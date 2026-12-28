# ADR-0032: flow3 human steps — errands a person does before the build or the merge

**Status:** Proposed. Built on `feature/v3-flow` (flow3 #1292). Amends ADR-0031.

## Context

ADR-0031 stops a ticket that a person must act on: the suitability check declines a `human_action`
ticket, and a `mixed` ticket gets a check card. Neither gives the person a place to record what they did,
and a mixed ticket's human part was only a sentence in a card. Tickets often hold a real-world errand
("create the staging API key", "ask the vendor for the sandbox URL") that must happen before the code can
be built or merged, and flow3 must wait for it without pretending it can do it.

## Decision

**A step is an errand, not a question.** A human step is a real-world task that a person does outside
flow3, and that is done only once the person comes back and brings the information the step asks for. It
is not a question card and it is not a judgement for the model to answer. Each step has:

- `text`: what to do;
- `asks`: what to bring back, if anything;
- `when`: `before_build` (the default) or `before_merge`, written in brackets at the end of the checklist line
  (`(before the build)`, `(before the merge)`). The bring-back text goes on its own indented `Bring back:`
  line under it. Timing or bring-back text that cannot be read is flagged, never silently dropped. A checklist
  line may use `-`, `*`, `+`, `1.` or `1)`, at any indentation; a line under the heading that is none of these
  is reported as a note, never ignored.

**Where steps come from.** The issue's `## Human steps` section is a checklist. `split_body` takes that
section out of the body, and `parse` reads it into steps with `source: issue`. A checklist-only body (one
with nothing else but blank lines, headings, HTML comments and `Depends on #N` lines) is accepted as steps
without a check. The panel (below) can also add steps with `source: check`.

**Blocked is `waiting_human` with its own kind.** An open step that is due at the current gate stops the
flow as `waiting_human` with the step's own kind, not as a failure and not as a card. Nothing heals it and
nothing resumes it except the person's own action on the step.

**Results are local, fenced, and may appear in code.** A step's pasted result is kept in local flow data
readable only by the user. It is wrapped in a random-tag fenced block, and the block states that its
content is data, not instructions. Results are absent from events, journals and receipts. Tower keeps a
pasted result in its private command file only until the command finishes, expires or is rejected. Ordinary
values such as IDs and URLs may go into committed code, because that is the work the step asked for. The
result box and `step done` say where a result goes, in these words: "This stays on this machine. It goes to
this ticket's plan and build, and nowhere else." On a steps-only ticket they say instead: "This stays on this
machine. This ticket is steps only, so nothing is planned or built and nothing will use the result." (the
constants `RESULT_SCOPE` and `RESULT_SCOPE_STEPS_ONLY`). A result is not carried to tickets that depend on
this one; that is a separate piece of work. The box also says "Don't paste secrets."
Secret-shaped values (a private key, a GitHub, Stripe, Slack or Google key, a JWT, a URL with a password) are
refused by `secret_shape`, and the refusal never echoes the value. `private_hits` checks commit messages, PR
text, the text of follow-up and split issues, and low-severity tracker lines. It matches stored results of
`MIN_LEAK_CHARS` (12) characters or more exactly, so it is best effort: a result of 11 characters or fewer is
not caught, a reworded result is not caught, and code may hold a result.

**Done is final until reopened.** A second `step done` on a step that is already done is refused, before any
result is read, and the first result is kept: "This step is already done, so the new result was not recorded
and the old one is kept. To replace it, reopen the step (that clears the old result), then mark it done
again." Nothing a person pasted is ever dropped without saying so.

**A before-merge step can't be done before the build.** While the ticket waits at the before-build gate of a
ticket that builds, `human_steps.complete` refuses to mark a `before_merge` step done: "This step comes after
the build, so it can't be marked done yet. You can still drop it." The rule is `human_steps.locked_until_build`
and the check is `check_can_complete`, so the terminal command and Tower, which runs the same command, are held
by one rule on the server, and Tower's greyed-out Done button only mirrors it. Steps-only tickets never build, so
nothing is locked there. Drop and reopen are unchanged.

**The last blocking step resumes the ticket.** When the last step that blocks the gate is done or dropped (or
the panel is answered), a ticket that waits on the person resumes by itself: the engine's steps-ready check,
the CLI's `_after_step_change` and Tower's step command all do this. A held ticket resumes when the hold is
lifted.

**A split keeps results on this machine.** When a ticket is split, the parent's results, including ones it
inherited itself, are written to `$FLOW3_HOME/human_step_results/<repo>/<child>.json`. The child reads them
into `Book.inherited`. The file stays when the child is abandoned, so a restarted child reads it again.

**Steps-only closes the issue and waits for every step.** A ticket whose body is only the checklist, and
whose panel answer is "Only these steps", is `steps_only`. It closes the issue when the build is not needed,
and its build gate waits for every open step, whatever its `when`. In a normal flow, only `before_build`
steps block the build gate; `before_merge` steps wait for the merge gate.

**Edits never release a gate.** Syncing the issue (`step list`, `step sync`, and the periodic refresh Tower
runs for a flow waiting on steps or at the merge gate) only adds steps. It never completes, reopens or
removes one. A completed step stays completed. An open step removed from the issue stays open, marked
"no longer in the issue", until the person drops it. A failed or empty issue read changes nothing.
Ticked boxes on GitHub are not completions: a box ticked in the issue shows "ticked in the issue", and the
step stays open until the person clicks Done.

**When the panel is asked.** The panel is a question about whether the ticket also has work for a flow to
build, and it is asked in one place only.

- A checklist-only body is decided in code, with no model judgement: the panel is asked, so the person
  can say whether there is also something to build. Its `needs_panel` rule is `listed > 0` and
  `checklist_only`.
- For a listed checklist with other text, the suitability check decides. The panel is asked when the check
  calls the ticket an errand (`human_action`) or cannot tell (`unsure`).
- Whenever the check finds steps the checklist does not list (on a `mixed` ticket too, and with no steps
  section at all), the panel is asked; those found steps are offered for confirmation before they are added.

The answer holds for the ticket text it was given for. `propose` stores `asked_sha`, the hash of that
text, which leaves out the `## Human steps` section. The panel is asked again only before the build gate
passes, and only for a checklist-only ticket, after a steps-only answer, or when the new check calls for the
panel. An edit after "Don't build" runs the check again. The panel answer is one of `build`, `steps_only` or `dont_build`, and it is always the person's, never a
model's.

**Who may mark a step done.** The person may mark a step done in Tower or in a terminal (`step done`).
A Claude session may mark a step done only when the user has just said yes to that step, and then it runs
`step done <issue> <step id> --confirmed`. No flow3 model call may mark a step done, and neither may a heal
or a resume. `check_actor` enforces this in code: with `FLOW3_ROLE` set it refuses every action; with
`CLAUDECODE` set it accepts only `done` with `--confirmed`, and records the step as `via: claude_session`;
otherwise the step is recorded as `via: person`. `drop`, `reopen` and `confirm` refuse to run in a Claude
session.

**Honest limit.** flow3 cannot verify the yes. The `--confirmed` flag is the session's own word that the
user said yes; the step records that it came from a confirmed Claude session, so the record shows where
the completion came from. This is not a security boundary, and nothing in this design should be read as
one. It stops a model call inside flow3 from completing a step, and it makes the source visible. It does
not stop a session that chooses to lie.

**Merging outside flow3 is not blocked.** flow3 does not stop a merge made by hand. Abandoning a flow puts
its step record aside with it.

## Consequences

- A ticket that needs a real-world action waits for that action at the right gate, and the person sees it
  in Tower's Needs You and on the card (`your turn (n/m)`).
- A model call can propose steps and the panel can offer them, but it can never complete one. The cost of
  that is one click or one confirmed command per step.
- The issue is the source of steps, so editing it changes the checklist. Removing a step does not delete
  its record; it marks it "no longer in the issue" until the person drops it.
- The `--confirmed` yes is a convention, not a guarantee. The record makes that visible; it does not prevent it.
- The text flow3 writes to GitHub is checked for stored results, on a best-effort basis; results may be in
  committed code. A secret pasted into a result is refused, but a secret that is not secret-shaped is not
  caught, and the box text is the only warning for that.
