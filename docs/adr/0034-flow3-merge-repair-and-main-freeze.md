# ADR-0034: flow3 merge repair step, shared record of a red main, freeze and fix ticket

**Status:** Proposed. Built on `feature/v3-flow` (flow3 #1509). Amends ADR-0021 (the #792 default branch sweep):
the sweep's red record now also freezes main and names a fix ticket, and a full check that fails at merge is repaired
rather than stopped.

## Context

A full check that fails at merge used to stop the flow. It could not tell a failure the ticket caused from one main
already had, so a broken main poisoned every ticket that tried to merge after it. The #792 sweep showed a red main
but did not stop other flows from merging on top of it, and nothing said who was fixing it.

The person's direction (#1509) was that the repair belongs in its own step, self contained, and that a break on main
is one shared problem: it is fixed once, other flows do not each try to repair it, and affected work is rebased
later (rebase-avoidance itself stays with #1525).

## Decision

**A separate repair step.** When the full check fails at merge, the merge stage hands off to the `merge_repair` step
and does not merge. The step compares the failing tests with the base (by file, and by test name where a file fails
on both sides; a name that cannot be read falls back to the file result). A failure main already has stops the flow as
`base-red`. A failure the branch alone causes is repaired in at most two rounds (`repair_record.MAX_ROUNDS`). When a
round changed a file that decides how checks run, the person is asked; without a yes the flow stops as `protected`.
A round's edits to spec-test or protected files are dropped as out of bounds with no question. Other existing tests a
round edited are judged, and a weakened one is reverted with a `protected` stop.
The step never merges and never approves a head. It returns to the merge gate, where the person chooses merge again.

**One shared record of a red main.** The sweep state (`mainsweep`, one file per repo) records main as red, with the
tip, the suspects and the log. Every flow reads it through `current_red`, which never raises; an unreadable state
counts as green, as the merge hold already does.

**The freeze.** While main is recorded red, only the marked fix ticket may build, repair and merge as normal. Other
flows pause as `base-red` when their fast check fails on a failure main already has, before any fixer runs, and do not
merge main in. A merge approved before main turned red is refused the same way. A person may merge one ticket with
`--while-red`; that decision is journaled in the flow data (`merge_override`). A green check lifts the freeze.

**The fix ticket.** A person marks the ticket that fixes main with `main-check --fix-ticket N` (0 clears). The mark is
refused when main is not recorded red. flow3 does not start the fix itself. The mark stays while main is red.

**Paused worktrees.** Paused flows keep their steps that are already running and start nothing new that would need
main's fix. A paused flow is resumed once by hand after main is green. Flows that do not hit main's failure keep working.

**Off switch.** `check.sweep_every: 0` turns off the sweep, the freeze and the hold together.

**A PR merged or closed by hand during a repair.** A PR merged by hand is handled by the merge stage as already merged:
uncommitted repair edits are kept with a warning, and commits the gate never judged refuse the resume. A PR closed
without merging is not merged by the flow.

## Consequences

- A broken main is repaired once, by the person-chosen fix ticket, and no other flow tries. Work that depends on the
  fix waits for it (paused), and rebasing afterwards stays with #1525.
- The person decides who may merge while main is red, through the fix ticket mark and `--while-red`. The freeze is
  a human rule, not a security boundary: a merge outside flow3 is not held (as ADR-0021 already says).
- The record is shared, so `main-check --status`, the inbox, the gate, the stop text and Tower show the same frozen main
  and fix ticket.
- Each repair round is bounded at two. A repair that ends red is a broken merge, not a base-red pause.
