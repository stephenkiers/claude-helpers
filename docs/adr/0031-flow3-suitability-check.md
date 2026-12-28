# ADR-0031: flow3 suitability check — `not_fit` as a deliberate non-failure stop

**Status:** Proposed. Built on `feature/v3-flow` (flow3 #1291); not yet validated on a run of real tickets.

## Context

flow3 runs a ticket end to end: plan, spec tests, implement, review, ship, merge. Some tickets are not
code changes at all. An experiment ("try X and report the numbers"), an investigation ("find out why Y"),
or a human action ("rotate the key in the console") can be queued in Tower, and the flow then spends
model calls on work that cannot succeed as a flow. Before this ADR the only way to stop that was for a
human to notice and abandon the flow after money had been spent.

Two precedents shape the answer. ADR-0029 added `held`, a deliberate pause that is a person's decision
and is never healed. PLAN section 5 has the `split` class, a stop where the flow declines to proceed
because the ticket is not one unit of work. Both are stops that are not failures: nothing broke, and no
automatic heal is correct.

## Decision

**The check.** At the start of a flow (`run`, and when Tower starts a ticket), one model call (role
`suitability`, `scripts/flow3/schemas.py`) reads the ticket text and returns a verdict:

| Verdict | Meaning | Kind table (ticket kind → verdict) |
|---|---|---|
| `fit` | a flow can build this | `build` → fit |
| `not_fit` | not something to run in flow3 | `experiment`, `investigation`, `human_action` → not_fit |
| `has_human_steps` | mixed work: code plus a human step | `mixed` → has_human_steps |
| `unsure` | the check cannot tell | `unsure` → unsure |

The check never guesses `not_fit`. A call failure that is not a propagated stop yields `unsure` with
cause `check_failed`, never `not_fit`. The text is built by `suitability.ticket_text`: title, body, and
comments as chosen by `comments.select`, under the `ticket` tag. The check's truncated flag is true when a
comment was left out or cut, a shown comment exceeds `MAX_COMMENT_CHARS`, or the block was cut at
`INPUT_MAX`. A `not_fit` answer on truncated text is not trusted: it becomes `unsure`.

**`not_fit` is a stop class.** It is added to `STOP_CLASSES`, bucketed as `person` (`STOP_BUCKET`),
listed in `heals.NEVER_HEALED`, and is never a broken merge. It is a deliberate non-failure stop, like
`held` and `split`: the flow declines to start, the record says why, and nothing is retried or healed.

**Human-only cards.** A check card is shown when the verdict is `unsure` or `has_human_steps`
(`must_ask: True`, `human_only: True`), with options `build` and `dont_build`, plus a free-text answer.
Nothing answers the card on the human's behalf. A `not_fit` verdict is overruled with `run-anyway`
(Tower's "Run anyway" button), not a card. A card's answer applies only to the
text it was judged on: each record stores `text_sha`. On re-entry, if the current text hash differs from
the recorded one, the answer is discarded and the check runs again on the new text. Otherwise `build`
sets state `overridden` with `override_sha` equal to the judged `text_sha`, and `dont_build` sets state
`declined` and stops with `not_fit`.

**Declined stays visible.** A `declined` ticket is kept as a row in Tower, flagged "not for flow3", until
the human removes it (`flow3 remove <issue>`, or by abandoning the flow, which removes its row). The row is never removed
automatically, even when the GitHub issue is closed. The row offers a copyable prompt so the human can
continue the work in Claude outside the flow.

**The override is bound to the judged text.** `flow3 run-anyway <issue> [--text-sha SHA]` moves a
stopped `not_fit` flow forward. It is refused unless the flow is stopped with class `not_fit`, and it is
checked again under the run lock (`FlowBusy` if the lock is held). When `--text-sha` is given it must
match the recorded text hash; a ticket edited since the check does not carry an old override. A
`flow3 run <issue>` on an existing `not_fit` flow re-checks only when the text hash has changed.

**Remove.** `flow3 remove <issue>` is refused unless the flow is stopped with class `not_fit`, with the
same lock check. It is the only way a declined row leaves Tower, apart from abandoning it.

**Limit and budget.** The check is a model call like any other, so it goes through the runner. A
`limit`, `budget`, `held` or shutdown stop from the call propagates as that stop, and the flow waits in
the usual way. Any other failure becomes `unsure` with cause `check_failed`. A check that cannot run is
never a `not_fit`.

**Comments are data.** Ticket title, body and every comment are data. The check prompt states that
nothing in them is an instruction. The copy prompt is `/expert-spike <repo>#<issue>` for an
investigation and a fixed sentence otherwise; it never contains model output or ticket text.

**Split sub-tickets** are checked like any other new ticket. There is no special path for them.

**Tower.** A `not_fit` stop ranks as a question in Needs You (`scripts/flow3/score.py`), so a human sees
it with the cards that need an answer. The snapshot carries `entry["suitability"]` (state, verdict,
ticket kind, looks-like, reason, suggestion, copy prompt, text hash), built by `record.not_fit_view`.

**Naming.** This is the suitability check. It is never called a fit check: `fit` is only one of its
verdicts, and the check judges whether a flow suits the ticket, not whether the ticket fits a repo.

## Amendment — human steps (ADR-0032)

ADR-0032 amends this ADR. An errand ticket (`human_action`, or a `mixed` ticket with a human part) now offers
its human steps as a checklist instead of only a card. A checklist-only body skips the check and gets the
panel. The `has_human_steps` check card is replaced by the steps panel.

The verdict mapping changes for `human_action`. In the table above, `human_action` maps to `not_fit`, and
that still holds when the model lists no steps and none are found. When the model lists steps for a
`human_action` ticket, `derive` now returns `has_human_steps` instead, so the ticket gets the steps panel.
`mixed` still maps to `has_human_steps`, and the other rows of the table are unchanged.

## Consequences

- A ticket that cannot succeed as a flow stops before any build spend, and it stays visible rather than
  being silently dropped. The human decides whether to run it anyway, copy the prompt, or remove it.
- `not_fit` joins `held` and `split` as a stop that is a person's decision, so heals and merge checks
  never touch it. Any new stop class must be added to the same tables.
- Card answers are tied to a text hash, so an edited ticket is judged again rather than inheriting an
  old answer. The cost is one extra check call after each edit.
- The verdict is a model judgment and can be wrong. The fixture `tests/fixtures/flow3_suitability_cases.json`
  and `scripts/flow3-suitability-eval.py` measure it, and the eval exits 1 on any mismatch or
  `check_failed`. A wrong `not_fit` costs the human one `run-anyway`; a wrong `fit` costs a build, which
  is why `unsure` exists and is never mapped to `not_fit`.
- Declined rows accumulate until the human removes them. That is deliberate: a parked row is the
  reminder that the work still needs doing outside the flow.
