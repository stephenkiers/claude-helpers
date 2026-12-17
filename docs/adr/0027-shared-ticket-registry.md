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
