# Workflow CLI Invariants

This document specifies the safety invariants and contracts that every `scripts/workflow/` module must uphold.

## Unknown State Signal (Decision 8)

**Invariant:** Every operation layer (`inspect`, `plan`, `apply`) that encounters a state it cannot recognize must return an explicit `Unknown(reason: str)` result rather than guessing, defaulting, or silently falling through to a default behavior.

**Rationale:** The wrapper (Markdown command + model) needs to know when the CLI has given up so it can pause and ask the user, or make the judgment call itself. A bare exit code or silent default would lose that signal.

**Implementation:** Use `workflow.safety.Unknown` across all modules:
- `worktrees.detect_worktree_parent()` returns empty string if git repo is undetectable.
- `stack.detect_layout()` returns `"unknown"` when layout is ambiguous.
- `cache.read_github_cache()` returns `(None, Unknown(...))` on read failure.
- `project.detect_repo_identity()` returns `None` for local-plan mode (intentional, not a failure).

**Note (2026-11-01, ADR-0013 Amendment 9):** `checks.detect_package_json_check` is a deterministic file read of `package.json` `scripts.check`, not a guess. It names a command only when the root lockfile resolves to a single package manager, and it never probes a package manager. When the lockfile is ambiguous it names nothing and the ambiguity is reported, not guessed around. `checks.suggest_from_claude_md` extracts a candidate from `CLAUDE.md` text for display only. `CLAUDE.md` text is suggest-only: it is never resolved, executed, or persisted without a human's answer. A command `/shipit` persisted from `CLAUDE.md` prose earlier is kept by `/shipit` until a human changes it (a documented residual; see ADR-0023, 2026-11-01 amendment).

## Fail-Closed Layout Detection (ADR-0011)

**Invariant:** Stack layout detection never guesses. When in doubt, return `"unknown"`.

**Layouts:**
- `"single-driver"`: One working copy has all stack branches' state locally; no sibling worktrees are checked out for other stack branches; `gh stack sync` is safe.
- `"per-branch"`: Other stack branches are already checked out in sibling worktrees; `gh stack sync` / `checkout` / `init` are fatal.
- `"unknown"`: The layout cannot be proven from worktree metadata or sibling caches; caller must resolve manually.

**Implementation:** `stack.detect_layout()` must:
1. Check if the subject's parent is checked out in any sibling worktree → per-branch.
2. Check if any sibling worktree marks the subject as their parent → per-branch.
3. Check if the subject has a known parent but no siblings checked out → single-driver.
4. Else → unknown (never default to single-driver or per-branch).

## Deterministic Outputs (Phase 1)

**Invariant:** Given identical repository state, the same inputs produce identical outputs every time. No randomness, no timestamps, no "best guess" heuristics.

**Deterministic operations:**
- Worktree list parsing and parent detection (ADR-0010 logic).
- Stack detection from cache or ancestor search (ADR-0011 logic).
- Project root and repo identity via `gh repo view`.
- Cache validation against schema.

**Non-deterministic operations (out of scope Phase 1):**
- Check execution results (depends on system state, environment, installed tools).
- GitHub API results (depends on remote state, network, API rate limits).
- File permissions and symlink resolution (depends on OS and filesystem state).

## No Side Effects (Phase 1)

**Invariant:** Phase 1 modules only read files, call `git`/`gh` for inspection, and return results. They never mutate anything.

**Read-only operations:**
- Reading `.claude/github-cache.json`, `.claude/repo-cache.json`, `issues.json`.
- Calling `git` with read-only subcommands: `branch`, `rev-parse`, `worktree list`, `symbolic-ref`, `merge-base --is-ancestor`, `rev-list --count`, `ls-remote`, etc.
- Calling `gh` with read-only operations: `repo view`, `api user`, `pr view`, etc.

**Forbidden in Phase 1:**
- Writing cache files (Phase 2+ when mutations begin).
- Creating worktrees (Phase 3+); deleting worktrees (Phase 2+ — `cleanup.py`).
- Creating or updating branches (Phase 2+).
- Staging, committing, or pushing (Phase 2+).

## Worktree Parent Detection Determinism (ADR-0010)

**Invariant:** Worktree parent detection must always return a deterministic path without user input or config.

**Algorithm:**
1. If a second worktree exists, use its parent directory.
2. Else if main worktree is already under `worktrees/`, use that directory.
3. Else create `worktrees` as a sibling directory to main worktree (path only; Phase 1 does not create it).

**Rationale:** Three-way fallback ensures every repo can discover its worktree parent deterministically, enabling local-plan-mode (no GitHub) and avoiding per-fork configuration.

## Cache Schema Versioning

**Invariant:** Every cache file includes a `schema_version` field. Reads validate the version before parsing. Invalid versions cause read failure, not silent parsing or default values.

**Deliberate exception (Phase 3a):** the project-root array-format `issues.json` (Local Plan
Mode's `LocalTrackerData`) has no `schema_version` field and no wrapper object to put one in — its
on-disk format is a plain top-level JSON array (`[{"id": 1, "title": "...", ...}, ...]`), and that
shape already exists in the wild, so adding a version key would mean changing the format itself.
`validate_local_tracker_data()` is structural-only (checks field presence/types per entry) rather
than version-gated.

**Versions:**
- `.claude/github-cache.json` (worktree-parent, dict-keyed, `GitHubCacheData`): `schema_version: "1.0"`
- `.claude/repo-cache.json`: `schema_version: "1.0"`
- `<worktree-parent>/issues.json` (dict-keyed, `IssuesCacheData`): `schema_version: "1.0"`
- `<project-root>/issues.json` (array format, `LocalTrackerData`): no `schema_version` — see the
  exception above. This is a structurally different file that happens to share the same filename
  as the worktree-parent `issues.json` above, at a different path.

**Validation:** `models.py` provides `validate_*_cache()` functions that all readers must use.

## Subprocess Safety

**Invariant:** All `git` and `gh` invocations must use argument arrays, never `shell=True` or string interpolation into a shell command (CLAUDE.md requirement).

**Implementation:** `git.py` functions accept `List[str]` args only:
```python
def run_git_command(args: List[str], ...) -> str
```

Callers pass arguments as a list:
```python
git.run_git_command(["merge-base", "--is-ancestor", ancestor, descendant])
```

Never:
```python
git.run_git_command(f"merge-base --is-ancestor {ancestor} {descendant}")
```

## Exit Codes and Categorized Results

**Invariant:** Phase 1 modules never return bare exit codes. All failures return categorized, structured results so callers can decide next steps.

**Return types:**
- `(result: T or None, error: Unknown or None)` tuple.
- String literals for enums (`"single-driver"`, `"per-branch"`, `"unknown"`).
- Dict/dataclass results for composite data.

**Caller responsibility:** Inspect results and handle errors explicitly; never assume success.

**`checks validate` CLI exit codes (2026-11-05, #462):** `0` = the check passed, `1` = a check failed,
`2` = a config or usage error (`status: "error"` in the JSON output). `checks run` and `checks receipt` were
removed (ADR-0013 Amendment 12); callers use `checks validate --mode minimum|full`. The `checks validate`
output is a JSON object on stdout. The coverage assertion below still applies to the `run_checks()` helper.

**Gate modes (2026-11-05, #462):** PR-level gates and force-push gates (`/shipit`, `/stack-sync`, flow
verify/implement/fix) run `checks validate --mode minimum`, which falls back to the full command when
`commands.check_minimum` is undeclared. The merge gate (`merge.py`, ADR-0021) runs the full check and is the
authoritative gate. A minimum record never satisfies the merge gate.

The merge queue's PR gate (ADR-0021 #491 amendment) accepts only a passing full record under its guards; a miss runs the gate.

## Change Note: checkTimeoutSecs Semantics (2026-10-13)

**Scope:** The `checkTimeoutSecs` per-repo override is honored by `checks validate` (`scripts/workflow/cli.py`);
the cleanup path uses its own timeout logic (`scripts/workflow/cleanup.py`) and does not read `checkTimeoutSecs`.
To ensure future compatibility and correct caching, `RepoCacheData.to_dict()` now explicitly maps the
internal `check_timeout_secs` field to the JSON key `checkTimeoutSecs` (camelCase), matching what
`from_dict()` reads. This fixes a round-trip inconsistency where to_dict() would have output `check_timeout_secs`
(snake_case), breaking the cache's ability to preserve the value across a read-and-rewrite cycle.

**Timeout precedence** (applies to `checks validate`; resolved by `checks.resolve_check_timeout`; the `--timeout` flag was removed with `checks run`):
1. `SHIPIT_CHECK_TIMEOUT_SECS` environment variable
2. `checkTimeoutSecs` in the file the command was resolved from (project.yaml or repo-cache)
3. `checkTimeoutSecs` in the worktree repo-cache.json, then the main repo-cache.json
4. 300 seconds (default)

## Check Gate Coverage (ADR-0013 Amendment 3)

**Invariant:** A check gate must never report success without having executed at least one check.
`executed ∪ skipped` (by command type) must always equal the full set of keys present in the input
`commands` map — null-valued keys included, since `build_check_order` records a `null_command` skip
entry for every key present, not just non-null ones — a gate that silently drops a configured
command is a defect, not a valid outcome. **A cached pass reports `cache: hit`, `executed: []`, never
silent success.** Project configuration (`.claude/project.yaml`, the local tier per ADR-0005) owns the
declared checks.

**Rationale:** `/shipit`'s gate once returned `{"results": [], "all_passed": true}` for a cache with
`commands.test` set but an empty `parallelizable` array — a check gate that passes having run
nothing. `/merge-and-cleanup` independently merged a PR with no gate at all because its check-lookup
read only `commands.check`. Both are the same failure shape: success reported without verification.
See issue #116.

**Implementation:** `checks.build_check_order(commands)` is the single source of truth for which
commands run and why any command is skipped (`null_command`, `superseded_by_check`, `not_a_check`,
`not_reached`) — reused by `run_checks()` (`/shipit`), `merge.py`'s merge gate, and `cleanup.py`'s
post-merge regression gate. `run_checks()` asserts `set(executed) | {s.command_type for s in
skipped} == set(commands.keys())` before returning; a violation returns `Unknown` instead of a
result that looks complete. Zero eligible commands returns `status="no_checks_ran"` with
`all_passed=False` (never `True`), so callers still checking only `all_passed` fail closed.

**Historical note:** an earlier version of this assertion compared against only the non-null
command keys, which meant any cache explicitly listing every command type (the exact schema
`commands/shipit.md` documents, with unused types set to `null`) failed the assertion on every
run, since `build_check_order` records a `null_command` skip entry for null-valued keys too. Fixed
2026-08-30 by comparing against `set(commands.keys())` instead.

## No Per-Project Configuration (Decision 3)

**Invariant:** The CLI has no per-project runtime configuration or extension points beyond the trusted, per-machine settings it reads. Behavior is fixed by the code.

**Amendment (2026-11-01, #417, ADR-0013 Decision 3 / D5):** The CLI may read the main worktree's `.claude/project.yaml` (the trusted, per-machine file, read for `commands.check`, `checkOptOut` and `commands.install`). Its writes are the following, each an atomic temp-file-and-`os.replace` write:
1. `checks ensure-check` writes a `package.json`-detected check command into the main `repo-cache.json` `commands.check`, with `commandSources` provenance.
2. `checks record-check-answer` text-appends a human's answer (`commands.check` or `checkOptOut`) to the main `.claude/project.yaml`. It never round-trips the file through a YAML writer. If the answer does not resolve against main after the write, the file is restored to its original bytes (or removed if it did not exist) and the command reports failure with the YAML line to add by hand.
3. `deps ensure` writes a per-worktree stamp, `deps-stamp.json`, under the worktree's git dir (`<git dir>/claude-helpers/`). It is never in the committed tree. The stamp holds the install command and a lockfile hash, and it is deleted before each install and rewritten only after exit 0. `deps ensure --approve-manifest` also records the `approved-manifest-sha` approval key in that same stamp.

Installs run only through the fixed-argv helper in `scripts/workflow/deps.py` (`shell=False`, `stdin` closed, a hard timeout, a redacted output tail). No step runs a package manager directly.

The CLI never executes a command derived from prose. `deps ensure` runs only a frozen install from a closed lockfile table, or an explicit `commands.install` from the main `project.yaml`. A `CLAUDE.md`-derived command is never executed or persisted by the CLI.

**Consequence:** Forks that need different behavior must edit `scripts/workflow/` directly in their own copy. This is intentional — the repo is designed to be forked and adapted at the source level, not via a runtime config layer.

**Example:** If a fork wants to prioritize different checks or detect additional toolchains, it edits `checks.py` and commits its own version.

## Cleanup Teardown Hook (ADR-0013 Amendment 12.1)

**Invariant:** `cleanup apply` may run one project-declared teardown command, `commands.cleanup`, read only from the main worktree's `.claude/project.yaml` (never the target worktree's own copy), immediately before the worktree is removed. The main worktree is resolved explicitly, and when it is the target itself no hook runs.

**Implementation:** `scripts/workflow/cleanup.py` `_run_cleanup_hook`: `shell=True` by design (documented usage such as `npm run sandbox:down` and `&&` chains; unlike `commands.install`, which is `shlex`-split, `shell=False` and approval-gated), `cwd` the target worktree, stdin closed, its own session with the process group killed on the 300s timeout, parent environment inherited. A non-zero exit, timeout, launch failure or unreadable declaration blocks removal and is recorded in `CleanupResult.hook_failures`, separate from `validation_failures`.

**Preflight (Amendment 17):** `cleanup check-hook` runs the optional `commands.cleanup_check`, read and executed the same way, without removing anything; `/merge-and-cleanup` runs it before merging and stops on `fail`. It is the only other shell-string execution.

## Issue Comments Subcommand

**Invariant:** The `issue-comments` subcommand has no side effects in the `fetch` phase, fixed behavior governed by code constants, and mandatory `--cwd` for provider repo pinning.

**Commands:**
- `issue-comments fetch`: Fetches a GitHub issue and its comments, applies deterministic filtering (trusted vs. unverified, age, markers, budgets, scouts), and outputs typed JSON or markdown. No writes to any file.
- `issue-comments finalize`: Validates scout reports (if present) and re-applies budgets; used when scouts filter unverified comments. Fail closed: an unverified comment is kept only by an explicit, valid `include` verdict for its id; a missing verdict file, invalid JSON, or an unknown verdict or reason drops it. Trusted comments are never subject to verdicts. Re-running on the same inputs gives the same output. No side effects.

**Exit codes:**
- `0`: JSON or markdown emitted. `comments_status` field or status line is one of `ok|unavailable|unsupported`.
- `2`: Usage or validation error (malformed reference, bad `--cwd`, foreign repo without `--allow-other-repo`).
- `3`: The issue itself could not be fetched.

**Relevance filter and scout batching:** When more than 5 unverified comments survive filtering, the `fetch` output carries `relevance_filter: {required: true, threshold: 5, batches: [[id1, id2, ...], ...]}` with comment ids split into at most 6 batches. Otherwise `relevance_filter: {required: false}`. The calling command dispatches one Haiku scout per batch (prompts/comment-relevance-scout.md) and passes the scout reports to `finalize`.

**Fixed behavior:**
- Trust tier: `TRUSTED_ASSOCIATIONS = {"OWNER", "COLLABORATOR"}` (code constant, not config).
- Markers and budgets: `SUPERSEDED_PLAN_MARKER`, `IMPLEMENTATION_PLAN_MARKER`, `CONTINUE_LABEL`, `TRUSTED_MAX_COMMENTS`, `TRUSTED_CHAR_BUDGET`, etc. (code constants).
- Age rule: deterministic relative-age drop (comparing timestamps, never wall-clock time).

**Mandatory `--cwd`:** Every invocation must pass `--cwd <caller dir>` so the provider can pin the repo against the caller's repo identity, not the process cwd. A missing or unresolvable `--cwd` exits 2.

## Stack Detection Cache Order (ADR-0011)

**Invariant:** `is_stacked()` checks the cache first, then falls back to ancestor search. Cache is always the source of truth when present.

**Priority:**
1. If `.claude/github-cache.json` exists and contains `.stack.isStacked`, use it (and `.stack.parentBranch`, `.stack.parentPr`).
2. Else, search other worktrees' branches for the tightest (fewest-commits) ancestor.
3. Else, not stacked.

**Rationale:** Cache allows explicit override of auto-detection; users can set `"isStacked": false` to disable stack detection if auto-detection misfires.

## Phase 1 Test Coverage

**Design intent:** Automated tests aim to cover all supported repo states:
- Normal repo (single worktree, stacked, single-driver).
- Bare worktree setup.
- Local-plan mode (no GitHub remote).
- External tracker repos.
- Stacked per-branch layout.
- Dirty working directory.
- Stale cache (content mismatch).
- Missing remote.

**Implementation:** Phase 1 uses inline temporary directories and mocks rather than pre-built fixture files. Future phases may expand to fixture-based testing for readability and reusability.

**Rationale:** Ensures code paths are exercised before mutation phases begin.

## Error Messages and Diagnostics

**Invariant:** All error messages must include enough context for a human to understand what went wrong and what to try next.

**Format:** `Unknown(reason: str)` where `reason` explains:
- What was attempted.
- Why it failed.
- What the caller should try (if obvious).

**Example:**
```python
Unknown("github-cache.json schema validation failed: missing .stack field")
```

Not:
```python
Unknown("cache error")
```
