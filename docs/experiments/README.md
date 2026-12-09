# Experiments

Measured experiments on this repo's own workflow: what was tried, how it was measured, what the numbers
were, and what was concluded. A negative result belongs here as much as a positive one. The point is that
nobody repeats an experiment, or re-proposes a rejected change, without knowing what was already learned.

This is not an ADR. An ADR records a design decision and its rationale. An experiment record holds the
evidence. An ADR may cite an experiment, but the data lives here.

How this differs from its neighbours:

- `docs/adr/` is decisions.
- `docs/spikes/` is research that answers a closed question, usually before building anything.
- `docs/metrics/` is standing baselines that are regenerated at phase boundaries.
- `docs/experiments/` is a change that was built or a hypothesis that was measured, with a before and an
  after.

## Conventions

One file per experiment, named `YYYY-MM-DD-<slug>.md`. Start with the verdict, so a reader who stops after
ten lines still has the answer. Sections, in this order:

1. **Verdict**: adopted, not adopted, or inconclusive, in one sentence, plus the date.
2. **Question**: what was being tested and why it was worth testing.
3. **Rule fixed before measuring**: the pass or fail threshold and the outlier rule, written before any
   after-run was taken. If no rule was fixed in advance, say so.
4. **Method**: what was compared with what, how many runs, on what, and in what order.
5. **Results**: the numbers, in a table, with the per-run values when they are small enough to list.
6. **Disclosure and known gaps**: what differed from the clean method, what is unexplained, what data was not
   kept.
7. **Where the code lives**: a tag or commit for anything built, since the branch may be deleted.
8. **Do not retry unless**: the specific new evidence that would justify reopening it.

Raw data goes under `docs/experiments/data/<slug>/` when it is small and contains no private names or paths.
Large or private logs stay out of the repo, and the record says where they were and that they are not
kept.

Public-repo rule: no private project names, issue numbers from private projects, or personal paths.

## Index

| Date | Experiment | Verdict |
|---|---|---|
| 2026-12-06 | [P6 pre-warm round sizing](2026-12-06-p6-prewarm-round-sizing.md) | Not adopted |
| 2026-12-07 | [P3 optimistic final check](2026-12-07-p3-optimistic-final-check.md) | Not adopted |
