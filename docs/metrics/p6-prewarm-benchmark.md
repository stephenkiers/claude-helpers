# P6 pre-warm benchmark: method and results

This document fixes the measurement method for the P6 pre-warm change (#651) before any after-run is
taken. The method is written first so the after-batch cannot be tuned to the result.

## 1. Baseline (before-batch, already measured)

The before-batch was collected from the ticket and is **not re-run**.

| Item | Value |
|---|---|
| Valid runs | 8 |
| Fixture | fixed fixture (same for before and after) |
| Plan | one 3-unit plan |
| Mean wall time | 408 s |
| Threshold | 20.4 s |
| P6 recoverable | 22.9 s |
| p6_seconds per run | 20.1 s to 27.3 s |
| Round 1 join per run | 51 s to 74 s, with one outlier at 182 s |

Baseline standard deviation of p6_seconds: **TBD, to be copied from the existing before-batch data**
(not computed here, because the per-run values are not all in this document).

## 2. After-batch method

### 2.1 Fixture and plan

- Use the same fixed fixture as the baseline.
- Use the same 3-unit plan as the baseline.

### 2.2 When and what is measured

- Run the batch on `main` immediately after this change (#651) merges.
- #650 and #651 merge one at a time. Each change gets its own separate measurement, so the batch
  here isolates only this change.
- If #650 merged first, its post-merge measurement is the comparison point for this change. In that
  case, report results against both that measurement and the original baseline in section 1.

### 2.3 p6_seconds definition (unchanged)

p6_seconds = plan sizing time + idle gap between the end of the Round 1 join and the start of fanout,
with the total capped at the Round 1 join duration.

This definition is the same as the baseline. Do not change it for the after-batch.

### 2.4 Outlier rule (fixed before measuring)

Let M be the median Round 1 join across the batch. A run whose Round 1 join exceeds **3 x M** is
reported in the table but **excluded from the mean**.

Misses are not outliers. A run with a PREWARM miss stays in the mean like any other run.

### 2.5 PREWARM hit rate

Record the PREWARM outcome for every run (`hit`, `miss-sha`, `miss-key`, `miss-invalid`,
`miss-absent`). The hit rate is:

hit rate = (number of `hit` runs) / (total runs in the batch)

## 3. Results (to be filled in by the human from the post-merge batch)

Misses stay in the table. Do not delete or exclude a miss row.

| run | p6_seconds | round1_join_s | PREWARM outcome |
|---|---|---|---|
|  |  |  |  |

### Summary

- Baseline mean p6_seconds: TBD, from the existing before-batch data. (The 408 s in section 1 is mean
  wall time, not p6_seconds, so it is not used here.)
- Baseline standard deviation: TBD (see section 1).
- After mean p6_seconds (excluding outliers per 2.4): TBD.
- Delta (after mean minus baseline mean), compared with the baseline standard deviation: TBD.
- PREWARM hit rate: TBD.
- If #650 merged first: the same delta is also reported against #650's post-merge measurement: TBD.

**The PR must not claim the P6 win until this table is filled in from the post-merge batch.**
