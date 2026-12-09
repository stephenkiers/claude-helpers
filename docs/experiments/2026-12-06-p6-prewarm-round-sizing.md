# P6: pre-warm round sizing in `/implement-with-haiku`

## Verdict

**Not adopted** (2026-12-06). P6 was built and measured. It failed both of its pre-registered conditions
and made the gap it targeted worse. The code is not on `main`. It is preserved at the git tag
`archive/651-p6-prewarm-not-adopted` (commit `9546ed99`, the head of pull request #690, which is closed
unmerged; issue #651 is closed as not planned).

## Question

Issue #596 set out to speed up `/implement-with-haiku`. It ranked candidate changes (P1 to P6) by the
wall-clock time each could recover and set a qualification bar: a change is worth its complexity only if it
recovers at least 20.4 s per run. #596 also says to drop a proposal whose gain does not hold.

P6 (issue #651) proposed pre-warming. While Round 1 implementers run, a detached runner computes the round
sizing, the planned paths and the integration-gate inputs, so that after the Round 1 join the orchestrator
can start fanout at once. The premise was that the idle gap between the end of the Round 1 join and the
start of fanout (the "gap") was recoverable.

P6 cleared the bar on paper only because its figure, `p6_seconds` (22.9 s mean), included plan-sizing time
that must finish before Round 1 and cannot be hidden. The honest metric is the gap alone, which had a
baseline of 13.8 s (SD 1.6 s). About 3.8 s of that gap is the integration gate, which pre-warming cannot
overlap. The ceiling was therefore about 7 to 10 s of roughly 340 s per run, about 2 percent, below the
bar. This expectation was written down before any after-run was taken.

## Rule fixed before measuring

One interleaved ABBA decision batch, 8 runs per side, same fixture and same 3-unit plan. P6 would merge
only if both held:

- the after mean gap was at least 3.3 s below the before mean gap of the same batch (about 2 SD of the
  baseline gap), and
- the prewarm hit rate on the after side was at least 7/8.

Outlier rule: a run whose Round 1 join exceeded 3 times the batch median was to be reported but left out of
the mean. A prewarm miss was never an outlier.

## Method

- **Before side:** `origin/main` plus the measurement-only infrastructure from #596 (the stage markers
  `plan-sizing` and `fanout`, and the benchmark harness), because those existed only on #596's branch.
- **After side:** the same overlay plus P6's 14 commits.
- The overlay was built by resolving three trivial conflicts (`mypy.ini`, a mypy-support test and
  `CLAUDE.md`), keeping `main`'s side and adding the two bench scripts to the type-check list. Both sides
  carry the same instrumentation, so the comparison is like for like.
- 16 runs, Claude Code 2.1.335, heal on, started 2026-12-06 08:40 and finished 11:06 local time, on a
  quiet machine (load at most 3.0, no other Claude process), bench harness at commit `baacb509`. Every run
  used the full pipeline (16 of 16).

## Results

| Measure | Before (main) | After (P6) | Rule |
|---|---|---|---|
| Mean gap | 11.2 s (SD 2.9) | 17.7 s (SD 6.9) | after at least 3.3 s lower: **failed** (6.5 s higher) |
| Prewarm hits | n/a | 5/8 | at least 7/8: **failed** |
| Median wall time | 284 s | 387 s | not a rule; reported |
| Mean wall time | 339 s | 693 s | not a rule; reported |

Per-run wall times, in seconds, in run order within each side:

| Side | Runs |
|---|---|
| Before | 272, 262, 282, 384, 272, 444, 286, 511 |
| After | 314, 316, 747, 273, 374, 1441, 401, 1679 |

The 384 s before run is a retry: its first attempt was invalid because the stages `fanout`, `final-check`,
`round3-followup` and `round4-closure` were missing.

The five after runs that hit averaged about 19 s of gap, against about 11 s on the before side. A hit was
slower, not faster.

The headroom argument stands independently of the batch. With a real before gap of 11.2 s and about 3.8 s
of it spent in the integration gate, the most P6 could save is about 7 s of roughly 340 s, about 2
percent. Even a perfect pre-warm would not have qualified.

## Disclosure and known gaps

- **Baseline drift.** The historical baseline said 13.8 s; the in-batch before side measured 11.2 s. The
  decision uses the in-batch figure, as the rule required.
- **Archive tip.** The tag is the head of the PR branch as it stood at the gate. The benchmark ran the same
  14 commits rebased onto a newer `main`; the content under test is the same.
- **Idle waiting in the slow after-side runs** (traced 2026-12-07). After runs 3, 6 and 8 took 747 s,
  1441 s and 1679 s. Runs 6 and 8 were mostly idle waiting. In run 6 the orchestrator's wait on subagent
  report files ran on after the subagents had finished, about 18 of its 24 minutes, including about 18
  minutes in Round 1. In run 8 the same kind of wait took about 21 of its 28 minutes, about 8 minutes each
  in fanout and Round 3 follow-up (issue #757). Run 8 also had a hung setup command. In run 3, a hung setup
  shell command ran until the harness stopped it at its background time limit, about 300 s (about 5 minutes).
  That explains about 300 s of the roughly 470 s of run 3 that no stage covers. The remaining roughly 170 s
  is unexplained. Why those commands hung is unknown.
- **Whether P6 caused any of it.** P6 changes no report or wait instruction, and run 6's stall came before
  P6 launches its runner. No before run had these stalls (0 of 8). Chance is the likeliest reading for the
  report stalls, but that is not established, and P6 has not been ruled out for the hung commands. An
  earlier version of this record said chance did not fit and suggested that the runner starved a check of
  its queue slot. The main transcripts of runs 3, 6 and 8 show no check-queue wait (subagent transcripts
  were not searched).
- **Two after runs recorded no prewarm outcome**, and one was recorded as a miss with the outcome absent.
  These may be an instrumentation gap rather than real misses. Either way the hit rate is below the rule,
  and the mean gap fails on its own.
- **Raw per-run logs are not in the repository.** They stayed on the machine that ran the batch. The
  tables above are the durable record.

## Where the code lives

Tag `archive/651-p6-prewarm-not-adopted`. It contains the prewarm script, its tests, the change to
`commands/implement-with-haiku.md`, and `docs/metrics/p6-prewarm-benchmark.md`, the method document (which
says "Status: unverified" and has an empty results section; this file supersedes it).

## Do not retry unless

A new measurement shows the recoverable gap on `main` is above the 20.4 s bar (for example because the
integration gate or a later round changed shape), and the premise that the gap is idle time still holds.

## What carries forward

- `commands/implement-with-haiku.md` keeps its current, non-pre-warm Round 1 to fanout path.
- The benchmark method (interleaved ABBA, a rule fixed before measuring, an outlier rule that excludes no
  misses) worked and should be reused for P3 (#650, optimistic final check).
- Idle waits like those above (#757) can swamp a timing difference. Fix or account for them before judging
  P3, and check each slow run for them.
