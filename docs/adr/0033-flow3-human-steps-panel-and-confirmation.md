# ADR-0033: flow3 human steps — when the panel is asked, and who may mark a step done

**Status:** Proposed. Built on `feature/v3-flow` (flow3 #1292). Refines ADR-0032 on one point: when the
panel is asked (and points to ADR-0032 for who may complete a step). The rest of the design (what a step is, blocking, results,
edits, steps-only, who may complete a step) stays as ADR-0032 records it.

## Context

ADR-0032 says the panel is asked "in one place only". The question left for the record is exactly when the
panel is asked for each kind of ticket. It shapes what the person can rely on, so it is written down here.

## Decision

**When the panel is asked.** The panel asks the person whether the ticket also has something to build. It is
asked on these conditions only:

- **Checklist-only body:** decided in code, with no model judgement. A body whose only content is the
  `## Human steps` checklist (plus blank lines, headings, HTML comments and `Depends on #N` lines) skips the
  suitability check and goes straight to the panel. The rule is `listed > 0` and `checklist_only`.
- **Listed checklist with other text:** the suitability check decides. The panel is asked when the check
  calls the ticket an errand (`human_action`) or cannot tell (`unsure`).
- **Found steps:** the panel is asked whenever the check finds steps the checklist does not list, on a `mixed`
  ticket too and with no steps section at all. Those found steps are offered for the person to keep or remove
  before they are added; none is added silently.

The answer holds for the ticket text it was given for. The hash of that text (`asked_sha`), which leaves out
the `## Human steps` section, is stored with the answer. The panel is asked again only before the build gate
passes, and only for a checklist-only ticket, after a steps-only answer, or when the new check calls for the
panel. An edit after "Don't build" runs the check again. A sync with the same hash keeps the answer. The
answer is one of `build`, `steps_only` or `dont_build`, and it is always the person's, never a model's.

**Who may mark a step done.** ADR-0032 ("Who may mark a step done" and "Honest limit") is the rule and holds
unchanged: the person, or a Claude session after the user's yes with `--confirmed`; no flow3 model call; `drop`,
`reopen` and `confirm` the person's only. `check_actor` enforces it, and a Claude session that runs `step done`
without `--confirmed` is told to ask the user first. The confirmed yes is unverifiable, so `via: claude_session`
means "a session said the person confirmed", not proof.

## Consequences

- The person is asked the panel question only where it can change what gets built. A checklist-only ticket is
  always asked, because code cannot tell whether a bare checklist also needs building.
- The panel answer cannot go stale against a text the person did not see. The cost is one more question after
  each edit to the ticket text.
- This ADR is built with ADR-0032 in #1292. It records the rules that `needs_panel`, `propose` and `confirm`
  enforce.
