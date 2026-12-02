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
- **Tools:** gh (GitHub CLI), python3 (3.8+), just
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
  --out <dir>
```

- `--tooling-sha`: The full 40-character SHA of the code being tested (e.g., from your branch HEAD)
- `--batch`: Either `before` (baseline) or `after` (candidate implementation)
- `--runs`: Number of runs to perform (suggested 2 for initial testing)
- `--out`: Output directory for run records (created if missing)

The `before` batch uses a SHA that contains this PR's stage markers, so "before" means "before the optimizations", not "before the PR". Run records missing any stage targeted by `proposals.json` are invalid. Metric keys such as `ledger_calls_seconds` are not stages and are not required.

The `run` subcommand is not implemented yet: it validates the fixture and arguments, then exits non-zero without executing any runs.

### Select runs for reporting

```bash
python3 scripts/bench-implement.py select --before <dir> [--proposals <path>]
```

`--proposals` defaults to `proposals.json` in this fixture directory (`benchmarks/implement-with-haiku/`), not the current directory. Reads `proposals.json` and the valid before-runs and writes `selection.json`. Each candidate is listed as `qualifies` or `does-not-qualify`, with the numbers and the rule applied (recoverable time, averaged over the valid before-runs, is at least `min_share_pct` of mean total wall time or at least `min_seconds`).

### Generate a report

```bash
python3 scripts/bench-implement.py report \
  --before <dir> \
  --after <dir>
```

Writes, per stage and metric, the before mean and range, the after mean and range, the delta and a verdict (`real` or `within-noise`), computed across all valid runs in each batch.

## Runner Permission Flags

The runner uses these Claude CLI flags for all calls:

```bash
claude -p \
  --output-format json \
  --permission-mode bypassPermissions
```

The runner records these exact flags in each run record for auditing.

## Win Rule

A proposal qualifies as a win if its **recoverable time** (the targeted stage time, capped as defined in `proposals.json` for each proposal), **averaged over the valid before-runs**, is at least **`min_share_pct`** of the mean total wall time **or** at least **`min_seconds`** (default 5% or 180 seconds).

See `proposals.json` for per-proposal thresholds and the targeted stages for each proposal.

## Known Limitations

- **Time-of-day drift:** API speed and model latency vary throughout the day; run before and after batches at similar times on the same machine to minimize noise
- **Model-driven stages are noisy:** Proposals marked `model_driven: true` (P2, P4, P7) rely on model behavior and inherently have higher variance than deterministic stages
- **Requires consistent environment:** Results are only comparable when run on the same machine, with the same Claude CLI account, same model tier, and no competing heavy jobs
