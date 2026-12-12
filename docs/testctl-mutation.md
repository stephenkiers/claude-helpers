# Periodic mutation run (`just mutation-run`)

`python3 -m scripts.testctl mutation` (or `just mutation-run`) looks for two kinds of weak tests. A **pseudo-tested**
function is one whose owner suites all still pass after its body is replaced by a default return. A **surviving
mutant** is a small change that no owner suite notices: a negated comparison, `and` swapped with `or`, a changed int
or bool constant, or a dropped statement. The run only reports. It never edits, skips or deletes a test.

Part of #1069; built in #1097.

## How a run works

- **Owner suites.** Each module's mutants run only that module's owner suites, from the same mapping
  `scripts/check-minimum.py` uses: the suites the module owns (`test_<name>*.py`), else up to three suites that
  refer to it. A function with no owner suite is listed as *untested*. A suite that fails before any mutation is
  left out and listed.
- **Mutator.** The mutator is a small stdlib AST mutator, not mutmut. mutmut 3 drives pytest, and this repo's suites
  are Harness scripts that run their checks at import and end in `sys.exit`, so pytest collects nothing from them.
  Each suite runs as a plain subprocess with a timeout of `max(30 s, 3 x its unmutated wall time + 10 s)`. A timeout
  counts as a kill.
- **Safety.** Every mutant is written into a temporary detached `git worktree` of the run's revision (default
  `HEAD`), never into your checkout. The original file is written back after each mutant, and the worktree is
  removed at the end. Uncommitted changes are not mutated.
- **Scope by module.** Owner suites take from seconds to several minutes each. On this repo a pseudo pass over all
  of its roughly 4,000 functions would cost about a day of CPU. So a run without `--paths` or `--functions` covers a
  few modules: those with functions changed since a run last covered them, topped up to `--slice` modules (default 5)
  with the modules covered longest ago. The covered modules get a pseudo mutant for every function, and their
  selected functions also get up to `--max-per-function` operator mutants (default 8). The whole-repo pseudo pass
  builds up over successive runs, and the report shows how many modules have been covered so far.
- **Budget and resume.** A run stops cleanly before the next mutant once its children have used `--budget-min` CPU
  minutes (default 30). Wall time is usually 1.5 to 4 times that. Every invocation runs at least one mutant. The next
  invocation continues the newest unfinished run; `--new` plans a fresh one instead.
- **Queue.** Each mutant, and each first unmutated run of a suite, takes a turn of the repo's check queue at **low**
  priority (`check_queue.PRIORITY_LOW`). That turn is granted after every waiting normal and gate check, so a real
  check waits at most for one mutant's suites. `--no-queue` skips the queue.

## Output

Each run is one JSON file under `~/.claude/testctl/mutation/<owner>.<name>/<UTC time>.json`, outside the repo.
`--store DIR` changes the location. The file holds the kill matrix: every mutant with its status and the suites that
killed it, each suite's unmutated result, and the CPU used by each invocation.

At the end of a run the command prints a short report. `--report` prints the newest run's report without running
anything, `--report FILE` prints a given run, and `--json` prints the summary as JSON. The report lists:

- top surviving functions (`survived/mutants`)
- pseudo-tested functions
- functions no suite tests
- suites that killed no unique mutant. Every mutant those suites killed was also killed by another suite, so they are
  cleanup candidates to look at, never deletions.

## Useful forms

```sh
just mutation-run                                    # resume or plan the next slice, 30 CPU-minute budget
just mutation-run --budget-min 120                   # a longer run
just mutation-run --paths scripts/testctl            # pseudo every function under a path; operators on a slice of it
just mutation-run --functions scripts/flow3/cli.py::positive_int --new   # one function, now
just mutation-run --report                           # the newest run's report
```

## Weekly schedule

The command exits 0 when its budget runs out, so a weekly job slowly works through the repo. Point the job at the
main checkout and give it a PATH that finds `python3` and `git`. `just` is optional; the module can run directly.

launchd (macOS): save as `~/Library/LaunchAgents/local.claude-helpers.mutation-run.plist`, then run
`launchctl load ~/Library/LaunchAgents/local.claude-helpers.mutation-run.plist`. This example runs every Sunday at
03:00:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>local.claude-helpers.mutation-run</string>
  <key>WorkingDirectory</key><string>/path/to/claude-helpers/worktrees/main</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/env</string><string>python3</string><string>-m</string><string>scripts.testctl</string>
    <string>mutation</string><string>--quiet</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>StartCalendarInterval</key>
  <dict><key>Weekday</key><integer>0</integer><key>Hour</key><integer>3</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>/tmp/claude-helpers-mutation-run.log</string>
  <key>StandardErrorPath</key><string>/tmp/claude-helpers-mutation-run.log</string>
  <key>LowPriorityIO</key><true/>
  <key>Nice</key><integer>10</integer>
</dict>
</plist>
```

cron (any Unix), every Sunday at 03:00:

```cron
0 3 * * 0  cd /path/to/claude-helpers/worktrees/main && nice -n 10 python3 -m scripts.testctl mutation --quiet >> /tmp/claude-helpers-mutation-run.log 2>&1
```

Read the result with `just mutation-run --report` from the same checkout.
