"""
Gate reuse for the merge queue's Phase 7 (ADR-0021 amendment, #491).

When a passing full-mode check record already covers the exact tree, command and toolchain the queue
would test, the queue may skip its repeat run of the gate steps. The record is a cache hint that the queue
verifies, never an authority. decide_gate_reuse re-derives the expected key with the same checks.py code
`checks validate` uses, and every guard below is unconditional: no config can relax them. The first failing
guard wins, and any exception inside the decision is a miss, never a reuse.

diagnose_gate_step is the read-only counterpart: it reports, for the configured queue, every reason reuse can
never hit (it never changes a merge decision).

This module must not import merge_queue at load time, because merge_queue imports this module. The one
runtime use of merge_queue (is_tree_clean) is a lazy import inside the decision.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, List, Literal, Optional, Union

from . import git
from .checks import (
    DigestMismatch,
    ConfigKind,
    ExpectedFullKey,
    Found,
    KeyUnavailable,
    MinimumOnly,
    NoRecord,
    RecordsUnsafe,
    RecordUnparseable,
    classify_full_record,
    expected_full_key_detail,
    resolve_check_detail,
    resolve_check_timeout,
    worktree_tree,
)
from .deps import find_lockfile, installed_state, manifest_sha
from .models import _never

if TYPE_CHECKING:
    from .merge_queue import MergeQueueConfig, Step


# Every reason a reuse decision can miss. Ordered as the status output lists them.
MissReason = Literal[
    "disabled",
    "steps-unmappable",
    "command-mismatch",
    "tracked-state",
    "dirty-tree",
    "tree-mismatch",
    "stale-base",
    "digest-uncomputable",
    "deps-not-covered",
    "deps-unstamped",
    "records-unsafe",
    "record-unparseable",
    "minimum-record-only",
    "digest-mismatch",
    "no-record",
    "audit-write-failed",
    "error",
]

# Paths whose presence in the tested tree refuses reuse (Q2): committed config or committed check records
# could forge the record the queue would trust.
_GUARDED_PATHS = (".claude/repo-cache.json", ".claude/project.yaml")
_GUARDED_PREFIX = ".claude/check-record"

# The one documented invocation that installs a PR worktree's dependencies through deps.py (used in fix texts).
# It runs from the claude-helpers dir so the target repo's cwd is never on sys.path (a target `scripts/` or a
# PR's `scripts/workflow` would otherwise shadow the installed package); the PR worktree is passed by path.
GATE_SETUP_DEPS_ENSURE = (
    'cd "$CLAUDE_HELPERS_DIR" && PYTHONPATH="$CLAUDE_HELPERS_DIR" python3 -m scripts.workflow.cli deps ensure '
    '--worktree "$OLDPWD" --main-worktree "$MERGE_QUEUE_MAIN_WORKTREE"'
)


@dataclass(frozen=True)
class Reuse:
    """The gate may be skipped: a passing full record covers the expected key."""
    record_name: str
    written_at: float
    expected: ExpectedFullKey


@dataclass(frozen=True)
class Miss:
    """The gate must run. `reason` is one of MissReason; `detail` is for humans and never branched on."""
    reason: MissReason
    detail: str


GateReuse = Union[Reuse, Miss]


@dataclass(frozen=True)
class StepMatchProblem:
    """One reason reuse can never hit for the configured queue. `detail` is '<actual> vs <expected> (<source>); <fix>'."""
    reason: str
    detail: str


def queue_gate_step(config: "MergeQueueConfig") -> Optional["Step"]:
    """
    The one gate step, when the queue has exactly one step and none were dropped while loading the config.

    Returns None otherwise. A queue with dropped entries cannot prove what its gate was, so it cannot map.
    """
    if len(config.steps) == 1 and config.steps_dropped == 0:
        return config.steps[0]
    return None


def effective_gate_timeout(
    config: "MergeQueueConfig", step: "Step", worktree: Path, main_worktree: Optional[Path]
) -> int:
    """
    The run timeout the queue gives this step, and the one its record key is computed at (#491).

    An explicit step timeout_secs wins. Without one, a step that is byte-equal to the resolved full check
    command resolves its timeout exactly as `checks validate` does (checkTimeoutSecs and its fallbacks), so the
    key the queue looks up matches the key validate wrote; any other step keeps mutation_timeout_secs. Phase 7
    passes this same value to run_step, so the keyed limit and the enforced limit cannot diverge.
    """
    if step.timeout_secs is not None:
        return step.timeout_secs
    resolution = resolve_check_detail(worktree, main_worktree, mode="full")
    if resolution.command is None or step.cmd != resolution.command:
        return config.mutation_timeout_secs
    source_kind: ConfigKind = "project.yaml" if resolution.source == "project.yaml" else "repo-cache"
    timeout, _source = resolve_check_timeout(
        worktree, main_worktree, resolution.source_file, source_kind, resolution.source_scope,
    )
    return timeout


def decide_gate_reuse(
    config: "MergeQueueConfig",
    worktree: Path,
    main_worktree: Path,
    tested_sha: str,
    base_sha: str,
) -> GateReuse:
    """
    Decide whether the queue's gate steps may be skipped for tested_sha.

    The guards run in this fixed order and the first failure wins: kill switch, single step, command equal to
    the resolved full check, tracked-state refusal, clean tree, worktree tree equal to tested_sha^{tree}, a fresh
    origin/<base> equal to base_sha and an ancestor of tested_sha, the expected full key, the deps stamp (the
    PR worktree's install is proven by deps.py), then the record lookup.
    Any exception returns Miss("error"); there is no path that turns an error into Reuse.

    Not pure: guard 7 runs `git fetch origin <base>`, bounded by config.mutation_timeout_secs, and guard 5 and the
    toolchain probes run git and tool subprocesses in the worktree. A failed fetch is a Miss("error").
    """
    try:
        return _decide(config, worktree, main_worktree, tested_sha, base_sha)
    except Exception as e:
        return Miss("error", f"{type(e).__name__}: {e}")


def _decide(
    config: "MergeQueueConfig",
    worktree: Path,
    main_worktree: Path,
    tested_sha: str,
    base_sha: str,
) -> GateReuse:
    """The guarded decision body; decide_gate_reuse wraps it so that any exception is a miss."""
    # Lazy: merge_queue imports this module at load time.
    from .merge_queue import is_tree_clean

    # 1. Kill switch. Reuse stays enabled only for the exact boolean False (the default when the key is absent).
    # Any other value forces a miss. A non-boolean is rejected when merge-queue.json loads (validate_config_data),
    # so this branch is the second line of defence for a config built without that validation.
    if config.gate_reuse_disabled is not False:
        return Miss(
            "disabled",
            f"gate_reuse_disabled is set in merge-queue.json (value {config.gate_reuse_disabled!r})",
        )

    # 2. Exactly one step, none dropped.
    step = queue_gate_step(config)
    if step is None:
        return Miss(
            "steps-unmappable",
            f"{len(config.steps)} step(s) configured, {config.steps_dropped} dropped while loading",
        )

    # 3. The queue step must be byte-equal to the resolved full check command. No normalisation.
    resolved = resolve_check_detail(worktree, main_worktree, mode="full").command
    if step.cmd != resolved:
        return Miss("command-mismatch", "queue step is not the resolved full check command")

    # 4. Nothing that keys or forges a record may be tracked at the tested commit.
    tracked = _tracked_guarded_paths(worktree, tested_sha)
    if tracked:
        return Miss("tracked-state", f"tracked at tested_sha: {', '.join(tracked[:3])}")

    # 5. The PR worktree is clean.
    if not is_tree_clean(worktree):
        return Miss("dirty-tree", "worktree has uncommitted or untracked changes")

    # 6. The worktree's full working tree is exactly the tested tree.
    tree = worktree_tree(worktree)
    tested_tree = git.run_git_command(["rev-parse", f"{tested_sha}^{{tree}}"], cwd=worktree).strip()
    if tree is None or tree != tested_tree:
        return Miss("tree-mismatch", "worktree tree does not equal tested_sha^{tree}")

    # 7. Fresh base: origin/<base> is the base Phase 4 pinned, and it is an ancestor of the tested commit.
    try:
        git.run_git_command(["fetch", "origin", config.base], cwd=worktree, timeout=config.mutation_timeout_secs)
        fresh_base = git.run_git_command(["rev-parse", f"origin/{config.base}"], cwd=worktree).strip()
    except Exception as e:
        return Miss("error", f"fetch of origin/{config.base} failed: {type(e).__name__}: {e}")
    if fresh_base != base_sha or not git.is_ancestor(base_sha, tested_sha, cwd=worktree):
        return Miss("stale-base", "origin/base moved or is not an ancestor of tested_sha")

    # 8. The expected full key, at the effective step timeout (the same value Phase 7 hands run_step).
    step_timeout = effective_gate_timeout(config, step, worktree, main_worktree)
    key = expected_full_key_detail(worktree, main_worktree, timeout=step_timeout)
    prefix = "expected full key could not be computed for this tree"
    if isinstance(key, KeyUnavailable):
        return Miss("digest-uncomputable", f"{prefix}; cause: {key.cause}: {key.detail}")
    expected = key
    if expected.tree != tree:
        return Miss(
            "digest-uncomputable",
            f"{prefix}; cause: tree-changed: the key was built for tree {expected.tree}, the worktree tree is {tree}",
        )

    # 8b. The PR worktree's dependencies must be proven installed by the deps stamp.
    deps_miss = _deps_guard(worktree)
    if deps_miss is not None:
        return deps_miss

    # 9. The record lookup, mapped one-to-one.
    lookup = classify_full_record(worktree, expected.key)
    # Lookup misses record the inputs that produced the key, so a permanent miss can be traced to its cause.
    context = (
        f"run timeout {step_timeout}s, command digest {expected.command_digest[:12]}, "
        f"toolchain digest {expected.toolchain_digest[:12]}"
    )
    if isinstance(lookup, Found):
        return Reuse(record_name=lookup.name, written_at=lookup.record.written_at, expected=expected)
    if isinstance(lookup, RecordUnparseable):
        return Miss(
            "record-unparseable",
            f"the record at the expected name does not parse as a passing full record ({context})",
        )
    if isinstance(lookup, MinimumOnly):
        return Miss("minimum-record-only", f"only a minimum-mode record exists for this tree and digest ({context})")
    if isinstance(lookup, DigestMismatch):
        return Miss("digest-mismatch", f"a full record exists for this tree under a different digest ({context})")
    if isinstance(lookup, NoRecord):
        return Miss("no-record", f"no full record exists for the expected key ({context})")
    if isinstance(lookup, RecordsUnsafe):
        return Miss("records-unsafe", f"the records directory or a record file is a symlink ({context})")
    _never(lookup)


def _deps_guard(worktree: Path) -> Optional[Miss]:
    """
    Proof that the PR worktree's install came from deps.py (ADR-0021 #609), or the Miss that says why not.

    Checked in order: a table (JavaScript) lockfile and no ambiguity; a deps stamp present; the stamp records a
    lockfile; the stamp's manifest hash equals the current manifest hash. It never turns a miss into a hit.
    """
    lockfile, ambiguous = find_lockfile(worktree)
    if ambiguous is not None:
        return Miss(
            "deps-not-covered",
            f"ambiguous lockfiles ({ambiguous}): the deps stamp cannot prove an install",
        )
    if lockfile is None:
        return Miss(
            "deps-not-covered",
            "no JavaScript lockfile from the deps table: the deps stamp cannot prove an install for this repo, "
            "so reuse cannot hit",
        )
    state = installed_state(worktree)
    if state is None:
        return Miss("deps-not-covered", "the deps stamp could not be read, so it cannot prove an install")
    if state == {"stamp": "absent"}:
        return Miss(
            "deps-unstamped",
            "no deps stamp in this worktree: dependencies were not installed through deps ensure; run deps ensure",
        )
    if state["lockfile_sha256"] == "none":
        return Miss("deps-not-covered", "the deps stamp records no lockfile")
    current = manifest_sha(worktree)
    if state["manifest_sha256"] != current:
        return Miss(
            "deps-unstamped",
            f"deps stamp manifest {state['manifest_sha256'][:12]} differs from current manifest {current[:12]}; "
            "run deps ensure",
        )
    return None


def diagnose_gate_step(
    config: "MergeQueueConfig", worktree: Path, main_worktree: Optional[Path]
) -> List[StepMatchProblem]:
    """
    Every reason reuse can never hit for the configured queue, or [] when it can hit. Read-only; never raises.

    Uses the same helpers as the guards. A problem is reported with its actual and expected values and a fix.
    """
    try:
        return _diagnose(config, worktree, main_worktree)
    except Exception as e:
        return [StepMatchProblem(
            "resolution-error",
            f"{type(e).__name__}: {e} vs a readable queue, check and deps state (gate diagnosis); "
            "fix: make sure the PR worktree and the main worktree are readable git worktrees",
        )]


def _diagnose(
    config: "MergeQueueConfig", worktree: Path, main_worktree: Optional[Path]
) -> List[StepMatchProblem]:
    problems: List[StepMatchProblem] = []
    if config.gate_reuse_disabled is not False:
        problems.append(StepMatchProblem(
            "disabled",
            f"gate_reuse_disabled={config.gate_reuse_disabled!r} vs False (merge-queue.json); "
            "fix: remove gate_reuse_disabled or set it to false",
        ))

    step = queue_gate_step(config)
    if step is None:
        problems.append(StepMatchProblem(
            "steps-unmappable",
            f"{len(config.steps)} step(s), {config.steps_dropped} dropped vs exactly one step, none dropped "
            "(merge-queue.json steps); fix: keep one gate step and move extra commands such as install into gate_setup",
        ))

    resolution = resolve_check_detail(worktree, main_worktree, mode="full")
    source = str(resolution.source_file or resolution.source or "no source")
    if resolution.command is None:
        problems.append(StepMatchProblem(
            "no-resolved-check",
            f"no full check command resolves vs a resolved full check command ({source}); "
            f"fix: configure the full check so it resolves in this repo ({resolution.failure_reason or 'no reason given'})",
        ))

    if step is not None:
        if resolution.command is not None and step.cmd != resolution.command:
            problems.append(StepMatchProblem(
                "command-mismatch",
                f"queue step {step.cmd!r} vs resolved {resolution.command!r} ({source}); "
                "fix: make the queue step byte-equal to the resolved check and move install into gate_setup",
            ))
        tracked = _tracked_guarded_paths(worktree, "HEAD")
        if tracked:
            problems.append(StepMatchProblem(
                "tracked-state",
                f"tracked at HEAD: {', '.join(tracked[:3])} vs no guarded path tracked (_GUARDED_PATHS); "
                "fix: untrack these paths on the PR branch",
            ))
        if step.timeout_secs is not None and resolution.command is not None:
            source_kind: ConfigKind = "project.yaml" if resolution.source == "project.yaml" else "repo-cache"
            resolved_timeout, timeout_source = resolve_check_timeout(
                worktree, main_worktree, resolution.source_file, source_kind, resolution.source_scope,
            )
            if step.timeout_secs != resolved_timeout:
                problems.append(StepMatchProblem(
                    "timeout-skew",
                    f"step timeout_secs {step.timeout_secs}s vs resolved check timeout {resolved_timeout}s "
                    f"({timeout_source}); fix: remove timeout_secs or set it to {resolved_timeout}",
                ))

    lockfile, ambiguous = find_lockfile(worktree)
    if lockfile is None:
        if ambiguous is not None:
            detail = (
                f"ambiguous lockfiles ({ambiguous}): this repo installs outside deps.py (no single JavaScript "
                "lockfile), so gate reuse can never hit here; keep your own install in gate_setup"
            )
        else:
            detail = (
                "this repo installs outside deps.py (no JavaScript lockfile), so gate reuse can never hit here; "
                "keep your own install in gate_setup"
            )
        problems.append(StepMatchProblem("deps-not-covered", detail))
    else:
        has_deps_ensure = any("deps ensure" in cmd for cmd in config.gate_setup)
        is_main_checkout = main_worktree is not None and worktree.resolve() == main_worktree.resolve()
        if is_main_checkout:
            if not has_deps_ensure:
                # The main checkout's stamp is not evidence that PR worktrees get one, so it does not count.
                problems.append(StepMatchProblem(
                    "deps-unstamped",
                    "the main checkout's deps stamp does not show that PR worktrees get one; "
                    f"{_gate_setup_entry_advice(has_deps_ensure)}; "
                    "a custom install goes in commands.install in the main worktree's .claude/project.yaml",
                ))
        else:
            # A PR worktree is judged by the guard itself, so status never says reuse can hit when the guard
            # would refuse. gate_setup runs only after a miss, so a deps ensure entry there cannot supply the
            # stamp this decision reads.
            miss = _deps_guard(worktree)
            if miss is not None and miss.reason == "deps-unstamped":
                problems.append(StepMatchProblem(
                    "deps-unstamped",
                    f"{miss.detail}; the stamp must exist in the PR worktree before its check record is written "
                    "and before the queue decides, so run deps ensure when the worktree is created or before "
                    "checks validate (gate_setup runs only after a miss and cannot supply it); "
                    f"{_gate_setup_entry_advice(has_deps_ensure)}; "
                    "a custom install goes in commands.install in the main worktree's .claude/project.yaml",
                ))
            elif miss is not None:
                problems.append(StepMatchProblem(miss.reason, miss.detail))
    return problems


def _gate_setup_entry_advice(present: bool) -> str:
    """The pasteable gate_setup list entry for deps ensure, with the raw shell command it holds."""
    verb = "keep this entry in" if present else "add this entry to"
    return (
        f"{verb} the gate_setup list in merge-queue.json: {json.dumps(GATE_SETUP_DEPS_ENSURE)} "
        f"(shell command: {GATE_SETUP_DEPS_ENSURE})"
    )


def _tracked_guarded_paths(worktree: Path, tested_sha: str) -> List[str]:
    """Guarded paths present in the tested commit's tree (ls-tree lists literal paths, so filter in Python)."""
    listing = git.run_git_command(["ls-tree", "-r", "-z", "--name-only", tested_sha], cwd=worktree)
    return [
        path
        for path in listing.split("\0")
        if path in _GUARDED_PATHS or path.startswith(_GUARDED_PREFIX)
    ]
