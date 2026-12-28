# ADR-0030: flow3 shutdown — park at a stage boundary, resume through Tower

**Status:** Proposed (#1241)

## Context

Restarting the machine, or Tower, while flows are running cuts their steps off part way. Paid work is lost and a
killed step may leave files behind. A human needs a way to stop new work, let the running steps finish, know
when it is safe to restart, and get the same flows going again afterwards.

A hold (ADR-0029) parks flows, but it is a human's instruction about particular tickets: only a release lifts
it, and a held flow is never auto-resumed. A shutdown is machine-wide and temporary, and the flows it parks
should come back without a release for each one.

## Decision

- **A separate shutdown record.** `$FLOW3_HOME/_shutdown.json`, one for all repos, written atomically under a
  lock. Its phase is `draining` or `starting`, and it holds an entry per parked flow (`pending`, `sent`,
  `resumed` or `skipped`, with a reason) and the repos that were paused. No hold file is written, so cancelling
  or starting up never touches a human's holds.
- **Parking at stage boundaries only.** While the record is draining or unreadable, `hold.holds_for` adds a
  hold of scope `shutdown` to every ticket. The engine's existing stage-boundary check then parks each running
  flow as `held` before its next stage, and new runs and resumes are refused.
- **Startup is manual.** Only `flow3 startup` or `flow3 shutdown --cancel` moves the record to `starting`.
  Nothing does so on a timer or because Tower started.
- **Tower resumes.** `startup` launches nothing. A live Tower resumes the recorded flows with `resume --auto`,
  which records no human answer. Recorded flows and new tickets share one priority order for the free slots.
  There is no separate rolling start. A pause in a repo holds back new tickets only; its recorded flows are
  still resumed.
- **Never kills.** `shutdown` signals no process. For a stuck step it lists the processes, and the human opens
  Claude or kills them by hand. A flow killed this way is not recorded until `flow3 startup --recover`.
- **Skips are reported, not forced.** A recorded flow that no longer exists, has moved on, is refused by the
  normal resume checks, or whose resume does not start, is marked `skipped` with the reason.

## Consequences

- A shutdown takes as long as the longest running step. It never times out.
- A `run` or `resume` typed during a drain is refused.
- Without a live Tower the parked flows stay parked. `startup` prints the `resume --auto` commands.
- An unreadable record stops every flow and launch until `flow3 shutdown --cancel` clears it, which also
  loses the list of parked flows.
- Epic sweeps and main checks are not tracked, so "Safe to restart." does not cover them.
- A review follow-up ticket launched moments before may have no flow folder yet, and is then not listed. (2026-12-27, #1290: review follow-ups are now only queued, never launched, so this no longer happens.)

## Follow-up to be tracked: parking within a stage

Parking only between stages can mean a long wait. These are **candidate** stop points inside a stage. None is
built, and each must be verified to resume without redoing paid work before it is used.

| Stage | Candidate stop points |
|---|---|
| plan | after expert selection; after the experts; after Carl; after first synthesis; after each rebuttal round; after the audit |
| implement | between units |
| review | between sweep, promote, Carl, verify, triage, stances, rebuttal and filing |
| fix | between units |
| spec_tests, ship, merge gate, merge | not yet examined; merge needs care |

### Questions pauses

A flow paused while asking questions already stays waiting for the human, and must restart at those same
questions:

- plan: the plan questions
- implement: `waiting_edits`, `waiting_unit`, `waiting_judge`, `waiting_blocked`
- fix: `waiting_unit`
- review: `waiting_answers`

## Amendment — `just tower --live` may ask for the startup

Startup stays a human decision, and `tower up` still never releases a shutdown. The `just tower --live` recipe
runs `flow3 startup --ask` first. When the record is draining, or a flow is marked running with no live driver, it
lists them and asks. Only a typed yes runs `startup --recover`; a no, or no terminal, changes nothing. A record
that is already starting asks nothing. The check is not part of `tower up`, so restarting the server another way
cannot release anything.

## Amendment — Tower also writes the shutdown record (ADR-0027)

ADR-0027 decision 1 made `tickets.json` the only file under `$FLOW3_HOME` that Tower writes. A second exception
now applies: Tower may also update **its own repo's entries** in `$FLOW3_HOME/_shutdown.json`, so that it can
record what became of each flow it resumes.

- Every such write goes through `scripts.flow3.shutdown`, under that module's lock. Tower never opens the file
  directly.
- Tower sets an entry's status, or drops the entry of a flow that no longer exists. The module removes the record
  once the phase is `starting` and nothing is left to resume. Tower never changes the phase.
- The file is shared by every repo. An orchestrator leaves other repos' entries as they are, so repos stay
  sandboxed.
- A dry run writes nothing.

## Amendment — Tower resumes shutdown-parked `held` stops without a release (ADR-0029)

ADR-0029 says a `held` flow is never auto-resumed and that a release continues it. That stays true for a human
hold. A flow parked by a shutdown stops with the same `held` class, but once the record is `starting`, Tower
resumes it with `resume --auto` and no `flow3 release`.

- This applies only to flows the shutdown record lists.
- A recorded flow that a human hold also covers is not resumed while that hold stands.
- Human holds, who may place them, and how they are released are unchanged.
