# ADR-0033: flow3 human steps — when the panel is asked, and who may mark a step done

**Status:** Proposed. Built on `feature/v3-flow` (flow3 #1292). Refines ADR-0032 on two points: when the
panel is asked, and who may complete a step. The rest of the design (what a step is, blocking, results,
edits, steps-only) stays as ADR-0032 records it.

## Context

ADR-0032 says the panel is asked "in one place only" and that a Claude session may mark a step done after a
yes. Two questions were left for the record: exactly when the panel is asked for each kind of ticket, and what
the `--confirmed` flag does and does not prove. Both shape what the person can rely on, so they are written
down here.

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

**Who may mark a step done.** A step is completed by exactly one of these:

1. **The person**, in Tower's Done button or with `step done <issue> <step id>` in a terminal. The step records
   `via: person`.
2. **A Claude session where the user has just said yes to that step**, which runs
   `step done <issue> <step id> --confirmed`. The step records `via: claude_session`.

No flow3 model call may complete a step. Neither may a heal, a resume, a sync or a background refresh. `drop`,
`reopen` and `confirm` are the person's actions only, and they refuse to run in a Claude session. This is
enforced in code by `check_actor`: it refuses every action when `FLOW3_ROLE` is set, and in a Claude session
(`CLAUDECODE` set) it accepts only `done` with `--confirmed`.

**Honest limit.** flow3 cannot verify the yes. The `--confirmed` flag is the session's own word that the user
said yes. The step records that it came from a confirmed Claude session, so the record shows where the
completion came from. This is not a security boundary. It stops flow3's own model calls from completing a
step, and it makes a session's completion visible in the record. It does not stop a session that chooses to
claim a yes it did not get.

## Consequences

- The person is asked the panel question only where it can change what gets built. A checklist-only ticket is
  always asked, because code cannot tell whether a bare checklist also needs building.
- The panel answer cannot go stale against a text the person did not see. The cost is one more question after
  each edit to the ticket text.
- A Claude session can finish a step quickly, but only after the person's explicit yes in that conversation.
  The cost is one confirmation per step.
- Because the yes is unverifiable, the record of `via: claude_session` is the only evidence of source. Anyone
  reading a completed step should treat `claude_session` as "a session said the person confirmed", not as proof.
- This ADR changes no code. It records the rules that `needs_panel`, `check_actor`, `propose` and `confirm`
  already enforce, and the wording the docs use to state them.
