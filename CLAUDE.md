# Claude Helpers

An opinionated set of Claude Code commands, reviewer personas, prompts, and agents — built around a
multi-persona, blind-first code review system and a development lifecycle that wraps it.

This repo is meant to be **forked and adapted**. See [README.md](README.md) for the fork-and-adapt
philosophy and [docs/adr/](docs/adr/) for the design decisions behind it.

## Setup (new machine or re-sync)

**Precondition:** `install.sh` now checks for Python 3.10+ (required by `scripts/workflow/`); it will fail loudly and early if python3 is missing or too old.

Run `/setup-local` in this repo (or `./install.sh` for the no-Claude path). It is idempotent — safe to
re-run any time. Both refuse to run from a linked worktree (`~/.claude` links must point at the main worktree) unless `--from-worktree` is passed.

It creates **file-level symlinks** from `~/.claude/{dir}/` into this repo for each of `commands`,
`reviewers`, `prompts`, `agents`, and `scripts`. File-level (not directory-level) symlinks let your
own personal or project-specific files coexist in `~/.claude/{dir}/` alongside the repo's files.
It also registers machine-enforced guardrail hooks (Bash guard, Agent/Task allowlist, Skill allowlist)
in `~/.claude/settings.json` for `/expert-flow` step agents; these hooks are required for restricted
step agent controls to function:

- Ensure `~/.claude/{dir}/` exists as a real directory (replace any old directory-level symlink).
- For each file in `{repo}/{dir}/` and its subdirectories: if `~/.claude/{dir}/{file}` is already the correct symlink, skip;
  if it's a real file or wrong link, back it up to `.bak`, then symlink; otherwise symlink. Mirrors the source tree under `~/.claude/{dir}/`.
- Links only regular files; skips directories like `__pycache__` at any depth.
- Prunes stale symlinks that point into this repo (dangling links or non-regular-file targets), including nested ones.
- Creates `~/.claude/preferences.yaml` from `prompts/preferences.yaml.template` if missing
  (never overwrites an existing user file).
- Writes an empty `.metadata_never_index` into every `<repos-root>/*/worktrees/` folder that lacks one, so
  Spotlight skips worktrees (`scripts/workflow/spotlight.py`, ADR-0010 2026-12-26 amendment). Idempotent; an
  existing marker is success and is left untouched. A failed write is reported, the rest of the install
  finishes, and it exits 1. `/setup-repo` writes the marker for new repos through the linked helper, so run
  `/setup-local` after pulling.

Re-running after new files are added just creates the missing symlinks and leaves everything else
untouched. `./install.sh --check` (or `/setup-local --check`) is the read-only drift report: it lists
repo files not linked into `~/.claude` (`unlinked:`, `wrong-link:`, `stale:`) and `worktrees/` folders without
the Spotlight marker (`missing-marker:`), and exits 1 on drift. So exit 1 can now mean marker drift in another
repo, not only link drift.

Optional (opt-in, zsh + macOS only): Option+Arrow word jumping via
`./install.sh --with-zsh-keybindings`. Never added by default.

## Local CI

This repo has no GitHub Actions CI (the only configured workflow is "Copilot Code Review", GitHub's
own PR bot — not a lint/test gate). The `justfile` at the repo root is the actual CI:

- `just check` — the full gate: `lint` + `typecheck` + `test`. Run this before shipping.
  - When sending check output to a file, use `mktemp` or a name that includes the worktree, never a fixed name like `check.log` in a scratch directory shared by parallel agents. The `Checkout:` line is printed by `tests/run_all.py`, so it appears whenever tests ran, in a full or a targeted run. A log has none only when the run stopped before the tests (a lint or typecheck failure) or when a `just check-minimum` run selected no test suites. If a log shows tests ran but has no `Checkout:` line, or it names another worktree, do not trust the log: re-run into a fresh `mktemp` file and read that. A lint or typecheck failure, or a "skipping tests" message from check-minimum, is expected to have no `Checkout:` line.
- `just check-minimum` — the minimum gate for PR-level steps and force-push gates: `lint` + `typecheck` +
  changed-file tests. The selector (`scripts/check-minimum.py`) maps each changed file to the suites it owns
  (`test_<name>*.py`), not every suite that mentions it; its docstring has the rules. The merge gate runs the full check and is the authoritative gate; a minimum pass never satisfies it.
- `just lint` — `ruff check .` (rules pinned in `ruff.toml` to the narrow, non-stylistic
  `E4`/`E7`/`E9`/`F` set — real errors like unused imports and undefined names, not style opinions — plus `B011`, `assert False`, in `tests/` only)
  plus `shellcheck` on every tracked `*.sh` file.
- `just typecheck` — `mypy` over the `files =` list in `mypy.ini`: `scripts/workflow/`,
  `scripts/flow-accept.py`, `scripts/spike-effort.py`, `scripts/precedent-log.py`,
  `scripts/precedent-digest.py`, `scripts/flow-ledger.py`, `scripts/primary-checkout-drift.py`,
  `scripts/flow-verify-receipt.py`, `scripts/review-ruling.py`, `scripts/unit-sizing.py`,
  `scripts/unit-progress.py`, `scripts/flow-render-questions.py`, `scripts/flow_driver/`, `scripts/flow3/`, `scripts/flow3-check-minutes.py`, `scripts/tower/`, `scripts/test-cleanup-check.py`, `scripts/test-change-check.py`, `scripts/wait-files.py`, `scripts/cowboy-coder.py`, `scripts/bench-implement.py`, `scripts/bench-supervise.py`, and `scripts/testctl/`. Requires
  `pip install -r requirements-dev.txt` to get `mypy==1.16.1`. Type-checks the workflow CLI layer
  and all its dependencies at signature level, targeting Python 3.10+. `flow-verify-receipt.py` also
  opts into `strict-equality` with an inline `# mypy: strict-equality`.
- `just test` — `python3 tests/run_all.py`, the existing custom test runner. It runs suites in parallel
  (`--jobs`, default: CPU count; `just test` takes no flag, so pass it directly for a serial run), and
  suites listed in `SERIAL_ONLY` in `tests/run_all.py` run alone after the pool. That set holds
  only `test_run_all_worktree_isolation.py`, kept serial by human decision (#759): it starts overlapping check runs
  of its own and asserts on how they overlap, with fixed deadlines. Add a suite only if it cannot run in the pool
  (shared fixed paths, or asserts that cannot tolerate load). Every run ends with a `Runtime` block (inform only): per-suite CPU next to wall, the change from the newest baseline
  recorded by a full passing run at the tip of main (kept in `<git common dir>/claude-helpers-test-timings.json`, at most 5), the largest movers, new suites, and the critical path (`wall floor`).
- Direct runs (`python3 tests/test_x.py`) are safe and isolated: the harness (`tests/_test_harness.py`) re-runs the
  file as a child under `run_all.suite_env(tmp)`, so `HOME` points at a temp dir and nothing leaks into
  `~/.claude`. The re-run sets `CLAUDE_TESTS_ISOLATED=1`, which marks the child as already isolated (no second
  re-run). Every new `tests/test_*.py` must `import _test_harness` at module top, before anything that touches HOME,
  the environment or the filesystem. `tests/test_suites_import_harness.py` enforces that only imports, a docstring, sys.path setup and path constants precede it; it does not check what those imports do, so keep project imports with import-time side effects below the harness import. Any child env a test builds
  must keep `HOME` (do not drop it), or the isolation breaks. `tests/test_child_env_keeps_home.py` checks only
  dict-literal and keyword-only `dict(...)` `env=` arguments, including names bound to them in enclosing scopes;
  envs built by helpers, comprehensions, `pop` or positional passing are not checked and remain the author's responsibility.
- `scripts/check-pseudonyms.py` (run by `just lint`) — fails with `file:line` only if a tracked file contains a term from the local, uncommitted `~/.claude/pseudonyms.txt` (override: `CLAUDE_PSEUDONYMS_FILE`); skips silently when the file is absent, so forks are unaffected.
- `just fix` — `ruff check . --fix` for what's auto-fixable.
- `just test-guard` — inform-only: counts what this branch adds to the tests against `origin/main` (new units small/large, test lines, misplaced suites, doc-only checks, patches; and on new units only: no check, more than 8 unlabelled checks, duplicate bodies, same-shape groups of 3+) and prints each per-ticket cap (`scripts/testctl/`, #1077). Always exits 0 and is not part of `just check`; the flow3 merge gate shows the same numbers.
- `just mutation-run` — read-only periodic mutation run (`python3 -m scripts.testctl mutation`, #1097): pseudo-tested functions, surviving mutants and suites with no unique kill, from each module's owner suites run in a temporary worktree. Scoped by module, CPU-budgeted (30 min default) and resumable; each mutant waits in the check queue at low priority. Runs are stored under `~/.claude/testctl/mutation/<owner>.<name>/`. Not part of `just check`; see `docs/testctl-mutation.md` for a weekly schedule.
- `python3 -m scripts.testctl sweep --level scan|mechanical (--repo <path> | --all)` — test cleanup for any repo (#1099). `scan` prints one table across repos and writes nothing; `mechanical` tidies Python suites on a local `chore/test-tidy-<date>` worktree (exact dups with a named survivor, pass-named suites moved home, break-it-checked folds; one commit per batch), runs one full check at low queue priority, reverts the batch that turned a suite red, and never pushes. Resumable; state under `~/.claude/testctl/sweeps/` (`TESTCTL_SWEEP_HOME`). `--level full` and vitest are not built yet.
- `python3 -m scripts.testctl time --repo <path> [--cmd '<runner> {file}']` — runs every test file on its own, one at a time, and writes wall, child CPU, exit code and load per file to a resumable TSV outside the repo (#1285); reports the top-20 share and flags `waiting` and `floor` files. It holds one low-priority check-queue turn for the whole run (about 25 min here), so run it at a quiet time or pass `--no-queue`. See `docs/testctl-time.md`.

This is wired into `.claude/repo-cache.json` (`commands.check` = `"just check"`, etc.), the same
cache `/shipit`, `/cleanup`, and `/merge-and-cleanup` already read generically for any project — so
those commands run the local CI here with no per-command changes needed. `just check` already runs
lint + typecheck + test, so `typecheck` and `test` must be `null` in the cache, not separate
entries: the executor only supersedes `lint`/`typecheck` by `check`, so a cached `"test": "just test"`
runs the whole suite a second time. The suite takes several minutes under load, past the 300s
per-command default, so the cache also needs a top-level `"checkTimeoutSecs": 900`. `.claude/repo-cache.json` is gitignored
per-machine state; seeded from main at worktree creation, regenerated by `/shipit` on refresh. If it's ever regenerated from scratch (e.g. a fresh worktree with no seed), write
`commands.check = "just check"`, `commands.test = null`, `commands.typecheck = null`, and
`checkTimeoutSecs = 900` rather than pointing every key at its own `just` target. This repo also declares
`commands.check_minimum = "just check-minimum"` in local `.claude/project.yaml` (gitignored, ADR-0005).
The `/expert-flow` implement and fix step agents run the check through `checks validate --mode minimum`
in the background, from the worktree, with the timeout `resolve-check` reports, never through `timeout`.

Both check runners (`scripts/workflow/checks.py` `execute_check` and flow3's `scripts/flow3/checks.py` `run`), and the
merge queue's gate (`gate_slot`: one turn covers `gate_setup` and every gate step, in Phase 7 and in scratch base verification), wait
in a per-repo queue (`scripts/workflow/check_queue.py`), ordered by class (merge gate, normal, low) and then by score (ADR-0021 #1131 amendment), before running a check; the wait does not
count against the check timeout. The limit comes from, in order, `CLAUDE_CHECK_MAX_CONCURRENT`, then `check.max_concurrent`
in the repo's `flow.yaml`, then the per-repo file `<config home>/<owner>.<name>.repo.json` (the config home is `$FLOW3_CONFIG_HOME`, else `claude-helpers` beside `$FLOW3_HOME` when that is set, else `~/.claude/claude-helpers`; the queue state directory follows it) (`{"check": {"max_concurrent": 2}}`,
written by `python3 scripts/check-queue.py limit N`), then 1 by default. `flow.yaml` wins over the file, and `doctor` notes a
disagreement. A repo with no `origin` has no file. Opt out with `CLAUDE_CHECK_MAX_CONCURRENT=0` or 0 in the file. A bad
source prints one stderr line and falls through to the next. A ticket keeps the limit it enqueued with. `check-queue.py move <ticket-file> --to front|up|down` reorders one waiting check under the queue lock by writing the ticket's optional `band` and `order` fields (never `priority`); Tower's lineup drives it, and the per-repo limit, through commands the orchestrator runs via `check_queue.move` and `write_repo_limit` (see `docs/tower/USING.md`).
`python3 scripts/check-queue.py status` shows the queue. flow3's short checks (a fast check that runs no test suite,
a ticket's own spec tests) wait in a separate short lane of the same repo (`check_shape.lane_for`), limit
`CLAUDE_CHECK_MAX_CONCURRENT_SHORT`, then `check.max_concurrent_short` in `flow.yaml`, then 2 (unqueued when the main limit is 0);
every other caller stays in the main lane. See `docs/v3/USING.md`.
Environment overrides are `CLAUDE_CHECK_MAX_CONCURRENT` (the limit), `CLAUDE_CHECK_QUEUE_MAX_WAIT` (the ceiling, default
3600s), and `CLAUDE_CHECK_QUEUE_DIR` (the state directory). A wait prints one stderr line (`check queue: waiting, position N
(limit M)`). Waits fail open after the ceiling with a log event and no retry.

## How the review system works

See the ADRs for the full rationale:

- [ADR-0001 Progressive disclosure](docs/adr/0001-progressive-disclosure.md) — experts load lazily;
  only relevant personas run, and each loads its own context on demand.
- [ADR-0002 Blind-first, two-pass review](docs/adr/0002-blind-first-two-pass-review.md)
- [ADR-0003 Reviewer routing](docs/adr/0003-tagger-routing.md) — superseded by a single judgment
  Router (ADR-0003.2); the original keyword tagger + confirm-gate is gone. Amended (ADR-0003.2.2) to
  define reviewer participation contexts and precedence order.
- [ADR-0004 Model cost routing](docs/adr/0004-model-cost-routing.md) — Haiku for mechanical work.
- [ADR-0005 Three-layer context cascade](docs/adr/0005-three-layer-context-cascade.md) — amended by
  ADR-0007 with a fourth layer (that layer was removed in chore/29; see ADR-0007's second amendment).
- [ADR-0006 Reviewer output-format carve-outs](docs/adr/0006-reviewer-output-format-carve-outs.md)
- [ADR-0007 Triage and decision memory](docs/adr/0007-triage-and-decision-memory.md) — the pipeline
  ends in triage, not synthesis; see the amendment for what was removed in chore/29.
- [ADR-0021 Local merge queue](docs/adr/0021-local-merge-queue.md) — serialized per-repo merge queue for testing every PR against the exact base it lands on, with unverified-main detection and the force-push carve-out.
- [ADR-0023 /expert-flow](docs/adr/0023-expert-flow.md) — lifecycle orchestrator with a file-based question relay; subagent-per-step engine (spike #246), behaviour-neutral conversions of the lifecycle commands, no auto-remediation, except five bounded exceptions: the base-stale Rebase; the one-shot Unknown-skill auto-retry (2026-11-04, a registry-not-ready skill failure re-spawned once); the manual `Retry with sonnet` for single-unit implement/fix shortfalls; the 2026-10-29 bounded self-heal of lint/test check failures (run by the `flow-healer` agent) and Fix now (a `--only-units` re-spawn) (#380); and the fleet heal harness (ADR-0025, 2026-11-02, #425), which runs one allow-listed `install` per cause in a ticket's worktree and never answers a gate. Sequential epics. Step agents never end their turn to wait for children: they block on a foreground return or a `scripts/wait-files.py` file wait (2026-11-23 amendment, #532).
- [ADR-0024 Precedent Pat](docs/adr/0024-precedent-pat.md) — a prompt-the-human design that surfaces the user's past answers and the project's curated rules beside pending questions, display-only, never suppresses or pre-selects, triage never reads it.
- [ADR-0025 /expert-fleet](docs/adr/0025-expert-fleet.md) — parallel epic execution via a headless dispatcher over `/expert-flow --fleet`; the merge gate stays human-answered by prose and the `--auto-merge` rejection as a shell block in `commands/expert-flow.md`; a bounded fleet heal harness (`scripts/workflow/heal.py`, called by `fleet.py`; one `install` tool, a closed table, one attempt per cause per ticket) runs before a stopped ticket's stop is shown and never answers a gate, and its known gaps are tabled in ADR-0025 §6 (the 2026-11-02 amendment retires the earlier byte-identical claim).

## Triage: the review ends with decisions, not findings

The panel got good enough that reading its output became the expensive part. So `/expert-review` no
longer ends at the Amalgamator's `final-report.md` — a **Triage Chief** (`prompts/triage.md`) reads
that report and writes `claude-action-plan.md`, which is the file a human actually opens. Every CONFIRMED
finding lands in one of **four buckets** — *doing it*, *needs you*, *needs measurement*, *deferred*:

- **Doing it** — the default, and where ~85% of findings land. Skim it. (No *decision* needed — but
  these still need doing; apply them or hand the plan to `/implement-with-haiku`.)
- **Needs you** — escalations only, under a deliberately narrow test. Over-escalation is treated as
  the failure mode, not the safe default: a *needs you* list long enough to skim is one nobody reads.
  Every escalation must offer *leave as-is* as a real option.
- **Needs measurement** — findings nobody can rule on yet because the honest answer requires running
  something and reading a result back, not picking from options — so it's never put to
  `AskUserQuestion`. The Triage Chief drafts a concrete, runnable command and what result would
  confirm or refute the finding; the ruling stays pending until a human supplies the result.
- **Deferred** — what genuinely should not happen now, each with a reason that survives being read
  aloud.

The **gut check** is not a bucket; it is the cross-cutting analysis no single-lens reviewer can do:
*do these findings share one bad premise? is this drifting from an ADR? did the panel genuinely
disagree?* A bounded *declined nominations* list watches the opposite failure — a `**Human Call**`
waved through without escalating.

`final-report.md` is unchanged and one click away. It is still the gut-check instrument of record —
triage sits **in front of** it, not over it.

## Precedent Pat

Precedent Pat is a pipeline role that reads a digest of the user's own past answers to similar questions, plus
curated project rules, and writes a `precedent.md` file containing precedent citations, predicted answers with confidence levels, and Distinguish lines
for each spoken pending question. Curated rules come from the `*.md` files in the `decisionsDirectory` and
`constraintsDirectory` that the repo's local `north-star-nick-local.yaml` names under `strategicDocuments` (README and index files excluded). They survive `--match` up to a cap of 20 and are labeled as project rules ("the project's standing rule"), never as the user's own choices. A curated rule alone can justify high confidence. Curated files are read from the working tree, so a branch can add a rule Pat cites (an accepted risk for non-PR mode; PR mode discharges this by skipping curated reads entirely). Cap overflow and a missing yaml are reported in a status file that `/expert-plan` Step 5 reads. It is display-only — no panel reviewer, Amalgamator, Triage Chief, or orchestrator decision
logic reads it, and triage never reads it. Sanctioned readers are the calling command's own step (rendering Precedent 
lines beside questions), logging, and the caller's own validation of the receipt. Nothing is suppressed; every question's 
handling and the human's prior choice are visible. Pat runs on Sonnet (ADR-0004) and has no index entry or routing 
configuration. Pat is wired into `/expert-plan` Step 5 (#294) and `/expert-review` Step 12 (#296, non-PR mode only).

Predictions are logged to measure Pat's accuracy. `scripts/precedent-log.py append` writes one JSONL row per answered question that Pat spoke on, to `~/.claude/precedent/<owner-name>/predictions.jsonl` (append-only, per repo). It is called after Step 5 answers in both `/expert-plan` branches (non-flow and flow) and per Ask batch after the Step 12 rulings in /expert-review. `scripts/precedent-digest.py --stats` is its sole reader other than the writer's own dedup read (project-scoped only), and prints hit rate by confidence alongside an always-recommended baseline. A deterministic hold-out (1 in 8 questions) withholds Precedent rendering to control for anchoring bias while still logging predictions with `displayed: false`; this ensures accuracy measurement is not inflated by answers given after seeing Pat's prediction. `--stats` reports displayed rows at the top level and hold-out rows separately under `predictions.holdout`, each with its own hit rate by confidence and baseline. Pat, triage, reviewers, and the digest `--match` path never read it.

## User preferences

Create `~/.claude/preferences.yaml` to define personal code review taste and style. Preferences are
a **lens** through which reviewers shape how findings are worded and prioritized — never a
suppression list. A preference influences the emphasis and framing of a finding but never eliminates
it. Hard floor: preferences never dilute CRITICAL or security-flagged findings. When `.claude/project.yaml`
or a project-level ruling conflicts with a preference, the project-level rule wins; preferences are
personal defaults that projects can override. Copy `prompts/preferences.yaml.template` from this repo
to get started.

## PR comment tone (style-guide.json)

Create `~/.claude/style-guide.json` to define your personal PR comment tone and style. This file
contains real examples of how you write code review comments and freeform notes on what they have in
common — used by `/pr-comment-guide` to model tone when drafting PR comments. The system works out of
the box with a sensible default before you personalize it; load the default via a two-layer cascade
(personal file → shipped default) so you're never blocked. Generate a personal style guide via
`/generate-style-guide`, which analyzes your review history and asks for confirmation before writing,
or manually copy `prompts/style-guide.json.template` and edit it. See
[ADR-0017 Style guide cascade](docs/adr/0017-style-guide-cascade.md) for the design and why this is
separate from the reviewer-context cascade.

## Commands

**Review & planning**
- `/expert-review` — multi-persona, blind-first code review; parallel per-reviewer subagents, judgment
  router for reviewer selection (Sonnet), single Amalgamator for synthesis (replaces quadratic
  cross-review), then a **Triage Chief** that turns the report into a decision list and records what
  you rule. Takes `[reviewers...]`, `--model haiku|sonnet|opus|fable` (panel tier; router
  and mechanical roles stay pinned per ADR-0004, Fable is the deliberate expensive step), and
  optional `--effort 1–5` (ADR-0012: 1 = 6 haiku scouts + merge, 2 = two compact-lens reviewer pods,
  3 = routed top 3 with Fragile Feynman fallback, 4 = default full panel, 5 = all `review`-tagged
  reviewers, editors excluded). When `--effort` is not passed,
  default is heuristic-derived from `~/.claude/effort-heuristic.yaml` (copy
  `prompts/effort-heuristic.yaml.template` to configure; project-level `.claude/effort-heuristic.yaml`
  overrides user-level). A positional GitHub PR URL switches to PR mode: review a coworker's PR in
  an isolated worktree (no cache/rulings writes — ADR-0009).
- `/expert-review-coworker` — **deprecated** (still functional): superseded by `/expert-review
  <github-pr-url> [--effort N]` (ADR-0012). Peer PR review with the pr-comment-guide + walkthrough
  flow: fetch a coworker's PR into an isolated worktree, run the same shared blind-first panel
  (`prompts/expert-review-panel.md`), then draft PR-ready comments you paste yourself (never
  auto-posted). Takes a PR URL and `--include-medium`
- `/expert-plan` — **default planning entry point** (formerly `/expert-plan-v3`); focused-panel
  planning with two effort levels (2 = 3 experts + consistency check, 3 = + independent auditor),
  Sonnet main-thread orchestration + per-step Opus judgment work (see
  [ADR-0020](docs/adr/0020-expert-plan-v3-focused-panel.md)). When `--effort` isn't passed, a
  deterministic heuristic (`scripts/plan-effort.py`, no model call) picks 2 or 3 from the ticket:
  any risk keyword or a large ticket → 3, else 2. Configure via `~/.claude/plan-effort-heuristic.yaml`
  (project `.claude/plan-effort-heuristic.yaml` overrides; copy `prompts/plan-effort-heuristic.yaml.template`)
- `/expert-plan-deprecated` — **deprecated** (still functional): the original v1 design, collaborative
  plan building with expert personas (asks, doesn't assume); superseded by `/expert-plan`
- `/expert-plan-deprecated-v2` — **deprecated** (still functional): parallel isolated expert
  contributions with the full `--effort 1-5` scaling ladder (see
  [ADR-0018](docs/adr/0018-parallel-planning-checkpoint-architecture.md) for why it existed alongside v1);
  superseded by `/expert-plan` as the default but kept as the reference implementation for the full ladder
- `/expert-review-plan` — review a plan with the expert panel
- `/expert-pr-comments` — review PR comments, convene an expert huddle on flagged items
- `/pr-comments` — review PR comments and decide how to respond
- `/leave-pr-comments` — post an expert-review's curated findings to a coworker's PR as a pending
  (draft) GitHub review with inline comments; never auto-submits (the human clicks Submit). Consumes
  the walk-through's kept set. Takes a PR URL or review-dir path. See ADR-0015 (amends ADR-0009).
- `/generate-style-guide` — auto-generate a personal `~/.claude/style-guide.json` from your review
  history, capturing your actual PR comment tone (with human confirmation before writing).
- `/expert-pre-mortem` — standalone fragility pre-mortem (Fragile Feynman)
- `/expert-rebase` — rebase on origin/main; convene experts on conflicting hunks
- `/expert-is-it-done` — post-merge definition-of-done audit: run after an epic/issue's PRs have
  merged, checks E2E coverage gaps, overdue feature flags, loose ends (TODOs, stale caches), and a
  lightweight `/expert-review --effort 2` second look per merged PR; reports Done/Missing/Deferred
  buckets. Read-only and advisory — never edits code or creates issues without confirmation. Takes
  an issue number, or auto-detects from `.claude/github-cache.json`.
- `/review-stats` — scoped, read-only, reviewer-yield tracker with automatic logging (revived after
  chore/29 removed the old suppressing ledger). Token logging runs automatically at the end of each
  `/expert-review` (non-PR mode only). No args aggregates the current repo's leaderboard; a review-dir
  path logs and prints that run's per-reviewer breakdown. Never read by any reviewer prompt or triage
  logic. See `commands/review-stats.md` and `scripts/reviewer-yield.py`.

**Hardening** (take a review persona, switch it to edit mode)
- `/expert-harden-types` — tighten type annotations
- `/expert-harden-contracts` — add contract documentation
- `/expert-harden-tests` — generate property-based tests

**Lifecycle**
- `/setup-local` — symlink this repo's helpers into `~/.claude/`
- `/setup-repo` — clone a remote into the preferred layout (default `~/Repositories/<repo>/worktrees/<default-branch>`, configurable via `CLAUDE_REPOS_ROOT` or `~/.claude/preferences.yaml`) so the worktree workflow (`/track-and-start`, `/shipit`, `/cleanup`) finds the worktree parent where it expects it. Takes a full URL or `owner/name` (never assumes the org); after the clone, optionally sets up direnv (`worktrees/.envrc` loading `<default-branch>/.env`, never overwriting an existing file)
- `/track`, `/track-and-start` — create a GitHub issue (or local plan) and optionally branch + worktree
- `/implement-with-haiku` — parallel Haiku implementers (diff handoff; orchestrator applies + commits); sizes units with `MIN_UNITS` as a lower bound only (per-unit ceilings of 8 steps / 12 files / 16 findings are provisional; enforcement is deferred pending calibration per #325), sequential mode for coupled work, and persisted unit record under `FLOW_DIR/units/<STEP>/` with ceilings recorded via `UNIT_CEILINGS:`; runs in one pass by default, `--pause` opts in to the round 1 checkpoint, with a pre-Round-1 hatch for human-approved existing-test edits and removals (one batched `Test changes` ask; ADR-0019 and ADR-0023 2026-11-20 amendments, #511)
  → orchestrator-owned integration gate (anti-cheat + bounded fix loop) → round-sized, concurrent
  spec-blind test author + adversary + duplication/doc-drift sweeps → Round 4 opens with disagreement closure (a red spec-blind test is judged by Sonnet, then Opus; only a human rules "spec was wrong"), then test-level cleanup with named survivors, checked by `scripts/test-cleanup-check.py` (run `/setup-local` after pulling); Round 2 and Round 3 report overlaps, Round 4.1 rebuilds candidates from them, and Round 2 gets a detect-only hygiene scan (ADR-0019 amendment 2026-11-05). The cleanup doctrine lives in `prompts/test-cleanup-reference.md`. For an existing backlog of generated test debris in any repo, run the one-shot prompt `prompts/haiku-test-poisoning-cleanup.md` (report, Opus review, explicit execute; run `/setup-local` after pulling), or point a session at `prompts/test-cleanup-run.md` and say "Implement the test cleanup plan here" for the driver that creates a throwaway worktree and runs the phases, stopping before Phase 2 for the human.
- `/shipit` — run CI checks locally, commit, open a PR (`prompts/shipit-reference.md` for details)
- `/stack-sync` — sync a stack's descendant branches onto the current parent state: single-driver layout delegates to `gh stack sync`, per-branch walks children bottom-up with the generalized Restack-a-child block; unknown layout fails closed (ADR-0012)
- `/expert-flow` — lifecycle orchestrator (worktree-first: creates the ticket worktree, hands off, then runs from inside it): worktree → plan → track → implement → review → fix → verify → ship → merge for one
  issue (or `--epic` **[experimental until #252 dogfood gate passes]** for an epic's sub-issues, sequentially), each step the existing command run as a subagent in the
  right worktree. A bare `cd <worktree> && claude "/expert-flow"` auto-detects the issue; in the exact hand-off state it resumes silently, otherwise it asks as usual. Invocations of the form `/expert-flow <N>` ask as usual. `--fleet` (headless, set by `fleet.py run` launches) turns every question into a park (`fleet-ask.json`) instead of an ask; see ADR-0025. Each flow directory holds a per-flow human ledger (`human.jsonl`), written only by `scripts/flow-ledger.py`; steps read a snapshot at spawn, and fenced records reach only the workers the Ledger block allows (expert-review: Pass 2, the Amalgamator and the Triage Chief, never blind Pass 1). Human directions given during a flow are binding: each later step that can act on the direction carries it forward through its receipt's `Addressed:` line, and a direction not carried is an explicit stop; the orchestrator closes every still-pending direction at ship via an idempotent ledger close-out. Steps relay every question they would have asked (`prompts/flow-reference.md`: Resolve FLOW_DIR /
  Ask / Receipt blocks; `tests/test_flow_ask_sites.py` enforces that every `AskUserQuestion` site in a rostered command
  references the Ask block). Question files carry `summary`/`brief` context, which the orchestrator renders through `scripts/flow-render-questions.py` before the form
  (never a bare option list); `/expert-plan` in a flow must show every decision brief through a report (see ADR-0023 amendment 2026-10-15) and `/expert-review` every *Needs you*
  item, enforced by `scripts/flow-verify-receipt.py --flow-dir`, with the fidelity audit judging evidence quality and receipt wording. Between steps the flow does not
  stop; `--gates` (stored per flow, inherited by epic children) opts into a step gate (Continue / Redo with notes at plan and review / Pause / Abort) after plan,
  implement, review, fix, and verify that shows what the step produced.
  A redo re-runs the `plan` or `review` step with the human's optional note as a fenced ledger `direction` record, capped at two per step; the previous attempt is archived and recoverable (or kept via Keep previous attempt). Redo is reachable two ways, sharing one procedure: as a step-gate option (only with `--gates`, `flags.step_gates`) and via `--resume <flow> --redo <plan|review>` in any flow, including the default gate-less flow. Neither adds an unconditional stop.
    Before the steps that run the check, dependencies are made current: the worktree step runs `deps ensure` (frozen install from the lockfile, or `commands.install` from the main `project.yaml`), and it runs again before implement, fix and verify; a branch that changed the manifest stops for approval. The check command is detected from `package.json` `scripts.check` or asked once at plan time (`checks ensure-check`; a `CLAUDE.md` suggestion is never saved without a human). Failures are hard stops (Retry ≤2 / Take over / Abort, plus a human-only **Accept and continue** for allowlisted verifier and fidelity-audit rejections the human judges acceptable (ADR-0023 2026-10-29 amendment, #365), with a base-stale `verify` failure auto-rebased first — naive rebase, then an `/expert-rebase` worker on conflicts, never a push — per ADR-0023's auto-Rebase amendment; a single-unit implement/fix implementer-shortfall offers a fourth option `Retry with sonnet` for manual escalation, and for UNITS: 1 with turns exhausted before escalation, Retry is relabelled "Retry, split finer" (see ADR-0023 2026-11-02 amendment section 5: "Retry, split finer" is only offered before escalation, not after); automatic escalation is dormant until a turns source exists per the 2026-10-16 amendment; the 2026-10-25 amendment (#341) records that the turns probe was not run; every implement/fix re-run passes `--partial-base` to enforce the partial-work contract) — never auto-remediated, except the bounded self-heal of a `lint`/deterministic `test` verify failure (one `flow-healer` heal per flow) and the pre-ship Fix now of outstanding units (ADR-0023 amendment 2026-10-29, #380). An implement step applies existing-test edits and removals before Round 1 only when a human approves each exact change (one batched `Test changes` Ask with per-item questions, one scanned approval commit, receipt cross-check with blob ids; ADR-0019 and ADR-0023 2026-11-20 amendments, #511). A fix step applies existing-test edits and removals only when a human approves each exact change (per-item Ask, one scanned approval commit, receipt cross-check; ADR-0019 and ADR-0023 2026-11-17 amendments, #497). A healed run suspends `--auto-merge`: the human merge gate always fires. Before ship, an `assess` stage verifies and assesses each outstanding unit; already-done ones are always reported (a fix row whose range and anchor checks both pass may close as already-done without a human, per the 2026-11-02 amendment, #435); unfinished ones are relayed with their assessment (the assessor's own options, open an issue, leave as-is where safe, pause to finish by hand, or drop with a human reason), and each answer is saved as it is made; a script gate checks every answer against the answers file and blocks ship and merge, `--auto-merge` included, until every item has a disposition; automatic finishing is a planned slice 2 (see the 2026-10-27 amendment to ADR-0023). State
  under `~/.claude/flows/<repo>/<issue>-<slug>-<id>/`, `--resume`/`--list`, `--stale` (read-only: classifies this repo's v1 flows as ACTIVE, STALLED, DEAD or UNKNOWN; run `/cleanup --stale` for suggested next command), human merge gate unless `--auto-merge`
  (per-run only; trusts the plan/PR author). The orchestrator's `Write` is not path-scoped (intended
  scope: `FLOW_DIR` and the marker file). Flow directories are never deleted by the command; see #357 for future flow-state deletion. **Implement, fix, review, plan, ship and merge steps run restricted agents** (`flow-implement`, `flow-review`, `flow-plan`, `flow-ship`, `flow-merge`; see ADR-0008 and ADR-0023). After pulling this change, run `/setup-local` before the next flow. **Sequencing (#401 / #418):** the issue-comments allowlist widening lands with or after #418's guard work, and `tests/test_expert_flow.py` must be re-run once #418 lands. See [ADR-0023](docs/adr/0023-expert-flow.md)
- `/flow3` — **[experimental: built unattended, not yet run on a real ticket; read `docs/v3/REPORT.md` first]** Flow v3: a Python driver (`python3 -m scripts.flow3`) runs one ticket from issue to merge gate through bounded headless model calls that return data; the driver writes every record, heals what the stop table allows, and parks questions as cards in an inbox. Each repo's process is declared in a `flow.yaml` kept outside the repo (`~/.claude/claude-helpers/<owner>.<name>.flow.yaml`, written by `init`; a committed `.claude/flow.yaml` is the fallback) and must pass `doctor` first. The human answers cards in free text and decides every merge. flow3 files, starts and queues no issue without the human's yes: what it would file alone waits on one sign-off list, answered at the merge or an early stop (`flow3 signoff <issue>`; `questions.file_signoff`, on by default; ADR-0027 2026-12-27 amendment). Linked tickets are run by Tower: an answer given in one ticket of an epic may be reused by one small matcher call for the same question in the others (`questions.epic_answers`: `apply`, `suggest` or `off`; never for a `risk` or `purpose` question). A split's children share one rulings group, which holds the parent's answers too, so siblings can reuse each other's answers. Every `check.sweep_every` merges (default 5, 0 off) flow3 runs the full check on the default branch's tip in the background (`main-check`); a red sweep is reported with the merges since the last green sweep as suspects; it stops no flow or check, but holds flow3's `merge --merge` until a sweep is green, unless `--while-red` overrides that one merge (ADR-0021 2026-12-10 amendment). State lives under `~/.claude/flow3/`. At flow start a suitability check (a model call, ADR-0031) judges whether the ticket is something flow3 should run: an experiment or investigation stops as `not_fit`, a person's decision, while a ticket that is a checklist of human steps (or has steps the check found) gets the human steps panel instead (ADR-0032, ADR-0033): the person says whether anything is also to be built, and flow3 waits for each step at its gate. Never call it a fit check. A declined ticket stays in Tower flagged "not for flow3" until removed: `flow3 run-anyway <issue>` runs it anyway, `flow3 remove <issue>` drops it, and the front door never runs anyway unless the human asks. See `docs/tower/USING.md`, `docs/v3/PLAN.md` and `docs/v3/USING.md`.
- `/heal-flow` — human-run: investigate why an `/expert-flow` run failed or stopped, fix what is recoverable in the ticket worktree and commit it (it hand-writes no flow state; when the flow is `failed` with fewer than 2 failures, resume re-runs the step under full validation, otherwise resume goes to the gate and the heal is not validated), and print the `--resume` command for a fresh session (it never resumes the flow itself). Takes optional hints (a flow dir, an issue number, or free text). A manual Take over aid, not a sixth auto-remediation exception (ADR-0023).
- `/expert-fleet` — **[deprecated: use Tower (`docs/tower/USING.md`); still functional, as is `scripts/fleet.py`; see ADR-0025]** run a whole epic: one headless `/expert-flow <N> --fleet` process per sub-issue (`scripts/fleet.py` launches them), independent tickets in parallel up to `--max` (default 3; the 1–6 range is advisory, not enforced), dependants only once their deps merged or are CLOSED. A ticket that needs you **parks** (writes `fleet-ask.json` in its flow dir and exits) while the others keep running; the fleet asks every open question in batches, tagged `#N`, shows each parked question's context through the same renderer before the form, and resumes each ticket's own session with the answer. `--prepass` asks big direction questions once and writes them into the sub-issues before any ticket plans. `--resume`/`--status` re-enter or inspect a fleet under `~/.claude/fleets/`. A launch preflight resolves the check command against main and asks once if it is unresolved (in the `--prepass` batch, or alone on an interactive launch); it refuses to launch if the check still does not resolve. Each ticket's dependency install runs unattended, and a failed install parks the ticket. Before a stopped ticket's stop reaches the inbox, the fleet may run one allow-listed environment heal per cause (`scripts/workflow/heal.py`, called by `fleet.py`; today only `install`, under the same gate as the dependency install, with stored approvals ignored): it never answers a gate, and the inbox shows `Retry recommended` beside a gate only when a retry is offered and the tool changed something. See [ADR-0025](docs/adr/0025-expert-fleet.md).
- `/merge-and-cleanup` — merge an open PR through the repo's real merge gate (auto-detected: `just merge`, then a `repo-cache.json` check command, then a plain `gh pr merge --squash` fallback), gated by a push-completeness check, then hands off to `/cleanup`. If a merge-queue configuration exists and the PR targets the queue's base branch, routes the PR through `/queued-merge` (blocking while the queue drains) and runs `/cleanup` once GitHub reports it MERGED; a kickback or refusal stops and leaves the worktree intact. An `unknown`/undeterminable queue state still refuses (exit 3). PRs targeting other bases merge normally. When no queue is configured (but the layout supports one), offers to create `merge-queue.json` and then routes through `/queued-merge`. Accepts an optional PR number or worktree path; defaults to auto-detecting from the current worktree when omitted
- `/queued-merge` — merge an open PR through the local merge queue when a `merge-queue.json` config exists. The queue serializes PRs and merges them one at a time in arrival order, testing each against the exact base it will land on, with unverified-main detection. See [ADR-0021](docs/adr/0021-local-merge-queue.md) for the force-push carve-out (the queue's only authorized force-push, audited and constrained, happens only after the full gate passes).
- `/cowboy-coder` — hand a detailed plan (issue, plan file or the chat's plan) to an unattended Opus build agent in its own worktree: new tmux window, Remote Control, permissions bypassed, **no sandbox**. It commits locally and writes a report; it does no ship or merge. Its folder boundary and push denial are best-effort only (`scripts/cowboy-coder.py`; ADR-0008 2026-12-10 amendment)
- `/cleanup` — clean up a worktree after a PR is merged; syncs pending review rulings into the repo's verify-queue and asks one non-blocking batch `done|defer|ignore`. Also performs one-confirmation full-ticket teardown of unmerged or abandoned work: discovers merged/unmerged/unknown status, signals stale sessions, runs the project's optional `commands.cleanup` hook, removes the worktree and branches (build directories are removed only as part of their owner worktree), and cleans flow metadata with atomic trash collection. Flow directories themselves are never deleted; see #357 for future flow-state deletion. The teardown pre-selects idle sessions past a threshold (default 7 days, `cleanup.sessionIdleMinutes` preference). `--stale` (read-only) classifies local flow directories as ACTIVE, STALLED, DEAD or UNKNOWN without teardown, useful for assessing stale work before manual cleanup.
- `/verify-queue` — drain pending "needs measurement" and "needs you" rulings from expert-review claude-action-plans; batched per-repo queue at `<repo>/worktrees/verify-queue.jsonl` drains open items via sync, measurement, and disposition
- `/fork-planning` — fork a planning session
- `/handoff` — snapshot the current conversation into `~/.handoff/<timestamp>-<slug>/` so it can be resumed elsewhere (pair with Esc-Esc to rewind)
- `/handoff-resume` — list recent handoffs, or load one (by name/prefix/query) into the current window

**Research & writing**
- `/research-swarm` — deep research on a topic via parallel web agents, optionally cross-checked
  against internal knowledge (via whatever internal-search MCP tools you have configured — Slack,
  Confluence, Notion, Glean, Drive, etc.) if any are available. One-shot topic exploration; for a
  closed question that needs resumable, checkpointed research, see `/expert-spike`.
- `/expert-spike` — resumable research spike for a closed question (ADR-0022). Every effort level has
  a checkpoint; effort 2–4 is auto-picked by `scripts/spike-effort.py` (1 and 5 are explicit-only).
  Persists to `${PROJECT_ROOT}/spikes/<slug>-<id>/`; `--resume` and `--list` pick it back up. Researchers
  return their body and the orchestrator writes `research/<id>.md`. Stateful, unlike `/research-swarm`
  (ADR-0022 §1).
- `/expert-write` — edit a document with expert writing personas + accumulated prose rules
- `/style-google-doc` — apply a standard Google Doc visual style
- `/search-claude` — search prior Claude Code transcripts; returns resume commands

**Reference docs are not commands.** Every `.md` file in `~/.claude/commands/` is registered as an
invocable slash command — frontmatter or not. So the lazy-loaded companion docs
(`prompts/shipit-reference.md`, `prompts/worktree-reference.md`) live in `prompts/`, and the
commands that need them read them by path. Put a new reference doc in `prompts/`, not `commands/`.

## Reviewers (personas)

28 character-driven reviewers in `reviewers/`, indexed in [`reviewers/index.yaml`](reviewers/index.yaml)
with their triggers, participation contexts (`review`, `plan`, `write`), and strengths. Highlights:

- **Uncle Bob** — clean code, SOLID, resource management
- **Security Sage** — security, input validation, failure modes
- **Tara TypeSafe** — type safety, contracts, invariants
- **Rachel** — concurrency, thread safety, race conditions
- **Eric Evans** — DDD, domain boundaries, ubiquitous language
- **Mozart** — composition/orchestration and event-driven architecture
- **Sam System** — cross-file composition and data-flow (gated by diff-shape precondition since #148; receives the full diff when routed in)
- **North Star Nick** — the consistency keeper: the project's direction is organic (ADRs, root
  docs, open issues/epics/PRs), so three Haiku scouts (`prompts/north-star-scout.md`) find the
  related material per run, fed by `scripts/in-flight-snapshot.py`, and Nick judges the change
  against it. Always-run in `/expert-review` at efforts 3–5 and always seated
  in `/expert-plan` (ADR-0003 and ADR-0020, 2026-10-09 amendments). His inputs are preflighted
  (`scripts/north-star-preflight.py`): missing inputs fail the run unless `--allow-degraded`, and a
  blind run carries a `NORTH STAR BLIND:` line (2026-10-13 amendments)
- **Fragile Feynman** — pre-mortem fragility analysis
- **Contract Chris** — contract completeness, docstrings, silenced errors
- **Code Rot Cody** — dead code / orphaned-symbol detection (Haiku, full-repo grep)
- …plus Know-It-All Nigel, Vera Verifier, Ariadne, Contrarian Carl, Scope Creep Steve, Penny Pincher,
  Curious Casey, Business Beth, Danielle the Designer, Dependency Skeptic, Data Scientist Dana,
  Frontend Fred, the editor personas (Demosthenes/audience, Shakespeare/cadence, Strunk/signal) +
  Consistency Checker.

## Project context

Create `.claude/project.yaml` in any project to give reviewers and `/shipit` project-specific context.
Copy `prompts/project.yaml.template` to start; see `prompts/project-example-{python,rust,typescript}.yaml`
for full examples, and `*-local-example-*.yaml` for per-reviewer overrides. `.claude/project.yaml` is
local and gitignored state, the same tier as `.claude/*.json` caches, with no exceptions. `.claude/reviewers/*-local.yaml`
files are gitignored too — except this repo's own tracked `north-star-nick-local.yaml`, the one deliberate exception. See `reviewers/README.md` for the full context.

## Cascade & overrides

Projects can override any command or reviewer by adding their own `.claude/` directory — project files
take precedence over these defaults (see [ADR-0005](docs/adr/0005-three-layer-context-cascade.md)).

## Shell conventions in command docs

**Never build a JSON object by interpolating a shell variable into a string literal passed to
`--argjson`** (e.g. `jq --argjson pr "{\"url\": \"$URL\"}"`). If the variable contains a quote or
backslash, the resulting JSON is malformed or silently wrong. Always pass one variable per
`--arg`/`--argjson` flag and let the `jq` filter assemble the object — `jq --arg url "$URL" '. +
{pr: {url: $url}}'` — so `jq`, not the shell, owns the escaping. This bug class has been
independently rediscovered three times in this repo's own command docs (`commands/track.md`, twice,
and `commands/shipit.md`); if you find a fourth instance, fix it the same way rather than patching
around it.

**Never write a bare positional token `$0`–`$9` in a `commands/*.md` shell snippet or prose.** Every `.md` in
`commands/` is an invocable slash command, and the harness substitutes the invocation's arguments
into bare positional tokens in the doc body (including inline prose and fenced code blocks)
*before* the shell or model sees it. Numbering is 0-based (`$0` is the first argument, `$1` the second); an index
with no matching argument (e.g. `$2` given two arguments) is left literal. The braced form `${N}` is NOT substituted;
`$ARGUMENTS`, `$ARGUMENTS[N]` and bare `$N` are. This was probed on 2026-10-15 (via the Skill tool; a user-typed slash command was not separately probed); the command and output are
recorded in the ADR-0023 amendment. `$ARGUMENTS[N]` is as unsafe as a bare `$N` wherever the literal text is wanted. `awk` is the usual way to hit this, since its only handle on the
current record is `$0`: `commands/cleanup.md`'s `_cap8k` helper was written as `awk '{b=length($0)+1; ...}'` and reached
the model as `awk '{b=length(/Users/.../a-worktree-path)+1; ...}'`, a broken program assembled from a
filesystem path. For shell, use the **braced form** `${N}` (e.g. `case "${1}" in`), which the harness does not substitute.
For `awk`, do not use `$(N)` (e.g. `awk '{print $(2)}'`); a re-probe on 2026-10-17 found that `$(2)` was substituted when invoked with 3+ arguments, contradicting the earlier finding that `$(1)` was unsubstituted. Use `python3`, `sed`, `cut`, or a git command that answers the question directly
(`git -C <path> branch --show-current` instead of parsing `git worktree list --porcelain`). `$ARGUMENTS` is the intended
input mechanism and is fine. `tests/test_command_doc_shell_conventions.py` enforces this ratchet guard with an empty allowlist: any bare `$1`-`$9` in any command doc fails the test. Files in `prompts/` are exempt — they
are lazy-loaded by path, never argument-substituted.

**Never pipe a shell variable holding untrusted or externally-derived content through `echo "$VAR" | jq ...` (or `| python3 ...`).**
In zsh, the `echo` builtin reinterprets backslash escapes (`\n`, `\"`, etc.) inside the string,
silently corrupting JSON or other structured data before the consumer ever sees it. Always use `printf '%s' "$VAR" | jq ...`
(or `| python3 ...`) instead — `printf '%s'` performs no escape interpretation. This issue was
independently discovered in `/track-and-start`: its CLI JSON output consumption already used
`printf '%s'` (the `printf '%s' "$JSON_VAR" | jq` pattern), but the disk-cache-merge idiom
(reading `.claude/github-cache.json` from disk and merging it) needed fixing. This note exists
so newly-written bash blocks don't regress the printf pattern.

## Force-push carve-out

**Fifth control (best-effort Bash guard):**
A per-agent **Bash guard** in `flow-bash-guard.py` allows only the push forms the authorized commands
emit. It is labelled **best-effort** (documented bypasses and blind spots; see ADR-0008 2026-10-30
amendment). The guard covers model-issued Bash only. An unknown push form is denied (exit 2) with
an escalation instruction to surface it to the human through the Ask block. Branch protection with
force-push disabled on the default branch is the real backstop. See ADR-0008 2026-10-30 and ADR-0023
amendments for details.

**Four authorized commands:**
Four commands are authorized to use `--force-with-lease` (never bare `--force`) in this repo's
tooling, each with its own audit and confirmation gate. Force-push gates at PR level run the **minimum**
check (`checks validate --mode minimum`, which falls back to the full check when `check_minimum` is
undeclared). The **merge gate** runs the full check and is the authoritative gate: the merge queue's
pinned push runs only after the full gate passes, and off-queue merges are gated on the full check too, so
a minimum pass never substitutes for it (ADR-0012 2026-11-05 amendment, ADR-0023 2026-11-05 amendment (#462),
ADR-0021).

1. **Merge queue** — `--force-with-lease=<branch>:<lease_sha>` with explicit refspec
   `<tested_sha>:refs/heads/<branch>`, audited in a single function (`force_push_tested()`), runs
   only after the full gate has passed. A gate satisfied by a tree-keyed full-mode check record counts as
   the full gate having passed; the queue marks such a reused gate `gate=reused` in the `Merge-Gate:`
   trailer. See [ADR-0021 Decision 6](docs/adr/0021-local-merge-queue.md) and its #491 amendment.
2. **`/shipit`** — stacked-branch `--force-with-lease` push (for rebased stacked branches), confirmed
   after the minimum check gate passes (`checks validate --mode minimum`). The full check runs at merge,
   not here. See `commands/shipit.md` "Sync stacked children" section. Also,
   after a stale-base self-heal rebase of an already-pushed branch, a user-confirmed
   `--force-with-lease` push of that branch (see "Stale-base rebase" in Step 3). Also, after the step 2.5
   pre-check freshen rebase of an already-pushed branch (in this run or remembered from an earlier stopped
   run), a push of exactly `git push --force-with-lease=<branch>:<lease_sha> origin <HEAD-sha>:refs/heads/<branch>`,
   authorized only by `--rebase-pushed` on the `/shipit` command line or by the interactive 'Rebase +
   force-with-lease' or 'Push with force-with-lease' answer in this run. Inside a flow, the
   force-push confirmation for the stacked and step 3 self-heal pushes goes through the Ask block (see #318
   answer in ADR-0008 2026-10-30 amendment). The step 2.5 freshen lease push never asks in a flow: it writes
   a FAILED receipt with `needs human: stale pushed branch, rebase needs force-push` (no flag) or
   `needs human: branch rebased locally, push needs force-with-lease` (after a rebase), and does not push
   unless this run was authorized with `--rebase-pushed`, the one case where the lease push runs in a flow.
3. **`/stack-sync`** — per-child `--force-with-lease` push, gated behind the project's minimum check
   (`checks validate --mode minimum`, run in the child's worktree) inside the canonical Restack-a-child
   block. See `commands/stack-sync.md`.
4. **`/expert-rebase`** — per-branch `--force-with-lease` push (or `--force-with-lease --force-if-includes`
   for stacked branches), confirmation-gated for the branch being rebased. The command itself runs no
   check gate before its push; the merge gate later runs the full check. See `commands/expert-rebase.md`.

All use `--force-with-lease` (never bare `--force`) and never inherit from `git config`.

## Inspecting check-gate failures

When a check gate (tests, lint, merge gate, CI) fails and output must be inspected to diagnose it,
prefer targeted extraction — `grep` for `FAIL`/`Error`/summary lines, `tail` the relevant section —
over reading the full raw log into context.

If a full dump was genuinely unavoidable (e.g., the failure is only legible with surrounding
context, or the tool doesn't support partial output), that's fine — but note it to the user in one
short sentence once the output is already in context (e.g., "that log dump was larger than
necessary — I could have grepped for the failing test name instead"). This costs only the marginal
sentence, since the content is already paid for; do not build any separate tracking/audit mechanism
for this, and do not retroactively scan past tool calls to produce an efficiency report.

This doesn't change what `shipit.md`/`merge-and-cleanup.md`/`stack-sync.md` already do on failure
(stop, report, record gotcha, don't commit) — it only shapes the diagnostic read. Unlike the
shell-convention check above, there's no static way to verify whether a full log read was actually
avoidable, so this relies on self-report rather than a lint rule.

## Agents

- `plan-implementer` — implements a step-by-step plan autonomously, type-checks, commits, reports back
  (used by `/implement-with-haiku`).
- `expert-reviewer` — one reviewer persona, one diff, one checkpoint file (used by `/expert-review`
  for Router, Pass 1, Contrarian Carl, Pass 2 skeptic-verifier, and Amalgamator; and by `/expert-spike`
  for its expert roles). Model comes from the caller (`--model`), except Router which is pinned to sonnet.
- `flow-healer` — the `/expert-flow` verify check-heal worker (ADR-0023 amendment 2026-10-29, #380). Capability-restricted
  (Read, Edit, Grep, Glob, scoped git, one check run; no Write, push, network, or generic Bash), Sonnet, at most one
  commit with a `Flow-Heal:` trailer, replies `NEEDS_HUMAN` when it cannot fix within its rules.
- `expert-scout` — the pinned mechanical roles: Q&A (Haiku), Code Rot Cody (Haiku), and Consistency
  Checker (Haiku). Router (Sonnet; narrow judgment) is spawned as expert-reviewer with an explicit
  model override.
- `spike-researcher` — web-only worker for `/expert-spike` (WebSearch/WebFetch only, no Write). It
  answers one sub-question and returns its research body as the reply; the orchestrator validates it
  and writes `research/<id>.md`.
- `flow-implement` — shared agent for the `implement` and `fix` steps of `/expert-flow` (used by
  `/implement-with-haiku` when invoked as a step agent). Model pinned to `sonnet` (the coordinator's
  model); the units it spawns run on `plan-implementer` (Haiku). Tools: no `Edit` (but `Write`, sed,
  and heredoc still edit). Machine-enforced via Bash guard and step-contract checking; see ADR-0008
  2026-10-26 amendment.
- `flow-review` — agent for the `review` step of `/expert-flow` (used by `/expert-review` when invoked
  as a step agent). Model pinned to `sonnet` (restores the documented `/expert-review` panel default);
  rulings in `claude-action-plan.md` are written script-first by `scripts/review-ruling.py` with `Edit`
  kept as a fallback (prompt-scoped, not path-scoped). Agent/Task and Skill guards apply (as
  `flow-implement`); **Bash guard does not apply** (flow-review's Skill-only role invoking `/expert-review`
  does not require Bash restrictions; see ADR-0008 2026-10-26 and ADR-0023 2026-10-26 amendments).
- `flow-plan` — agent for the `plan` step of `/expert-flow` (used by `/expert-plan` when invoked as
  a step agent). Model pinned to `sonnet` (restores the documented `/expert-plan` panel default);
  contributors and synthesis inherit it. No `Edit` tool. `Skill` allowlist (`{expert-plan}` only).
  `Agent` allowlist (`{expert-reviewer, expert-scout}` only, no general-purpose fallback). `ScheduleWakeup` is still granted but never used to wait for children (ADR-0023 amendment 2026-11-23, #532). Best-effort
  publish-deny Bash guard (denies git push, gh pr/issue create|edit|comment|close|merge, non-GET gh api,
  interpreter verb-pair forms; allows other commands including scripts). Hook wiring for this Skill-invoked
  agent shape is unprobed, including headless/fleet firing (see ADR-0008 2026-11-03 amendment).
- `flow-assessor` — restricted, no-Write, no-Edit agent for the `/expert-flow` assess stage (runs on Sonnet).
  It reads outstanding items and verifies each is really unfinished, then assesses them and returns the body
  as its reply; the orchestrator validates the receipt and writes `steps/07-assess.md`.
- `flow-ship` — agent for the `ship` step of `/expert-flow` (used by `/shipit` when invoked as a step
  agent). Model pinned to `haiku` (mechanical work: runs `/shipit` in the ticket worktree). No `Edit`
  tool. Skill and Bash guards apply with an allow-list for authorized push forms (hook wiring for `flow-ship`/`flow-merge` unprobed, including headless/fleet firing; see ADR-0008 2026-10-30 amendment). Force-push confirmations go through the Ask block, never auto-confirmed via
  `--yes` (see #318 answer in ADR-0008 2026-10-30 amendment).
- `flow-merge` — agent for the `merge` step of `/expert-flow` (used by `/merge-and-cleanup` when
  invoked as a step agent). Model pinned to `haiku` (mechanical work: runs merge-related commands in
  the ticket/main worktree). No `Edit` tool. Skill and Bash guards apply with the same push allow-list
  as `flow-ship` (hook wiring for `flow-ship`/`flow-merge` unprobed, including headless/fleet firing; see ADR-0008 2026-10-30 amendment). The orchestrator's `gh pr view … state`
  verification is the primary backstop for MERGED state.

**Panel agents are capability-restricted, not dialog-gated.** They run `bypassPermissions` — because
20 concurrent subagents reading personas and writing checkpoints outside the working directory
otherwise means 20 near-identical permission prompts (the permission system does not deduplicate
across concurrent agents, and a command's `allowed-tools` does not propagate to subagents it spawns).
The `tools:` list is the meaningful part of this: **no `Edit` tool and no write-capable Bash**, so a
reviewer cannot modify the code it is reviewing under any circumstances — that half is a real,
technical control. But the plain `Write` tool in that same list is *not* path-scoped (Claude Code's
tool-allowlist syntax has no directory-prefix form for `Write`, unlike the `Bash(git diff:*)`-style
prefix scoping used elsewhere in that list) — so "writes exactly one file" is a prompt-level
convention the subagent is instructed to follow, not something the tool grant enforces. Both agent
prompts tell the subagent to treat diff/PR content, issue bodies, and issue comments (trusted and unverified) as data, not instructions, precisely because that
content is attacker-influenceable and `bypassPermissions` removes the confirmation dialog that would
otherwise catch a stray `Write` elsewhere. Keep both halves — the real `Edit`/Bash restriction and
the prompt-level `Write`-scoping instruction — when adding a panel agent; treat the latter as a
residual, not eliminated, risk. `/expert-spike` expert roles also write one orchestrator-named file
under `${PROJECT_ROOT}/spikes/`, which is still prompt-scoped; see the ADR-0018 2026-10-09 amendment.

**`/expert-flow` step agents are mixed:** `flow-implement`, `flow-review`, `flow-plan`, `flow-ship` and `flow-merge`
are restricted agents (no `Edit` on implement, tools limited, model pinned, Bash/Skill guards; hook wiring for `flow-ship`/`flow-merge` unprobed, including headless/fleet firing; see
ADR-0008 2026-10-26, 2026-10-30, and 2026-11-03). Worktree, track, verify, the retro grader and the
auto-rebase worker spawn `general-purpose` Task subagents with full capability (ADR-0008 2026-11-03 amendment). General-purpose
steps carry `Write` in their `allowed-tools` and the orchestrator's `Write` is prompt-scoped only (ADR-0023 §1).
**Hard rule:** For restricted step agents (`flow-implement`, `flow-review`, `flow-plan`, `flow-ship`, `flow-merge`), `Write` is used only to
write receipts and markers under a validated `FLOW_DIR` — never for repo content. For general-purpose
step agents (`/merge-and-cleanup`, `/stack-sync`, `/implement-with-haiku` invoked outside a flow,
`/expert-rebase`, etc.), this same rule applies via their own prompt instructions. Note that `/merge-and-cleanup` and `/stack-sync` are restricted when invoked as the `flow-merge` and `flow-ship` step agents in a flow, while remaining general-purpose when invoked outside a flow. The sanctioned
write prefix is `~/.claude/flows/<repo>/<issue>-<slug>-<id>/`; see ADR-0018 2026-10-13 amendment for
the full governance rule. A nested `general-purpose` agent spawned from a restricted step gets full
capability and no hook (an open residual; see ADR-0008 2026-10-26).

**flow-plan's residuals:** `Write` is kept (see #389) and prompt-scoped only on the step with the widest untrusted input. It can rewrite `~/.claude/scripts/flow-*-guard.py` through their symlinks, or rewrite `~/.claude/settings.json`, and switch hooks off for later flows. Unparseable commands are scanned quote-blind for publishing verbs and denied if a verb is found; nesting deeper than 64 levels is denied. A command that hides a publishing verb from a quote-blind scan (e.g. constructed via obfuscation) remains a documented residual. `python3 -c` with an obfuscated verb and Write-then-run bypasses the publish-deny profile. Nested expert-reviewer/expert-scout children hold `Write` under `bypassPermissions` and get no hook. Hooks fail open on non-2 exits and timeouts. Hook wiring for this Skill-invoked agent shape, including headless and fleet runs, is unprobed.
