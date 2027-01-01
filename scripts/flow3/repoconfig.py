"""
A repo's own Flow v3 process: its flow.yaml (PLAN.md section 9), plus init-time detection and the
doctor that proves the file works against the untouched base before any ticket runs.

The file is looked up outside the repo first, at `<config home>/<owner>.<name>.flow.yaml`
(~/.claude/claude-helpers by default), then at `<repo_root>/.claude/flow.yaml`. The outside file wins
whole: the two are never merged. So a repo needs nothing checked in or ignored to run a flow.
"""

import dataclasses
import hashlib
import json
import math
import posixpath
import re
import shlex
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple, cast

import yaml  # type: ignore[import-untyped]

from scripts.flow3 import check_shape, checks, config, gitops, scratch
from scripts.flow3.paths import config_home, repo_dir
from scripts.testctl import guard as test_guard
from scripts.workflow import repo_identity
from scripts.workflow.fsutil import atomic_write_text, read_json_object

CONFIG_RELPATH = ".claude/flow.yaml"
# How the user runs this driver; the name every next-step hint shows. Not `flow3`, which is not installed.
DRIVER = "python3 -m scripts.flow3"
_MODELS = ("haiku", "sonnet", "opus", "fable")
_PROVIDERS = ("github", "local")
_TOP_KEYS = ("base", "provider", "install", "format", "commit_hooks", "check", "merge", "protected_paths", "principles",
             "budget", "models", "questions", "comments", "plan", "tests", "deps")
_CHECK_KEYS = ("fast", "full", "tests", "timeout_secs", "base", "per_unit", "confirm_red", "max_concurrent",
               "max_concurrent_short", "sweep_every", "collect")
_QUESTION_KEYS = ("trust", "epic_answers", "confirm_plan", "panel_stances", "consensus", "stakes", "file_signoff")
_STAKES = ("off", "low")
_EPIC_ANSWERS = ("apply", "suggest", "off")
_CONSENSUS = ("show", "apply")
_COMMENT_KEYS = ("trust_org_members",)
_PLAN_KEYS = ("split_over_units",)
_DEPS_KEYS = ("strict_closed",)
# RepoConfig field -> dotted key, for every setting that widens trust. A flow.yaml in the repo cannot set these;
# clamp_in_repo caps them, so only the file outside the repo can.
TRUST_WIDENING: Dict[str, str] = {
    "questions_trust": "questions.trust",
    "questions_epic_answers": "questions.epic_answers",
    "questions_confirm_plan": "questions.confirm_plan",
    "questions_file_signoff": "questions.file_signoff",
    "questions_consensus": "questions.consensus",
    "comments_trust_org_members": "comments.trust_org_members",
    "soft_usd": "budget.soft_usd",
    "hard_usd": "budget.hard_usd",
}
# Every other RepoConfig field (except source and ignored). The command keys and protected_paths are an open gap:
# a repo's in-repo file can still set them, tracked in #729.
NOT_WIDENING: Tuple[str, ...] = (
    "base", "provider", "install", "check_fast", "check_full", "check_timeout_secs", "check_base",
    "merge_method", "merge_command", "pre_merge", "post_merge", "protected_paths", "principles", "models",
    "format_cmd", "commit_hooks", "check_per_unit", "check_confirm_red", "check_max_concurrent",
    "check_max_concurrent_short", "check_tests", "check_sweep_every",
    "check_tests_by_pattern", "check_collect", "questions_panel_stances", "plan_split_over_units", "tests_guard",
    # low is the default, so a file can only keep it or turn it off: it never widens trust past the default.
    "questions_stakes",
    "deps_strict_closed",
)
_TRUST = ("low", "normal")
Trust = Literal["low", "normal"]
EpicAnswers = Literal["apply", "suggest", "off"]
Consensus = Literal["show", "apply"]
Stakes = Literal["off", "low"]
ConfigSource = Literal["external", "in_repo"]
TESTS_PLACEHOLDER = "{files}"
# For runners that select tests by name and not by path (cargo, go): the files' names without the extension.
NAMES_PLACEHOLDER = "{names}"
_TESTS_PLACEHOLDERS = (TESTS_PLACEHOLDER, NAMES_PLACEHOLDER)
# The driver quotes the substituted paths itself, so a template that quotes the placeholder breaks them.
_QUOTED_PLACEHOLDER = re.compile(r"""['"]\{(?:files|names)\}['"]""")
_FILL_PLACEHOLDER = re.compile(r"\{files\}|\{names\}")


def _placeholder_in_quotes(template: str) -> str:
    """The placeholder ({files} or {names}) that sits inside a quoted span of the shell template, or ""."""
    quote = ""
    i = 0
    while i < len(template):
        ch = template[i]
        if quote:
            if ch == "\\" and quote == '"':
                i += 2
                continue
            if ch == quote:
                quote = ""
            elif template.startswith(_TESTS_PLACEHOLDERS, i):
                for ph in _TESTS_PLACEHOLDERS:
                    if template.startswith(ph, i):
                        return ph
        elif ch == "\\":
            i += 2
            continue
        elif ch in "'\"":
            quote = ch
        i += 1
    return ""


_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_MERGE_KEYS = ("method", "command", "pre_merge", "post_merge")
_BUDGET_KEYS = ("soft_usd", "hard_usd")
DEFAULT_PRINCIPLES = "docs/principles.md"
DEFAULT_TIMEOUT_SECS = 900


class ConfigError(Exception):
    """The repo's flow.yaml is missing or invalid. The message names the bad key."""


@dataclass(frozen=True)
class RepoConfig:
    base: str
    provider: str
    install: Optional[str]
    check_fast: str
    check_full: str
    check_timeout_secs: int
    check_base: bool
    merge_method: str
    merge_command: Optional[str]
    pre_merge: Tuple[str, ...]
    post_merge: Tuple[str, ...]
    protected_paths: Tuple[str, ...]
    principles: str
    soft_usd: float
    hard_usd: float
    models: Dict[str, str]
    format_cmd: Optional[str] = None
    commit_hooks: bool = True
    # per_unit: true runs the fast check after every unit of a stage; per_unit: false (default) runs it once
    # after all units. A tree that already has a result for a command is reused and never re-measured.
    check_per_unit: bool = False
    # Re-run a failing check once to rule out a flaky test before a fixer is called: true always, false never,
    # "auto" (default) only when the output names no failed test, lint finding or type error.
    check_confirm_red: checks.ConfirmRed = checks.CONFIRM_RED_AUTO
    # At most this many checks of this repo run at once on this machine; the rest wait in order. None: no limit.
    check_max_concurrent: Optional[int] = None
    # At most this many short checks (a static fast check, the ticket's own spec tests) run at once, in their own
    # lane beside the suite runs. None: CLAUDE_CHECK_MAX_CONCURRENT_SHORT, else 2. Unqueued when the main limit is 0.
    check_max_concurrent_short: Optional[int] = None
    # After this many merges since the last green sweep, the full check runs on the default branch's tip in the
    # background (mainsweep, `main-check`). 0 turns the sweep off.
    check_sweep_every: int = 5
    # The command that runs named test files, with {files} where the paths go (absolute, shell-quoted,
    # space-separated). With it the driver runs the ticket's own test files on their own, by exit code. With
    # neither form set, a ticket that has test files stops as `config`; the fast check never stands in for them.
    check_tests: Optional[str] = None
    # The same, per kind of file: (pattern, command) pairs from a `check.tests` mapping, in the order
    # written. The first pattern that matches a spec test file gives its command; a command may use
    # {names} (the files' names without the extension) where the runner selects tests by name. A spec
    # test file that no pattern matches stops the flow before any test is written.
    check_tests_by_pattern: Tuple[Tuple[str, str], ...] = ()
    # The command that says whether the full suite runs one test file: {files} is that one file's absolute,
    # shell-quoted path; exit 0 means it is run. Used by scripts/flow3/collection.py: ship runs it and it only informs.
    check_collect: Optional[str] = None
    # low (default): a principle or a step's recommendation never answers a judgment question; it is
    # shown on the card as the recommendation. normal: PLAN.md section 6 as written.
    questions_trust: Trust = "low"
    # What an earlier answer in the same epic does to a repeated question (docs/tower/USING.md "Epic groups").
    questions_epic_answers: EpicAnswers = "suggest"
    # A plan that needed no answer from the human still stops once and asks whether to continue, with the
    # decisions the plan made on its own shown beside it. False: such a plan goes straight on.
    questions_confirm_plan: bool = True
    # flow3 files, starts and queues no issue without the human's yes: what it would have filed alone goes on one
    # list, asked at the merge gate or after an early stop (signoff.py). False: it files as it goes, for later.
    questions_file_signoff: bool = True
    # Every seated expert and Carl give a stance on every open question (plan and review). Costs one call per
    # expert per batch.
    questions_panel_stances: bool = False
    # Whether to show panel consensus on eligible questions (show) or apply it as an answer (apply).
    questions_consensus: Consensus = "show"
    # low (default): a review question about low or nit findings only, in files this ticket changes, and not a risk
    # or purpose question, is settled with its recommended option and listed at the merge gate (#1118). off: carded.
    questions_stakes: Stakes = "low"
    # Trust GitHub org members as project members when reading issue comments for planning.
    comments_trust_org_members: bool = False
    # A plan with more units than this is offered a split into linked tickets (scripts/flow3/plan_split.py).
    # 0 turns it off. The plan stage acts on it in steps/plan_split_step.py.
    plan_split_over_units: int = 5
    # True (default): an issue closed without a merged pull request that reached origin/<base> is not met.
    # False: a closed issue counts as met (`why: closed`) on every path.
    deps_strict_closed: bool = True
    # The `tests:` mapping for the inform-only test guard at the merge gate (scripts/testctl/guard.py):
    # `caps.<id>` and `large_markers`. Validated by testctl's own parser; {} keeps the defaults.
    tests_guard: Dict[str, Any] = dataclasses.field(default_factory=dict)
    # Where this config was read from. parse() always leaves these at their defaults; only load() sets them.
    source: ConfigSource = "external"
    # (dotted key, requested value) for each trust-widening key the in-repo clamp lowered, in TRUST_WIDENING order.
    ignored: Tuple[Tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        """Validate that check.tests is either one command or a mapping, not both."""
        if self.check_tests and self.check_tests_by_pattern:
            raise ValueError("check.tests is either one command or a mapping, not both")


def tests_commands(cfg: RepoConfig) -> Tuple[str, ...]:
    """Every distinct `check.tests` command, in the order written."""
    out = [cfg.check_tests] if cfg.check_tests else []
    out += [command for _, command in cfg.check_tests_by_pattern]
    return tuple(dict.fromkeys(out))


def has_tests(cfg: RepoConfig) -> bool:
    """True when `check.tests` is set in either form, so spec tests can be measured on their own."""
    return bool(cfg.check_tests or cfg.check_tests_by_pattern)


def fast_runs_tests(cfg: RepoConfig) -> bool:
    """
    True when the fast check runs tests: it is the full check, or names a test runner. False means 'not sure',
    since check_shape.runs_test_suite only reports what it is sure of; callers must word warnings as
    'does not look like'.
    """
    return cfg.check_fast == cfg.check_full or check_shape.runs_test_suite(cfg.check_fast)


def tests_command_for(cfg: RepoConfig, path: str) -> Optional[str]:
    """
    The `check.tests` command that runs the test file at `path` (relative to the repo root), or None
    when no pattern matches it. The one-command form runs every file. A pattern matches like a
    protected path: `*.rs` matches at any depth, `tauri/src/` matches everything below it.
    """
    for pattern, command in cfg.check_tests_by_pattern:
        if gitops.match_any(path, [pattern]):
            return command
    return cfg.check_tests


def fill_tests_command(template: str, worktree: Path, files: List[str]) -> str:
    """Put the files into a `check.tests` command: {files} as absolute quoted paths, {names} as quoted stems."""
    if NAMES_PLACEHOLDER in template:
        for f in files:
            if Path(f).stem.startswith("-"):
                raise ConfigError("the spec test file %s has a name starting with \"-\", which the test runner would "
                                  "read as an option in place of {names}; rename the file" % f)
    paths = " ".join(shlex.quote(str(worktree / f)) for f in files)
    names = " ".join(shlex.quote(Path(f).stem) for f in files)
    values = {TESTS_PLACEHOLDER: paths, NAMES_PLACEHOLDER: names}
    # One pass: text inserted for one placeholder (a file name may contain "{names}") is never scanned again.
    return _FILL_PLACEHOLDER.sub(lambda m: values[m.group(0)], template)


def _tests_template(value: Any, where: str, allowed: Tuple[str, ...] = _TESTS_PLACEHOLDERS) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("%s: expected a non-empty command" % where)
    command = value.strip()
    if not any(ph in command for ph in allowed):
        if allowed == (TESTS_PLACEHOLDER,):
            raise ConfigError("%s: must contain %s where the test file path goes" % (where, TESTS_PLACEHOLDER))
        raise ConfigError("%s: must contain %s where the test file paths go (or %s for their names without "
                          "the extension)" % (where, TESTS_PLACEHOLDER, NAMES_PLACEHOLDER))
    m = _QUOTED_PLACEHOLDER.search(command)
    quoted = m.group(0).strip("'\"") if m else _placeholder_in_quotes(command)
    if quoted:
        raise ConfigError("%s: remove the quotes around %s; the driver quotes the paths itself" % (where, quoted))
    return command


def _collect_template(value: Any) -> str:
    """
    check.collect: a command with {files}, filled with one absolute path. {names} is refused, because a file's
    stem cannot tell apart two test files that share a name in different directories.
    """
    if isinstance(value, str) and NAMES_PLACEHOLDER in value:
        raise ConfigError("check.collect: must not contain %s; the command gets one absolute path in %s, and a "
                          "file's name alone cannot tell two files apart" % (NAMES_PLACEHOLDER, TESTS_PLACEHOLDER))
    return _tests_template(value, "check.collect", allowed=(TESTS_PLACEHOLDER,))


def _tests_rules(value: Any) -> Tuple[Optional[str], Tuple[Tuple[str, str], ...]]:
    """`check.tests` as (the one command, or None; the per-pattern pairs)."""
    if value is None:
        return None, ()
    if isinstance(value, dict):
        if not value:
            raise ConfigError("check.tests: the mapping is empty; give at least one pattern and its command")
        pairs = []
        for pattern, command in value.items():
            if not isinstance(pattern, str) or not pattern.strip():
                raise ConfigError("check.tests: each key must be a file pattern such as \"*.rs\"")
            pairs.append((pattern.strip(), _tests_template(command, "check.tests[%s]" % pattern.strip())))
        return None, tuple(pairs)
    return _tests_template(value, "check.tests"), ()


@dataclass(frozen=True)
class DoctorReport:
    ok: bool
    lines: Tuple[str, ...]
    # Set by check_tests_command when no base file matched the pattern, so the tests command never ran.
    # ok is still True then: a skip is not a failure, but a caller must not report that the command ran.
    # Invariant: tests_skipped implies ok and sample == "" (a skip is never a failure, and a run always has a sample).
    tests_skipped: bool = False
    # The base file the tests command was filled in with, or "" when none was used (a skip, or an early FAIL).
    sample: str = ""


# ---------------------------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------------------------

def _mapping(value: Any, where: str) -> Dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError("%s: expected a mapping" % where)
    return value


def _no_unknown(d: Dict[str, Any], allowed: Tuple[str, ...], prefix: str) -> None:
    for key in d:
        if key not in allowed:
            raise ConfigError("unknown key %s%s (allowed: %s)" % (prefix, key, ", ".join(allowed)))


def _string(d: Dict[str, Any], key: str, where: str, default: Optional[str]) -> Optional[str]:
    if key not in d or d[key] is None:
        return default
    value = d[key]
    if not isinstance(value, str) or not value.strip():
        raise ConfigError("%s: expected a non-empty string" % where)
    return value.strip()


def _string_list(d: Dict[str, Any], key: str, where: str) -> Tuple[str, ...]:
    value = d.get(key)
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ConfigError("%s: expected a list of non-empty strings" % where)
    return tuple(v.strip() for v in value)


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ConfigError("%s: expected a finite positive number" % where)
    return float(value)


def _bool(d: Dict[str, Any], key: str, where: str, default: bool) -> bool:
    """A boolean key of a mapping: `default` when absent, else the value, which must be true or false."""
    if key not in d:
        return default
    value = d[key]
    if not isinstance(value, bool):
        raise ConfigError("%s: expected true or false" % where)
    return value


def check_epic_answers(value: Any) -> str:
    """The one validation of `questions.epic_answers` (apply, suggest or off); used by parse and by init."""
    if value not in _EPIC_ANSWERS:
        raise ConfigError("questions.epic_answers: must be apply, suggest or off, got %r" % (value,))
    return str(value)


def check_consensus(value: Any, panel_stances: bool) -> str:
    """The one validation of `questions.consensus` (show or apply); used by parse and by init."""
    if value not in _CONSENSUS:
        raise ConfigError("questions.consensus: must be show or apply, got %r" % (value,))
    if value == "apply" and not panel_stances:
        raise ConfigError("questions.consensus: apply needs questions.panel_stances: true (consensus reads the stance views)")
    return str(value)


def parse(text: str) -> RepoConfig:
    """Parse flow.yaml text. Raises ConfigError naming the bad key."""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError("not valid YAML: %s" % exc)
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError("the file must be a mapping of keys")
    _no_unknown(raw, _TOP_KEYS, "")

    base = _string(raw, "base", "base", "main") or "main"
    provider = _string(raw, "provider", "provider", "github") or "github"
    if provider not in _PROVIDERS:
        raise ConfigError("provider: must be one of %s, got %r" % ("/".join(_PROVIDERS), provider))
    install = _string(raw, "install", "install", None)
    format_cmd = _string(raw, "format", "format", None)
    commit_hooks: Any = raw.get("commit_hooks", True)
    if not isinstance(commit_hooks, bool):
        raise ConfigError("commit_hooks: expected true or false")

    chk = _mapping(raw.get("check"), "check")
    _no_unknown(chk, _CHECK_KEYS, "check.")
    full = _string(chk, "full", "check.full", None)
    if full is None:
        raise ConfigError("check.full: required (the command that proves the repo is green)")
    fast = _string(chk, "fast", "check.fast", full) or full
    timeout: Any = chk.get("timeout_secs", DEFAULT_TIMEOUT_SECS)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        raise ConfigError("check.timeout_secs: expected a positive integer")

    check_base: Any = chk.get("base", False)
    if not isinstance(check_base, bool):
        raise ConfigError("check.base: expected true or false")

    per_unit: Any = chk.get("per_unit", False)
    if not isinstance(per_unit, bool):
        raise ConfigError("check.per_unit: expected true or false")
    confirm_red: Any = chk.get("confirm_red", checks.CONFIRM_RED_AUTO)
    if not isinstance(confirm_red, bool) and confirm_red != checks.CONFIRM_RED_AUTO:
        raise ConfigError("check.confirm_red: expected true, false or auto")

    max_concurrent: Any = chk.get("max_concurrent")
    if max_concurrent is not None and (isinstance(max_concurrent, bool) or not isinstance(max_concurrent, int)
                                       or max_concurrent < 1):
        raise ConfigError("check.max_concurrent: expected a positive integer")
    max_short: Any = chk.get("max_concurrent_short")
    if max_short is not None and (isinstance(max_short, bool) or not isinstance(max_short, int) or max_short < 1):
        raise ConfigError("check.max_concurrent_short: expected a positive integer")

    sweep_every: Any = chk.get("sweep_every", 5)
    if isinstance(sweep_every, bool) or not isinstance(sweep_every, int) or sweep_every < 0:
        raise ConfigError("check.sweep_every: expected a non-negative integer (0 turns the sweep off)")

    tests, tests_by_pattern = _tests_rules(chk.get("tests"))
    collect = _collect_template(chk["collect"]) if chk.get("collect") is not None else None

    qst = _mapping(raw.get("questions"), "questions")
    _no_unknown(qst, _QUESTION_KEYS, "questions.")
    trust = qst.get("trust", "low")
    if trust not in _TRUST:
        raise ConfigError("questions.trust: must be low or normal, got %r" % (trust,))
    epic_answers = check_epic_answers(qst.get("epic_answers", "suggest"))
    confirm_plan = _bool(qst, "confirm_plan", "questions.confirm_plan", True)
    file_signoff = _bool(qst, "file_signoff", "questions.file_signoff", True)
    panel_stances = _bool(qst, "panel_stances", "questions.panel_stances", False)
    consensus = check_consensus(qst.get("consensus", "show"), panel_stances)
    stakes = qst.get("stakes", "low")
    if stakes is False:  # YAML 1.1 reads a bare `off` as false; mean "off", as written (#1117 F10)
        stakes = "off"
    if stakes not in _STAKES:
        raise ConfigError("questions.stakes: must be off or low, got %r" % (stakes,))

    pln = _mapping(raw.get("plan"), "plan")
    _no_unknown(pln, _PLAN_KEYS, "plan.")
    split_over: Any = pln.get("split_over_units", 5)
    if isinstance(split_over, bool) or not isinstance(split_over, int) or split_over < 0:
        raise ConfigError("plan.split_over_units: expected a non-negative integer (0 turns the split offer off)")

    dps = _mapping(raw.get("deps"), "deps")
    _no_unknown(dps, _DEPS_KEYS, "deps.")
    strict_closed = _bool(dps, "strict_closed", "deps.strict_closed", True)

    cmt = _mapping(raw.get("comments"), "comments")
    _no_unknown(cmt, _COMMENT_KEYS, "comments.")
    comments_trust = _bool(cmt, "trust_org_members", "comments.trust_org_members", False)

    mrg = _mapping(raw.get("merge"), "merge")
    _no_unknown(mrg, _MERGE_KEYS, "merge.")
    method = _string(mrg, "method", "merge.method", "squash") or "squash"
    if method not in ("squash", "command"):
        raise ConfigError("merge.method: must be squash or command, got %r" % method)
    command = _string(mrg, "command", "merge.command", None)
    if method == "command" and command is None:
        raise ConfigError("merge.command: required when merge.method is command")
    pre = _string_list(mrg, "pre_merge", "merge.pre_merge")
    post = _string_list(mrg, "post_merge", "merge.post_merge")

    protected = _string_list(raw, "protected_paths", "protected_paths")
    principles = _string(raw, "principles", "principles", DEFAULT_PRINCIPLES) or DEFAULT_PRINCIPLES

    bud = _mapping(raw.get("budget"), "budget")
    _no_unknown(bud, _BUDGET_KEYS, "budget.")
    soft = _number(bud["soft_usd"], "budget.soft_usd") if "soft_usd" in bud else config.SOFT_BUDGET_USD
    hard = _number(bud["hard_usd"], "budget.hard_usd") if "hard_usd" in bud else config.HARD_BUDGET_USD
    if soft > hard:
        raise ConfigError("budget.soft_usd: must not exceed budget.hard_usd")

    mdl = _mapping(raw.get("models"), "models")
    models: Dict[str, str] = {}
    for role, model in mdl.items():
        if not isinstance(role, str) or (role != "*" and role not in config.MODELS):
            raise ConfigError("models.%s: unknown role" % (role,))
        if model not in _MODELS:
            raise ConfigError("models.%s: must be one of %s, got %r" % (role, "/".join(_MODELS), model))
        models[role] = model

    tests_guard = raw.get("tests")
    try:
        test_guard.parse_config(tests_guard)
    except test_guard.ConfigError as exc:
        raise ConfigError(str(exc))

    return RepoConfig(base=base, provider=provider, install=install, check_fast=fast, check_full=full,
                      check_timeout_secs=timeout, check_base=check_base, merge_method=method, merge_command=command,
                      pre_merge=pre, post_merge=post, protected_paths=protected,
                      principles=principles, soft_usd=soft, hard_usd=hard, models=models,
                      format_cmd=format_cmd, commit_hooks=commit_hooks,
                      check_per_unit=per_unit, check_confirm_red=confirm_red, check_max_concurrent=max_concurrent,
                      check_max_concurrent_short=max_short, check_sweep_every=sweep_every,
                      check_tests=tests, check_tests_by_pattern=tests_by_pattern, check_collect=collect,
                      questions_trust="normal" if trust == "normal" else "low",
                      questions_epic_answers=cast(EpicAnswers, epic_answers),
                      questions_confirm_plan=confirm_plan, questions_file_signoff=file_signoff,
                      questions_panel_stances=panel_stances,
                      questions_consensus=cast(Consensus, consensus),
                      questions_stakes=cast(Stakes, stakes),
                      comments_trust_org_members=comments_trust,
                      plan_split_over_units=split_over, deps_strict_closed=strict_closed,
                      tests_guard=dict(tests_guard or {}))


def external_config_file(repo_root: Path) -> Path:
    """The repo's flow.yaml outside the repo: <config home>/<owner>.<name>.flow.yaml."""
    return config_home() / ("%s.flow.yaml" % repo_key(repo_root))


def external_principles_file(repo_root: Path) -> Path:
    """The repo's principles file outside the repo: <config home>/<owner>.<name>.principles.md."""
    return config_home() / ("%s.principles.md" % repo_key(repo_root))


def config_source(repo_root: Path) -> ConfigSource:
    """'external' when the flow.yaml outside the repo exists (it wins whole), else 'in_repo'."""
    return "external" if external_config_file(repo_root).is_file() else "in_repo"


def always_protected(cfg: RepoConfig) -> List[str]:
    """
    Paths an agent may never edit, whatever the unit allows: the driver's own config, then the principles
    file as written and, when it differs, in normalised repo-relative form (so `./docs/p.md` and `docs//p.md`
    protect `docs/p.md`, the path git reports). An absolute path is left as written.
    """
    raw = cfg.principles
    normal = posixpath.normpath(raw.replace("\\", "/"))
    out: List[str] = []
    for path in (CONFIG_RELPATH, raw, normal):
        if path not in out:
            out.append(path)
    return out


def is_always_protected(path: str, cfg: RepoConfig) -> bool:
    """
    True when `path` matches an always-protected path, ignoring case. The user's platform (macOS) is
    case-insensitive by default, so `.Claude/flow.yaml` names the same file as `.claude/flow.yaml`.
    """
    return gitops.match_protected(path, always_protected(cfg))


def config_file(repo_root: Path) -> Path:
    """The flow.yaml in force: the one outside the repo when it exists, else <repo_root>/.claude/flow.yaml."""
    return external_config_file(repo_root) if config_source(repo_root) == "external" else repo_root / CONFIG_RELPATH


def _as_text(value: Any) -> str:
    return ("true" if value else "false") if isinstance(value, bool) else str(value)


def clamp_in_repo(cfg: RepoConfig) -> RepoConfig:
    """
    Cap every trust-widening setting to its safe value, for a flow.yaml read from inside the repo: a repo's
    own file cannot widen trust, only the file outside the repo can. Returns the config with source 'in_repo'
    and `ignored` listing (dotted key, requested value) for each key that changed, in TRUST_WIDENING order.
    """
    soft = min(cfg.soft_usd, config.SOFT_BUDGET_USD)
    hard = min(cfg.hard_usd, config.HARD_BUDGET_USD)
    if soft > hard:
        soft = hard
    safe: Dict[str, Any] = {
        "questions_trust": "low" if cfg.questions_trust == "normal" else cfg.questions_trust,
        "questions_epic_answers": "suggest" if cfg.questions_epic_answers == "apply" else cfg.questions_epic_answers,
        "questions_confirm_plan": True if not cfg.questions_confirm_plan else cfg.questions_confirm_plan,
        "questions_file_signoff": True,
        "questions_consensus": "show" if cfg.questions_consensus == "apply" else cfg.questions_consensus,
        "comments_trust_org_members": False if cfg.comments_trust_org_members else cfg.comments_trust_org_members,
        "soft_usd": soft,
        "hard_usd": hard,
    }
    changes: Dict[str, Any] = {}
    pairs: List[Tuple[str, str]] = []
    for field, key in TRUST_WIDENING.items():
        requested = getattr(cfg, field)
        if safe[field] != requested:
            changes[field] = safe[field]
            pairs.append((key, _as_text(requested)))
    return dataclasses.replace(cfg, source="in_repo", ignored=tuple(pairs), **changes)


def load(repo_root: Path) -> RepoConfig:
    """Read the flow.yaml in force (see config_file). Raises ConfigError when it is missing or invalid."""
    # The source is decided once, so the file read and the clamp decision always agree.
    source = config_source(repo_root)
    path = external_config_file(repo_root) if source == "external" else repo_root / CONFIG_RELPATH
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        raise ConfigError("no flow.yaml at %s or %s (run `%s init`)"
                          % (external_config_file(repo_root), CONFIG_RELPATH, DRIVER))
    cfg = parse(text)
    return clamp_in_repo(cfg) if source == "in_repo" else cfg


def ignored_lines(cfg: RepoConfig, repo_root: Path) -> List[str]:
    """WARN lines for trust-widening keys an in-repo flow.yaml asked for and was not given. [] when none."""
    if not cfg.ignored:
        return []
    outside = external_config_file(repo_root)
    lines = ["WARN in-repo config: %d trust-widening key(s) ignored; the config in force is the in-repo %s, "
             "which cannot widen trust; to use them, copy it to %s, then delete every key you do not want to "
             "grant: everything in the outside file takes effect, including the ignored keys listed here and the "
             "command keys." % (len(cfg.ignored), CONFIG_RELPATH, outside)]
    for key, value in cfg.ignored:
        lines.append("WARN ignored %s: %s; put it in %s to use it" % (key, value, outside))
    return lines


def in_repo_command_line(cfg: RepoConfig, repo_root: Path) -> Optional[str]:
    """A WARN line when the config in force is the in-repo file, whose commands run as written. None for external."""
    if cfg.source == "external":
        return None
    return ("WARN in-repo config: commands (install, format, check.*, merge.*) and protected_paths are still read "
            "from %s and run as written; review changes to it like code" % CONFIG_RELPATH)


def config_hash(repo_root: Path) -> str:
    """sha256 of the bytes of the flow.yaml in force."""
    return hashlib.sha256(config_file(repo_root).read_bytes()).hexdigest()


# ---------------------------------------------------------------------------------------------
# Repo name and detection
# ---------------------------------------------------------------------------------------------

def _git_out(repo_root: Path, args: List[str]) -> str:
    try:
        return gitops.git(args, repo_root, check=False)
    except gitops.GitError:
        return ""


def repo_name(repo_root: Path) -> str:
    """
    The repo's name for state directories: the last path component of the origin URL without `.git`,
    else the directory name. Always a safe single path component.
    """
    name = repo_identity.repo_name(repo_root, strict=False)
    if name is None:
        raise ConfigError("could not determine repo identity")
    return name


def repo_key(repo_root: Path) -> str:
    """
    The repo's name for config kept outside the repo: `<owner>.<name>` from the origin URL, so two
    repos with the same name under different owners do not share a file. Falls back to repo_name.
    """
    key = repo_identity.repo_key(repo_root, strict=False)
    if key is None:
        raise ConfigError("could not determine repo identity")
    return key


def _recipes(text: str) -> List[str]:
    return re.findall(r"^([A-Za-z_][A-Za-z0-9_-]*)\b[^:=\n]*:(?!=)", text, re.MULTILINE)


def _detect_check(repo_root: Path) -> Dict[str, str]:
    for name in ("justfile", "Justfile", ".justfile"):
        jf = repo_root / name
        if jf.is_file():
            recipes = _recipes(jf.read_text(encoding="utf-8", errors="replace"))
            if "check" in recipes:
                static = check_shape.static_command("just", recipes)
                fast = "just check-minimum" if "check-minimum" in recipes else static or "just check"
                return {"full": "just check", "fast": fast}
    pkg = repo_root / "package.json"
    if pkg.is_file():
        try:
            scripts = json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {})
        except (ValueError, AttributeError):
            scripts = {}
        if isinstance(scripts, dict):
            for key in ("check", "test"):
                if key in scripts:
                    cmd = "npm run " + key
                    return {"full": cmd, "fast": check_shape.static_command("npm run", scripts) or cmd}
    for name in ("Makefile", "makefile", "GNUmakefile"):
        mk = repo_root / name
        if mk.is_file():
            targets = re.findall(r"^([A-Za-z_][A-Za-z0-9_-]*)\s*:(?!=)",
                                 mk.read_text(encoding="utf-8", errors="replace"), re.MULTILINE)
            for key in ("check", "test"):
                if key in targets:
                    cmd = "make " + key
                    return {"full": cmd, "fast": check_shape.static_command("make", targets) or cmd}
    return {}


def detect(repo_root: Path) -> Dict[str, Any]:
    """
    What `flow3 init` can work out alone, in the same nested shape `render` takes:
    {"base", "provider", "install" (or None), "check": {"fast", "full"} (empty when nothing found)}.
    """
    head = _git_out(repo_root, ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"])
    base = head.split("/", 1)[1] if "/" in head else ""
    if not base:
        base = _git_out(repo_root, ["branch", "--show-current"]) or "main"
    origin = _git_out(repo_root, ["remote", "get-url", "origin"])
    provider = "github" if "github.com" in origin else "local"
    install: Optional[str] = None
    if (repo_root / "package-lock.json").is_file():
        install = "npm ci"
    elif (repo_root / "requirements.txt").is_file():
        install = "pip install -r requirements.txt"
    return {"base": base, "provider": provider, "install": install, "check": _detect_check(repo_root)}


def _q(value: str) -> str:
    """A YAML double-quoted scalar (JSON strings are valid YAML)."""
    return json.dumps(value)


def _qlist(values: Any) -> str:
    return "[" + ", ".join(_q(str(v)) for v in values) + "]"


def _tests_lines(value: Any, indent: str) -> List[str]:
    """The `tests:` key as YAML lines: one quoted command, or a block mapping of pattern to command."""
    if isinstance(value, dict):
        return [indent + "tests:"] + ["%s  %s: %s" % (indent, _q(str(k)), _q(str(v))) for k, v in value.items()]
    return ["%stests: %s" % (indent, _q(str(value)))]


def render(values: Dict[str, Any]) -> str:
    """
    The flow.yaml text for `values` (the shape `detect` returns, plus optional `merge`,
    `protected_paths`, `principles`, `budget`, `models`). Missing keys get their defaults.
    """
    chk = values.get("check") or {}
    mrg = values.get("merge") or {}
    bud = values.get("budget") or {}
    trust_value = str((values.get("questions") or {}).get("trust") or "low")
    if trust_value not in _TRUST:
        raise ConfigError("questions.trust: must be low or normal, got %r" % trust_value)
    epic_value = check_epic_answers((values.get("questions") or {}).get("epic_answers") or "suggest")
    qvals = values.get("questions") or {}
    cvals = values.get("comments") or {}
    confirm_plan_value = _bool(qvals, "confirm_plan", "questions.confirm_plan", True)
    file_signoff_value = _bool(qvals, "file_signoff", "questions.file_signoff", True)
    stances_value = _bool(qvals, "panel_stances", "questions.panel_stances", False)
    consensus_value = check_consensus(qvals.get("consensus", "show"), stances_value)
    comments_trust_value = _bool(cvals, "trust_org_members", "comments.trust_org_members", False)
    full = chk.get("full")
    fast = chk.get("fast") or full
    lines = [
        "# Flow v3: how this repo is built, checked, and merged. Committed; read by `flow3`.",
        "# Run `flow3 doctor` after editing: it proves the config and install work on a clean base.",
        "",
        "# The branch tickets start from and merge into.",
        "base: %s" % _q(str(values.get("base") or "main")),
        "# github (uses gh) or local (a bare remote; for tests).",
        "provider: %s" % _q(str(values.get("provider") or "github")),
    ]
    if values.get("install"):
        lines += ["# Run in a fresh worktree before checks.", "install: %s" % _q(str(values["install"]))]
    else:
        lines += ["# install: <command run in a fresh worktree before checks>"]
    if values.get("format"):
        lines += ["# Run before each commit the driver makes.", "format: %s" % _q(str(values["format"]))]
    else:
        lines += ["# format: <command that fixes formatting; run before each commit the driver makes>"]
    if values.get("commit_hooks") is False:
        lines += ["# The driver's own commits on the flow branch skip the repo's commit hooks.",
                  "commit_hooks: false"]
    else:
        lines += ["# commit_hooks: false   (the driver's commits skip commit hooks; its checks still gate)"]
    lines += ["", "check:"]
    if full:
        lines += ["  # Intended shape: fast = static checks only (lint, types); tests = the ticket's own test",
                  "  # files; full = the whole suite, run once at the merge gate.",
                  "  # fast runs mid-flow (once after the last unit of implement, once per fix attempt, and",
                  "  # before ship); full runs at merge and is the authority.",
                  "  # per_unit: true runs the fast check after every unit; per_unit: false (default) runs it",
                  "  # once after all units. A tree that already has a result for a command is reused.",
                  "  # base: true also runs fast on the untouched base at the start of each ticket.",
                  "  # confirm_red: auto (default) re-runs a failing check once before a fixer only when its",
                  "  # output names no failed test, lint or type error; true always re-runs, false never does.",
                  "  fast: %s" % _q(str(fast)), "  full: %s" % _q(str(full))]
        for key in ("base", "per_unit"):
            if chk.get(key) is True:
                lines += ["  %s: true" % key]
        if isinstance(chk.get("confirm_red"), bool):
            lines += ["  confirm_red: %s" % ("true" if chk["confirm_red"] else "false")]
        lines += ["  # max_concurrent: at most this many checks of this repo run at once on this machine; the",
                  "  # rest wait in order, and the wait does not count toward timeout_secs. Unset means the per-repo",
                  "  # `<owner>.<name>.repo.json` (set via `check-queue.py limit N`), else 1; CLAUDE_CHECK_MAX_CONCURRENT=0",
                  "  # opts out."]
        if chk.get("max_concurrent"):
            lines += ["  max_concurrent: %d" % int(chk["max_concurrent"])]
        if chk.get("max_concurrent_short"):
            lines += ["  max_concurrent_short: %d" % int(chk["max_concurrent_short"])]
        if isinstance(chk.get("sweep_every"), int) and not isinstance(chk.get("sweep_every"), bool):
            lines += ["  # sweep_every: after this many merges, the full check runs on the default branch's tip",
                      "  # (default 5; 0 turns it off).",
                      "  sweep_every: %d" % int(chk["sweep_every"])]
        if chk.get("tests"):
            lines += ["  # The command that runs named test files; {files} is replaced by their paths. Lets the",
                      "  # driver run a ticket's own test files by exit code. It may also be a mapping from a",
                      "  # file pattern to a command, one per kind of test file; {names} is the files' names",
                      "  # without the extension, for runners that select tests by name."]
            lines += _tests_lines(chk["tests"], "  ")
        else:
            lines += ["  # tests: <the command that runs named test files; {files} is replaced by their paths;",
                      "  #         unset, a ticket with test files stops until it is set>"]
        if chk.get("collect") is not None:
            lines += ["  # collect: exits 0 when the full suite runs the one test file in {files} (ship runs it; it only informs)",
                      "  collect: %s" % _q(str(chk["collect"]))]
        else:
            lines += ["  # collect: <command that exits 0 when the full suite runs the test file in {files}>"]
    else:
        lines += ["  # full: <command that exits 0 only when the repo is green>   (required)"]
    lines += ["  timeout_secs: %d" % int(chk.get("timeout_secs") or DEFAULT_TIMEOUT_SECS), "", "merge:",
              "  # squash pins the head commit; command runs your own merge procedure.",
              "  method: %s" % _q(str(mrg.get("method") or "squash"))]
    if mrg.get("command"):
        lines += ["  command: %s" % _q(str(mrg["command"]))]
    lines += ["  pre_merge: %s" % _qlist(mrg.get("pre_merge") or []),
              "  post_merge: %s" % _qlist(mrg.get("post_merge") or []),
              "",
              "# Paths a ticket may not edit without a risk question (migrations, lockfiles, ...).",
              "protected_paths: %s" % _qlist(values.get("protected_paths") or []),
              "principles: %s" % _q(str(values.get("principles") or DEFAULT_PRINCIPLES)),
              "budget:",
              "  soft_usd: %s" % (bud.get("soft_usd") or config.SOFT_BUDGET_USD),
              "  hard_usd: %s" % (bud.get("hard_usd") or config.HARD_BUDGET_USD),
              "# trust: low shows every judgment question as a card, with any principle or recommendation",
              "# as advice only; normal lets a principle settle a question it directly decides.",
              "questions:",
              "  trust: %s" % _q(trust_value),
              "  # In a Tower epic, an answer you gave to one ticket is reused for the same question in another:",
              "  # suggest (show the earlier answer on the card; the default), apply (answer it, listed at the merge gate), off.",
              "  epic_answers: %s" % _q(epic_value),
              "  # confirm_plan: a plan that needed no answer from you still stops once and asks whether to go on.",
              "  confirm_plan: %s" % ("true" if confirm_plan_value else "false"),
              "  # file_signoff: true asks you before any issue is filed that you did not choose on a card (one list, at the",
              "  # merge gate or after a stop); false files them without asking, for later.",
              "  file_signoff: %s" % ("true" if file_signoff_value else "false"),
              "  # panel_stances: every seated expert and Carl give a stance on every open question (plan and review); costs one call per expert per batch. Also feeds the plan rebuttal round (which runs either way) and turns on the review rebuttal round (one `review_rebuttal` call per seat that holds a live view on any split question, covering all of that seat's split questions, per review round).",
              "  panel_stances: %s" % ("true" if stances_value else "false"),
              "  # consensus: show (default) | apply: see USING. Trust-widening keys (questions.trust, epic_answers,",
              "  # confirm_plan, file_signoff, consensus, comments.trust_org_members, and budget above the defaults) work only from the",
              "  # outside file (<config home>/<owner>.<name>.flow.yaml); in an in-repo .claude/flow.yaml they are capped,",
              "  # and doctor or run warns.",
              "  consensus: %s" % consensus_value,
              "  # stakes: low (default) settles a review question about low or nit findings in files this ticket",
              "  # changes with its recommended option, listed at the merge gate; off cards it.",
              "comments:",
              "  trust_org_members: %s" % ("true" if comments_trust_value else "false"),
              "# role -> haiku | sonnet | opus | fable; \"*\" sets every role.",
              ]
    models = values.get("models") or {}
    if models:
        lines += ["models:"] + ["  %s: %s" % (_q(str(k)), _q(str(v))) for k, v in sorted(models.items())]
    else:
        lines += ["models: {}"]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------------------------
# Doctor
# ---------------------------------------------------------------------------------------------

def _last_line(text: str) -> str:
    rows = [r for r in text.strip().splitlines() if r.strip()]
    return rows[-1][:200] if rows else ""


def _command_program(command: str) -> str:
    """
    The executable a shell command starts with: the first word that is not a leading NAME=value
    assignment, or "" when there is none. Raises ValueError when shlex cannot split the command.
    """
    for word in shlex.split(command):
        if not _ASSIGNMENT.match(word):
            return word
    return ""


def _file_exists(path: Path) -> bool:
    """True when `path` exists, including a symlink whose target is gone (that is a present, unusable file).
    An OS error while checking counts as existing, so the doctor never claims a file is absent when it
    could not look."""
    try:
        p = Path(path)
        return p.is_symlink() or p.exists()
    except OSError:
        return True


def _limit_notes(cfg: RepoConfig, repo_root: Path) -> List[str]:
    """
    Doctor notes on the check limit, built from the resolved source so they never contradict it.
    The flow.yaml and file notes appear only when flow.yaml is the source; the per-repo file is read at
    most once, and only on that path (resolve_limit did not reach it there). Never raises from the
    check_queue lookups. If a lookup fails (OSError or ValueError), the result is a single note saying the
    check limit could not be determined, so the caller can tell the notes are missing rather than absent.
    """
    notes: List[str] = []
    cfg_limit = cfg.check_max_concurrent
    try:
        from scripts.workflow import check_queue
        limit = check_queue.resolve_limit(repo_root)
        repo_path = check_queue.repo_limit_file(repo_root)
        repo_limit = None
        if limit.source == "flow.yaml" and cfg_limit is not None:
            repo_limit = check_queue.read_repo_limit(repo_root)
    except (OSError, ValueError) as exc:
        return ["note check limit could not be determined (%s)" % exc]
    if cfg_limit is not None:
        if limit.source == "flow.yaml":
            notes.append("note check.max_concurrent is %d: at most %s of this repo runs at a time on this "
                         "machine; others wait in order" % (cfg_limit,
                         "one check" if cfg_limit == 1 else "%d checks" % cfg_limit))
        else:
            notes.append("note flow.yaml sets check.max_concurrent %d (overridden by %s)"
                         % (cfg_limit, limit.source))
    src = "repo-file %s" % repo_path if limit.source == "repo-file" else limit.source
    if limit.value == 0:
        notes.append("note check limit is 0 (from %s): opted out, checks run without queueing" % src)
    else:
        notes.append("note check limit is %d (from %s)" % (limit.value, src))
    if limit.source == "default":
        if repo_path is None:
            notes.append("note per-repo limit file: none (no origin remote)")
        elif _file_exists(repo_path):
            notes.append("note per-repo limit file: %s (present but not used: no valid check.max_concurrent; "
                         "ignored)" % repo_path)
        else:
            notes.append("note per-repo limit file: %s (not present)" % repo_path)
    if limit.source == "env":
        notes.append("note CLAUDE_CHECK_MAX_CONCURRENT overrides flow.yaml and the per-repo file")
    elif limit.source == "flow.yaml" and cfg_limit is not None:
        if repo_limit is not None and repo_path is not None:
            if repo_limit == 0:
                notes.append("note %s opts out (0) but flow.yaml sets check.max_concurrent %d, which wins: "
                             "checks still queue" % (repo_path, cfg_limit))
            elif repo_limit != cfg_limit:
                notes.append("note check.max_concurrent is %d in flow.yaml but %d in %s; flow.yaml wins"
                             % (cfg_limit, repo_limit, repo_path))
    if cfg.check_max_concurrent_short is not None and limit.value == 0:
        notes.append("note check.max_concurrent_short is %d but the check limit is 0: short checks run without "
                     "queueing too, so the setting has no effect" % cfg.check_max_concurrent_short)
    return notes


_RETIRED_PRINCIPLE = "P-smallest-change"


def _principle_migration_lines(repo_root: Path, principles_path: str) -> List[str]:
    """
    A WARN line when the repo's principles file still carries the retired `P-smallest-change` principle
    (replaced by `P-sibling-fix`; see docs/v3/USING.md). Checks the in-repo file and the external one.
    Never fails the doctor: the migration is a hand edit the human makes.
    """
    candidates = [repo_root / (principles_path or DEFAULT_PRINCIPLES), external_principles_file(repo_root)]
    for path in candidates:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if _RETIRED_PRINCIPLE in text:
            return ["WARN principles: %s still has `%s`. Replace it by hand with `P-sibling-fix` (see the "
                    "principle migration note in docs/v3/USING.md)." % (path, _RETIRED_PRINCIPLE)]
    return []


def _merge_line_notes(repo_root: Path) -> List[str]:
    """
    A doctor note naming the merge line this repo's merges share. A note only, never a failure: on any
    exception it returns no notes, so a broken lookup never fails the doctor.
    """
    try:
        from scripts.workflow import merge_line
        return ['note merge line: %s (shared by flow3, the merge queue and /merge-and-cleanup; one merge at a '
                'time, in arrival order)' % merge_line.state_dir_for(repo_root)]
    except Exception:  # noqa: BLE001 - a broken lookup must not fail the doctor
        return []


def _gate_reuse_notes(repo_root: Path) -> List[str]:
    """
    One doctor note per reason the merge queue's gate reuse can never hit here (#609), e.g. a repo that installs
    outside deps.py, so no JavaScript lockfile is covered. A note only, never a failure: no merge-queue.json means
    no notes, and any exception also gives no notes, so a broken lookup never changes the doctor's result.
    """
    try:
        from scripts.workflow import merge_queue
        from scripts.workflow.gate_reuse import diagnose_gate_step
        config_path = merge_queue.resolve_config_path(cwd=repo_root)
        if not config_path.exists():
            return []
        # Validate `base` against the target repo's default branch, not the process cwd's.
        config = merge_queue.load_and_validate_config(config_path, cwd=repo_root)
        main_worktree = merge_queue._main_worktree_of(repo_root)
        return ["note gate reuse: %s" % problem.detail
                for problem in diagnose_gate_step(config, repo_root, main_worktree)]
    except Exception:  # noqa: BLE001 - a broken lookup must not fail the doctor
        return []


# Test-file kinds a repo may mix; one `check.tests` command cannot run more than one of them.
_TEST_KINDS = (
    ("Python", re.compile(r"(?:^|/)(?:test_[^/]*|[^/]*_test)\.py$")),
    ("JavaScript/TypeScript", re.compile(r"\.(?:test|spec)\.[cm]?[jt]sx?$")),
    ("Go", re.compile(r"_test\.go$")),
)


def _test_kinds(repo_root: Path, ref: str) -> List[str]:
    """The kinds of test file tracked at `ref` (see _TEST_KINDS), or [] when the tree cannot be listed."""
    listing = _git_out(repo_root, ["ls-tree", "-r", "--name-only", ref])
    if not listing:
        return []
    names = listing.splitlines()
    return [kind for kind, pattern in _TEST_KINDS if any(pattern.search(n) for n in names)]

def _base_ref(repo_root: Path, base: str) -> str:
    """The ref to check out for the base: origin/<base> when it exists, else <base>; "" when neither does."""
    for candidate in ("origin/" + base, base):
        if _git_out(repo_root, ["rev-parse", "--verify", "--quiet", candidate + "^{commit}"]):
            return candidate
    return ""


def doctor(repo_root: Path, run_checks: bool = False) -> DoctorReport:
    """
    Prove the repo's flow.yaml works: load it, find the base, make a throwaway worktree of the base,
    run install (if any) there, remove the worktree. A pass records doctor.json.

    The base is assumed green: the checks run on it only when `run_checks` is set (`doctor --checks`),
    because a full check can cost many minutes and the merge gate is where it is the authority.
    Every report, including a config error, ends with the leftover-folder notes from the sweep.
    """
    try:
        sweep_result = scratch.sweep(repo_root, report=False)
    except Exception:  # noqa: BLE001 - a broken sweep must not fail the doctor
        sweep_result = scratch.SweepResult(removed=[], kept=[], failed=[], unmarked=[], warnings=[])
    notes = tuple("note leftovers: " + line for line in scratch.report_lines(sweep_result))
    try:
        rep = _doctor_body(repo_root, run_checks)
    except BaseException:
        # The sweep may already have deleted leftovers; the notes would be lost with the raise, so say them now.
        for line in scratch.report_lines(sweep_result):
            sys.stderr.write("flow3: " + line + "\n")
        raise
    return dataclasses.replace(rep, lines=rep.lines + notes)


def _deps_lines(repo_root: Path, cfg: RepoConfig) -> List[str]:
    """The dependency lines for doctor (#1197): WARN for dangling and cyclic requirements, closed-unmerged or
    unverified ones, and disagreeing sources; note for backfilled done ones. Never raises, never changes ok."""
    try:
        from scripts.flow3 import deps, merge_evidence, provider, tickets
        repo = repo_name(repo_root)
        rows = tickets.load_strict(repo)
        flows = tickets.flow_rows(repo)
        live = [r for r in rows if r.get("state") != "removed"]
        # Done rows stay as evidence and known issues; their reads, lookups and warnings are skipped (#1197).
        active = [r for r in live if r.get("state") != "done"]
        requires = sorted({n for r in active for n in tickets.requires_of(r)})
        prov = provider.for_repo(repo_root, cfg)
        states: Dict[int, str] = {}
        readable_known = True
        warnings: List[str] = []
        if requires:
            try:
                states = dict(prov.issue_states(requires))
            except Exception as exc:  # noqa: BLE001 - doctor reports what it could not check, it does not stop
                readable_known = False
                reason = " ".join(str(exc).split())[:300] or type(exc).__name__
                warnings.append("WARN deps: could not check requirement states: %s" % reason)
        merged: List[int] = []
        unverified: Dict[int, str] = {}
        if cfg.deps_strict_closed:
            closed = merge_evidence.needs_merge_check(requires, states, flows, rows)
            if closed:
                checked = merge_evidence.merge_evidence(prov, repo_root, cfg.base, closed)
                merged, unverified = checked["merged"], checked["unverified"]
        ev = deps.evidence(flows=flows, rows=rows, states=states, merged=merged, unverified=unverified,
                           strict=cfg.deps_strict_closed)
        conflicts: Dict[int, List[Any]] = {}
        unread_tickets: set = set()
        for row in active:
            ticket = row.get("issue")
            if not isinstance(ticket, int):
                continue
            own = merge_evidence.stored_edges(active, ticket)
            is_epic = own["epic"]
            body: Optional[str] = None
            links: Optional[List[int]] = None
            subs: Optional[List[int]] = None
            try:
                body = prov.get_issue(ticket).body
            except Exception:  # noqa: BLE001 - a read that fails is not read: None, so no conflict is claimed
                body = None
                unread_tickets.add(ticket)
            try:
                links = [int(n) for n in prov.blocked_by(ticket)]
            except Exception:  # noqa: BLE001
                links = None
                unread_tickets.add(ticket)
            if is_epic:
                try:
                    subs = [int(n) for n in prov.sub_issues(ticket)]
                except Exception:  # noqa: BLE001
                    subs = None
                    unread_tickets.add(ticket)
            read = deps.read_edges(ticket, stored=own["stored"],
                                   stored_source=own["stored_source"], body=body, links=links,
                                   sub_issues=subs, epic=is_epic)
            if read["conflicts"]:
                conflicts[ticket] = list(read["conflicts"])
        if unread_tickets:
            names = ", ".join("#%d" % n for n in sorted(unread_tickets))
            warnings.append("WARN deps: could not read every dependency source for %s; disagreements there may be "
                            "missed" % names)
        return warnings + deps.doctor_lines(rows=live, ev=ev, conflicts=conflicts, readable=list(states),
                                            readable_known=readable_known)
    except Exception as exc:  # noqa: BLE001 - the dependency check never fails doctor
        reason = " ".join(str(exc).split())[:300] or type(exc).__name__
        return ["WARN deps: could not check requirements: %s" % reason]


def _doctor_body(repo_root: Path, run_checks: bool) -> DoctorReport:
    lines: List[str] = []
    try:
        cfg = load(repo_root)
    except ConfigError as exc:
        return DoctorReport(False, ("FAIL config: %s" % exc,))
    lines.append("ok   config: %s parsed" % config_file(repo_root))
    # Warnings only: they never change ok.
    lines.extend(ignored_lines(cfg, repo_root))
    lines.extend(_deps_lines(repo_root, cfg))
    command_line = in_repo_command_line(cfg, repo_root)
    if command_line:
        lines.append(command_line)
    for command in tests_commands(cfg):
        if any(op in command for op in ("|", ";", "&&")):
            lines.append("WARN tests: check.tests `%s` has a pipe, `;` or `&&`; a pipe or chain can hide the test "
                         "command's exit code, so a failure may read as a pass" % command)

    ref = _base_ref(repo_root, cfg.base)
    if not ref:
        lines.append("FAIL base: branch %r not found (tried origin/%s and %s)" % (cfg.base, cfg.base, cfg.base))
        return DoctorReport(False, tuple(lines))
    base_sha = gitops.git(["rev-parse", ref + "^{commit}"], repo_root)
    lines.append("ok   base: %s at %s" % (ref, base_sha[:10]))

    ok = True
    with scratch.scratch_dir("flow3-doctor-", repo_root, sweep_first=False) as tmp:
        wt = tmp / "base"
        try:
            gitops.git(["worktree", "add", "--detach", str(wt), ref], repo_root)
        except gitops.GitError as exc:
            lines.append("FAIL worktree: %s" % exc)
            return DoctorReport(False, tuple(lines))
        lines.append("ok   worktree: throwaway checkout of %s" % ref)
        steps: List[Tuple[str, str, str]] = []
        if cfg.install:
            steps.append(("install", cfg.install, "install"))
        if run_checks:
            for index, command in enumerate(tests_commands(cfg)):
                # Run once with no files named, so a broken spec command is found before a ticket runs. It is
                # gated with the other check runs: a runner that fails when it is given nothing to run would
                # otherwise FAIL a healthy repo. A non-zero exit is a FAIL like any other command check, and
                # a program that does not exist surfaces as exit 127.
                steps.append((_tests_step_name(index),
                              fill_tests_command(command, wt, []), "tests"))
            if cfg.check_fast != cfg.check_full:
                steps.append(("fast", cfg.check_fast, "fast check"))
            steps.append(("full", cfg.check_full, "full check"))
        for mode, command, label in steps:
            res = checks.run(command, wt, mode, cfg.check_timeout_secs, tmp / "logs" / (mode + ".log"),
                             agents_dir=scratch.agents_dir(tmp))
            if res.ok:
                lines.append("ok   %s: `%s` passed in %.1fs" % (label, command, res.duration_secs))
            else:
                why = "timed out after %ds" % cfg.check_timeout_secs if res.timed_out else \
                    "exited %d" % res.exit_code
                lines.append("FAIL %s: `%s` %s on the untouched base. %s"
                             % (label, command, why, _last_line(res.trimmed)))
                ok = False
                break
    if ok and not run_checks:
        lines.append("skip checks: the base is assumed green%s (run `doctor --checks` to prove it)"
                     % (", and check.tests is not run" if has_tests(cfg) else ""))
    if ok:
        lines.append("note questions.trust is %s" % ("normal" if cfg.questions_trust == "normal"
                                                       else "low (default)"))
        if cfg.questions_epic_answers != "suggest":
            lines.append("note questions.epic_answers is %s" % cfg.questions_epic_answers)
    if ok and cfg.questions_consensus == "apply":
        lines.append("note questions.consensus is apply: plan questions may be answered by a unanimous panel "
                     "that includes Carl, listed at the merge gate with an overrule command. Config at %s" % config_file(repo_root))
    if ok and cfg.comments_trust_org_members:
        lines.append("note comments.trust_org_members is on: comments by GitHub organisation members count as "
                     "project members when planning")
    if ok and cfg.check_fast != cfg.check_full and check_shape.runs_test_suite(cfg.check_fast):
        lines.append("note check.fast `%s` looks like it runs a test suite, so every mid-flow check runs tests. The "
                     "intended shape is static checks (lint, types) in check.fast, the ticket's own tests in "
                     "check.tests, and the whole suite once at the merge gate in check.full." % cfg.check_fast)
    if ok and cfg.check_fast == cfg.check_full:
        lines.append("note check.fast is the same command as check.full, so every mid-flow check costs a "
                     "full one. Set a cheaper check.fast if the full check is slow.")
        if cfg.check_per_unit:
            lines.append("note check.per_unit is on with that one command: the check runs after every unit. "
                         "Turn check.per_unit off unless the check is quick.")
        if cfg.check_confirm_red is True:
            lines.append("note a failing mid-flow check is re-run once before a fixer is called. Set "
                         "check.confirm_red: false to skip that re-run if the check is slow.")
        elif cfg.check_confirm_red == checks.CONFIRM_RED_AUTO:
            lines.append("note check.confirm_red is auto: a failing mid-flow check is re-run once before a fixer "
                         "only when its output names no failed test, lint or type error. Set true to always "
                         "re-run, false to never.")
    if ok:
        lines.extend(_limit_notes(cfg, repo_root))
        lines.extend(_merge_line_notes(repo_root))
        lines.extend(_gate_reuse_notes(repo_root))
        from scripts.flow3 import mainsweep  # imported here: mainsweep is not needed to load a config
        lines.append(mainsweep.doctor_line(repo_root, cfg.check_sweep_every))
    kinds = _test_kinds(repo_root, ref) if ok and not cfg.check_tests_by_pattern else []
    if len(kinds) > 1:
        lines.append("WARN tests: this repo has %s test files, but check.tests %s. One command cannot run both; make "
                     "check.tests a mapping from file pattern to command (`*.py: ...`, `*.test.ts: ...`)."
                     % (" and ".join(kinds), "is one command" if cfg.check_tests else "is not set"))
    if ok and cfg.check_tests:
        lines.append("note check.tests is one command for every test file. If this repo has tests in more than "
                     "one language, make it a mapping from file pattern to command (`tests-command`), so a "
                     "ticket in the other language is not measured with the wrong runner.")
    # Check for catch-all patterns in check.tests_by_pattern
    if ok and cfg.check_tests_by_pattern:
        # Several probe paths, with and without directories: a catch-all such as `**/*` or `*` must match
        # every one, and a pattern that only fits one shape (`*.zzz`, `x*`) must not be flagged.
        probes = ("a/b/x.zzz", "a/x.qqq")
        for pattern in [p for p, _ in cfg.check_tests_by_pattern]:
            if all(gitops.match_any(probe, [pattern]) for probe in probes):
                lines.append("note the pattern %r in check.tests matches every file, so the fit check never stops "
                             "a spec test of another kind. Replace it with real patterns such as `*.ts`." % pattern)
    if ok and not has_tests(cfg):
        lines.append("WARN tests: check.tests is not set, so a ticket with test files will stop until it is set. Save "
                     "the command that runs named test files, one per kind of file (for example '*.py' and "
                     "'pytest -q {files}'): `%s tests-command '<pattern>' '<command>' --repo-root %s`"
                     % (DRIVER, shlex.quote(str(repo_root))))
        if not fast_runs_tests(cfg):
            lines.append("WARN tests: check.fast `%s` does not look like it runs tests, and check.tests is not set, "
                         "so no check before the merge gate runs any tests. Set check.tests."
                         % cfg.check_fast)
    if ok and cfg.merge_method == "command":
        # Dry run of the merge procedure as far as is safe: the command's program must exist.
        try:
            program: Optional[str] = _command_program(cfg.merge_command or "")
        except ValueError:
            program = None
        if program is None:
            lines.append("WARN merge: could not read merge.command `%s` (shell quoting); its program was not checked"
                         % cfg.merge_command)
        elif program and (shutil.which(program) or (repo_root / program).exists()):
            lines.append("ok   merge: command `%s` found (not run)" % cfg.merge_command)
        else:
            lines.append("FAIL merge: the program for merge.command `%s` was not found" % cfg.merge_command)
            ok = False
    elif ok:
        lines.append("ok   merge: squash with the head commit pinned, through the %s provider" % cfg.provider)
    if ok:
        lines += _principle_migration_lines(repo_root, cfg.principles)
        lines.append("ok   worktree: removed")
        record = {"config_hash": config_hash(repo_root), "base_sha": base_sha, "ts": time.time()}
        atomic_write_text(_doctor_file(repo_root), json.dumps(record, indent=1) + "\n")
    return DoctorReport(ok, tuple(lines))


def git_ls_files(wt: Path) -> List[str]:
    """The tracked files of the checkout at `wt`, relative to its root, in git's order."""
    return [line for line in gitops.git(["ls-files"], wt).splitlines() if line]


def check_tests_command(repo_root: Path, pattern: str) -> DoctorReport:
    """
    Run the `check.tests` command saved for `pattern` once on a throwaway worktree of the base, after
    install (if set), with {files}/{names} filled with the first base file matching `pattern`. When no
    base file matches, the tests step is skipped: only a `skip tests` line is added, and the report is ok
    with tests_skipped=True and sample="" (install still runs if set). A failed install or test run is
    never a skip: ok is False and tests_skipped is False. A run that happens reports the file it used in sample. Never runs check.fast or check.full and never writes doctor.json. Stops at the first
    failure.
    """
    lines: List[str] = []
    try:
        cfg = load(repo_root)
    except ConfigError as exc:
        return DoctorReport(False, ("FAIL config: %s" % exc,))
    command = next((c for p, c in cfg.check_tests_by_pattern if p == pattern), None)
    if command is None:
        return DoctorReport(False, ("FAIL tests: no check.tests command is saved for %s" % pattern,))
    ref = _base_ref(repo_root, cfg.base)
    if not ref:
        return DoctorReport(False, ("FAIL base: branch %r not found (tried origin/%s and %s)"
                                    % (cfg.base, cfg.base, cfg.base),))

    ok = True
    sample: Optional[str] = None
    with scratch.scratch_dir("flow3-testscheck-", repo_root) as tmp:
        wt = tmp / "base"
        try:
            gitops.git(["worktree", "add", "--detach", str(wt), ref], repo_root)
        except gitops.GitError as exc:
            return DoctorReport(False, ("FAIL worktree: %s" % exc,))
        lines.append("ok   worktree: throwaway checkout of %s" % ref)
        steps: List[Tuple[str, str, str]] = []
        if cfg.install:
            steps.append(("install", cfg.install, "install"))
        # Run the command on one real base file that matches the pattern, so only that spec runs. With no
        # such file there is nothing to measure: the run is skipped, not sent to the whole suite.
        sample = next((f for f in git_ls_files(wt) if gitops.match_any(f, [pattern])), None)
        if sample is None:
            lines.append("skip tests: no file on the base matches %s, so `%s` was NOT run and the command is not "
                         "validated. Next: check %s for typos, or add a file matching it to the base, then re-run "
                         "`tests-command`." % (pattern, command, pattern))
        else:
            steps.append(("tests", fill_tests_command(command, wt, [sample]), "tests"))
        for mode, step_command, label in steps:
            res = checks.run(step_command, wt, mode, cfg.check_timeout_secs, tmp / "logs" / (mode + ".log"),
                             agents_dir=scratch.agents_dir(tmp))
            if res.ok:
                lines.append("ok   %s: `%s` passed in %.1fs" % (label, step_command, res.duration_secs))
            else:
                why = "timed out after %ds" % cfg.check_timeout_secs if res.timed_out else \
                    "exited %d" % res.exit_code
                lines.append("FAIL %s: `%s` %s on the untouched base. %s"
                             % (label, step_command, why, _last_line(res.trimmed)))
                ok = False
                break
    # A skip is only ok with no sample: a failed install (ok False) is a failure, never a skip.
    return DoctorReport(ok, tuple(lines), tests_skipped=ok and sample is None, sample=sample or "")


def doctor_passed(repo_root: Path) -> bool:
    """True when a recorded doctor pass matches the current flow.yaml."""
    rec = read_json_object(_doctor_file(repo_root))
    if not rec:
        return False
    try:
        return rec.get("config_hash") == config_hash(repo_root)
    except OSError:
        return False


# ---------------------------------------------------------------------------------------------
# Saving a spec-test command
# ---------------------------------------------------------------------------------------------

_KEY_LINE = re.compile(r"^(\s*)([A-Za-z_][\w-]*)\s*:(.*)$")


def _doctor_file(repo_root: Path) -> Path:
    """The path to doctor.json for the repo: <repo_dir>/<repo_name>/doctor.json."""
    return repo_dir(repo_name(repo_root)) / "doctor.json"


def _by_hand(path: Path, rules: Dict[str, str], why: str) -> ConfigError:
    """The error for a flow.yaml this cannot edit safely: says why, and gives the lines to add by hand."""
    return ConfigError("could not write check.tests in %s: %s. Add it by hand under `check:` as\n%s"
                       % (path, why, "\n".join(_tests_lines(rules, "  "))))


def _tests_step_name(index: int) -> str:
    """Doctor's step name for the nth `check.tests` command. The first stays "tests" so a doctor.json
    written before the mapping existed still names the same step."""
    return "tests" if not index else "tests-%d" % (index + 1)


def _merged_tests_rules(cfg: RepoConfig, pattern: str, command: str) -> Dict[str, str]:
    """
    The `check.tests` mapping after saving `command` for `pattern`. The existing entries keep their order,
    with a one-command `check.tests` as the last entry under `*`. A pattern already there gets the new
    command in place; a new pattern goes first, so it wins over a broader one already there.
    """
    existing: List[Tuple[str, str]] = list(cfg.check_tests_by_pattern)
    if cfg.check_tests:
        existing.append(("*", cfg.check_tests))
    if any(p == pattern for p, _ in existing):
        return {p: (command if p == pattern else c) for p, c in existing}
    rules: Dict[str, str] = {pattern: command}
    rules.update(existing)
    return rules


def _tests_span(lines: List[str], start: int, end: int, indent: str) -> Tuple[Optional[int], Optional[int]]:
    """
    Find the span of lines that belongs to the old `tests:` value, extending over blank lines,
    comment-only lines, and lines indented deeper than the `tests:` key. Returns (at, stop) or (None, None).
    """
    at: Optional[int] = None
    for i in range(start + 1, end):
        m = _KEY_LINE.match(lines[i])
        if not m or not m.group(1):
            continue
        if m.group(1) == indent and m.group(2) == "tests":
            at = i
            break
    if at is None:
        return None, None

    # Extend the span over blank, comment-only, and deeper-indented lines
    stop = at + 1
    while stop < end:
        line = lines[stop]
        # Empty line
        if not line.strip():
            stop += 1
            continue
        # Comment-only line
        if line.lstrip().startswith("#"):
            stop += 1
            continue
        # Line indented deeper than the `tests:` key
        line_indent = len(line) - len(line.lstrip())
        if line_indent > len(indent):
            stop += 1
            continue
        # Otherwise stop
        break

    # Trim trailing blank and comment-only lines
    while stop > at + 1:
        line = lines[stop - 1]
        if not line.strip() or line.lstrip().startswith("#"):
            stop -= 1
        else:
            break

    return at, stop


def _splice_tests(text: str, rules: Dict[str, str], old_at: int, old_stop: int,
                  indent: str, old_line: str) -> str:
    """
    Replace the old tests block with new lines built from rules. Preserves trailing comment
    on the old `tests:` line. Returns the new text.
    """
    lines = text.splitlines()

    # Preserve trailing comment from the old `tests:` line
    old_comment = ""
    m = _KEY_LINE.match(old_line)
    if m:
        rest = m.group(3)  # What's after the colon
        # A ' #' only starts a comment outside a quoted value: `"pytest {files} # slow"` is part of the command.
        # Only a quote at the value's first non-space character opens one, as in YAML; an apostrophe in a
        # plain value (`bun test don't`) is just text.
        value_start = len(rest) - len(rest.lstrip())
        quote = ""
        for i, ch in enumerate(rest):
            if quote:
                if ch == quote:
                    quote = ""
            elif i == value_start and ch in ("'", '"'):
                quote = ch
            elif ch == "#" and i > 0 and rest[i - 1] in (" ", "\t"):
                old_comment = " " + rest[i:]
                break

    # Build new block lines
    new_block = _tests_lines(rules, indent)
    # Append the old comment to the first line if there is one
    if old_comment and new_block:
        new_block[0] = new_block[0].rstrip() + old_comment

    # Keep comment-only lines that were inside the span
    inside_comments: List[str] = []
    for i in range(old_at + 1, old_stop):
        line = lines[i]
        if line.lstrip().startswith("#"):
            inside_comments.append(line)

    # Splice: replace old block with new block + inside comments
    lines[old_at:old_stop] = new_block + inside_comments

    return "\n".join(lines) + "\n"


def carry_doctor_pass(repo_root: Path, new_hash: str) -> None:
    """Update doctor.json to record the new config_hash after an edit that doesn't require re-running checks."""
    doctor_file = _doctor_file(repo_root)
    record = read_json_object(doctor_file) or {}
    record["config_hash"] = new_hash
    atomic_write_text(doctor_file, json.dumps(record, indent=1) + "\n")


def set_tests_command(repo_root: Path, pattern: str, command: str) -> Path:
    """Save the command as `save_tests_command` does, and return only the file's path."""
    return save_tests_command(repo_root, pattern, command)[0]


TestsSaveOutcome = Literal["added", "replaced", "migrated"]


def save_tests_command(repo_root: Path, pattern: str, command: str) -> Tuple[Path, TestsSaveOutcome]:
    """
    Save `command` as the `check.tests` command for files matching `pattern`, in the flow.yaml in force.
    Returns (that file's path, outcome): "added" for a new pattern, "replaced" when the pattern was already
    there (including saving `*` over a one-command check.tests), or "migrated" when a one-command
    check.tests was kept under `*` to make room for a real pattern. The rest of the file, comments included,
    is left as it is.

    The new pattern goes first, so it wins over a broader one already there. A one-command
    `check.tests` is kept as the last entry under the pattern `*`, so every other file runs as before.
    A doctor pass that matched the file before the edit is kept and moved to the new file's hash. A pass
    recorded without `--checks` never ran check.tests; one recorded with `--checks` ran the old command.
    Either way the new command has not been run: `flow3 doctor --checks` runs it.

    Raises ConfigError when the pattern or command is not usable, or when the file's `check:` block is
    not written in a shape this can edit (the message says to edit it by hand).
    """
    pattern = pattern.strip()
    if not pattern:
        raise ConfigError("the file pattern is empty; give one such as \"*.rs\"")
    command = _tests_template(command, "the command")
    path = config_file(repo_root)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        raise ConfigError("no flow.yaml at %s (run `%s init`)" % (path, DRIVER))
    cfg = parse(text)
    passed_before = doctor_passed(repo_root)

    rules = _merged_tests_rules(cfg, pattern, command)
    outcome: TestsSaveOutcome
    if any(p == pattern for p, _ in cfg.check_tests_by_pattern) or (pattern == "*" and cfg.check_tests):
        outcome = "replaced"
    elif cfg.check_tests and not cfg.check_tests_by_pattern:
        outcome = "migrated"
    else:
        outcome = "added"

    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if re.match(r"^check\s*:\s*(#.*)?$", line)), None)
    if start is None:
        raise _by_hand(path, rules, "there is no `check:` block written as a key on its own line")
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or lines[end][:1] in (" ", "\t", "#")):
        end += 1
    indent = ""
    for i in range(start + 1, end):
        m = _KEY_LINE.match(lines[i])
        if not m or not m.group(1):
            continue
        if not indent:
            indent = m.group(1)
        break
    if not indent:
        raise _by_hand(path, rules, "the `check:` block has no indented keys")

    at, stop = _tests_span(lines, start, end, indent)
    if at is None:
        # No existing tests key; insert new block after check: line
        block = _tests_lines(rules, indent)
        lines[start + 1:start + 1] = block
        new_text = "\n".join(lines) + "\n"
    else:
        # Replace existing tests block; at and stop are guaranteed to be not None here
        assert at is not None and stop is not None
        old_line = lines[at]
        new_text = _splice_tests(text, rules, at, stop, indent, old_line)

    try:
        after = parse(new_text)
    except ConfigError as exc:
        raise _by_hand(path, rules, "the edited file did not parse (%s)" % exc) from exc

    # Verify the edit worked correctly
    # Check that every other field is unchanged
    cfg_stripped = dataclasses.replace(cfg, check_tests=None, check_tests_by_pattern=())
    after_stripped = dataclasses.replace(after, check_tests=None, check_tests_by_pattern=())
    if cfg_stripped != after_stripped:
        raise _by_hand(path, rules, "the edit would change keys other than check.tests")

    # Check that the new tests rules match what we intended
    if after.check_tests_by_pattern != tuple(rules.items()):
        raise _by_hand(path, rules, "the edited file does not read back as the intended mapping")
    if after.check_tests is not None:
        raise _by_hand(path, rules, "the edited file still reads as one command")

    # Two `tests:` keys under `check:` would parse as the last one only, so the read-back above cannot see it.
    after_lines = new_text.splitlines()
    tests_keys = 0
    for line in after_lines[start + 1:]:
        if line.strip() and not line.startswith((" ", "\t", "#")):
            break
        m = _KEY_LINE.match(line)
        if m and m.group(1) == indent and m.group(2) == "tests":
            tests_keys += 1
    if tests_keys != 1:
        raise _by_hand(path, rules, "the `check:` block would hold %d `tests:` keys" % tests_keys)


    atomic_write_text(path, new_text)
    # Hash the bytes actually on disk, the same way config_hash() will later check them.
    if passed_before:
        carry_doctor_pass(repo_root, config_hash(repo_root))
    return path, outcome
