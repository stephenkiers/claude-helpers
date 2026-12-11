# Benchmark Fixture for /implement-with-haiku

This directory contains a fixed benchmark fixture for measuring the performance of the `/implement-with-haiku` workflow. The fixture includes a synthetic implementation plan and configuration for reproducible benchmarking.

## Fixture Description

The fixture is built and pinned as follows:

- **Base:** claude-helpers at the fixed base SHA `42ba226aa84cce0d4c77939785a68806fa243b8d` (main once #629 merged). Fixture versions 2 (small) and 3 (medium) used `7608b63a0cea58257323e64bc12aab2fd7104ab4`, whose `check-minimum` could not map the plan's dotted imports (`from scripts.bench_sample.intervals import ...`) to their modules, so a run's final check fell back to the full test suite unless the generated test's docstring happened to name the files. Records from those versions do not compare with later ones.
- **Plan:** `plan.md` — a synthetic plan that adds three simple, pure-Python utility functions in independent steps under a new `scripts/bench_sample/` namespace package (no `__init__.py`):
  - `slug.py` with `slugify(text)` for URL-friendly slugs
  - `intervals.py` with `merge_intervals()` for merging overlapping intervals
  - `version.py` with `compare_versions(a, b)` returning -1/0/1 for semantic version comparison
- **Configuration:** `fixture.json` records the base SHA, plan SHA-256, expected unit count (3), and the target config (`.claude/repo-cache.json` and `.claude/project.yaml` written to each fresh worktree)

Changing the fixture requires bumping `fixture_version` in both `fixture.json` and `proposals.json`.

A second, larger fixture lives in `medium/` (`--fixture medium`, `fixture_version` 5): six independent modules from the same base commit, so Round 1 fans out wider and the per-unit stages carry more weight. Its unit count is left to the sizer (`expected_units` is `null`), so a different unit count does not invalidate a run. It shares the top-level `proposals.json`. Neither fixture uses a GitHub issue: the plan is a committed, hash-checked file run in a throwaway worktree at a frozen commit, so nothing can close or change it between runs.

## Dedicated Machine Prerequisites

Before running the benchmark, ensure your machine meets these requirements:

- **Dedicated machine:** A machine reserved for benchmarking (no other heavy jobs running during the batches)
- **Claude CLI account:** Signed in with `claude auth login`
- **Model tier:** The same account and plan for before and after batches (the orchestrator model is pinned with `--model sonnet`)
- **Tools:** gh (GitHub CLI), just, ruff, shellcheck, and `python3` 3.10 or newer first on `PATH` with `requirements-dev.txt` installed. Each run executes `just check` in its fixture worktree, and the fixture's base commit needs 3.10+ (on macOS the system `/usr/bin/python3` is 3.9; use a venv: `python3.12 -m venv ~/bench/venv && . ~/bench/venv/bin/activate && pip install -r requirements-dev.txt`)
- **claude-helpers installed:** Run `/setup-local` from the SHA of the code under test (the worktree's HEAD or a fresh clone)
- **No background processes:** No other `claude` processes or heavy jobs running (avoid time-of-day API speed drift and measurement noise)

## Runner Command Shapes

The benchmark runner is `python3 scripts/bench-implement.py` with the following commands:

### Run a batch (before or after)

```bash
python3 scripts/bench-implement.py run \
  --tooling-sha <sha> \
  --batch before|after \
  --runs 2 \
  --out <dir> \
  [--fixture small|medium] \
  [--telemetry-log <path>]
```

- `--tooling-sha`: The full 40-character SHA of the code being tested (e.g., from your branch HEAD)
- `--batch`: Either `before` (baseline) or `after` (candidate implementation)
- `--runs`: Number of runs to perform (suggested 2 for initial testing)
- `--out`: Output directory for run records (created if missing). Records are written as `<batch>-<n>.json`; the runner refuses to overwrite an existing record.
- `--fixture`: `small` (default, this directory) or `medium` (`medium/`)
- `--telemetry-log`: The telemetry event log to read stage timings from (default `~/.claude/telemetry/events.jsonl`)

The `before` batch uses a SHA that contains this PR's stage markers, so "before" means "before the optimizations", not "before the PR". Run records missing any stage targeted by `proposals.json` are invalid. Metric keys such as `ledger_calls_seconds` are not stages and are not required.

What `run` does, under the benchmark lock (`~/.claude/bench/bench.lock`), once per run and sequentially:

1. Verifies the fixture (plan SHA-256, base SHA) and that `proposals.json` is committed.
2. Creates a fresh worktree of this repository at `base_sha` on its own throwaway `bench-run-*` branch (`/implement-with-haiku` refuses a detached HEAD) in a temporary directory, writes `.claude/repo-cache.json` and `.claude/project.yaml` from `target_config`, and copies `plan.md` next to the worktree.
3. Records the byte size of the telemetry log, then runs `claude -p "/implement-with-haiku <plan>"` with the flags below, with the worktree as its working directory, and times it with a monotonic clock. That elapsed time is the record's `wall_seconds`, the run's total.
4. Reads only the telemetry lines appended during the run, finds the `implement-with-haiku` `command.begin` whose `cwd` is the worktree, and sums the `elapsed_seconds` of its `stage.end` events per stage into `stages`. Stages can overlap, so their sum is not a total.
5. Writes the record, then removes the worktree and deletes only the `bench-run-*` branch and the new branch the worktree ends on, if any, even if the run failed. Other local branches are left alone.

A run is invalid (written with `valid: false` and its `invalid_reasons`) if any of its stages ended swept or interrupted, if it has no `command.begin` in the worktree, if `claude` exited non-zero or reported an error, if the command did not end with `success`, if a targeted stage is missing, or if the unit count is unknown or differs from `expected_units`. The unit count is the last `UNITS: <n>` line in the command's final message; else the number of distinct `Unit-Id:` trailers on the run's commits since the base (the command commits each round-1 unit with one, so this does not depend on how the model words its summary); else the `[<n> units ...]` count on the summary's `Round 1 (implement):` timing line, or the last `Units: <n>` line of its round-1 section. When none is present, `units` is `null` and the run is invalid. A fixture with `expected_units: null` accepts any known unit count. `run` exits non-zero if any run was invalid.

Each record also carries:

- Provenance: `claude_version` (`claude --version`), `fixture_version`, `base_sha`, `plan_sha256` and `claude_flags`. Together these are the batch fingerprint; `select` and `report` refuse to mix records whose fingerprints differ.
- Metrics from the run's session transcript (`~/.claude/projects/*/<session>.jsonl`): `tool_calls`, `ledger_calls`, `ledger_calls_seconds`, `serial_test_loop_seconds` (back-to-back test runs), `judge_opus_count`, `asks`, `gate_scans` and `agents`. A metric is `null` when the transcript cannot be found.
- Derived metrics: `p6_seconds` (plan-sizing plus the idle gap before fanout, capped at round1-join) and `sweep_share_seconds` (how long sweep agents run past the last other agent in fanout).
- `path`: the route the run took (unit count, whether an Opus judge ran, whether a question was asked, whether the gate rescanned, and the subagents by type and model). When enough runs share the most common route (2 for `select`, 3 per batch for `report`), only those runs are averaged; the path counts are reported either way.

**Isolation.** Every `claude` the runner starts gets `DISABLE_AUTOUPDATER=1` (so the CLI cannot change mid-batch) and `GH_TOKEN`/`GITHUB_TOKEN` set to a dummy value. The fixture worktree's `origin` gets an unusable push URL. These controls only stop accidental publishing. They are not a sandbox: measured runs use `bypassPermissions`, so a command can unset the dummy tokens so `gh` uses a stored login, or run `git push` to an explicit URL using SSH keys or a credential helper. The benchmark machine must therefore have no write-capable GitHub credentials: no `gh auth` login and no push-capable SSH key.

### Select runs for reporting

```bash
python3 scripts/bench-implement.py select --before <dir> [--proposals <path>]
```

`--proposals` defaults to `proposals.json` in this fixture directory (`benchmarks/implement-with-haiku/`), not the current directory. Reads `proposals.json` and the before-runs, re-validates every record (invalid and malformed records are skipped and counted), checks they share one fingerprint, keeps the runs on the most common path, and writes `selection.json` (with the fingerprint and path it used). Each candidate is listed as `qualifies`, `does-not-qualify`, or `unmeasured` (no run recorded its metric), with the numbers and the rule applied (recoverable time, averaged over the valid before-runs, is at least `min_share_pct` of the mean `wall_seconds` or at least `min_seconds`). A proposal with status `already-done`, or `dropped` (built, measured and not adopted; `dropped_ref` names its experiment record), is always `does-not-qualify`. Recoverable time is the proposal's `metric` when it names one, else its stages combined by `combine` (`sum` by default; `min` for overlap proposals, since overlapping two stages can save at most the shorter one).

### Generate a report

```bash
python3 scripts/bench-implement.py report \
  --before <dir> \
  --after <dir>
```

Prints the valid and invalid run counts per batch, then, for the total (`wall_seconds`) and per stage, the before mean and range, the after mean and range, the delta and a verdict (`real` or `within-noise`), computed across the valid runs in each batch. Every record is re-validated; invalid ones are skipped. It refuses to compare batches whose fingerprints differ (a different claude version, fixture, base commit, plan or flags). Both batches may live in one directory (`--before <dir> --after <dir>`), as the interleaved supervisor writes them.

## Running unattended on a dedicated machine

`scripts/bench-supervise.py` runs benchmark runs one at a time until every slot has a valid record, and is meant to be left running over SSH. Run it from a dedicated clone (the harness), with the code under test in separate checkouts. The harness clone must sit in the worktrees layout, at `<dir>/worktrees/<name>/` (for example `git clone <url> ~/bench/claude-helpers/worktrees/main`): some of the fixture's own tests resolve the merge-queue config from the checkout's path and fail on every run in a flat clone, so the supervisor refuses one at startup.

Interleaved (recommended for before/after): both batches in one night, in ABBA order (before, after, after, before, ...), so drift lands on both sides equally.

```bash
tmux new -s bench
caffeinate -i python3 scripts/bench-supervise.py --before-checkout ~/bench/before --after-checkout ~/bench/after --pairs 8 --out ~/bench/runs-1
```

Single batch:

```bash
caffeinate -i python3 scripts/bench-supervise.py --batch before --runs 8 --out ~/bench/before-1 [--checkout <path>]
```

- The harness (`bench-implement.py`, the fixture, the repo holding the base commit) is always the supervisor's own checkout. What is measured is the command installed in `~/.claude`, so before every attempt the supervisor runs that side's `install.sh --from-worktree`, removes `~/.claude` links into the other side's checkout (`install.sh` only prunes its own dangling links), and checks that `~/.claude/commands/implement-with-haiku.md` resolves into this side's checkout. The tooling sha passed to the run is that checkout's `HEAD`.
- `--out` must be outside every checkout. Each attempt runs `bench-implement.py run --runs 1` into `<out>/attempts/<batch>-<slot>-a<n>/` (with its `bench.log`), and a valid record is copied to `<out>/<batch>-<slot>.json` with a `supervisor` field (batch, slot, attempt, checkout, tooling and harness shas, run order, the quiet-gate reading, and a hash of `~/.claude/settings.json`). `select` and `report` read those top-level records only.
- `--fixture small|medium` is passed through to every run.
- `environment.json` in `--out` records the claude, python, git and just versions, the harness sha, the fixture and the checkouts. The batch stops if the claude version changes mid-batch, and a resume with a different version, harness, fixture or checkouts is refused: start a new `--out`.
- **Quiet gate.** Before each attempt the supervisor waits until the 1-minute load average is at most `--max-load` (default 3.0) and no other `claude` process runs, polling every 30 seconds for up to `--quiet-wait` seconds (default 1800). If the machine never gets quiet, the run starts anyway and its `supervisor.quiet.ok` is `false`.
- Progress: `<out>/supervisor-status.json` (state `waiting`, `running`, `healing`, `done` or `stopped`, the last message, the attempt history) and `<out>/supervisor.log`.
- Exit codes: 0 when every slot has a valid record, 1 when the batch stopped, 2 when it refused to start.
- Re-running the same command resumes: slots that already have a valid record are skipped.

**Frozen code.** The supervisor records the harness `HEAD` and each checkout's sha (`--tooling-sha` in single-batch mode, default its `HEAD`) and refuses to start unless each is at its sha with a clean working tree. It checks again before every attempt and stops the batch if anything changed.

**Healing, between runs only.** When a run is invalid and attempts remain (`--max-attempts`, default 3 per slot, so at most 2 reruns), the supervisor calls `claude -p` (`--heal-model`, default `opus`) with the failure reasons and log paths. The heal agent classifies the failure as `env`, `fixture`, `harness`, `code-under-test` or `model-noise`. It may only repair the environment: re-run `install.sh --from-worktree`, remove leftover benchmark worktrees, temporary directories and stale locks, kill a hung `claude`, check `claude auth status`. For `model-noise` it changes nothing and the slot is simply rerun. It must not edit, commit, check out or reset anything in any checkout (`git worktree prune` is allowed). It ends its reply with `CLASS: <class>` and `HEAL: retry <what it did>` or `HEAL: stop <why>`; a missing verdict is a stop, and so is a retry for a `fixture`, `harness` or `code-under-test` failure, which needs a human. The reply is saved as `heal.json` in the failed attempt's directory. Healing never runs during a measured run. `--no-heal` retries without it.

**SSH notes (macOS).** The login keychain is usually locked in an SSH session, so `claude` can fail to authenticate. Create a long-lived token on the machine with `claude setup-token` and export it as `CLAUDE_CODE_OAUTH_TOKEN` in the shell that runs the supervisor. Run inside `tmux` so the batch survives a disconnect (detach with `Ctrl-b d`, reattach with `tmux attach -t bench`), and under `caffeinate -i` so the machine does not sleep.

## Runner Permission Flags

The runner uses these Claude CLI flags for all calls:

```bash
claude -p \
  --output-format json \
  --permission-mode bypassPermissions \
  --model sonnet \
  --append-system-prompt "<BENCH_STEER>"
```

The orchestrator model is pinned to Sonnet so an account default change cannot shift the measurement; the units the command spawns keep their own pinned models.

`BENCH_STEER` (in `scripts/bench-implement.py`) tells the orchestrator to run the full pipeline whatever the plan's size. On 2026-12-06 Sonnet began implementing the small fixture directly and skipping the pipeline, even on code that ran it 8/8 two days earlier, so no stage was measured. Both sides of a comparison get the same text. It is part of `claude_flags`, so `report` refuses to compare runs made with it against runs made without it.

The runner records these exact flags in each run record for auditing.

## Win Rule

A proposal qualifies as a win if its **recoverable time** (the targeted stage time, capped as defined in `proposals.json` for each proposal), **averaged over the valid before-runs**, is at least **`min_share_pct`** of the mean total wall time (`wall_seconds`) **or** at least **`min_seconds`** (default 5% or 180 seconds).

See `proposals.json` for per-proposal thresholds and the targeted stages for each proposal.

## Known Limitations

- **Time-of-day drift:** API speed and model latency vary throughout the day; run before and after batches at similar times on the same machine to minimize noise
- **Model-driven stages are noisy:** Proposals marked `model_driven: true` (P2, P4, P7) rely on model behavior and inherently have higher variance than deterministic stages
- **Requires consistent environment:** Results are only comparable when run on the same machine, with the same Claude CLI account, same model tier, and no competing heavy jobs
