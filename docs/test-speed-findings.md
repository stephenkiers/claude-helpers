# Test-speed findings

What made this repo's tests slow, what helped, and what did not. Written so the same checks can be run on other repos. Measured in December 2026 on a 16-core Mac.

## Method

1. Time every test file on its own, recording wall time and child CPU. Here: 623 suites, about 1470s wall serial, 1145s CPU; the 20 slowest were 43% of the wall. `python3 -m scripts.testctl time --repo <path>` does this and flags the files that wait or set the floor; see [testctl-time.md](testctl-time.md).
2. Wall far above CPU means the test is waiting. Total `time.sleep` and `Popen.wait`/`communicate` time per call site to find where.
3. For CPU-heavy suites, wrap `subprocess.Popen` and count processes by program and caller.
4. Judge a fix by process counts and child CPU. Wall time is unreliable on a loaded machine.
5. Run every suite that exercises a changed function, at least twice. A speedup can expose timing races.

## Check the machine first

A full check costs about 2,300 CPU-seconds. When many sessions share one machine, load is the main reason it takes 25 minutes. Run `uptime` before blaming a suite.

## What helped

| Finding | How to detect it elsewhere | Result | PR |
|---|---|---|---|
| A negative test ("this must block") sat out its own 60s timeout | wall far above CPU; long `timeout=` | 65s to 6.6s | #1280 |
| Tests reached real production waits (post-launch pause, git timeout, poll interval) | `*_SECS` / `*_TIMEOUT` constants that tests hit; lower them in the test | about 38s serial | #1281 |
| One script started about 200 times by one suite | many starts of the same script that has `main(argv)`; call it in-process, after proving both ways give the same output | 25.6s to 15.6s | #1282 |
| One suite set the floor of the parallel run | longest suite above total CPU divided by cores; split it, shared fixtures in a non-test module | 108s to three parts of about 32s | #1283 |
| Repeated `git remote` and boot-id reads | process counts | `git remote` calls down 46-86% | #1209 |
| `ps` started for each process start time | process counts; read it from the OS | 455 calls to 0 in one suite | #1222 |
| `git rev-parse` for HEAD and git dirs | `rev-parse` near the top of the counts; read the files, test against git's answer | 174 to 31 in one suite | #1225, #1279 |

## What did not help

- **Deleting tests.** A scan found about 870 removable lines in 230,000 (under 0.5%).
- **Caching `git status`.** Almost every call is a real question about a tree that may have changed. Count back-to-back repeats first; only those are free to remove.
- **Batching `git cat-file`.** About 1.4s in one suite.
- **Faster fake-CLI start-up.** Each start costs about 24ms, 10ms of it the bare interpreter; flags and import tricks saved under 7%.
- **Templating test repo setup.** Already cheap once seeded repos are shared.
- **Splitting more suites.** Once every suite is under total CPU divided by cores, only less CPU shortens a full run.
- **Shortening waits that are the thing under test** (lock holds that prove ordering, injected race windows). It trades seconds for flakiness.

## Open choices

These need an owner's decision because they change what is covered or how strict it is.

- An in-process fake model for tests of driver logic, keeping real processes for runner tests. Fake model processes are the largest single CPU cost in several suites.
- `install.sh --check` starts about 850 `readlink` processes per run. A shell `-ef` test would remove them but would accept a link chain that is reported as wrong today.
- The suites for the experimental flow driver stub (about 30s) could go if the stub goes.
