# P3: optimistic final check in `/implement-with-haiku`

## Verdict

**Not adopted** (2026-12-07). P3 was built and benchmarked, and it never reused its early result (0 of 8
runs). The code is not on `main`. It is preserved at the git tag `archive/650-p3-optimistic-not-adopted`
(commit `e6a333a1`, the head of pull request #789, which is closed unmerged; issue #650 is closed as not
planned).

## Question

Issue #596 set out to speed up `/implement-with-haiku`, with a qualification bar of 5% of mean wall time.
P3 (issue #650) proposed starting the implement step's final check early. After the Round 3 follow-up
commits, a detached runner makes a pinned worktree, installs dependencies there and runs the minimum check
while Round 4 runs. The final check reuses that result only if the tree and the check inputs are unchanged,
the worktree is clean and the run passed.

The premise came from the baseline taken after #640: 8 valid runs, mean wall time 408 s, bar 20.4 s,
final-check times of 20, 21, 24, 27, 27, 27, 27 and 28 s, and a mean recoverable time of 25.1 s. In all 8
runs Round 4 did not change the tree.

## Rule fixed before measuring

- #596 committed per-proposal thresholds before the baseline (here 20.4 s) and said to drop any proposal
  that does not win under its threshold.
- #596 and #650 also said to drop P3 if the after-runs showed that the pinned worktree's install cost
  cancelled the gain. That cost had not been measured.
- #650 required an interleaved before/after batch showing the final-check change against before-batch
  variance.

No outlier rule specific to this batch is recorded in #650.

## Method

One benchmark batch of 8 interleaved before/after pairs, on an idle machine.

## Results

| Measure | Result | Bar |
|---|---|---|
| Runs that reused the early result | 0 of 8 | any saving depends on reuse: **failed** |
| Runs where `deps ensure` refused the pinned worktree | 8 of 8 | n/a |
| Expected saving if the refusal were fixed | about 14 s | at least 20.4 s: **below** |

Every after run failed the same way:

```
worktree …/optimistic/wt is outside the worktree parent
```

**Why it refused.** `scripts/optimistic-check.py` creates the pinned worktree under the run's scratch
directory, which `/implement-with-haiku` makes with `mktemp -d`. `deps ensure`
(`scripts/workflow/deps.py`, `_validated_worktree`) accepts only a directory under the repository's
worktree parent. A real run therefore never gets past the install step, so the early check never runs.

**Why fixing it would not be enough.** The "about 14 s" figure is derived, not measured. Round 4 changed
the code in about half of the runs, and a changed tree means the early result must be discarded. About half
of a final check of 20 to 28 s is under the bar.

## Disclosure and known gaps

- **Per-run numbers are not in this record.** The raw logs stayed on the machine that ran the batch. The
  figures above come from that session's summary. Wall times, per-run final-check times, the exact commits,
  the harness version and the batch date are not recorded here.
- **The install cost is still unmeasured.** The install was refused, so the batch says nothing about the
  risk #650 set out to measure.
- **The Round 4 premise did not hold.** The baseline saw Round 4 leave the tree unchanged in 8 of 8 runs;
  this batch saw it change the code in about half. Why they differ is unknown. Eight runs is a small sample
  for a rate that decides the whole saving.
- **Review, tests and the merge gate did not catch the refusal.** The test fixtures put the scratch
  directory beside the test worktrees, inside the worktree parent, where `deps ensure` accepts it. Real
  runs put it in a system temporary directory.
- **Open review findings were not fixed.** The change reached the merge gate with findings still open. The
  three main ones, in case the code is ever revived:
  - the command doc's wait block runs `status`, the wait and `status` in one shell block, which hides the
    wait's exit code;
  - `status` and `accept` test for liveness differently, so an orphaned process group shows `running` until
    the deadline;
  - `kill_and_confirm` returns failure if the group exits during its ownership check, which causes a hard
    stop.

## Where the code lives

Tag `archive/650-p3-optimistic-not-adopted`. It contains `scripts/optimistic-check.py`, its tests, and the
changes to `commands/implement-with-haiku.md` and `scripts/workflow/checks.py`.

## Do not retry unless

Both hold:

- A new measurement on `main` shows an expected saving above 20.4 s, counting only the runs where Round 4
  leaves the tree unchanged (for example because the final check became much slower, or Round 4 stopped
  changing code).
- The design puts the pinned worktree somewhere `deps ensure` accepts, and a test uses the same layout as a
  real run: a scratch directory outside the worktree parent.

## What carries forward

- `commands/implement-with-haiku.md` keeps its current final check, started after Round 4.
- A script that works with worktrees or paths should be tried once in a real layout before it is
  benchmarked. Temporary fixtures can satisfy a containment check that real runs fail.
