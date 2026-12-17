# ADR-0029: flow3 hold — a human pause on in-flight flows

**Status:** Proposed (#1206)

## Context

Tower can pause a repo, but a pause only stops new launches; running flows keep going. When a human needs
to stop work on a ticket, an epic's members or a whole repo while it is in flight (for example, waiting on
an outside review), there was no way to park those flows. Stopping them by hand means abandoning or
resuming runs that were never meant to end, and resuming is an action a human should not have to repeat
for every flow after each stage.

The stop model already has three reasons a flow stops for a human: a question, the merge gate, and a failure
that survived its heal budget (`docs/v3/PLAN.md` section 5). A hold needs a fourth, and it must not be
confused with any of the three.

## Decision

- **A `held` stop class.** A flow covered by a hold parks before its next stage with `stop.json` class
  `held` and the events `held` `{stage, holds}`. `held` is one of `STOP_CLASSES`. A held flow is never
  auto-resumed, and `resume` is refused while a hold covers it. Only a human's `flow3 release` continues it.
  Section 5 of the plan lists `held` as the fourth stop reason.
- **One file per scope, written atomically.** Holds live under `$FLOW3_HOME/<repo>/holds/`, one file per
  scope: `ticket-<n>.json`, `epic-<n>.json` or `repo.json`. Each file is written atomically (temporary file
  then rename), so a reader sees the old hold or the new one, never a torn file. A `Hold` records its id,
  repo, scope, target, reason, placement time and who placed it. Placement is human-only: `placed_by`
  defaults to `human`, and no agent or driver stage places or lifts a hold.
- **Scope is resolved when the hold is read.** A `ticket` hold covers one issue. An `epic` hold covers the
  epic's members, and membership is taken from the registry's `requires` at read time, not copied into the
  hold file. A `repo` hold covers every flow in the repo. A later change to the epic's requirements therefore
  changes what the hold covers without rewriting it.
- **The engine stage-boundary check is the single authoritative guard.** Tower's preview, its launch gate and
  its heal gate read holds to show and to avoid waste, but none of them is what stops a flow. The engine checks
  holds at each stage boundary and parks the flow there. A flow that Tower launched before the hold was placed
  is therefore still stopped, and a gate that was stale is not a safety hole.
- **Release semantics with overlapping scopes.** Scopes overlap (a ticket can be covered by its own hold, its
  epic's and the repo's). Releasing one scope lifts only that scope's hold. A flow stays held until every
  covering hold is released. A release resumes, detached, each flow that is stopped `held` and that no other
  hold covers, unless the normal resume checks refuse it. A release of a scope with no hold is a no-op.
- **Pause stays separate.** The repo pause (`control.json`) keeps its meaning: it stops new launches only and
  running flows self-heal. A hold never sets or reads the pause flag, and unpausing never lifts a hold.
- **Answers are kept while held.** A reply given to a held flow is saved and read as usual; the flow stays
  parked until released.

## Consequences

- Humans can park work without losing it: a held flow keeps its state, its worktree and its answers, and
  `flow3 release` continues it at the stage where it parked.
- The stop class `held` is distinct from the failure stops, so the inbox and the stop screen can say a flow is
  held rather than broken.
- Because the engine is the only guard, Tower's preview can be slightly stale without risk. The cost is that
  a flow in a running stage finishes that stage before it parks, so a hold is not an instant stop.
- Scope resolved at read time means an epic hold follows membership changes automatically. That is a
  deliberate choice; a human who wants a fixed list should hold the tickets directly.
- Per-scope files make the store easy to inspect and to repair by hand, at the price of more files than one
  combined file would have. A corrupt file is reported, not silently treated as no hold.
- Overlapping scopes need care: releasing the repo hold does not free a ticket that has its own hold. The
  `--dry-run` form of `hold` and `release` shows the covered tickets before anything changes.

## Amendment — shutdown holds are resumed by Tower (ADR-0030)

The decision above says a `held` flow is never auto-resumed and that only `flow3 release` continues it.
[ADR-0030](0030-flow3-shutdown.md) revises that for one case. A `held` stop parked by `flow3 shutdown` is
resumed by Tower with `resume --auto` and no release, after `flow3 startup`.

- Human holds are unchanged. They are still never auto-resumed and still need `flow3 release`.
- A flow that a human hold also covers is not resumed while that hold stands.
