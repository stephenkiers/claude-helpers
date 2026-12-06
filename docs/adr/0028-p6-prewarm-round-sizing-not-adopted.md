# ADR-0028: P6 pre-warm round sizing was built and measured, and is not adopted

**Status:** Accepted (evidence record; the human confirms before merge)

This ADR is a record of a negative result. It exists so nobody attempts the same change again without
new evidence. The code is not on `main`. It is preserved at the git tag
`archive/651-p6-prewarm-not-adopted` (commit `9546ed99`, the head of pull request #690).

## Context

Issue #596 set out to speed up `/implement-with-haiku`. It ranked candidate changes (P1 to P6) by the
wall-clock time each could recover, and set a qualification bar: a change is worth its complexity only
if it recovers at least 20.4 s per run.

P6 (issue #651) proposed pre-warming. While Round 1 implementers run, a detached runner would compute
the round sizing, the planned paths, and the integration-gate inputs, so that after the Round 1 join
the orchestrator could start fanout at once. The premise was that the idle gap between the end of the
Round 1 join and the start of fanout (the "gap") was recoverable.

P6 cleared the bar only because its figure, `p6_seconds` (22.9 s mean), included plan-sizing time that
must finish before Round 1 and cannot be hidden. The honest decision metric is the gap alone, which
had a baseline of 13.8 s (SD 1.6 s). About 3.8 s of that gap is the integration gate, which pre-warming
cannot overlap. So the ceiling was about 7 to 10 s of roughly 340 s per run, about 2 percent, which is
below the bar. The benchmark method document (kept in the archive tag as
`docs/metrics/p6-prewarm-benchmark.md`) recorded this expectation before any after-run was taken.

#596 also says to drop P6 if the gain does not hold. The decision was therefore to measure it.

## Decision

1. **P6 is not adopted.** Pull request #690 is closed unmerged and issue #651 is closed as not planned.
   The implementation (a prewarm script, its tests, and a change to `commands/implement-with-haiku.md`)
   stays only in the archive tag.
2. **The measurement was fixed before it was taken.** One interleaved ABBA decision batch, 8 runs per
   side, same fixture and same 3-unit plan. P6 would merge only if both held:
   - the after mean gap was at least 3.3 s below the before mean gap of the same batch (about 2 SD of
     the baseline gap), and
   - the prewarm hit rate on the after side was at least 7/8.

   A run whose Round 1 join exceeded 3 times the batch median was to be reported but left out of the
   mean. A prewarm miss was never an outlier.
3. **The batch ran and P6 failed both conditions.**

   | Measure | Before (main) | After (P6) | Rule |
   |---|---|---|---|
   | Mean gap | 11.2 s (SD 2.9) | 17.7 s (SD 6.9) | after at least 3.3 s lower: **failed** (6.5 s higher) |
   | Prewarm hits | n/a | 5/8 | at least 7/8: **failed** |
   | Median wall time | 284 s | 387 s | not a rule; reported |
   | Mean wall time | 339 s | 693 s | not a rule; reported |

   Run conditions: 16 runs, Claude Code 2.1.335, heal on, started 2026-12-06 08:40 and finished 11:06
   (local time), on a quiet machine (load at most 3.0, no other Claude process), with the bench
   harness at commit `baacb509`. Every run used the full pipeline (16 of 16).

   Per-run wall times, in seconds. Before: 272, 262, 282, 384, 272, 444, 286, 511 (the 384 s run is a
   retry; its first attempt was invalid because the stages `fanout`, `final-check`, `round3-followup`
   and `round4-closure` were missing). After: 314, 316, 747, 273, 374, 1441, 401, 1679.

   The five after runs that hit averaged about 19 s of gap, against about 11 s on the before side. A
   hit was slower, not faster.
4. **The headroom argument stands independently of the batch.** With a real before gap of 11.2 s and
   about 3.8 s of it spent in the integration gate, the most P6 could save is about 7 s of roughly 340 s,
   about 2 percent. That is far below the 20.4 s bar. Even a perfect pre-warm would not have qualified.
5. **Do not retry P6 without new evidence.** Reopen the idea only if a new measurement shows the
   recoverable gap on `main` is above the 20.4 s bar (for example because the integration gate or a
   later round changed shape), and the premise that the gap is idle time still holds.

## Method notes and disclosure

- **Overlay.** The stage markers the metric needs (`plan-sizing`, `fanout`) and the benchmark harness
  existed only on #596's branch, not on `main`. The before side was therefore `origin/main` plus the
  measurement-only infrastructure from #596. The after side was that same overlay plus P6's 14 commits.
  The overlay was built by resolving three trivial conflicts (`mypy.ini`, a mypy-support test, and
  `CLAUDE.md`), keeping `main`'s side and adding the two bench scripts to the type-check list. Both
  sides carry the same instrumentation, so the comparison is like for like.
- **Baseline drift.** The historical baseline said 13.8 s; the in-batch before side measured 11.2 s.
  The decision uses the in-batch figure, as the method required.
- **Archive tip.** The archive tag is the head of the PR branch as it stood at the gate. The benchmark
  ran the same 14 commits rebased onto a newer `main`; the content under test is the same.

## Known gaps

- **The three slow after-side runs are not explained.** After runs 3, 6 and 8 took 747 s, 1441 s and
  1679 s. For run 3, about 470 s was covered by no recorded stage. Run 6 spent almost all its time in
  Round 1. Run 8 spent it in fanout and Round 3. None of this was traced to a cause. Ordinary API noise
  does not fit: 3 of 8 after runs were slow and 0 of 8 before runs were, in interleaved order.
  A plausible but untested lead is that a detached runner holding a check-queue slot starves a later
  check. This is a hypothesis, not a finding.
- **Two after runs recorded no prewarm outcome**, and one was recorded as a miss with the outcome
  absent. These may be an instrumentation gap rather than real misses. Either way the hit rate is
  below the rule, and the mean gap fails on its own.
- The raw per-run logs live on the machine that ran the batch and are not in the repository.
  The table above is the durable record.

## Consequences

- `commands/implement-with-haiku.md` keeps its current, non-pre-warm Round 1 to fanout path.
- The P3 change (#650, optimistic final check) shares the idea of overlapping work with a detached
  runner. Its measurement should check for the same slow-run pattern before it is judged, using the
  same pre-registered rule style (a threshold and a hit rate fixed before measuring).
- The benchmark method (interleaved ABBA, a rule fixed before measuring, an outlier rule that excludes
  no misses) worked and should be reused for P3.
