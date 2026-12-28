# Per-file test timing (`python3 -m scripts.testctl time`)

Runs every test file of a repo on its own, one at a time, and records wall time, child CPU, exit code and load for
each. It then reports the totals, how much of the wall the 20 slowest files hold, which files wait, and which files
set the time of a parallel run. Use it as step 1 of the method in [test-speed-findings.md](test-speed-findings.md).

Part of #1219; built in #1285.

```sh
python3 -m scripts.testctl time --repo .                                   # this repo
python3 -m scripts.testctl time --repo ../other --cmd 'python3 -m pytest -q {file}'   # another repo
```

| Flag | Meaning |
|---|---|
| `--cmd` | shell command for one file, run from the repo root. Must contain `{file}`, which becomes the quoted path. Default: the Python running the tool, then `{file}` |
| `--glob` | test files, relative to `--repo` (default `tests/test_*.py`). The count is printed before anything runs |
| `--timeout` | seconds per file (default 600). A timeout kills the file's process group and is recorded as a result |
| `--cores` | cores for the `floor` threshold (default `os.cpu_count()`, which counts logical cores) |
| `--out` | the TSV; refused inside `--repo`. Default `~/.claude/testctl/time/<owner>.<name>/<time>.tsv` |
| `--force` | continue an `--out` that was written with another configuration |
| `--no-queue` | do not take a check-queue turn |
| `--jobs` | only 1 is supported |

Exit codes: 0 when the run completed (failing test files are results, not errors), 2 for a bad argument or output
file, 130 when interrupted.

## It holds the check queue

The whole run takes **one** low-priority turn of the repo's check queue. With the default limit of 1, no other check
of that repo starts until the run ends, and that includes merge gates. On this repo that is about 25 minutes, so run
it at a quiet time or pass `--no-queue`. If the queue's wait ceiling passes first, the run goes ahead without a turn
and says so.

## Resume

A row is appended as each file finishes. To continue a stopped run, use the resume command it printed (the same
arguments with `--out`). Files that already have a row, whatever its status, are skipped. On Ctrl-C or SIGTERM the
running file is killed and gets no row.

The header holds a hash of `cmd`, `glob`, `jobs` and `timeout`. If it differs from the current run the tool stops.
`--force` adds a second header and continues; the report then says how many configurations are mixed. The hash does not
cover the repo, so use one output file per repo.

## Output format

This is a stable contract; later tools read it.

```text
# testctl-time v1 config=<hash> cmd=<cmd> glob=<glob> jobs=<n> timeout=<s> cores=<n> host=<hostname>
path	status	exit_code	wall_s	cpu_s	load1	started
```

| Column | Meaning |
|---|---|
| `path` | repo-relative path |
| `status` | `pass` (exit 0), `fail` or `timeout` |
| `exit_code` | 124 for a timeout; negative when the command died by a signal |
| `wall_s` | wall seconds |
| `cpu_s` | user + system CPU of the command and every descendant it waited for. For a timeout this is a lower bound |
| `load1` | 1-minute load just before the start |
| `started` | UTC start time |

Readers should ignore a last line with no newline (a torn write), and keep the newest row when a path appears twice.

## What the flags mean

Totals, the top-20 share and both flags use only files that passed. Failed and timed-out files are listed apart.

- **`waiting`**: wall minus CPU is at least 1.0s, and CPU is at most half of the wall. Look for sleeps, timeouts and
  slow polls.
- **`floor`**: the file's wall is above total CPU divided by cores. That quotient is the best time a perfectly spread
  parallel run could reach, so such a file sets the time by itself. Split it or make it cheaper.

`floor` is not the `wall floor` in the `Runtime` block of `tests/run_all.py`. That one is a single number, the wall of
the slowest suite, which no parallel run can beat. `floor` here is a flag on each file above the CPU-per-core threshold.

Limits to keep in mind:

- Wall time grows under load, which can raise false `floor` flags. The report prints the cores and the lowest and
  highest load, and warns when load went above the core count.
- Every row pays the runner's start-up cost once. For a runner that normally runs all files in one process, the totals
  are higher than a real run and the `floor` threshold is too high.

## What it writes

The tool itself writes only the TSV and its queue ticket, never into the target repo, and sets
`PYTHONDONTWRITEBYTECODE=1` for the tests. **The tests it runs may write wherever they like**, the repo included.

This repo's suites isolate themselves: `tests/_test_harness.py` re-runs each under `run_all.suite_env` with a temp
`HOME`. Other repos get your plain environment and your real `HOME`.
