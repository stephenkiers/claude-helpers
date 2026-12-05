# P6 pre-warm benchmark: method and results

This document fixes the measurement method for the P6 pre-warm change (#651) before any after-run is
taken. The method is written first so the after-batch cannot be tuned to the result.

## 1. Baseline (before-batch, already measured)

The before-batch is **not re-run**. Source: issue #651 body; per-run data not reproduced here.
Every figure below is copied from that source. None was re-measured or re-derived.

| Item | Value | Source |
|---|---|---|
| Valid runs | 8 | issue #651 body |
| Fixture | v4, base 42ba226a (before-v5 batch) | issue #651 body |
| Plan | one 3-unit plan | issue #651 body |
| Mean wall time | 408 s (reference only, not used in the decision) | issue #651 body |
| Threshold | 20.4 s (reference only; see 1.1) | issue #651 body |
| P6 recoverable | 22.9 s (reference only; see 1.1) | issue #651 body |
| p6_seconds per run | 20.1 s to 27.3 s | issue #651 body |
| Round 1 join per run | 51 s to 74 s, with one outlier at 182 s | issue #651 body |

### 1.1 Where the reference figures come from

- 20.4 s and 22.9 s: these are taken as given from the issue #651 body. The derivation of 20.4 s from
  22.9 s is not in the source, so it is not reproduced here. Treat both as reference values only.

### 1.2 Decision baseline (copied from issue #651 body)

| Metric | Per-run values | Mean | SD |
|---|---|---|---|
| Gap: end of Round 1 join to start of fanout (decision metric) | 12.0, 14.3, 11.2, 15.5, 14.1, 13.1, 15.8, 14.5 s | **13.8 s** | **1.6 s** |
| p6_seconds (reference only) | 23.0, 27.3, 22.2, 23.5, 20.1, 23.1, 20.8, 23.5 s | 22.9 s | 2.2 s |

## 2. After-batch method

### 2.1 Decision metric

The decision metric is the **gap** between the end of the Round 1 join and the start of fanout, taken
from each run's stage windows. p6_seconds is kept in the results table for reference only. It is not
the decision metric, because it includes plan sizing, which must finish before Round 1 and cannot be
hidden.

### 2.2 Fixture and plan

- Use the same fixed fixture as the baseline (fixture v4).
- Use the same 3-unit plan as the baseline.

### 2.3 Fixed measurement sequence

Run these steps in this order. Each step gets its own results row.

1. **Pre-merge measurement (M0):** run the benchmark batch on `main` immediately before merging #651.
2. **Merge #651**, then run the batch again on `main` (**M1**).
3. **Merge #650** only after #651 is in. Then run a third, separate batch (**M2**). This batch belongs to
   #650's own measurement.

The effect of #651 is M1 minus M0, compared against the existing before-batch baseline in section 1.2.
The baseline is not re-measured.

### 2.4 Win rule (fixed before measuring)

P6 (#651) merges only if both conditions hold for the M1 batch:

- The after mean gap is at least **3.3 s** below the baseline mean gap of 13.8 s, that is 10.5 s or less.
  3.3 s is 2 SD of the baseline gap as set in the direction; the SD of 1.6 s gives 3.2 s, and the
  stated threshold of 3.3 s is used as written.
- The PREWARM hit rate is at least **7/8**.

Otherwise P6 does not merge.

### 2.5 Expected saving (note)

About 3.8 s of the gap is the integration gate, so the expected saving from P6 is at most about 10 s.
That is below #596's 20.4 s qualification bar. P6 qualified only because p6_seconds overcounted.

### 2.6 Outlier rule (fixed before measuring)

Let M be the median Round 1 join across the batch. A run whose Round 1 join exceeds **3 x M** is
reported in the table but **excluded from the mean**. The 3 x M cutoff is a convention chosen for this
method. It is not derived from the source, and no other justification is given.

Misses are not outliers. A run with a PREWARM miss stays in the mean like any other run.

### 2.7 PREWARM hit rate

Record the PREWARM outcome for every run (`hit`, `miss-sha`, `miss-key`, `miss-invalid`,
`miss-absent`). The hit rate is:

hit rate = (number of `hit` runs) / (total runs in the batch)

### 2.8 p6_seconds definition (unchanged)

p6_seconds = plan sizing time + idle gap between the end of the Round 1 join and the start of fanout,
with the total capped at the Round 1 join duration.

This definition is the same as the baseline. Do not change it for the after-batch.

## 3. Results (to be filled in by the human from the post-merge batches)

Misses stay in the table. Do not delete or exclude a miss row. Leave all rows blank until the human
fills them in before merge.

One results row per measurement point. Columns: run, gap_s (decision metric), p6_seconds (reference),
round1_join_s, PREWARM outcome.

### 3.1 M0: main before merging #651

| run | gap_s | p6_seconds | round1_join_s | PREWARM outcome |
|---|---|---|---|---|
|  |  |  |  |  |

### 3.2 M1: main after merging #651

| run | gap_s | p6_seconds | round1_join_s | PREWARM outcome |
|---|---|---|---|---|
|  |  |  |  |  |

### 3.3 M2: main after merging #650 (belongs to #650's measurement)

| run | gap_s | p6_seconds | round1_join_s | PREWARM outcome |
|---|---|---|---|---|
|  |  |  |  |  |

### Summary (M1 against the before-batch baseline)

- Baseline mean gap: 13.8 s (section 1.2).
- Baseline SD of gap: 1.6 s (section 1.2).
- Win threshold: after mean gap of 10.5 s or less (section 2.4).
- After mean gap, M1 (excluding outliers per 2.6): TBD.
- Effect of #651, M1 minus M0: TBD.
- PREWARM hit rate, M1: TBD (must be at least 7/8).
- Reference only: baseline mean p6_seconds 22.9 s (SD 2.2 s); M1 mean p6_seconds: TBD.

**Status: unverified.** The PR must not claim the P6 win until the M0 and M1 tables are filled in from the
post-merge batches and the win rule in 2.4 is checked against them.
