# ADR-0019: Content-driven pause checkpoints

**Status:** Accepted

## Context

`/implement-with-haiku` runs as an uninterruptible multi-round pipeline: Round 1 (implementation),
Integration Gate, Round 2–3 (tests and adversary review), and Round 4 (test cleanup). Users wanted
the ability to pause at specific named steps — not after every step, but only at points where work
is stable and committed. The [`/expert-plan-v2` checkpoint](../commands/expert-plan-v2.md#step-6-checkpoint-hard-stop)
already demonstrated a single hard-stop pattern with user confirmation (a modal `AskUserQuestion`
with a decline option); this ADR generalizes that single-checkpoint pattern by adding multiple
checkpoints and a "proceed and don't pause again" dismissal, needed only for multi-checkpoint runs.

The mechanism differs from [ADR-0016](0016-usage-yield-telemetry.md)'s usage gate: the usage gate is
**data-driven** (token totals trigger a threshold-crossing ask), whereas this is **content-driven**
(user declares via `--pause-at` which named steps should prompt). Both are stop-and-ask mechanisms;
they must remain independent and separately branded so the two systems don't interfere. (See also
ADR-0016's amendment on the run ledger being a control input, not just observational telemetry.)

## Decision

**Add an opt-in `--pause-at <name>[,<name>...]` flag** to `/implement-with-haiku`, with an `all`
shorthand. Default is off, preserving existing caller behavior (notably, `/track-and-start`'s
non-interactive use passes no arguments and must not hit an `AskUserQuestion`).

**Four named checkpoints** map onto step boundaries that already host usage-gate seams, so the
command gains a second, clearly-separate check at each point without adding new seam locations:

| Name | Location | Reason |
|---|---|---|
| `gate` | After Round 1 join (Step 4d), before Integration Gate | All units merged and committed; gate hasn't run |
| `fanout` | After Integration Gate passes, before Round 2/3 fan-out | Gate is clean and committed; tests haven't run |
| `round4` | After Rounds 2–3 complete, before Round 4 (test cleanup) | All fixes committed; cleanup hasn't run |

An `all` value expands to `gate,fanout,round4`.

**Decline = clean stop, no rollback.** When a user chooses "Stop here" at any checkpoint, the
command exits with status 0 immediately, printing the current `git status` and a one-line note that
the checkpoint was reached and work is committed. Nothing is reverted; no pending work is lost.
(This matches the real per-round commit structure — Round 1 is already committed before the gate
runs, tests are already committed before Round 3 follow-up runs, etc.)

**Three-option UI shape:**
- **Proceed** — continue to the next stage
- **Stop here** — exit cleanly, work committed
- **Proceed and don't pause again this run** — clears all remaining checkpoints from `$PAUSE_AT`
  and continues, so no further prompts interrupt the run

The third option enables the user to dismiss all future pauses mid-run without modifying the
command or re-invoking it.

**Validation and off-by-default.** Flag parsing happens in Step 0 before plan detection. Unknown
checkpoint names are rejected with an error before any work runs. The default (`$PAUSE_AT` empty)
is fully backward-compatible — no code path reaches `AskUserQuestion` when the flag is absent,
making this safe for non-interactive callers like `/track-and-start`.

## Consequences

- Pause checkpoints are **independent of the usage gate** — the two mechanisms can both be active
  without interfering. An `AskUserQuestion` prompt at a checkpoint is unrelated to ADR-0016's
  token-threshold ask. Both mechanisms share the `run-metrics.py` telemetry script and may be
  active at the same seam (usage-gate `AskUserQuestion` + pause `AskUserQuestion`); stacked prompts
  at a shared seam are accepted as-is without merging — the orchestrator may encounter both, or the
  user's decision at one gate may make the other moot (e.g., "stop here" exits before the next prompt).
- The pause mechanism is **off by default**, so existing non-interactive use (e.g. in
  `/track-and-start`) is unaffected.
- **Clean stops preserve work** — a user who chooses "Stop here" gets committed code/tests they can
  review or continue manually. This matches the real per-round commits already in place; nothing
  new is lost if the session ends.
- Both use `AskUserQuestion` for their checkpoint prompts. The `/implement-with-haiku` UI adds
  a "don't pause again" option not present in `/expert-plan-v2`, giving users mid-run control
  over remaining checkpoints.
- The pause mechanism is **purely prompt-level** — no hook support needed. Hooks cannot see
  step-level semantics; the command doc itself is where the prompt occurs.

## Amendment (2026-09-11): superseded by unconditional stop-and-wait checkpoints

The opt-in `--pause-at` flag, its `all` shorthand, and the `AskUserQuestion`-based three-option UI
described above were removed. All five checkpoints (`round1-join`, `gate-fix-loop`, `pre-fanout`,
`post-fanout`, `pre-round4`) now **always** stop unconditionally: the command prints the
`USAGE-GATE:` line and a one-line status, then stops and waits for the user's next message — no
flag, no `AskUserQuestion`, no proceed/stop decision computed by the tool.

**Why:** the `AskUserQuestion`-based decision (parsing `--pause-at`, evaluating which named
checkpoint fired, presenting three options) was itself burning tokens and adding a decision point
on every run, for a feature that in practice was either always wanted (safety checkpoints between
expensive, hard-to-undo rounds) or not worth the flag's discoverability cost. Removing the
conditional collapses two previously-independent mechanisms (this ADR's content-driven pause,
ADR-0016's data-driven usage gate) at each of the five seams into one unconditional stop that also
prints the usage-gate's token count.

**Consequence for this ADR's specific claims:** the "off by default, safe for non-interactive
callers like `/track-and-start`" guarantee (Decision and Consequences sections above) no longer
holds literally — there is no longer an off state. In practice this is not a functional regression:
every existing call site that invokes `/implement-with-haiku` (all four in `commands/track-and-start.md`)
prints a `cd <worktree> && claude "/implement-with-haiku"` command for a human to copy-paste and run
in their own interactive terminal session — there is no headless/automated invocation anywhere in
this repo today. A human is present at every current call site to reply "continue". If a genuinely
unattended/headless caller is ever added, it will hang at the first checkpoint; that caller would
need its own mechanism (e.g. a flag to skip checkpoints) at the time it's introduced, not before.
*(2026-10-26: a headless caller now exists, `/expert-fleet` running `/expert-flow --fleet` under `claude -p`; flow-relayed questions park to `fleet-ask.json` instead of hanging (see ADR-0025 "Fleet mode" and commands/expert-flow.md "Fleet mode").*)

**Status:** the `all`/named-checkpoint table, the three-option UI, and the "declined" language above
are historical — read them as describing the pre-2026-09-11 design.

## Amendment (2026-09-12): down to one mandatory checkpoint; the other four removed outright

Of the five unconditional checkpoints from the amendment above, only `round1-join` remains. The
other four (`gate-fix-loop`, `pre-fanout`, `post-fanout`, `pre-round4`) were removed — not made
conditional, deleted — along with their `usage-check` calls.

**Why:** [issue #174](https://github.com/stephenkiers/claude-helpers/issues/174) collected token
counts from 8 real runs. `round1-join` was over threshold in every single one — round 1's parallel
implementer fanout is reliably the biggest context cost in the whole pipeline. The other four seams
never once needed a `/compact` break in that sample. A first attempt tried to keep all five seams
but gate the stop on `usage-check`'s `DECISION:` field; that was reverted (see the issue) because
`DECISION:` measures subagent-only token accounting since the last `round1-join` reset — a different
quantity than the orchestrator's own context size — and that accounting is itself broken today (most
`SubagentStop` hook payloads lack a usable `agent_transcript_path`, degrading `DECISION:` to a
floor guess for the affected agent types — measured post-`97642e1` at 2/1,438 for named agent types
and 0/319 for `plan-implementer` specifically; see #142/#143 for the blank- and `unknown`-`agent_type`
populations this excludes). Given that, keeping four inert `usage-check` Bash calls (tokens and time
spent for a line nobody could act on) had no upside — so they were deleted outright, not just
skipped.

**Telemetry impact:** at the time of this amendment (2026-09-12), `/implement-with-haiku` was not yet
instrumented with the real ADR-0016 `command-begin`/`stage-begin` events — the five `usage-check
--seam ...` calls were always a separate, ephemeral, per-session mechanism (round1-join baseline +
floor logic), not the append-only `events.jsonl` log. That gap was closed by
[#160](https://github.com/stephenkiers/claude-helpers/issues/160), which added real `command-begin`/
`command-end` around the whole command and `stage-begin`/`stage-end` around two named stages,
`round1-join` and `integration-gate` (the fanout and round4 phases were deliberately left
uninstrumented — see #160 for why). *(Superseded by the 2026-12 amendment below, which instruments the fanout and round4 stages.)* The `usage-check --seam` mechanism described above remains a
distinct, unaffected mechanism regardless: it was never reading from `events.jsonl` and still isn't.
Subagent `agent.begin`/`agent.end` telemetry is captured by hooks independently of anything in this
command doc and is unaffected by any of this.

**Consequence:** the final summary's "Usage gate log" now has two rows — `round1-join` and `final`
— instead of five. Re-adding a dropped seam later should come with fresh measured-run data showing
it's actually needed, not a default restoration.

## Amendment (2026-09-15): round1-join now prints a resume command

The `round1-join` checkpoint still stops unconditionally with no flag and no `AskUserQuestion` (this
is unchanged from the prior amendment). The checkpoint is no longer output-free, however. It now:

(a) closes the run's telemetry as `interrupted` (i.e., runs `command-end --outcome interrupted`) before
stopping;

(b) prints a literal `RESUME-AFTER-CLEAR:` invocation when the run's plan reference is durable (i.e.,
a resume command a human can copy, paste after running `/clear`, and use to skip round 1 and re-enter
directly at the Integration Gate);

(c) re-opens telemetry with a `resumed_from` field (a new optional field being added to `command-begin`'s
event, linking a resumed run back to the interrupted one it continues) if the human replies "continue"
in the same context instead of clearing.

This is a continuation of [issue #174](https://github.com/stephenkiers/claude-helpers/issues/174), not
new tracked work.

**Why:** the uninterruptible design of earlier rounds meant large runs frequently hit the `round1-join`
checkpoint with context exhaustion unavoidable. Forcing a full clear-and-restart loses work committing
to triage and decision-making. The resume command provides a path for users to keep their decisions
while recycling context, and telemetry links resumptions back to the originating run so they can be
measured as continuations rather than separate sessions. Measuring the effect of this path against
`/compact`'s token-dropping strategy (captured in issue #174 over 8 real runs) determines whether
resumption is genuinely useful enough to keep.

**What's now stale:** the second amendment's (2026-09-12) claim that the `round1-join` checkpoint is
"output-free" (no emissions besides the usage-gate line) no longer holds — it now emits a command for
the human to paste. The "no flag, no `AskUserQuestion`" and "stops unconditionally" properties remain
unchanged.

**Status:** this amendment's material is now current, not historical.

**Kill criterion (pre-registered, verbatim):**

- *Sample*: the next **8 real `/implement-with-haiku` runs that reach round1-join** (matching #174's
  own sample size so the numbers are comparable), each recorded as a comment on #174 with: arm
  (`clear-resume` | `compact` | `neither`), round-sizing classification, gate-fix-Haiku iteration
  count, and the run's final `command.end` outcome.
- *Metric, readable off existing telemetry* (`~/.claude/telemetry/events.jsonl`): (a) fix-Haiku
  iterations = count of `agent.end` events with `agent_type=plan-implementer` whose timestamp falls
  inside the run's `integration-gate` `stage.begin`/`stage.end` window; (b) terminal outcome = the
  run's `command.end` `outcome.status` plus `failure_class` (`gate_not_converged` is the failure that
  matters here).
  *Note: before the telemetry failure-class vocabulary fix (2026-10-09), this kill criterion was evaluated
  on data that could not contain that class — the kebab-case form `gate-not-converged` was rejected by the
  schema and silently dropped.*
- *Refutation*: if the `clear-resume` arm does **not** show both a strictly lower mean fix-Haiku
  iteration count **and** no more failure outcomes than the `compact` arm, the resume branch is
  **deleted** — the `--resume-after-round1` branch and the `RESUME-AFTER-CLEAR:` print come out of
  `commands/implement-with-haiku.md`, and ADR-0019 gets a fourth amendment recording the negative
  result. Deleted, not tuned.
- *Default is removal*: if fewer than 3 runs land in either arm by the 8th recorded run, or if 8
  qualifying runs have not accumulated within **30 days of this amendment's date**, the result is "no
  usable signal" and the branch is deleted on the same terms. Absence of evidence kills it; it does
  not get to ship by default.
- *Who*: the maintainer who ran the runs, at the 8th recorded run or the 30-day mark, whichever comes
  first.
- *Stated honestly in the amendment*: N=8 across heterogeneous runs supports no statistical claim;
  this is a pre-registered decision rule, not an inference. Resumed runs are likely self-selected for
  being large, which biases the comparison against the resume arm, and arm membership is human
  self-reported because nothing in a resumed invocation can detect whether the human actually
  cleared.

## Amendment (2026-09-23): the round1-join pause is opt-in via `--pause`

The maintainer no longer finds the round 1 pause valuable, so `/implement-with-haiku` now runs
straight through in one pass by default. The `round1-join` checkpoint (resume line, "continue" /
`/clear` options, HEAD-drift re-check) only runs when `--pause` is passed. The `round1-join` stage-end
and `usage-check` telemetry still run either way.

**Unchanged:** the run still interrupts the human when it genuinely needs them — failed units
(abort vs. proceed with merged units), conflicts on unassigned/shared files, and gate non-convergence.
`--resume-after-round1` still works for runs that were started with `--pause`.

**What's now stale:** earlier amendments describe `round1-join` as the run's "one mandatory
checkpoint"; read that as "the one checkpoint, mandatory only under `--pause`". The kill criterion
above measures the resume arm and only accumulates data from `--pause` runs.

## Amendment (2026-11-04): Round 4 opens with disagreement closure and cleans up tests at test level

A red spec-blind (Round 2) test is a finding, not a fixture to bend. Round 4 now has new
responsibilities, and it runs them in this order. No ledger stage changed: the `round4` row and its
`round4: <D> deleted, <R> relocated` first line keep their shape, and the new state lives in evidence
files (`disagreements.json`, `round4-deletions.md`, `round4-merged.txt`), not in new step ids.

1. **Disagreement closure first (Round 4.0a).** Each red or open spec-blind test is judged against the
   original plan by a Sonnet judge, then by an Opus judge only if Sonnet escalates. A judge may conclude
   "the test is correct, the implementation is wrong", which sends the test to the Haiku fix loop. A
   judge may never rule "spec was wrong". The ladder only prepares the case. Model routing follows
   ADR-0004 (judgment on Sonnet, Opus only on escalation), and how a flow records these calls follows
   ADR-0023. There is no further cap: the ladder is at most two judge calls per disagreement, and the
   fix loop after a `test-correct` verdict is already bounded at K=3.
2. **The human is the only owner of a "spec was wrong" ruling.** Any amendment to, or deletion of, a
   test's oracle needs a human answer through the Ask block (`~/.claude/prompts/flow-reference.md`; a
   plain question outside a flow; fleet parks it), and the answer must carry a reason. Any other edit to a
   failing spec-blind test is fenced: only import lines, call-site names and argument counts may change,
   checked mechanically by `scripts/test-cleanup-check.py fence`. Anything else goes to the human. A
   Round 3 support-edit flip (a shared fixture or helper that turns a red test green) also goes to the human.
   "Take over" is a defined terminal path, and a red test the judges say is correct stays committed red
   and blocks the PR (ruling 1a).
3. **Test-level cleanup with named survivors.** Only once everything is green, except the ruling-1a
   blockers, Round 4 sorts the tests added since `ROUND2_START_SHA` (never pre-existing tests) into
   Exempt, Duplicate, No-op, judgment-delete and Unique. Each deletion names the surviving test that
   still covers the behaviour, or its mechanical proof (`comm` dedup or the reference-check). Unique
   tests, and Exempt tests, are merged into the module's normal test file with their bodies unchanged;
   Exempt tests are never deleted. The merged ids go into the commit body as provenance.
4. **Post-conditions before the commit.** The named-survivor check runs against a fresh collection, and
   a changed-public-behaviour floor requires each public symbol added or changed in the implementation
   to keep at least one test. Any deletion that breaks either is restored and re-merged as Unique. The
   red set must equal exactly the blocking set. `test-cleanup-check.py names` must find no surviving
   `spec-blind` name in the run's own working set. Only then is the cleanup commit made.
5. **Widened working-set invariant.** Round 4 only ever touches files in the working set plus the 4.5
   merge targets recorded in `round4-merged.txt` (recorded before the first write to each target). It
   never deletes or edits a pre-existing test in those targets; it only appends. Resume restores the
   union of the two when a cleanup was interrupted, and stops on any change outside it.

**Deferred to #367:** test budgets and the "fails at base" proof belong to
[#367](https://github.com/stephenkiers/claude-helpers/issues/367), not this amendment. The No-op bucket
is the slot a future at-base proof joins. Nothing here decides a budget or a fails-at-base rule.

**Unchanged:** the earlier amendments' pause semantics (`--pause`, the `round1-join` checkpoint, the
`round4` checkpoint in the table above) are not altered. The table's `round4` row still means "before
Round 4 starts", which now begins with disagreement closure.

**What's now stale:** the 2026-09-12 and earlier descriptions of Round 4 as "delete clearly-junk tests and
relocate the survivors" describe the pre-2026-11-04 cleanup. Read them as the cleanup's classification
step (4.1–4.5), now preceded by 4.0a and bounded by the post-conditions above.

**Operator note:** `scripts/test-cleanup-check.py` is new. Run `/setup-local` after pulling so the
`~/.claude/scripts/` symlink exists. The command calls the helper by its `$HOME/.claude/scripts/` path,
so a machine without the symlink has no helper to call for the Round 3 fence and the Round 4 post-conditions.

## Amendment (2026-11-05): early test-hygiene detection, overlap hints, layout evidence, shared cleanup doctrine

Round 2 and Round 3 authors report every added test's `<new id> | overlaps: <existing id or none>` line, so Round 4.1 can hint at candidates without requiring a rename-before-register gate. A detect-only hygiene scan runs after the Round 2 apply and writes evidence to `round2-hygiene.txt`, making no rename, no commit and no ledger row. The 2026-11-04 sentence "No ledger stage changed ... not in new step ids" still holds and is not superseded. Round 4.3–4.6 now live in `prompts/test-cleanup-reference.md`, read by path, so the one-shot prompt `prompts/haiku-test-poisoning-cleanup.md` (#463) can read the same file. *(Rescope note: #463 shipped as that prompt, not as an `/expert-test-cleanup` command.)*

1. **Detect-only hygiene gate after the Round 2 apply.** The orchestrator runs `test-cleanup-check.py names --hygiene --base "$ROUND2_START_SHA" --head HEAD` and records the result in `round2-hygiene.txt`. No rename, no `git mv`, no staging, no commit, no ledger row. Hits are fixed only at Round 4.5. The scan re-runs whenever Round 2 has been applied; on the "Cleanup commit already landed" resume path, no scan re-produces the evidence, and Step 9 records the fields as `null` (not zero) to distinguish resumed from clean runs.

2. **Overlap hints at Round 4.1, never a pre-classification and never a deletion.** Round 2 and Round 3 authors report each added test: `<new id> | overlaps: <existing id or none>`. The overlaps are parsed at Round 4.1 and written to `round4-candidates.md`. Candidates are hints for the 4.3 class 1 (Duplicate) review only. Every deletion still needs its named survivor (4.4) and the 4.6 post-conditions. This stays clear of #367's dedup-at-generation and budgets.

3. **Round 4 does not shrink.** The 4.0a, then cleanup, then post-conditions order is unchanged. Overlap candidates are hints only; the structure and decision points of 4.1–4.6 remain unchanged.

4. **Spec-blind layout evidence from the pre-implementation SHA.** The author prompt may carry file paths and test-definition names (never bodies), extracted by `test-cleanup-check.py layout`, from tests present at the pre-implementation SHA pinned in the unit record. That SHA is the commit before any of this flow's implementation: the `implement` record pins it once in `layout_base_sha`, and the `fix` record and every scoped (Fix now) record inherit it rather than pinning their own. A file absent at that SHA yields zero names, not an error. This ensures spec-blind independence: a fix run never sees names of tests the implement step added.

5. **Round 4.3–4.6 now live in `prompts/test-cleanup-reference.md`.** Read by path from the command doc (no inline copy). The reference doc carries a short **Caller contract** at the top: the inputs the caller supplies and the outputs it produces. `commands/implement-with-haiku.md` replaces 4.3–4.6 with a pointer section and keeps the implement-specific tail (the `round4.md` evidence lines and the `DONE round4` ledger row) under `### 4.6a Record Round 4 evidence`, placed before `## Final check`.

6. **Measurement: per-run hygiene counts.** Every run records `test-hygiene.json` with `round2_hygiene_hits`, `round4_hygiene_hits`, `overlap_candidates`, `overlap_none`, `overlap_unreported`, `round4_deleted`, `round4_relocated`, `layout_names_given` (bool), and `step` (`implement`/`fix`). On the "Cleanup commit already landed" resume path, fields not re-produced are written as `null` (never zero) to distinguish resumed from clean runs. In a flow, `FLOW_DIR/test-hygiene-<STEP>.json` is a sanctioned FLOW_DIR artifact (same precedent as `units/<STEP>/`): the orchestrator writes it with a second `test-cleanup-check.py hygiene-json --out "$FLOW_DIR/test-hygiene-<STEP>.json"` call (no `cp`; a failure prints a warning rather than being hidden). The output paths of `hygiene-json`, `layout-evidence` and `overlaps` share one confinement rule: inside the repo toplevel, `FLOW_DIR` (or the `--flow-dir` given), or the system temp dir where the run's scratch lives. A run that skips the Round 2 or Round 4 scan passes `--skip-round2` / `--skip-round4`, so stale evidence from an earlier invocation reads as `null`. Per-run files will answer a future question on whether a Round 2 rename gate (Q1 A) or a shortened Round 4 (D2 A) earns its cost.

7. **Operator note:** run `/setup-local` after pulling so the new `~/.claude/prompts/test-cleanup-reference.md` symlink exists.

## Amendment (2026-11-12): tests are a Round 2 deliverable; enforced at plan time and before Round 1 (#468)

Tests are written by the Round 2 spec-blind author (ADR-0019 2026-11-12 amendment). Dated clarification (2026-11-12): from this date, tests are written by the Round 2 spec-blind author, not by Round 1 implementers. This section is the record of that change.

- **Round 1 implementers never write tests.** They do not write tests in the `implement` step or the `fix` step.
- **Plans carry test intent in "Tests (written spec-blind in Round 2)" as spec statements,** with no red-first requirement. Spec statements hold the expected values and exact strings to assert, never a red-on-base check. A non-empty Tests section forces Round 2 to run (the Round sizing override).
- **Enforcement happens in two places,** both on `anti-cheat-scan.py`'s `is_test_path`:
  - `/expert-plan` Step 6: runs `plan-test-paths.py plan` after synthesis, with one bounded synthesis repair on a hit, then fail.
  - `/implement-with-haiku` Step 3 (preflight): runs `plan-test-paths.py units` before Round 1, over the finalized `units.json` in the run's own record directory.
- **The scan's behaviour is unchanged.** Rule A is the red-first ordering rule that this amendment replaces: within a unit, a spec-blind test was committed before the unit's implementation and had to fail on the base first. That ordering was expressible under rule A. It is no longer expressible, because tests now belong to Round 2 and carry no red-first requirement.
- **The D1 limitation: a planned change that breaks an existing test has no automatic owner.** The fix loop stops with `planned-change-breaks-test` instead of reverting, and the human takes over.
  - Two related shapes also stop before Round 1 for the same reason:
    - **Test-only plan.** If no non-test Round 1 work remains once test requirements are set aside, stop with `test-only-plan: no Round 1 work; tests are a Round 2 deliverable`. Do not invent a unit to satisfy `MIN_UNITS`. (Superseded 2026-11-23, #526: this stop is no longer emitted. See the 2026-11-23 amendment at the end of this ADR.)
    - **Existing-test edit.** If a plan step or a review action-plan item (fix step) requires changing an existing test's assertion or removing a test, which Round 1 may not do and Round 2 cannot do, stop with `existing-test-edit: <step or finding id> <path>`. A finding that asks for a *new* test is not a stop; it goes to Round 2 through the plan text. (For the `fix` step, this bullet is amended 2026-11-17: see the amendment at the end of this ADR. The `implement` step still stops as written here.)
- **The fix-loop early exit.** When the only fix is a test edit, the loop stops at `planned-change-breaks-test`, detected from the implementer's `STAGED: no NEEDS_TEST_UPDATE: <path>` trailer. This is a loop-shape change in #380's area.
- **The divergent `_is_test_path` in `scripts/test-cleanup-check.py:1117`.** It is deliberately not unified. It also matches `test/` directories, `_spec.` and case-insensitive names. If it ever is unified, it must move toward the anti-cheat predicate, not away from it.
- **Collisions.** #458 edits Round 2/4 prose in the same file. #456 / #484-#489 are the v2 driver (ADR-0026 Proposed). The driver's Layer 3 must carry both the plan-time and pre-Round-1 checks and the new failure reasons (`plan-test-paths`, `test-path-in-units`, `test-only-plan`, `existing-test-edit`, `planned-change-breaks-test`).

## Amendment (2026-11-17): fix-step existing-test edits are set aside and applied only with per-item human approval (#497)

The 2026-11-12 existing-test-edit bullet (above) originally read, for the `implement` step: "stands for the `implement` step, and its stop is unchanged." That is superseded by #511 (2026-11-20, see the ADR-0023 amendment of the same date): the `implement` step no longer stops on plain test edits and removals. It sets them aside and applies them before Round 1 only after a human approves each exact change, as described in the "Implement step" bullet below. For the `fix` step the 2026-11-12 bullet is amended as follows.

- **Scope.** The 2026-11-12 bullet applies in full to the `implement` step (superseded by #511: the implement step now sets aside test-edit items and applies them only with per-item human approval, before Round 1), and to a fix run with no Round 1 work left. In a fix run that still has ordinary Round 1 work, a test-edit item no longer stops the step. The 2026-11-12 test-only-plan stop does not apply to the `fix` step: a fix run with no Round 1 work left stops with `existing-test-edit` instead.
- **Set aside.** In the `fix` step, a test-edit item is set aside in `TEST_EDIT_ITEMS`. The item is classified as an edit (an assertion change) or a removal (a test or test file deleted). A coupled item, one that also changes non-test code, is set aside whole. Its code half is withheld from the units, it is never asked about, and it is reported `OUTSTANDING` with `test-edit-coupled`.
- **Ask.** Each pure edit item gets one in-step Ask, before Round 1, showing the finding id, the path and the exact proposed diff. Options are `Decline — leave OUTSTANDING` and `Approve edit: <finding id> <path>`. Neither is marked recommended, and a missing or unmappable answer counts as declined.
- **Approval commit.** Approved patches are applied unchanged in one `test:` commit after Round 4 (or where Round 4 would have run) and before the Final check. That commit is scanned alone with `--profile implement --allow-test-edit <path1> --allow-test-edit <path2> ...` (one flag per path), which suppresses `test-edit` for exactly those paths and nothing else. `test-removed` stays armed for the fix step. (#511 changes the implement step only: its approval commit lands before Round 1, not after Round 4, and approved removals are also passed to the single-commit scan through an exact-path `--allow-test-removal` flag, per the shared 4.7 procedure in `commands/implement-with-haiku.md`.) A patch that conflicts at apply time is skipped and reported `OUTSTANDING`, and so is a draft that fails `git apply --check` at draft time (`test-edit-apply-conflict`, with no question). The other approved patches still land, and each patch is applied by its own `git apply --3way` invocation. A scan failure, or a mismatch between the commit's name-status and the patches that applied, stops the step FAILED with `existing-test-edit`.
- **Outstanding.** Declined, coupled, removal and conflicting items are reported `OUTSTANDING` (superseded by #511: removals are now asked about in both implement and fix steps, with per-item `Approve removal:` or `Decline` options).
- **Unchanged rules.** Round 1 still never edits tests, and Round 2 still only writes new tests. The test-edit worker, which is the coordinator itself as in Round 4, is never a unit. The rule "never weaken behaviour to make an existing test pass" still holds.
- **Retry and resume.** Drafted patches, the ask counter and the approval commit persist under `FLOW_DIR/test-edits/`; a Retry reloads them, and Gate step 2 advances its scan base past a verified prior approval commit without ever receiving `--allow-test-edit` (ADR-0023 2026-11-17 amendment, (e)).
- **Residual.** The step's own one-commit scan with the exact-path allowlist is a step-level control that the receipt verifier does not re-run (ADR-0023 2026-11-17 amendment, (c)). Weakening inside an approved file is caught only by the human's view of the diff and by later review. It is not a mechanical check. An assertion-count or hunk-binding check is deferred (Vera's residual).
- **Parity (#530), partial.** The implement and fix steps share one approval-commit procedure (section 4.7 of `commands/implement-with-haiku.md`), so there is one copy of the scan and commit semantics. Parity is not complete: the two steps still differ, and each difference is listed in that section's "Differences between the steps" table with the reason it exists:
  - *Timing.* Implement applies before Round 1; fix applies after Round 4. Reason: implement's Round 1 must run on the approved tests, and fix's Round 1 work is unaffected by approvals.
  - *Apply method.* Fix applies each patch with `git apply --3way`; implement applies without `--3way`. Reason: fix patches are drafted against a tree that earlier fix commits may have moved; implement patches are drafted against the step's own start tree.
  - *Live re-verify and parent invariant.* Only implement checks that HEAD equals `START_SHA` and that the approval commit's first parent equals it. Reason: only implement commits at a known `START_SHA`; fix's base is advanced past earlier commits.
  - *Answers-file name and blob check.* Implement answers are `answers/implement-<SEQ>.json` and the verifier checks their blob ids; fix answers are `answers/fix-<SEQ>.json`. Reason: each step writes its own ledger header (see 2026-11-20 (d)).
  - *No-Round-1-work stop.* Historical (removed by #526, see the 2026-11-23 amendment): implement stopped with `test-only-plan` when a plan had no non-test work, while fix stopped with `existing-test-edit` (per the 2026-11-17 scope bullet). This difference was kept until #526 resolved it; implement now runs a zero-unit Round 2 instead.

  Delivered by #526 (the last row; see the 2026-11-23 amendment): the implement step no longer stops on a test-only plan and runs a zero-unit Round 2 instead. The other rows are kept on the reasons given. `tests/test_implement_fix_hatch_parity.py` fails on a second copy of the procedure or on any difference row not in the table.
- **Implement step.** Superseded by #511: the implement step now sets aside test-edit and removal items (classified as edits or whole-file removals). They are put to the human in one batched `Test changes` ask with one question per item, and the options are `Decline`, `Approve edit: <id> <path> <post-image blob>` (edits) or `Approve removal: <id> <path> <pre-image blob>` (removals). The approved changes land in one scanned approval commit before Round 1, not after Round 4. The implement step stops with `existing-test-edit` only for coupled items and other hard cases. Plan-time test edits are still a plan defect for re-planning. Superseded wording (2026-11-17, quoted for history): "the implement step now sets aside test-edit and removal items ... applies them before Round 1 only with per-item human approval, and stops with `existing-test-edit` only for coupled items and other hard cases." The approval path described above (batched ask, exact-change options, commit before Round 1) is the #511 change and is the operative text.

## Amendment (2026-11-17, #498): empty suites after cleanup deletion; workspace coverage at Phase 1

- **Empty suites.** `prompts/test-cleanup-reference.md` section 4.4 now carries the empty-suite rule: a provably empty `describe` suite, an emptied JS test file, an empty `Test*` class (pytest), or a `_test.go` file with no test function (Go). The read-only `test-cleanup-check.py empty-suites` gate detects them, and the check runs before the post-deletion re-scan.
- **Removal is model-executed, by content.** The model removes each `remove` block by its echoed text, not by line number, and re-runs the gate in a loop of at most 3 rounds. A `stop` finding, or a loop still not clean after 3 rounds, rolls the run back. Only JS suites are removed, and only JS files are deleted, and only when nothing imports them.
- **pytest and Go are report-only.** Their findings are hygiene reports, not gate fixes, and are never removed or deleted.
- **Phase 1 coverage key.** `framework.uncovered_workspaces` is a new required key, additive under `schema_version: 1`. It lists the analysed-test workspaces that the suggested command does not cover. Detection is static, and the entry says `cannot determine:` where coverage cannot be known without running repository code.
- **Operator note:** run `/setup-local` after pulling so `~/.claude/scripts/test-cleanup-check.py` and its new `empty-suites` subcommand resolve. The Phase 2 precondition refuses without them.

## Amendment (2026-11-23): zero-unit runs for test-only plans (#526)

This amendment supersedes the 2026-11-12 "Test-only plan" stop bullet (above). A plan whose only work is tests no longer stops before Round 1. It runs a **zero-unit** run instead.

- **Run shape.** The plan split records `SPLIT_BASIS: zero-units` and `UNITS: 0`. The Round 1 ledger row is `SKIPPED round1 no-round1-units`. Round 2 then writes the plan's tests.
- **Typed stops.** A zero-unit run stops with `zero-unit-plan-incomplete` when its plan is incomplete, with one of two reasons: `zero-unit-plan-incomplete: no Round 2 tests` (the Round 2 Tests section is empty), or `zero-unit-plan-incomplete: no Targets` (no `Targets:` files are declared).
- **Do not invent a unit.** The 2026-11-12 rule survives. A zero-unit run never creates a unit to satisfy `MIN_UNITS`.
- **Targets stand in for IMPL_FILES.** In a zero-unit run the plan's declared files replace the implementation-file list:
  - *implement:* the plan's `Targets:` line.
  - *fix:* the non-test `file:line` anchors of the new-test items.
  Spec-blind exclusion, the Part C reference and mutation checks, the sweeps and the test-path fence all keep their meaning on these files.
- **Fix-loop verdict.** In 4.0a, a `test-correct` verdict in a zero-unit run is not passed to the Haiku fix loop. It is recorded as `test-correct-zero-unit`, stays committed red, and is reported `OUTSTANDING` on an otherwise OK receipt. Gate 6 tolerates it only in a zero-unit run.
- **Scope of item b.** The `existing-test-edit` stop still applies to plans whose only work is approved test edits or removals. Completing edit-only plans is a follow-up ticket.
- **Non-empty Round 2.** A zero-unit run needs a non-empty Round 2 Tests section. In the `fix` step it needs at least one new-test item instead.
- **All items declined.** A zero-unit run in which every Test changes item is declined still reports OK, with each item `OUTSTANDING`, as in #511.
- **Parity.** The "No Round 1 work left" difference row in the parity table is closed by this amendment. `test-only-plan` is a legacy code that is never emitted.
- **Fleet evidence.** The deterministic fleet contract test is the merge gate. One recorded fleet run is required evidence. If fleet is not runnable at ship, record `OUTSTANDING: fleet-run (fleet-not-runnable: #<blocking ticket>)` as an item instead.

## Amendment (2026-11-30): the flow3 judge may apply a non-weakening spec-test edit unattended

This ADR reserves "the spec was wrong" for a human. The flow3 driver (`scripts/flow3/steps/implement.py`) diverges from that in one narrow case, recorded here so the divergence is visible from the ADR:

- **What diverges.** When a red spec-test measurement is judged `test_wrong` and the judge self-reports `edit_weakens: false`, the judge's edit is applied without a human, and recorded in the stage's `test_edits` and the journal.
- **What does not.** A weakening edit, and any `spec_wrong` verdict, still go to a human card. This is not governed by `questions.trust` (PROGRESS decisions 47 and 48), so it also applies at `low`.
- **Caveat.** The `edit_weakens` flag is the judge's own report. The merge gate lists the recorded edits so a human can overrule them there.

## Amendment (2026-12): instrumentation and benchmark protocol for /implement-with-haiku optimization (#596)

Phase 1 adds telemetry instrumentation and a benchmark protocol to measure the effect of optimization changes on the `/implement-with-haiku` command. This amendment records the stage markers, affirms no changes to the ledger structure, and specifies the measurement protocol.

**Stage markers.** New `stage-begin`/`stage-end` telemetry markers are added for fan-out and Round 4 timing, reversing [#160](https://github.com/stephenkiers/claude-helpers/issues/160)'s deliberate omission. The stage names are: `plan-sizing`, `round1-join`, `integration-gate`, `fanout`, `round2-apply`, `round3-followup`, `round4-closure`, `judge-sonnet`, `judge-opus`, `round4-cleanup`, `final-check`. These markers enable per-phase measurement of elapsed time and resource usage. No ledger stage ID, STEP_ID, or round order is changed by this amendment; the ledger structure remains stable (the ledger's `integration-gate` and `round1-join` rows remain and continue to record as before).

**Overlap-safe stage state.** To support overlapping stages that run concurrently, telemetry state now stores open stages in a uuid4-keyed map per command entry, rather than a single set of `stage_id`/`stage`/`stage_began_at` fields. The old single-field format remains readable for backward compatibility and is treated as a single map entry. `stage-end --stage-id <id>` closes exactly that stage by key; `stage-end --stage <name>` without `--stage-id` matches by name and closes the most-recently-begun (LIFO) among matches, leaving other open stages intact.

**Benchmark protocol.** The measurement protocol runs in two phases: Phase 1 (this change) adds instrumentation; Phase 2 builds and runs benchmarks on proposals qualifying after the Phase 1 merge. Phase 1 baseline and candidates are established as follows: (a) the human records `base_sha` and `plan_sha256` in a `fixture.json`, along with `expected_units` and `target_config`; (b) proposals list threshold requirements and stages to measure; (c) two runs per side (before and after an optimization) are executed with `scripts/bench-implement.py run --tooling-sha <sha> --batch <before|after> --runs 2`; (d) thresholds are committed in `proposals.json` before measuring the baseline, and only proposals meeting their thresholds are built in Phase 2. Each run produces a JSON record with `tooling_sha`, `base_sha`, `fixture_version`, `started_at`, `ended_at`, `stages` (a dict mapping stage name to elapsed seconds), `units`, `job_count`, `load` (min/mean/max), `serial_test_loop_seconds`, and other metrics. Valid runs have `valid: true` and no entries in `invalid_reasons`.

**Unchanged.** The command's ledger contract (`/implement-with-haiku`'s recorded STEP_ID and round sequence), the pause checkpoint mechanics (`--pause`, `round1-join`), and the fix-loop contract all remain as defined in prior amendments to this ADR.

## Amendment (2026-12-28): a human answer releases a flow3 spec test to the fixer that asked (#624)

In flow3 a fixer may offer, in a question's `adds_files`, to edit one of the flow's own protected spec tests. Only a human
answer releases the file, for the unit that asked and for later attempts at the same findings. No other answer source can,
and paths protected by `flow.yaml` or always protected are never released. An answer that names no file is read by one small call, and
an unclear one is asked about once more; still unclear means no. Permission is for the approved change, not for the file: a judge call compares the
edit with the approval, and an edit that drops a check the human did not approve is put back, with the finding left
open at the merge gate. A check the human agreed to drop stays dropped, which keeps "the spec was wrong" a human ruling.
