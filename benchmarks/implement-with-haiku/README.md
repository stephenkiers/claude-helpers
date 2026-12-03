# Benchmark Fixture for /implement-with-haiku

This directory contains a fixed benchmark fixture for measuring the performance of the `/implement-with-haiku` workflow. The fixture includes a synthetic implementation plan and configuration for reproducible benchmarking.

## Fixture Description

The fixture is built and pinned as follows:

- **Base:** claude-helpers at the fixed base SHA `7608b63a0cea58257323e64bc12aab2fd7104ab4` (main at #596 planning time)
- **Plan:** `plan.md` — a synthetic plan that adds three simple, pure-Python utility functions in independent steps under a new `scripts/bench_sample/` namespace package (no `__init__.py`):
  - `slug.py` with `slugify(text)` for URL-friendly slugs
  - `intervals.py` with `merge_intervals()` for merging overlapping intervals
  - `version.py` with `compare_versions(a, b)` returning -1/0/1 for semantic version comparison
- **Configuration:** `fixture.json` records the base SHA, plan SHA-256, expected unit count (3), and the target config (`.claude/repo-cache.json` and `.claude/project.yaml` written to each fresh worktree)

Changing the fixture requires bumping `fixture_version` in both `fixture.json` and `proposals.json`.

## Dedicated Machine Prerequisites

Before running the benchmark, ensure your machine meets these requirements:

- **Dedicated machine:** A machine reserved for benchmarking (no other heavy jobs running during the batches)
- **Claude CLI account:** Signed in with `claude auth login`
- **Model tier:** The tier used at planning time (early 2026; apply the tier consistently across before and after batches)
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
  [--telemetry-log <path>]
```

- `--tooling-sha`: The full 40-character SHA of the code being tested (e.g., from your branch HEAD)
- `--batch`: Either `before` (baseline) or `after` (candidate implementation)
- `--runs`: Number of runs to perform (suggested 2 for initial testing)
- `--out`: Output directory for run records (created if missing). Records are written as `<batch>-<n>.json`; the runner refuses to overwrite an existing record.
- `--telemetry-log`: The telemetry event log to read stage timings from (default `~/.claude/telemetry/events.jsonl`)

The `before` batch uses a SHA that contains this PR's stage markers, so "before" means "before the optimizations", not "before the PR". Run records missing any stage targeted by `proposals.json` are invalid. Metric keys such as `ledger_calls_seconds` are not stages and are not required.

What `run` does, under the benchmark lock (`~/.claude/bench/bench.lock`), once per run and sequentially:

1. Verifies the fixture (plan SHA-256, base SHA) and that `proposals.json` is committed.
2. Creates a fresh worktree of this repository at `base_sha` on its own throwaway `bench-run-*` branch (`/implement-with-haiku` refuses a detached HEAD) in a temporary directory, writes `.claude/repo-cache.json` and `.claude/project.yaml` from `target_config`, and copies `plan.md` next to the worktree.
3. Records the byte size of the telemetry log, then runs `claude -p "/implement-with-haiku <plan>"` with the flags below, with the worktree as its working directory, and times it with a monotonic clock. That elapsed time is the record's `wall_seconds`, the run's total.
4. Reads only the telemetry lines appended during the run, finds the `implement-with-haiku` `command.begin` whose `cwd` is the worktree, and sums the `elapsed_seconds` of its `stage.end` events per stage into `stages`. Stages can overlap, so their sum is not a total.
5. Writes the record, then removes the worktree and deletes every local branch created during the run (the throwaway branch and any the command made), even if the run failed. Run the benchmark from a dedicated clone: a branch you create there by hand during a run is deleted too.

A run is invalid (written with `valid: false` and its `invalid_reasons`) if any of its stages ended swept or interrupted, if it has no `command.begin` in the worktree, if `claude` exited non-zero or reported an error, if the command did not end with `success`, if a targeted stage is missing, or if the unit count is unknown or differs from `expected_units`. The unit count is the last `UNITS: <n>` line in the command's final message; else the number of distinct `Unit-Id:` trailers on the run's commits since the base (the command commits each round-1 unit with one, so this does not depend on how the model words its summary); else the `[<n> units ...]` count on the summary's `Round 1 (implement):` timing line, or the last `Units: <n>` line of its round-1 section. When none is present, `units` is `null` and the run is invalid. `run` exits non-zero if any run was invalid. Metrics nothing measures yet (`tool_calls`, `ledger_calls`, `serial_test_loop_seconds`, `judge_opus_count`) are recorded as `null`.

### Select runs for reporting

```bash
python3 scripts/bench-implement.py select --before <dir> [--proposals <path>]
```

`--proposals` defaults to `proposals.json` in this fixture directory (`benchmarks/implement-with-haiku/`), not the current directory. Reads `proposals.json` and the before-runs, re-validates every record (invalid and malformed records are skipped and counted), and writes `selection.json`. Each candidate is listed as `qualifies` or `does-not-qualify`, with the numbers and the rule applied (recoverable time, averaged over the valid before-runs, is at least `min_share_pct` of the mean `wall_seconds` or at least `min_seconds`).

### Generate a report

```bash
python3 scripts/bench-implement.py report \
  --before <dir> \
  --after <dir>
```

Prints the valid and invalid run counts per batch, then, for the total (`wall_seconds`) and per stage, the before mean and range, the after mean and range, the delta and a verdict (`real` or `within-noise`), computed across the valid runs in each batch. Every record is re-validated; invalid ones are skipped.

## Running unattended on a dedicated machine

`scripts/bench-supervise.py` runs a batch one run at a time until it has `--runs` valid records, and is meant to be left running over SSH.

```bash
tmux new -s bench
caffeinate -i python3 scripts/bench-supervise.py --batch before --runs 2 --out ~/bench/before
```

- `--out` must be outside the repository. Each attempt runs `bench-implement.py run --runs 1` into `<out>/attempts/<batch>-<slot>-a<n>/` (with its `bench.log`), and a valid record is copied to `<out>/<batch>-<slot>.json` with a `supervisor` field (slot, attempt, attempt directory, count of other `claude` processes seen). `select` and `report` read those top-level records only.
- Progress: `<out>/supervisor-status.json` (state `running`, `healing`, `done` or `stopped`, the last message, the attempt history) and `<out>/supervisor.log`.
- Exit codes: 0 when every slot has a valid record, 1 when the batch stopped, 2 when it refused to start.
- Re-running the same command resumes: slots that already have a valid record are skipped.

**Frozen code.** The supervisor records the code under test (`--tooling-sha`, default the repo's `HEAD`) and refuses to start unless `HEAD` matches it and the working tree is clean. It checks again before every attempt and stops the batch if anything changed, so nothing can alter the code between runs without the batch noticing.

**Healing, between runs only.** When a run is invalid and attempts remain (`--max-attempts`, default 3 per slot, so at most 2 reruns), the supervisor calls `claude -p` (`--heal-model`, default `opus`) with the failure reasons and log paths. The heal agent may only repair the environment: re-run `./install.sh`, remove leftover benchmark worktrees, temporary directories and stale locks, kill a hung `claude`, check `claude auth status`. It must not edit, commit, check out or reset anything in the repository (`git worktree prune` is allowed). It ends its reply with `HEAL: retry <what it did>` or `HEAL: stop <why>`; a missing verdict is a stop. The reply is saved as `heal.json` in the failed attempt's directory. Healing never runs during a measured run. `--no-heal` retries without it.

**SSH notes (macOS).** The login keychain is usually locked in an SSH session, so `claude` can fail to authenticate. Create a long-lived token on the machine with `claude setup-token` and export it as `CLAUDE_CODE_OAUTH_TOKEN` in the shell that runs the supervisor. Run inside `tmux` so the batch survives a disconnect (detach with `Ctrl-b d`, reattach with `tmux attach -t bench`), and under `caffeinate -i` so the machine does not sleep.

## Runner Permission Flags

The runner uses these Claude CLI flags for all calls:

```bash
claude -p \
  --output-format json \
  --permission-mode bypassPermissions
```

The runner records these exact flags in each run record for auditing.

## Win Rule

A proposal qualifies as a win if its **recoverable time** (the targeted stage time, capped as defined in `proposals.json` for each proposal), **averaged over the valid before-runs**, is at least **`min_share_pct`** of the mean total wall time (`wall_seconds`) **or** at least **`min_seconds`** (default 5% or 180 seconds).

See `proposals.json` for per-proposal thresholds and the targeted stages for each proposal.

## Known Limitations

- **Time-of-day drift:** API speed and model latency vary throughout the day; run before and after batches at similar times on the same machine to minimize noise
- **Model-driven stages are noisy:** Proposals marked `model_driven: true` (P2, P4, P7) rely on model behavior and inherently have higher variance than deterministic stages
- **Requires consistent environment:** Results are only comparable when run on the same machine, with the same Claude CLI account, same model tier, and no competing heavy jobs
