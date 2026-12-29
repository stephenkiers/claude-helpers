# ADR-0027: The shared ticket registry — Tower and flow3 both write `tickets.json`

**Status:** Proposed (the human confirms this decision before merge)

## Context

`docs/tower/PLAN.md` used to say Tower never writes `$FLOW3_HOME` and that every file has one writer.
The ticket registry (#675) changes that. Priority, dependencies, state and source for each
ticket live in one per-repo file, `$FLOW3_HOME/<repo>/tickets.json`, and both sides need to change it:
flow3 records a ticket when `FlowDir.create` makes its flow directory, and Tower edits priority
and queue state. flow3 core now imports `scripts.flow3.tickets`, so flow3 depends on the registry module.

## Decision

1. **One shared file, one module.** `$FLOW3_HOME/<repo>/tickets.json` is the only file under `$FLOW3_HOME`
   that Tower writes. Every write, from either side, goes through `scripts.flow3.tickets`. Tower never
   opens the file directly, and Tower writes nothing else under `$FLOW3_HOME`.
2. **Ownership.** flow3 owns the module and the schema. Tower reaches it through the re-export
   `scripts.tower.tickets`.
3. **Locking.** Every mutation holds an exclusive `flock` on `<repo>/tickets.lock`, then writes the file
   atomically (temp file, fsync, rename, directory fsync). Readers take no lock.
4. **Source field.** Each row carries `source` (`tower`, `flow3` or `backfill`; a missing value means
   `tower`). Queue handling (grace check, backoff, requeue, `unseen`, `next_to_launch`) applies to
   `tower` rows only. For every other row, status comes from the flow directory, not the registry's
   `state`.
5. **Registry is an index, not the record.** The flow directory remains the source of truth for what a
   flow did. A `backfill` row marked `done` carries no merge evidence.

## Known gap

flow3 and Tower name a repo differently, so one repository can end up with two registry files under two
repo keys. This is known and not fixed here. A single shared repo key is a cross-context change to the
#675 registry and belongs in its own follow-up ticket.

## Consequences

- A flow3 change to the row schema or the lock can break Tower, and the reverse. Tests cover both sides.
- Reverting the registry reverts the migration that imports the pre-#675 Tower-only file. That file is
  renamed `tickets.json.migrated` and never deleted.
- The "Tower never writes flow3 state" rule is now "Tower writes flow3 state only through the registry
  module".

## Amendment — Tower also writes the shutdown record (ADR-0030)

Decision 1 and the last consequence above are revised by [ADR-0030](0030-flow3-shutdown.md): Tower may also
update its own repo's entries in `$FLOW3_HOME/_shutdown.json`, only through `scripts.flow3.shutdown`. See the
amendment there.

## Amendment (2026-12-27) — follow-up issues are queued, never launched, and need a yes (#1290)

**New registry operation.** `tickets.queue_followup(repo, issue, title, blocker=None)` is the one way flow3 queues an
issue it filed or matched. It does the whole change under one lock: it adds or revives the row as a Tower-queued row
(`source: tower`), adds `blocker` to `requires` without replacing what is there, and refuses a loop with nothing written.
It reports a ticket that is already queued, running, done or an epic instead of changing it wrongly. Repeating a call
writes nothing. So a row may now be `source: tower` although flow3 wrote it: `source` says whose queue handles the row,
not which program wrote it.

**The direct launch is removed.** "File it and start now" on a review card used to launch a second flow from inside the
first one. That went round Tower's slot limit, its priorities and `requires`, and the shutdown record (ADR-0030). It also
had a crash window: a stop between the filing and the saved result could file the issue, or start its flow, a second
time. Now "start now" means "put it in Tower's queue". The cost is that nothing starts while Tower is not running; the
result says so.

**The sign-off rule.** flow3 files, starts and queues nothing without the user's yes. What it would have filed alone goes
on a list in the flow's `state.json` (`data.signoff`, written only by `scripts/flow3/signoff.py`) and is asked once, at
the merge decision or an early stop. A merge or an `abandon` is refused while an item has no choice. A yes is only an
answer from a person: an answer settled by a model or reused from another ticket goes on the list. Notes on existing
issues and lines on an existing low-severity tracker need no yes. `questions.file_signoff: false` restores the old
behaviour, and only the file outside the repo can set it, because turning it off widens what flow3 may do alone.

**Release rule unchanged.** ~~A ticket is still released only when what it requires is done or closed.~~ Superseded
by the 2026-12 amendment below (#1197). Stopping or abandoning a ticket does not release its dependants; flow3 and Tower
warn about them instead.

## Amendment (2026-12, #1197) — a closed issue must have merged work to release its dependants

**Release rule.** A requirement is met when either:
- its flow or registry row is `done`, or
- its closed issue has merged work under `origin/<base>`.

A closed issue with no merged work is blocked by default (`closed-unmerged`). The message asks for a reopen, a link to the
merged PR, or the setting below. `deps.strict_closed: false` in flow.yaml restores the old rule, where a closed issue
alone releases its dependants. This supersedes the "Release rule unchanged ... done or closed" sentence above.

**Epics.** An epic does not start work on top of its sub-issues, so it does not need their work merged: it is ready to close
once each sub-issue is met or closed. A sub-issue closed as won't-do counts for the epic and still blocks its dependants.
