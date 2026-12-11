# ADR-0023: /expert-flow — Lifecycle Orchestrator with a Question Relay

**Status:** Accepted (2026-10-09). Numbered 0023 because 0022 was taken by `/expert-spike` while
the flow proposal (which referred to itself as ADR-0022) was being spiked.

## Context

The lifecycle commands in this repo — `/expert-plan`, `/track-and-start`, `/implement-with-haiku`,
`/expert-review`, `/shipit`, `/merge-and-cleanup` — are each good enough that a ticket's golden
path is mostly typing the next command and answering the questions it asks. The expensive part is
no longer the work; it is the human sitting between the commands as a relay. Epic #245 asked for
one command that runs the chain end to end and only surfaces the questions.

Two constraints shaped the design, both verified by the Phase 0 spike (#246, findings in #260):

- **Subagents cannot ask.** The harness strips `AskUserQuestion` from subagents. Any command that
  runs as a child of an orchestrator loses its ability to ask the human — and every command in the
  chain asks something (planning checkpoints, review rulings, the merge-queue setup, force-push
  confirmations).
- **The orchestrator must survive `/compact`.** A run spans hours. Anything the orchestrator needs
  to continue must be on disk, not in the conversation.

The spike also settled the engine: **subagent-per-step** (harness 2.1.296), not an in-process
`Skill` chain or an external process. Its constraints are recorded in the proposal
(`docs/plans/expert-flow-proposal.md` §2): the concurrency cap of 20 includes the step agent, so a
step's own panel may spawn at most 19; a background child's completion notification re-invokes the
step, so steps must not poll; a newly created command is `Skill`-invocable only after a turn
boundary; and a resume must verify the answers file exists on disk before `SendMessage`.

## Decision

### 1. One orchestrator, eight steps, the existing commands unchanged in meaning

`commands/expert-flow.md` runs `plan → track → implement → review → fix → verify → ship → merge` by
spawning one `general-purpose` subagent per step with a one-line prompt: run this command in this
directory, you are inside a flow, follow `prompts/flow-reference.md`. The orchestrator is pinned to
`model: sonnet` (ADR-0004: it is coordination, not judgment); each step's command keeps its own
frontmatter model, with one exception: a single automatic Haiku-to-Sonnet escalation for implement/fix
shortfalls (see the 2026-10-16 amendment).

The orchestrator does no engineering work. Its `allowed-tools` grant read-only `git`/`gh`, `Write`
(for files under the flow directory and one marker file), `Task`, `SendMessage`, and
`AskUserQuestion`, plus the fixed-argv `deps ensure` and `checks` CLI entries added by the 2026-11-01 amendment. No `Edit`, no write-capable git (one human-gated exception, the Rebase option in
the gated Rebase amendment below), no `gh` mutation. Its `Write` grant is not
path-scoped; the intended scope is files under the flow directory and the one marker file (a
prompt-level rule, see Consequences). **Implement, fix, review, plan, ship and merge steps run restricted agents** (`flow-implement`, `flow-review`, `flow-plan`, `flow-ship`, `flow-merge`; hook wiring for `flow-ship`/`flow-merge` unprobed, including headless/fleet firing; see ADR-0008 2026-10-26, 2026-10-30, and 2026-11-03 amendments): they carry `tools:` restrictions and machine-enforced controls including model pins, tool omissions (no `Edit` on implement), Bash/Skill/push guards, and step-contract enforcement. The #318 answer (ask-block-confirmed force-push for step agents) is recorded in the ADR-0008 2026-10-30 amendment. **Other steps** (worktree, track, verify, the retro grader and auto-rebase worker) spawn `general-purpose` Task subagents and run with full capability (ADR-0008 2026-11-03 amendment). A step that fails produces a
hard stop with three options — Retry (capped at two attempts per step), Take over, Abort — and
nothing else, except that base-stale verify failures also offer a fourth, human-gated option, Rebase
(see the gated Rebase amendment below), and single-unit implement/fix shortfalls offer a fourth option, `Retry with sonnet`, for manual escalation (live; the automatic escalation path is dormant per the 2026-10-16 and 2026-10-25 amendments). `/expert-rebase` is suggested in the stop message when a step's receipt suggests it,
never invoked. This is the same stance ADR-0021 took for the merge queue: no auto-remediation,
because remediation is where an orchestrator starts making engineering decisions nobody reviewed.
There are five bounded exceptions: (1) the automatic base-stale Rebase (2026-10-14 amendment); (5) the one-shot Unknown-skill auto-retry (2026-11-04 amendment); (2) the single-unit implement/fix Sonnet escalation (manual `Retry with sonnet` live, automatic path dormant); (3) the bounded self-heal for check failures and Fix now (2026-10-29 amendment, #380); (4) the fleet heal (2026-11-02 amendment, #425), which runs in `fleet.py` outside any flow, never in this orchestrator. The rationale still holds, and the bounded heal does not violate it: the orchestrator never edits code. A step subagent does the edits, the result is mechanically scanned, and the human merge gate always stays.
A further addition is not a remediation of a failed step: a bounded, logged environment chore (the
dependency precondition) that runs before a step, as the 2026-11-01 amendment records.

### 2. The question relay: a file, a turn boundary, and a resume

Every converted command applies three blocks defined once in `prompts/flow-reference.md`:

- **Resolve FLOW_DIR** — `--flow <dir>` flag (for `/expert-plan` and `/stack-sync`, which can run
  where no ticket worktree exists), else the one-line marker `<worktree>/.claude/flow-run` the
  orchestrator writes after the track step, else not in a flow. The marker is what lets nested
  `Skill` invocations (`/merge-and-cleanup` → `/cleanup`, `/shipit` → `/stack-sync`) inherit the
  flow without the caller forwarding anything.
- **Ask** — at every `AskUserQuestion` site: when `FLOW_DIR` is empty, call the tool as written.
  When set, write `questions/<step>-<SEQ>.json` (the tool's input, verbatim, plus `step`,
  `command`, `context_path`), append an `<!-- awaiting-answers -->` marker to the receipt, close
  telemetry as `interrupted`, print `AWAITING ANSWERS`, and **end the turn**. The orchestrator asks
  the human in its own conversation, writes `answers/<step>-<SEQ>.json`, verifies it exists, and
  resumes the step with `SendMessage`. The step continues exactly as if the tool had returned.
- **Receipt** — `steps/<NN>-<step>.md`: the command's existing final summary, unchanged, plus a
  `Decision: OK | FAILED` and `ATTEMPT: <k>` trailer and the one or two `KEY: value` lines the orchestrator
  parses (`FINAL_PLAN_PATH`, `REVIEW_DIR` + `CONFIRMED` counts, `PR_URL`, `MERGED`); verified against on-disk artifacts — see §2.2.

**Behaviour-neutral outside a flow** is the invariant: every block starts by checking `FLOW_DIR`,
and with it empty the commands are byte-for-byte the same behaviour they had before. The relay
never adds a question and never picks a default. **For the plan checkpoint in a flow** (amendment
2026-10-15), silence-acceptance of a shown D or W item is the human's acceptance, not a default the
relay picks; `accepted-on-continue` is the human's explicit word, and the relay still never picks a
default for a Q on its own. It relays every question a command would ask
outside a flow, except the deliberately not relayed set below. `tests/test_flow_ask_sites.py`
enforces the shape: every line in a converted command that mentions `AskUserQuestion` must
reference the Ask block (or be an explicit negation such as "never relayed"), and every converted
command must reference `flow-reference.md`. The roster is the set of commands the flow can run.

Four kinds of decision point are deliberately **never relayed**: `/expert-review`'s needs-measurement
items (there is nothing to choose until a command has been run; they wait for `/verify-queue`),
`/cleanup`'s verify-queue `done|defer|ignore` batch (defaults to `defer`), `/implement-with-haiku`'s
`--pause` checkpoint (the flow never passes `--pause`), and decision points that became FAILED hard
stops in a flow. When a step fails, the flow does not turn the failed decision into a relayed
question; it stops under §1 with Retry / Take over / Abort (plus Rebase on base-stale verify failures, see the
gated Rebase amendment).

### 2.1 Receipt and marker lifecycle

- Receipts are **attempt-scoped**: each carries `ATTEMPT: <k>`, and the orchestrator reads the receipt
  for the attempt it dispatched. A retry writes a new attempt's receipt; earlier receipts stay on disk.
- An `<!-- awaiting-answers -->` marker is valid only while `state.json` status is `running` or
  `awaiting`. In any other status the marker is stale and is ignored. This stale rule governs the
  orchestrator's pending check only; it does not apply to verifier counting on a `step-end` receipt, which counts
  the markers that receipt carries (see the 2026-10-14 receipt-markers amendment).
- If several awaiting markers are present, the last one whose answers file is absent is the open
  question. Earlier markers are answered or stale.
- `AWAITING` is not a receipt `Decision` value. A waiting step is identified by its marker, not its receipt.
- The merge gate is the orchestrator's own question and is modeled in state: `gate_passed` records the
  answer and `step: merge-gate` marks where the flow sits. **`--resume` always re-asks the merge gate:**
  `gate_passed` is reset to `false` on every resume, so a human reviewing a resumed flow can re-confirm
  the merge decision. `auto_merge` is never restored from state; `--auto-merge` must be passed on each run.

### 2.2 Receipts are verified against artifacts, not trusted (amendment 2026-10-14, #276)

A receipt is a claim; disk and git are evidence. On `Decision: OK`, the orchestrator verifies the
step's on-disk artifacts with `scripts/flow-verify-receipt.py` before the step advances. The verifier
runs after validation rules 1–7 and before `live` is cleared or `PLAN_PATH` / `REVIEW_DIR` recorded,
so a rejected step leaves no poisoned state for `--resume`.

**Decision — A. Keep strict, record it:** The verifier rejects a plan step when any roster row (except `auditor` and `synthesis`) has a stand-in contribution (`## Decision` followed by `FAILED`), even though `/expert-plan` degrades gracefully on any single expert's absence. The rationale: #276 is about not trusting unverified work, so this stands closed on such evidence. Recovery cost: Retry (full plan re-run), Take over, or Abort. A future ruling (see #252 dogfooding) may relax this to a coverage-gap note if the cost proves real in practice.

**Decision — A. Document all three in the ADR:** Three verifier details are now recorded here:

1. **Identity floor (amendment 2026-10-21):** For plan and review steps, the verifier checks that `context.md` (plan) and `claude-action-plan.md` (review) mtime are >= a first-attempt identity floor minus 5 seconds. The floor is the timestamp of the newest `<STEP> begin` line in the flow's `log.md`, or `--since` if no `log.md` or `begin` line can be read. This floor's purpose is to reject an artifact from a prior flow or from before this step began in this flow, the same purpose the mtime rule served before. No base-drift gate is applied.

2. **Roster exemptions:** The plan verifier skips `auditor` and `synthesis` roster rows when checking for contributions; only seated experts' contributions are verified.

3. **Contribution filename fallback:** The verifier first looks for a contribution file named `<file_stem>-contribution.md` (where `file_stem` comes from the reviewer index), then falls back to `<kebab-cased expert name>-contribution.md` as a second candidate.

The checks per step:
- **plan**: session dir named by `FINAL_PLAN_PATH`'s invocation id; every `selected-experts.md` roster row (except `auditor` and `synthesis`) must have a contribution file with both properties: its last non-empty line is `<!-- contribution-end -->`, and it is not a stand-in (§2 Receipt defines stand-in as `## Decision` followed by `FAILED`). Context mtime must be >= identity floor - 5 seconds (amendment 2026-10-21). `FINAL_PLAN_PATH` must exist, and the session directory must contain `plan.md`. A current-attempt or marker-named question file (including a report-kind file) with no answers file fails closed: in the report-checkpoint branch with `plan checkpoint incomplete (question files without an answers file: <basenames>)`, and on the legacy path with the `unanswered:` suffix. A malformed or out-of-attempt question file also fails closed (`malformed:` / `out-of-attempt:`), even when enough other valid files satisfy the count (amendment 2026-10-21). A checkpoint ledger carrying D/W/Q handles without a validated report fails closed with the `ledger has D/W/Q handles` reason. (Verifier widening: 2026-10-19 amendment.)
- **review**: `REVIEW_DIR` contains `claude-action-plan.md`, `final-report.md`, `findings.json`, and ≥2 reviewer checkpoints (`*-pass1.md` or `*-pod.md`). Action plan mtime must be >= identity floor - 5 seconds (amendment 2026-10-21).
- **implement**: ≥1 new commit on the branch since the step began (base SHA recorded at spawn).
- **fix**: ≥1 new commit, with a carve-out: zero commits are accepted when `claude-action-plan.md` has no *Doing it* items. When a fix has nothing actionable, zero commits is correct.

A deviation also fails an OK receipt: `Deviation:` at line start, or `NOT dispatched` outside fenced code blocks, blockquotes and backtick spans. The reserved line `Deviation:` is never written by a step; a command that cannot run as documented writes `Decision: FAILED` and never substitutes its own procedure.

A missing artifact or deviation becomes a plain `FAILED` hard stop: `<step> artifacts missing (<what>)` or `receipt admits deviation`. The verifier lives in `scripts/flow-verify-receipt.py` (read-only, stdlib only, exit 0/1/2), and the orchestrator grants one `allowed-tools` entry to run it. No `PANEL:` line or `PLAN_SESSION_DIR:` key was added to the receipt grammar (Q3 in #276 proposal): the invocation id is derived from `FINAL_PLAN_PATH`'s basename, and the session dir is found by glob. No new required receipt keys.

`--review-effort 1` is rejected by `/expert-flow`: swarm effort writes no `findings.json`, which the review check (and `/expert-review`'s own receipt) requires.

**The strength stated plainly:** this catches honest drift and raises the cost of skipping. It does not prove a panel ran. Hand-written roster and contribution files with the sentinel would pass. It is not ADR-0008-style enforcement; a determined forger can work around it (the only defence for that is deployment controls outside this ADR). Stronger evidence (persona headers, a minimum size, `context.md` naming the issue URL) is deferred to future work.

Nested `Skill` and `Agent` spawning from step agents is available (spike #246 Q1) and the step prompt template now names the `Skill` tool, forbidding substitution of hand-written procedures.

### 3. State on disk, resumable, never auto-deleted

`~/.claude/flows/<repo-key>/<issue>-<slug>-<flow-id>/` holds `state.json` (issue, worktree, branch,
current step, status, attempts, plan path, review dir, PR, flags), `steps/`, `questions/`,
`answers/`, and a fixed-format `log.md`. `state.json` is the source of truth; the conversation is
a cache of it. `--resume` re-verifies from disk (worktree exists, last receipt) and **re-runs the
current step from its beginning** — a step subagent from an earlier session is gone, and an open
`awaiting-answers` marker is stale. Flow directories are never deleted by the command; `--list`
shows them.

### 4. The four epic-level decisions

Recorded here so the dogfooding phase (#252) argues with a decision, not a blank:

1. **Open-ended planning questions become free-text relays**, not a sidecar markdown exchange: one
   option labelled `Answer in your own words`, with the human's "Other" text passed through.
2. **The merge gate is human by default.** `--auto-merge` skips it per run and is never a stored
   default. The gate is the orchestrator's one own question; Hold leaves the flow paused at `merge`.
   `--auto-merge` trusts the plan and PR author; this ADR does not require enforcement of that trust.
3. **Epic v1 is sequential.** Ticket N+1 branches from main after N merges, because the flow already
   ends each ticket in `/merge-and-cleanup`; a stack buys nothing unless Hold is chosen. `--stack`
   is deferred until "Hold" is observed in practice (proposal §9 lists what it needs). Merges within
   an epic should be sequenced to avoid conflicts and ensure each ticket's work is stable before the
   next begins (see #320, #322 for overlap analysis).
   *(2026-10-26: parallel epic execution is a separate layer, `/expert-fleet`; see ADR-0025. `--epic` itself stays sequential.)*
4. **Verify, implement and fix run the minimum check.** The verify, implement and fix steps resolve
   `check_minimum` and run it if declared. If `check_minimum` is undeclared, they fall back to the
   full `commands.check`. A receipt that names the resolved full command is also accepted (a full pass
   satisfies a minimum request). Coverage, performance, and E2E remain `/expert-is-it-done`'s job after
   merge, where there is a merged diff to judge.

### 5. Epic mode piggybacks on `/expert-plan`

`--epic` runs the plan step with `--epic`, which makes `/expert-plan` mark `context.md` so
contributors (`prompts/plan-contribution-contract.md`) and the synthesizer
(`prompts/plan-synthesize-and-check.md`) emit a `## Sub-tickets` section — ordered, each with
title, 2–5 line scope, and `depends-on`. The human approves or edits it in one relayed question
(two edit rounds at most), sub-issues are created through `/track` with `Part of #<epic>` in the
body, and the single-ticket flow runs per sub-issue in a child flow directory. No new planning
machinery. The planning ADRs (0018, 0020) point here for `--flow` and `--epic` handling; the
flow-side behaviour is recorded in §2 and §5.

## Consequences

- **Epic mode is experimental** (shipped ahead of the #252 dogfooding gate). The proposal notes
  (#245 §9) that a sequential epic needs one complete relay cycle; if a ticket encounters >1 Take over,
  epic mode should defer until the relay's completeness is verified under #252 dogfooding.
- **Deterministic failures are still offered Retry.** The stop menu (§1) does not distinguish
  retryable from non-retryable failures, and it counts both toward the two-attempt cap. A
  step whose `Reason:` says it is deterministic and not retryable (the North Star preflight, #273:
  missing install or `gh` auth, empty snapshot) will fail identically on Retry; the reason text
  steers the human to Take over (fix the cause, then `--resume`) or `--allow-degraded`, which
  `/expert-flow` never forwards. Classifying failures as non-retryable in the menu itself is left
  open.
- One command, one conversation, and every human decision still made by the human. The cost of
  that is a strict discipline in the converted commands (end the turn, never guess), which the
  lint enforces structurally and the dogfooding (#252) must verify behaviourally.
- `tests/test_flow_ask_sites.py` makes adding a new `AskUserQuestion` to any rostered command a
  deliberate act: the line has to say how it relays. That is the point.
- `/track-and-start`'s existing-issue pivot lives in the command doc, not the `track plan` CLI
  (#262). The track step uses the doc path (`--issue N --plan-file P`); closing #262 would let the
  orchestrator call the CLI directly, and nothing in this ADR depends on which it is.
- The orchestrator's `Write` is not path-scoped (the same residual noted for panel agents in
  `CLAUDE.md`); "writes only under `FLOW_DIR` and the marker" is a prompt-level rule. The real
  control is the absence of `Edit` and write-capable git, bar the one human-gated Rebase in the gated
  Rebase amendment.
- Step agents run with full capability (§1). No machine-enforced guardrail applies to them; ADR-0008
  was considered and deferred for expert-flow.
- **Telemetry correlation (expected, to be confirmed in #252 dogfooding):** nested step-command
  telemetry lands under the long-lived `expert-flow` orchestrator record. ADR-0016 correlates
  telemetry only for sequential invocations, so this is a change to be checked, not assumed safe.
- **Open work touching the same orchestrator surfaces:** #179 (receipt-path safety) and #217 (checkpoint
  hygiene). The decision-relay completion check (decision points are asked and verified in
  `flow-verify-receipt.py --flow-dir`) shipped with the 2026-10-14 amendment.
- `/expert-implement-with-haiku-and-ship` is superseded; its CLAUDE.md entry is removed.

## Amendment: worktree-first invocation

The first dogfood runs kept the orchestrator in the main worktree for the whole flow, so the user's
session, its cwd, PR detection and metadata lived in `main` while the work happened in the ticket
worktree. `/expert-flow` is now worktree-first:

- A new first step `worktree` (receipt `steps/00-worktree.md`) runs
  `/track-and-start --issue <N> --worktree-only` in the main worktree. The receipt is
  orchestrator-written and verified against `git worktree list --porcelain` **before** anything is
  created at the reported path; only then are the flow marker and local-exclude line written (they
  moved here from the track step, which now only re-asserts the marker).
- A fresh single-ticket run started from main hands off after that step: state is
  `step: plan, status: paused`, event `handoff`, telemetry closed `interrupted`, and the orchestrator
  prints `cd <WORKTREE> && claude` then `/expert-flow <N>`. Run inside the worktree, a plain
  `/expert-flow <N>` with an existing flow behaves as `--resume <N>`, so no duplicate flow directory
  is created. (This behaviour is superseded in part by the 2026-10-15 amendment: a plain `/expert-flow <N>` asks the Existing-flow question; only the bare form in the hand-off state resumes silently.)
- Any invocation from main for a flow whose worktree exists prints the same hand-off and stops
  (`guard_block`); running from some other worktree is an error. Epic mode keeps running child flows
  from main with no hand-off.
- `plan` now runs in the ticket worktree; `track` (plan attach, reusing the worktree) and `merge`
  still run in the main worktree. `/cleanup` removes the worktree the orchestrator sits in, so after
  `merge` it runs no cwd-relative command and the done line adds `next: cd <MAIN_WORKTREE>`.

## Amendment (2026-10-13): gated Rebase on base-stale failures

The original §1 hard stop offered Retry / Take over / Abort and nothing else, and the orchestrator held
no write-capable git. In dogfooding, a `verify` failure caused only by a stale base (the receipt carries
`CHECK_CLASS: base-stale`) had no recovery path short of a hand-run `/expert-rebase`. This amendment
sanctions one narrow, human-gated git operation to close that gap.

- **Fourth option.** The hard stop menu gains **Rebase**, offered only when the failed step is `verify`
  and its receipt carries `CHECK_CLASS: base-stale`. It is not offered on stacked branches (the
  "Is-stacked" check in `prompts/worktree-reference.md`); there the stop prints the `/expert-rebase`
  suggestion instead.
- **Runs only after explicit human confirmation.** On confirmation, in the ticket worktree, the
  orchestrator runs `git fetch origin` and then `git rebase origin/<default branch>`. It does not push;
  the ship step pushes. A clean rebase is logged as `rebased` and verify re-runs through the normal loop.
  On conflicts the orchestrator runs `git rebase --abort`, prints the `/expert-rebase` hand-off line,
  and takes the Take over outcome. It never resolves conflicts.
- **Narrowed grants.** The git grants for this purpose are the exact forms `Bash(git fetch origin)`,
  `Bash(git rebase origin/main)`, `Bash(git rebase origin/master)`, and `Bash(git rebase --abort)` (the
  last used only to back out a conflicted rebase). The command's `allowed-tools` carries only these
  forms in place of the broader `Bash(git fetch:*)` and `Bash(git rebase:*)`. A repo whose default branch
  is neither `main` nor `master` gets a permission prompt for the rebase. Any remaining glob grant (such
  as `Bash(grep:*)` or `Bash(jq:*)`) is prompt-scoped beyond its literal prefix: the grant does not
  restrict the arguments a command is given.
- **Rationale.** The orchestrator already holds unscoped `Write` and `Task`, so the gap was never a
  capability the flow lacked; it was the missing record of what the orchestrator is allowed to do with
  git. The "orchestrator does not mutate git" stance in §1 and the Consequences now has one explicit
  exception: this human-gated, mechanical rebase. Conflict resolution, automatic rebase retries, and any
  push remain out of scope and need a human decision.

## Amendment (2026-10-14): base-stale Rebase is automatic, with an `/expert-rebase` worker fallback

The gated Rebase amendment above made the human click Rebase at every base-stale `verify` stop. In
dogfooding (#1777), main moved again before the human could act and verify stopped a second time; the
human was being used as a retry button for a mechanical operation. This amendment supersedes the
"explicit human confirmation" and "conflicts are never resolved" parts of that amendment.

- **Automatic, not offered.** On a `verify` failure with `CHECK_CLASS: base-stale` (not stacked,
  `failures[verify] < 2`), the orchestrator runs the same `git fetch origin` + `git rebase
  origin/<default branch>` without asking. Clean: log `rebased` and re-run verify.
- **Worker on conflict.** The orchestrator aborts the rebase and spawns one `general-purpose` Task
  subagent that follows `/expert-rebase` with overrides: no push, no questions, apply panel consensus,
  and abort with `NEEDS_HUMAN` on disagreement or intent-dependent conflicts. The orchestrator itself
  still never resolves a conflict and holds no new git grants; the worker is a Task subagent like
  every other step agent. `NEEDS_HUMAN`, a failed post-check, or an unreachable worker falls through to
  the ordinary Retry / Take over / Abort menu.
- **Still out of scope.** Pushing (ship pushes; `/shipit` owns the confirmed force-push after a
  stale-base rebase), stacked branches (stop prints the `/expert-rebase` suggestion), and any
  remediation of a non-base-stale failure.
- **Bounded.** The two-attempt cap per step is unchanged, so a base that keeps moving ends at a human
  stop rather than a loop.

## Amendment (2026-10-13): Start fresh deletes the old flow's worktree

Before this amendment, a plain `/expert-flow <N>` that found an existing flow offered Resume, Start fresh,
and Abort, and "Start fresh" only created a new flow directory and marked the old one abandoned. Its
worktree was left in place, so the new run's `worktree` step found two worktrees matching `<N>-` and could
not proceed. That was a dogfooding defect, not a design choice.

- **Start fresh deletes the old worktree.** The Start fresh option now names the old worktree, and it is
  the orchestrator's one sanctioned destructive action. It runs only after the human chose Start fresh,
  in this order: check the old worktree for uncommitted changes or unpushed commits (any found are listed,
  and a single `Delete worktree` question must be answered `Delete anyway`); delete it through the
  `/cleanup` helper's `cleanup plan` and `cleanup apply` (not a raw `git worktree remove`); create the
  new flow; then mark the old flow `abandoned`. A failed deletion is a hard stop with the existing flow
  untouched.
- **The abandon write does not bump `updated`.** The old flow's `state.json` is marked `abandoned` after
  the fresh run's is written, and leaving `updated` alone keeps the fresh run the newest flow, so the
  shared newest-flow lookup and a bare `--resume <N>` pick it.
- **Newest-flow lookup.** Every newest-flow selection (`--list`, `--resume <N>`, `--abandon <N>`,
  `--retro <N>`, and the Existing-flow check) uses one shared lookup: a `state.json` whose `updated` is
  not ISO-8601 is skipped with a stderr note, and the selection is `sort_by([.updated, .dir]) | last`, so
  ties break by directory name.
- **Rationale.** The orchestrator's rule that it never mutates git or the filesystem was always stated as
  having exactly one exception, the human-gated rebase. Deleting a worktree the human has asked to replace
  is a second, equally human-gated exception, and it goes through the existing `/cleanup` helper so
  the deletion logic is not duplicated.

## Amendment (2026-10-14): more human in the loop — context-carrying relay, full checkpoint relay, step gates

**Problem.** In practice the flow asked far fewer questions than the same commands run by hand, and the
ones it did ask arrived as a bare option list with a `skim:` pointer. Three causes, all observed in
`~/.claude/flows/`: plan steps dropped checkpoint batches after the first or adopted the recommended
defaults ("Q5 to Q7 were not asked"); open-ended planning themes never became free-text asks; and the
orchestrator relayed the stripped `questions[]` payload only, so the human decided without the decision
brief, the round-up, or the action plan they would have read in chat. Nothing enforced any of it: the
verifier and the fidelity audit checked that artifacts existed, not that the human had been consulted.

**Decision.**

- **Question files carry their context.** The Ask block adds a top-level `summary` (markdown the
  human reads before the questions) and a per-question `brief`. The orchestrator prints `summary`
  verbatim, then each `brief` under its question id, *before* the mandatory `AskUserQuestion` call;
  a file with neither is printed as its whole `context_path` file. Both fields are required for
  `/expert-plan`'s checkpoint (ticket refresher, North Star line, expert round-up; each `#### Q[n]`
  brief verbatim) and `/expert-review`'s rulings (triage digest; each *Needs you* block verbatim).
  The pointer-not-content rule for `context_path` still holds; the content now has its own fields.
- **Every checkpoint question is asked.** In a flow, `/expert-plan` relays every `#### Q[n]` brief across
  successive question files, each open-ended brief as its own free-text Ask; `/expert-review`
  relays every *Needs you* item. Adopting a default, dropping a later batch, or skipping the checkpoint
  for a "reduced" run is `Decision: FAILED` (`reduced run: checkpoint questions dropped` /
  `rulings dropped`). `flow-verify-receipt.py` enforces it from disk (`--flow-dir`): the briefs in
  `decisions.md` against the questions in `questions/plan-*.json` (`plan checkpoint incomplete`), the
  *Needs you* items against `questions/review-*.json` (`review rulings incomplete`); `decisions.md` is
  now a required plan artifact. The verifier is the sole owner of these counts. The fidelity auditor judges evidence quality and receipt wording for reduced runs. **Amendment 2026-10-15:** for the plan step
  with a report-kind checkpoint, the completeness rule is refined — see the amendment below. This rule
  applies to `/expert-review` Needs-you relay without change.
  Standalone `/expert-plan` outside a flow still applies the rule above.
- **Step gates.** After `plan`, `implement`, `review`, `fix`, and `verify` close `OK`, the orchestrator
  prints what the step produced; when the relay already printed the step's `summary`, the gate prints
  only the delta (for `plan`, the checkpoint results and decision index plus the head of the plan; for
  `review`, the action-plan header, *Doing it*, and *Deferred*), and whatever it prints is also written
  to `${FLOW_DIR}/gates/<NN>-<STEP>.md`; for other steps, it prints the receipt and `git log` of new
  commits, or the check result. Then it asks **Continue / Pause / Abort** (header `Step gate`). Continue
  is recorded in `state.json` `gates[<step>]` and is never re-asked; Pause leaves the flow `paused` at
  the completed step and `--resume` re-asks the gate (resume rule 2); free text is a Pause whose note is
  stored as `gate_note` and printed back on resume. #277's prose-ingestion work will extend the same
  anchor rule to the gate: a reply that plainly names Continue or Abort maps to that option, anything
  else stays a Pause with a note. `--no-gates` skips them for one run and, like `--auto-merge`, is never
  restored on resume. The gates are the orchestrator's own decision points, like the merge gate, so §2's
  rule stands: the *relay* never adds a question; the orchestrator does, at fixed points, on its own
  authority. This amendment supersedes "the orchestrator's one own question" in §2.1 and §4 (the
  orchestrator now has six fixed decision points: five step gates + the merge gate) and the §3 rule that
  `--resume` always re-runs the current step (a flow paused at a gate re-asks the gate; resume rule 2).

**Consequences.** A flow now stops after every substantive step and at every decision the commands
raise, with the material to decide on in the conversation; a human who changes nothing still reads
everything. Runs take more wall-clock turns; `--no-gates` is the per-run opt-out, and relayed
questions can never be opted out of. A plan or review that reaches the human with fewer questions
than it raised is a failed step, not a quiet default.

## Amendment (2026-10-14): receipt markers survive finalization

**Problem.** The 2026-10-14 checkpoint-relay amendment's verifier counts marker-named question files to enforce that every checkpoint question was relayed (§2's "every checkpoint question is asked" — **note:** this rule is superseded for report-kind plan checkpoints by amendment 2026-10-15, which uses the new completeness rule). But seven prose sites in five command docs and flow-reference told step agents to drop the markers on finalization, and flow-reference listed "`Decision:` together with an awaiting marker" as a forbidden trailer shape. The result was a plan step failing after all questions were answered, with the verifier reporting `plan checkpoint incomplete (briefs: 10, asked: 0)`.

**Decision.**

1. `<!-- awaiting-answers: … -->` and `<!-- reused-answers: … -->` markers stay on `OK` and `FAILED` receipts. They are this attempt's relay record. The receipt is stubbed per attempt (Attempt scope in Lifecycle), so markers are attempt-scoped.
2. The "`Decision:` together with an awaiting marker" forbidden shape is deleted.
3. The verifier counts a marker only when `answers/<STEP>-<SEQ>.json` exists. A marker without its answers file is a failed step with `unanswered: <basenames>`. In the report-checkpoint branch the same case fails with the marker-files reason (see the 2026-10-19 amendment).
4. **Superseded by the 2026-10-21 amendment (#310).** ~~Disk globbing is not a counting source. A receipt with zero markers fails closed when briefs or needs-you items exist, even when answered question files exist on disk. A zero-brief, zero-item checkpoint with zero markers passes.~~
5. Resume rule 5 re-asks only from receipts without `<!-- step-end -->`.

**Clarification.** This amendment clarifies §2.1 ("Earlier markers are answered or stale") and makes the 2026-10-14 amendment's "against the questions in `questions/plan-*.json`" precise: it means the questions in the files named by answered markers.

**Trust assumption.** The verifier trusts agent-authored receipt markers: it counts what the step agent wrote, and it cannot independently confirm that a marker was written. A dropped marker is therefore a known failure mode. If every question was answered but the agent drops the markers on finalization, the step hard-fails with `, receipt carries no plan-* markers` (or `, receipt carries no review-* markers` for a review step), which reads as a relay problem when the relay actually succeeded. An `answers/<STEP>-<SEQ>.json` fallback (orchestrator-owned evidence that a question was asked and answered, independent of the receipt) is the follow-up if recurrence is seen. That follow-up is tracked in #308.

**Substitution probe (2026-10-15).** A throwaway command doc `zz-probe-303.md` containing `$0`, `$1`, `$2`, `${0}`, `${1}`, `${2}`, `$(1)`, `$ARGUMENTS[0]`, `$ARGUMENTS[1]` and `$ARGUMENTS`, each wrapped as `name=[token]`, was invoked via the Skill tool with `args: "alpha beta"`. The expanded body was:

```
bare0=[alpha]  bare1=[beta]  bare2=[$2]
braced0=[${0}]  braced1=[${1}]  braced2=[${2}]
cmdsub1=[$(1)]
argsidx0=[alpha]  argsidx1=[beta]  args=[alpha beta]
```

So: numbering is 0-based; a bare token with no matching argument stays literal; the braced `${N}` and `$(1)` forms survive unsubstituted; `$ARGUMENTS`, `$ARGUMENTS[N]` and bare `$N` are substituted. The probe file was deleted afterward. Note that `$ARGUMENTS[N]` is also substituted, so it is as unsafe as a bare token in places where the literal text is wanted. The probe ran through the Skill tool, not a user-typed slash command; the harness uses the same expansion for both, but that was not separately probed.

**Substitution re-probe (2026-10-17).** A follow-up probe via the Skill tool re-tested the awk field form with the command `commands/handoff-resume.md` (which contains `awk '{print $(2)}'`), invoked with args `"alpha beta gamma delta"` (4 arguments). The expanded awk field reference `$(2)` was substituted to `gamma` (the third argument, 0-based indexing), resulting in `{print gamma}`. With the single argument `"alpha"`, the out-of-range reference `$(2)` stayed literal. The form `$(3)` was not probed. This contradicts the 2026-10-15 claim that "`$(N)` follows the same rule" as the unsubstituted `$(1)`: the 2026-10-15 result (`$(1)` unsubstituted with two arguments) does not generalize. With four arguments, `$(2)` **is substituted**, so `$(N)` for N >= 2 is not a safe awk form and should be avoided. The earlier `$(1)` result remains unexplained and unreproduced with four arguments, suggesting the probe was incomplete. The five live awk sites that used `$(1)`/`$(2)` (in `commands/handoff-resume.md`, `commands/expert-rebase.md` and `commands/stack-sync.md`) were exposed to substitution when invoked with 3+ arguments; all were replaced in the same PR with `cut`, `grep`, `git diff` and `python3` forms, and `tests/test_command_doc_shell_conventions.py` now fails on any `$(N)` token in `commands/*.md`.

**Consequences.** An agent that drops markers still hard-fails, now with an error that says why (`, receipt carries no plan-* markers` or `, receipt carries no review-* markers`). If that keeps happening, a robustness upgrade (an `attempt` field plus disk-only counting scoped to the attempt) becomes the fix.

## Amendment (2026-10-19): fidelity audit owns judgment only, verifier owns counts (#318)

**Problem.** The fidelity auditor re-resolved receipt marker paths against the plan-session directory instead of `FLOW_DIR`, contradicting the verifier's count on #293 even though every question and answers file existed in the right place.

**Decision.**

- **Ownership.** Rule 8's verifier (`flow-verify-receipt.py --flow-dir`) is the sole owner of every mechanical checkpoint fact: question counts, answers-file existence, dispositions, excerpts, ledger and reaction completeness, contributions, and artifact existence. The auditor's `plan:` and `review:` checklists are judgment-and-wording only: does the evidence show no protest, are excerpts substantive, did anyone push back twice, and does wording admit a reduced run. Receipt marker paths are relative to `FLOW_DIR`; the auditor is handed absolute `<FLOW_DIR>/…` evidence paths.
- **Verifier widening.** The verifier now also checks artifact existence: `FINAL_PLAN_PATH` must exist, the plan session directory must contain `plan.md`, a marker-named question with no answers file or an unreadable one fails closed (`plan checkpoint incomplete (marker files without a readable answered report: …)`), a checkpoint ledger carrying D/W/Q handles without a validated report fails closed, and an unreadable marker fails closed with the marker-files reason in the report branch and with the legacy `unreadable: <basenames>` suffix otherwise (an unreadable answers file for a report question also fails closed with the marker-files reason). This widening is what makes the verifier the sole owner of artifact existence.
- **Rejected.** Ticket proposal 3 (contradiction → `unavailable` reason code) — moot under this decision; a `RELAY:` stdout line — avoids a new contract that #310 and #308 will rework (they will rework the marker logic); audit re-run budget — moot, because the re-run existed to let the auditor recover from a mechanical miscount, and counts are now the verifier's alone, so there is nothing for the auditor to re-run. Each stands.

**Consequences.** The auditor can never diagnose a mechanical shortfall — that job moved wholly to the verifier. The auditor can only read the checkpoint's evidence files from their absolute FLOW_DIR paths, judge the quality of the excerpts it finds, and flag suspect wording. Coverage is verifier-resolution tests (split-location fixtures: answers in FLOW_DIR, decoys in the session directory) plus prompt pins that hold the auditor's `plan:` and `review:` checklists to judgment and wording.

**Related.** #310 and #308 will rework the marker logic this amendment depends on; the marker-resolution and fail-closed rules above should be re-checked when those land.

## Amendment (2026-10-15): bare /expert-flow in the ticket worktree (#302)

**Problem.** A ticket worktree created by `/track-and-start --worktree-only` or a completed hand-off requires the user to re-type `/expert-flow <N>` or copy `--resume <flow-dir>`. A bare `cd <worktree> && claude "/expert-flow"` should "just work".

**Decision.**

- **The bare form** takes no issue number and no other flags (`--resume`, `--abandon`, `--plan-effort`, etc.) — it is only meaningful inside a ticket worktree. An invocation with flags but no issue rejects with `(a bare /expert-flow takes no flags)`.
- **Detection order** (inside the ticket worktree):
  1. If the worktree holds a valid marker (`<HERE>/.claude/flow-run`) pointing to a flow under `FLOWS_ROOT` with matching `state.issue == worktree basename's leading digits`, continue with that flow.
  2. Otherwise, if there is no marker but `<HERE>/.claude/github-cache.json` exists, require its `.branch` to be non-empty and equal to the current branch (a parallel restatement of the `trusted_github_cache` rule in the command doc, not a shared implementation), `.issue.number` all digits, `.issue.number == basename leading digits`, and `.issue.url == "https://github.com/<REPO>/issues/<N>"`. On all four matches, continue as plain `/expert-flow <N>` with a fresh run if no flow exists. The URL check prevents a local-plan ID from binding to a same-numbered GitHub issue.
  3. Otherwise, ask the free-text "Which issue" question (Q7 below). Invalid input or no answer → `guard_block`, no flow started.
- **Silent resume predicate** (Q1): A bare run skips the "Resume?" question only when `state.json` has `step == "plan"`, `status == "paused"`, `live == null`, and `(.attempts.plan // 0) == 0` — the exact state the Hand-off writes. Any other `paused` or `awaiting` flow gets the "Existing-flow" question (Q3), which keeps Abort available in the worktree; Start fresh must be run from the main worktree, because its guard refuses to delete the worktree the session is in. Every other state keeps the existing Existing-flow question. This silent resume is a deliberate, narrowly scoped exception to Epic #290 principle 2 ("never adopted silently"): only the exact hand-off state, reached by a bare run in its own ticket worktree, resumes without a question.
- **Hand-off template**: Both "go into the worktree" sites (Main guard_block at step 0, and the post-track Hand-off) print the same one-line, shell-quoted command:
  ```
  ▶️ expert-flow #<ISSUE> — worktree ready: <WORKTREE>
     next:  cd <QUOTED_WORKTREE> && claude "/expert-flow"
  ```
  where `QUOTED_WORKTREE=$(printf '%q' "$WORKTREE")`. A `--from` run from Main instead prints the explicit form with the start point and plan-file preserved.
- **Trail line on silent resume of the hand-off flow** (Q3): The trail line prints on silent resume of the hand-off flow, and only then; the Existing-flow route prints nothing. It reads:
  ```
  ▶️ expert-flow #<N> — resuming flow <basename of NOARG_FLOW> at plan (hand-off).  Not this one? /expert-flow --abandon <N>, or /expert-flow <N> from the main worktree to choose Start fresh
  ```
  The "from the main worktree" phrase is necessary (audit Finding 1) because Start fresh's guard refuses to delete the worktree the session is in.
- **`/track-and-start` alternative**: All four handoff blocks (Local Plan, Tracker Ticket, GitHub Pivot, GitHub Fresh) add a labelled alternative: `Or run the whole lifecycle with /expert-flow` (GitHub blocks specify "starts again from planning — it re-runs /expert-plan and track for this issue"). Local Plan and Tracker blocks add an honest label: "(/expert-flow runs only for a GitHub issue — in this worktree it will stop and point you to the main worktree; it also needs a GitHub remote)". The existing `/implement-with-haiku` line stays.
- **No-issue question** (Q7, new ask site): When detection finds no issue, `AskUserQuestion` header `Which issue`, free-text input, parsed exactly like `ISSUE_ARG` (the `case "$ISSUE_ARG"` block in "Fresh run: resolve the issue", then `gh issue view`). Context carries the detection failure reason (e.g. "no `.claude/github-cache.json` here", "cache branch ≠ current branch"). Invalid input, `Abort`, or no answer → `flow not started — run /expert-flow <issue>` (guard_block, no telemetry). A non-GitHub worktree that has a non-GitHub cache blocks any answer with `this worktree is not for a GitHub issue — run /expert-flow <issue> from the main worktree`.
- **Per-run flags** (`--no-gates`, `--auto-merge`) remain not carried across the hand-off. This is pre-existing (resume rule 9), not a regression. *(`--no-gates` is gone since the 2026-10-16 third amendment; its replacement `--gates` is stored and does carry.)*

**Consequences.** `/track-and-start --worktree-only` and a completed hand-off both lead to a copyable bare `claude "/expert-flow"` that resumes at `plan` without prompting. A fresh `/track-and-start` GitHub-issue worktree with no existing flow runs `/expert-plan` and `track` again (accepted, Q6). Local Plan and Tracker worktrees always end at a pointer to the main worktree. A no-remote project stops at Project detection, not the new question. Concurrent bare orchestrators on the same hand-off flow both see `live == null` before either spawns; the second to start loses (same as today's `--resume` rule 1, no new concurrency hazard). The bare form is keyed on the argument count being zero, not on the parsed issue: any argument at all, including an empty string or one that parses to nothing, `guard_block`s, so an argument lost to a parse failure (the #307 class) fails loudly instead of silently routing to the no-argument run.

## Amendment (2026-10-15): The plan checkpoint is a report and a conversation

**Problem.** The 2026-10-14 checkpoint-relay amendment turned the `/expert-plan` step into a series of AskUserQuestion forms, one per brief. But reading a plan brief in the conversation is a cost that grows with the question count, and the form-escape-hatch design assumes the human can skim the forms before picking answers. A report that presents the briefs once, in a stable order, and takes one free-text reply is cheaper and more adaptable to follow-up.

**Decision.**

The plan step checkpoint in a flow becomes one readable markdown report instead of per-brief forms. The report shows: what the ticket does (ticket refresher), what was decided (D items), what is worth a look (W items), and what questions need answering (Q items, each with recommendation, experts, why, and business case). Every Q, every item an expert protested, and every item that changed since the human last saw it is a must-answer item. The human replies in one free text, and a shared prose interpreter maps the reply to per-item dispositions. Unresolved must-answer items are re-asked once in prose, then through a form escape hatch. The plan step runs a reaction pass after each human reply, and any first-time expert pushback opens a conversation round. The loop ends when every Q is answered or the human says "continue". Silence accepts D and W items only.

This amendment supersedes the 2026-10-14 rule "Every checkpoint question is asked" for the plan step in a flow only. Standalone `/expert-plan` outside a flow keeps today's per-question format, and `/expert-review`'s Needs-you relay keeps today's rule.

The new invariant for the plan checkpoint in a flow: **every brief is shown with its rationale; every Q, protested item, and changed item is answered in the human's own words, or explicitly accepted by the human's "continue" (recorded as `accepted-on-continue` with the quoted "continue"); silence accepts only D and W items the human was shown; nothing is ever guessed.**

**Implementation.** Tiers and conversation loop are spelled out in Step 5 of `commands/expert-plan.md` (flow branch). Briefly:

1. **Report file per round:** `kind: report` question file (not a per-brief Ask) carries the ticket refresher, D/W/Q handles, each item's recommendation, experts, why, business case, and must-answer reason. Tier comes from recorded reaction evidence: a `disagreement` brief is always a Q, any protest always makes an item a Q, and everything else is D or W.

2. **Prose reply:** the human replies to the report in one free-text message. A shared prose interpreter maps that reply to per-item dispositions with quoted excerpts. The raw reply is saved verbatim.

3. **Re-ask and form:** unresolved must-answer items are re-asked once in prose, then through a form escape hatch (D5). A form answer carries `source: "form"` and the selected label or Other text as the excerpt.

4. **Read-only echo:** if any reading is ambiguous (no excerpt names the item or option, or the excerpt maps to more than one; content paraphrase and positional references count as naming), print "Here's how I read it" and wait. Otherwise proceed with no extra stop.

5. **Reaction passes:** one pre-show pass per seated expert (contributors plus Contrarian Carl) before the report is shown; one reply-mode pass per round on any ruling. Each expert either resolves, agrees, flags as could-go-other-way, or protests (outcome: Q, D, or W with evidence). Only first-time pushbacks open a round; one pushback per expert per ruling.

6. **"Continue" end condition:** "continue" (or equivalent instruction to move on) is an end condition, not an ambiguity. Record any explicit answers in the same reply. Record each must-answer item still open as `accepted-on-continue`, with the quoted "continue" and value = the human's latest ruling on that handle in this attempt if one exists, otherwise the panel recommendation. No confirm stop.

7. **Verifier rule:** a `kind: report` checkpoint fails closed on: missing or unsentinelled reaction files; unresolved must-answer items; items tiered D or W with recorded protests or disagreement; missed must-answer quotes; `accepted-on-continue` without `loop_end: "continue"`; repeated pushbacks on the same ruling by the same expert.

The reason strings in the verifier are, for example, `plan checkpoint incomplete (must-answer without quote: Q2)`, `plan checkpoint tier mismatch (W3 protested by tara-typesafe)`, `plan checkpoint tier mismatch (W1 is a disagreement)`, `plan checkpoint repeated pushback (contrarian-carl on Q2)`, `receipt carries no plan-* markers`.

**Scope:** flow plan step only (Steps 1–6 of the plan, plus the Terms and Approach sections). The ADR amendment, the report variant in `prompts/flow-reference.md`, the reaction contract in `prompts/plan-checkpoint-reaction.md`, and the verifier and audit updates apply to the flow plan step. Standalone `/expert-plan` and `/expert-review` rulings stay as they are. A backport is a separate follow-up issue opened only if this succeeds.

**Consequences.** The checkpoint becomes a conversation: the panel proposes, the human answers, and experts may push back on rulings once. The human's answer is the final word. No question is dropped, no default is adopted, and nothing is guessed. A retried attempt re-asks everything. The cost is two or more extra paid reaction dispatches per expert per checkpoint (the human accepted this explicitly). The report replaces the per-brief forms, so the number of turns taken per checkpoint is fewer than with the 2026-10-14 rule.

## Amendment (2026-10-16): a resumed `OK` the loop never validated is validated before its gate

On `--resume`, a step whose receipt reads `OK` normally goes straight to its step gate. But Take over lets a human finish a `failed` step by hand, and the receipt then reads `OK` even though the loop never checked it. In #311's flow, the review step went failed → Take over → resume → gate, and the Fidelity audit never ran. Now resume rule 2 first checks how the receipt's `OK` was reached. The detection rule below (the newest `<STEP> (ok|failed)` line) is superseded by the second amendment; the `ok` branch and the rule that a resumed receipt is validated before its gate still hold.

~~If it is `failed`, the flow runs step 5's receipt validation and, for `plan`/`implement`/`review`/`fix`, the Fidelity audit before it shows the gate. If both pass, it logs `ok` and shows the gate. If either fails, it records a failure and Hard stops.~~ *Superseded by the second amendment: a newest `failed` line no longer marks a receipt hand-finished, because every spawned attempt's failure writes one. Hand-finished is now keyed to the `taken-over` line that Take over writes.*

## Amendment (2026-10-16, second): a hand-finished `OK` is human-attested, not audited

This replaces the `failed`-branch rule of the previous 2026-10-16 amendment (see the strikethrough there) and its
detection rule. The `ok` branch and the no-outcome-line branch of that amendment carry over, with the wording below.
Hand-finished is now keyed to a `taken-over` event, not to a `failed` line. A `failed` line is written by every
spawned attempt's failure (receipt validation, reduced-run rejection), so it cannot tell a human finish from an
agent shortcut. Take over is the only action that can record a human's choice, so it writes the event.

On `--resume`, the newest of the step's lifecycle lines matching `^[^ ]+ <STEP> (begin|retry|ok|taken-over|failed( \(.*\))?)$` in `log.md`
decides how a receipt reading `OK` reaches its step gate (where `failed` may optionally carry a sanitised reason in parentheses):

- **`taken-over`** → **hand-finished**. A human chose Take over and finished the step by hand. Receipt validation
  (rules 1–8, including the `ATTEMPT:` check) and the Fidelity audit are skipped. The orchestrator logs a
  `hand-finished` line, and the gate digest is prefixed `hand-finished, not audited`. The audit exists to catch
  agent shortcuts (rounds not run, panels never dispatched, checkpoint defaults adopted), and a human finish has
  none of those to catch, so the Take over choice is the attestation. The `taken-over` line stays the newest
  lifecycle line until a later `begin`, `retry`, `ok`, or `failed` supersedes it, so the classification holds on
  every later resume without a new attempt.
- **`ok`** → the loop validated the receipt; the gate follows as before.
- **`failed`, `begin`, or `retry`, or no line** → not hand-finished. The receipt is spawned-agent output and is
  validated before its gate, the same as the loop would have done. An empty result is never passed through
  unchecked. On the live path `--since` is the newest `begin` or `retry` line's timestamp; on the resume path
  rule 8 passes `--since-from-log`, which derives the same bound from `log.md` in code (scripts/flow_log.py).
  If neither line exists the validation fails.

Take over writes `taken-over` at the Hard stop (for the failed step) and at the merge gate (for `merge`). The merge
gate's Take over is audit only: its step has no step gate, so resume rule 2 never reads it.

A resume-time validation failure logs `failed` and goes to Hard stop **without incrementing
`failures[STEP]`**, because no attempt ran on resume. The Retry budget counts only spawned attempts.

Spawned-agent receipts are validated as before. Only the hand-finished case is exempt.

## Amendment (2026-10-16, third): step gates are opt-in

**Problem.** The 2026-10-14 "more human in the loop" amendment made the flow stop after `plan`, `implement`,
`review`, `fix`, and `verify` to ask Continue / Pause / Abort, with `--no-gates` as a per-run opt-out that
`--resume` never restored and epic child flows ignored. In practice that is a stop with nothing to decide:
the human's part of the flow is answering what a step asks, not confirming that it finished. The gates were
added alongside the relay-fidelity fixes, but what actually catches a step that skipped its questions is the
receipt verifier and the Fidelity audit, not a human clicking Continue. A flow that stops to be told to go on
is being babysat, and `--no-gates` could not be made to stick.

**Decision.** `--no-gates` is replaced by `--gates`, and the default flips:

- Step gates are **off by default**. Without `--gates` the flow stops only when a step relays a question,
  at the merge gate, and on a failure (Hard stop). The Step gate section, its digest files
  (`gates/<NN>-<STEP>.md`), Pause / Abort / free-text handling, and resume rule 2 are unchanged and run
  only when gates are on.
- `--gates` is persisted as `flags.step_gates` and **restored on `--resume`**. The "never a stored default"
  rule was written for flags that remove a safety stop (`--auto-merge`, which keeps that rule); a flag that
  adds stops is safe to remember. Epic child flows inherit the parent's `flags.step_gates`.
- The 2026-10-14 amendment's "a flow now stops after every substantive step" consequence no longer holds
  by default; "a plan or review that reaches the human with fewer questions than it raised is a failed
  step" still does, enforced by the verifier and the audit, not by the gate.

**Consequences.** A default run goes from issue to the merge gate with no stop that is not an answer or a
failure. Reviewing what a step produced before the next builds on it is a per-flow choice (`--gates`), and a
flow started with it keeps it across resumes and hand-offs. Existing `state.json` files carry `flags.no_gates`;
a resume reads a missing `flags.step_gates` as `false`.

## Amendment (2026-10-14): per-flow human-input ledger (#287)

Each flow directory now holds an append-only ledger of human input, `human.jsonl`, owned exclusively by `scripts/flow-ledger.py`. The orchestrator and steps read it; only the script and its delegated callers write it.

**State on disk:** The flow directory gains `human.jsonl`, an append-only record of every human direction, note, and answer for this flow. It is the source of truth for human input: `state.json` records nothing about human input and gains no `gate_note` field (see Supersessions below). Steps read it once at spawn; the snapshot they see is immutable within the step. The script is the sole writer, running in the orchestrator and in scripts it delegates (e.g., `flow-verify-receipt.py` calling `mark --by`, #288).

**Ownership and readers:** `scripts/flow-ledger.py` is the only writer. Callers are the orchestrator and scripts it runs on its behalf. The orchestrator's Bash grant scopes the script call to `append` and `list` subcommands only; `mark` is added when #288 needs it. **Steps are read-only**: they never write `human.jsonl`, never run `flow-ledger.py`, never edit records. Workers receive records verbatim through the worker-delivery mechanism (Ledger block, Passing it to workers); they never call the script.

**"Append-only" means:** records are never removed or reordered after creation. Only two fields change after creation: `status` (values: `pending` → `addressed` | `parked` | `superseded`) and `addressed_by` (null, or a relative path inside `FLOW_DIR` naming the artifact that moved the record out of `pending`, e.g. `steps/05-fix.md`; required for `addressed`, null for `parked`, kept as-is for superseded records). The script performs both the append and the status update atomically: one call appends a new record, another call (or a supersession) updates existing status fields. Plain appends are one locked full-line write; `mark` and supersede write a temp file and `os.replace()` it under `flock()`. `list` takes a shared lock (`LOCK_SH`) when `human.jsonl` exists; on a missing ledger it returns without creating any file. When the lock is taken, the sidecar `human.jsonl.lock` is created with mode 0600 if it is missing.

**Transition table:** The `mark` command moves `pending` records only. Valid transitions are:
- `pending` → `addressed` (the step read it and acted on it)
- `pending` → `parked` (the step read it, understood it, and deferred it)

`append --supersedes N` may supersede a `pending`, `addressed`, or `parked` record, so long as it is not already `superseded`, updating the old record's `status` to `superseded` and keeping its `addressed_by`. Supersession is the correction path (`--kind correction`); `mark` never sets `superseded`.

Any `mark` on a record that is not `pending` exits non-zero and leaves the file unchanged. On any OSError during a plain `append`, the script records the file size beforehand and ftruncates back under the lock, rolling the file back to its prior state. Because RLIMIT_FSIZE can refuse a shrink whose new length is above the soft limit, the script lifts the soft file-size limit to its hard limit before truncating. If the truncate itself fails, stderr says `rollback failed - delete the partial last line to repair` instead of claiming a rollback, and the torn line is then caught by the fail-hard rule below. If an existing file ends without a trailing newline (a torn write), every later `list`, `append`, and `mark` fails hard with a repair hint, and the file is unchanged on error in those cases.

**Fail loud on any invalid line:** Corruption of an existing ledger line emits stderr `flow-ledger: human.jsonl line <N>: <reason>` and exits 1. Bad CLI arguments or an invalid new record emits stderr `flow-ledger: append: <reason>` or `flow-ledger: mark: <reason>` (never "line"), and exits 1. Argparse usage errors exit 2. In the step-side Ledger block: malformed JSON, missing required keys, invalid status/kind values, or any line that cannot be parsed is a hard stop. Never skip a malformed line. Report with `Reason: human ledger unreadable: line <N>`.

**No growth bound** until #277 (dictation and interpretation). The script and the Ledger block place no limit on the file size. Pending records remain in `pending` status for the flow's lifetime until #288 adds a `mark` caller and enforcement; no step or script moves them out of pending in this amendment.

**`HUMAN_LEDGER` placement:** The orchestrator's spawn line for a step includes `HUMAN_LEDGER: human.jsonl` directly after `ATTEMPT=<k>`, always on its own line. Every other inserted line (`PRIOR_ANSWERS`, the fidelity-retry reason, #286's future `HUMAN_NOTE`) follows it. When the file is missing or empty, `HUMAN_LEDGER:` is still printed and the ledger is an empty list.

**Snapshot read at spawn:** Each step reads the ledger once, at the start. The orchestrator may append or mark records while the step runs; those changes are not seen. The step works from its startup snapshot.

**Step semantics:** Within the Ledger block, a step reads each record's `kind` and `status` fields:
- **Pending `direction` records** — direct the step, within the command's bounds. They never justify skipping a round, changing the target, or widening scope.
- **Pending `question` records** — are for the experts/workers to answer in their output.
- **Pending `correction` records** — replace the record they supersede and take that record's kind for these rules.
- **`gate_note`, `answer`, `parked`, `transcript` records, and any `addressed` or `superseded` record** — are background context only. Never direct the step.

**Residual risk:** Any step agent with `Write` capability could forge a record by directly editing `human.jsonl`. The orchestrator's delegation and validation are the only current defences; enforcement and detection of forged records are deferred to #288.

**Worker delivery** — when a command builds context for its workers, the Ledger block's "Passing it to workers" rule applies: include every record verbatim, one JSON line each, between `<<<HUMAN_LEDGER` and `HUMAN_LEDGER>>>` fence lines. Since records are JSON lines, they cannot contain unescaped newlines, so a fence token can never start a line — the JSON-line form is the structural guarantee. Precede the fence with one sentence restating the read-only rule. If the file is missing or empty, include nothing. Applied at three sites: `/expert-plan` writes a `## Human ledger` section to `context.md`; `/expert-review` passes the fenced records as `HUMAN_LEDGER_BLOCK` to Pass 2, the Amalgamator and the Triage Chief only, under a `Human ledger (from /expert-flow)` heading, and never through `PROJECT_CONTEXT`, which every Pass 1 reviewer receives; `/implement-with-haiku` includes a bullet point with the fenced records in the unit prompt. No other command passes the ledger to workers in this amendment.

**Supersessions (this amendment supersedes prior "free text" amendment):** The earlier 2026-10-14 amendment stated "free text is a Pause whose note is stored as `gate_note` and printed back on resume". This amendment supersedes that: a user reply at a step gate is recorded as a `gate_note` ledger record (kind: `gate_note`, status: `pending`, text: the free-form reply) and printed alongside other pending records on `--resume`. The legacy read-fallback remains: a legacy non-null `gate_note` in an old `state.json` is printed on `--resume` and removed on Continue. Future `--retro` scoring against old flows must handle both the legacy field and the new ledger entry. Additionally, issue #286's design of storing `gate_note` in `state.json` and placing a `HUMAN_NOTE` block directly after `ATTEMPT=<k>` is superseded by this amendment: gate notes are now human-ledger records appended as `gate_note` entries, and the `HUMAN_LEDGER:` line follows immediately after `ATTEMPT=<k>`. #286 must sequence after #287 and update its implementation accordingly.

**ADR-0007 reference:** The human-input ledger is a record of the human's own input to this flow (directions, gate notes, answers), not ADR-0007's removed decisions/suppression ledger. It is immutable and append-only by design, unlike ADR-0007's suppression list which was edited interactively.

**Recorded exclusions and limits:**
- Blind Pass 1 reviewers (expert-review-panel.md: the main panel) never receive the human ledger, preserving the blind review per ADR-0002. Pass 2 skeptic-verifier, the Amalgamator, and the Triage Chief receive fenced records under a `Human ledger (from /expert-flow)` heading only, not in `PROJECT_CONTEXT`. Pod verifiers, Haiku Q&A, Contrarian Carl, the Router and the Summarizer never receive it.
- The `HUMAN_LEDGER:` line is not carried by the fidelity-audit `expert-scout` prompt.
- The ledger is not read by the `--retro` grader or the auto-rebase worker (which is spawned only on a base-stale `verify` failure and stops on any conflict needing intent it cannot know, surfacing through the existing failure stop).
- `/expert-review --effort 2` reviewer pods do not receive the ledger, which goes only to Pass 2, the Amalgamator and the Triage Chief.

**Out of scope:** Cross-flow use (#291, #298, reading ledger from one flow in another); enforcement (#288, what happens if a step ignores a direction); dictation / prose-input (#277, extending directions to free-form); redo / `HUMAN_NOTE` (#286, replaying or correcting prior work).

## Amendment (2026-10-16, fourth): one implementer escalation path (#315)

When the `/implement-with-haiku` step for `implement` or `fix` fails because the Haiku `plan-implementer` unit could not finish the plan (a single-unit shortfall), a fourth hard-stop option `Retry with sonnet` is offered for manual escalation. An automatic escalation mechanism is designed but dormant — it would re-run the step once on Sonnet under a narrow, bounded path once a turns source becomes available (see #325). Every escalation is logged for later review. The manual `Retry with sonnet` option is the live path until the automatic mechanism activates.

### The dormant automatic path (reserved for when a turns source exists)

When a turns source becomes available, the orchestrator would check whether the step reached Hard stop by direct receipt failure. It would tell `flow-verify-receipt.py --escalation` how the step reached Hard stop (`--stop-source`) and ask whether the receipt meets all seven conditions. Only a direct receipt failure would qualify (not a validation rule or fidelity-audit rejection). The conditions would be:

1. `STEP` is `implement` or `fix`.
2. The receipt's `Decision: FAILED` came from the receipt itself, not from a validation rule or fidelity audit.
3. The receipt has the exact line `FAILURE_CLASS: implementer-shortfall` — a typed field only written for single-unit runs.
4. The receipt has the exact line `TURNS_EXHAUSTED: no` (not `yes`, `unknown`, or absent).
5. The receipt has `IMPLEMENTER_MODEL: haiku`, and `state.json` `implementer_model[STEP]` is unset, so there is no path back to Haiku after this escalation.
6. `escalations[STEP] == 0` — this is the first and only automatic escalation per step per flow.
7. `failures[STEP] < 2` after this failure was counted.

On `ESCALATE: auto sonnet`, the orchestrator would set `implementer_model[STEP]="sonnet"`, increment `escalations[STEP]`, log `escalated`, and re-run the step through the normal loop, passing `--implementer-model sonnet --partial-base <START_SHA>` to carry the partial work. The escalated attempt would count under the existing two-attempt cap; if it fails, the menu shows Take over / Abort only (no Retry).

### The turns-exhaustion exclusion

A failure with `TURNS_EXHAUSTED: yes` or `unknown` would never escalate automatically, because the larger Sonnet unit would face the same cap under the same `maxTurns`. Every attempt records `TURNS_USED` from a step-established source and `TURNS_EXHAUSTED` (computed as `yes` when the trailer is missing, `no` when complete and `TURNS_USED` is known and below the cap, or `unknown` otherwise). Currently, no reliable turns source exists, so every receipt carries `TURNS_USED: unknown` and `TURNS_EXHAUSTED: unknown`, and the automatic path remains inert (fail-closed) until a turns source exists (see #325).

### The partial-work contract (for escalated attempts)

When an escalated `/implement-with-haiku` runs, it would be told what is already present via `Partial work since: <START_SHA>` and makes one judgment: keep (the failed work is sound; finish the remaining steps and clean up its stubs) or reset (the failed work is broken; restore each changed file from `START_SHA` through `git show` and `Write`). The judgment and its reason would go into the receipt. The original `START_SHA` is preserved across the escalation, so the full run's anti-tamper scan covers all of the work. The escalated attempt would list files it added that should not survive in `DISCARDED_ADDED_FILES:`; the `/implement-with-haiku` orchestrator removes them with validation before committing, or stops for the human.

### Manual `Retry with sonnet` option

A fourth hard-stop menu option `Retry with sonnet` is offered to escalate manually to Sonnet. It is listed after Retry and labelled with its model, and shares the `failures[STEP]` cap with any future automatic escalations. It is available whenever a shortfall failure occurs, independent of whether the automatic path's conditions are met. A multi-unit failed attempt whose label mentions "single unit" shows the human what the collapse entails.

### Telemetry

On every escalation (auto or manual), the step appends one line to `$FLOWS_ROOT/escalations.jsonl` with: `flow`, `issue`, `step`, `attempt`, `trigger` (`auto|manual`), `stop_source`, `from_model`, `to_model`, `failure_class`, `units`, `turns_used`, `turns_exhausted`, `incomplete_steps` (array of `{id, source}`), and `ts`. After the escalated attempt validates, an outcome line is appended with `event: "outcome"`, `outcome` (`ok|failed`), `partial_work` (`keep|reset` with its reason), and `discarded_added_files`. Every failed attempt records `units`, `stop_source`, `TURNS_USED`, `TURNS_EXHAUSTED`, and incomplete-step count in an `event: "attempt"` line for after-ship analysis.

### Probe result

The probe in a throwaway git repo showed that the Agent `model` parameter override works: with `model: "sonnet"` the subagent ran on `claude-sonnet-5-5`; without it, it ran on `claude-haiku-4-5-20251001`. No sibling agent file is needed. The turns source: the Agent completion tool-use count does not equal assistant turns, and no reliable way was found for the orchestrator to locate a background subagent transcript, so `TURNS_USED` always reads `unknown` (fail-closed). The automatic path therefore ships disabled until a turns source exists.

### Still out of scope

- A user-facing model flag on `/expert-flow` at start.
- Raising or overriding `maxTurns`.
- A third implementer attempt after a failed escalation.
- Automatic escalation of multi-unit runs.
- Opus for implementer escalation (Sonnet only, never Opus).
- Orchestrator-side destructive git.
- Branch and unit-worktree cleanup after an escalated run.

### Amending §1

The "nothing else" sentence (in the Decision section) now points to this amendment for the one exception to "the step's command keeps its own frontmatter model". The exception is: a fourth hard-stop option `Retry with sonnet` is available for single-unit shortfalls to allow manual Haiku-to-Sonnet escalation. An automatic escalation from Haiku to Sonnet for `plan-implementer` is designed but dormant (reserved for when a turns source exists); when active, it would run once per step per flow, only on a typed shortfall class for a single-unit run, with turn exhaustion excluded, always logged, and Opus never used for implementer escalation.

## Amendment (2026-10-20): Redo with notes at the plan and review gates (#286)

This amendment supersedes any conflicting redo wording elsewhere in this ADR. It describes `commands/expert-flow.md` as shipped; where the two disagree, the command is the reference and this text follows it.

**Where Redo is reachable.** Redo is reached two ways, and both share one procedure (the "Redo" section of the command):

- as an option at the step gate after `plan` or `review`, only when the flow runs with `--gates` (stored as `flags.step_gates`, #319);
- via `--resume <flow> --redo <plan|review>` in any flow, including the default gate-less flow.

Neither path adds an unconditional stop. The default flow still does not pause between steps.

**The gate.** The step gate exists after plan, implement, review, fix, and verify. Its options are Continue / Redo with notes / Pause / Abort. Redo with notes is an option on two of the five step gates only: plan and review. At implement, fix, and verify the gate offers Continue / Pause / Abort; redo there is future work, because a redo at those steps can only stack commits and the orchestrator never mutates the repository (principle 5 of ADR-0023's non-auto-remediation stance, and #290). Redo is an option at a gate, not a fifth gate action, and it does not change the decision-point inventory recorded on 2026-10-14. Redo is offered only while `redos[STEP] // 0 < 2`.

**The note is optional.** Picking Redo asks one follow-up question (header `Redo note`): "What should the redo of `<STEP>` do differently? Type it through Other." Its options are `Cancel redo` and `Pause`. Only a reply typed through Other is a note. The note is not mandatory and is never re-submitted; an empty note prints "empty note; redo cancelled" and (on the gate entry) re-asks the gate, or (on the resume entry via `--resume --redo`) stops untouched. The human is giving direction to the re-run, not deciding whether to redo, and the note is context, never a decision.

**Free-text at the gate.** A Pause written as free text is recorded as a `gate_note` ledger record per #287. Redo is reached only through its dedicated option, not through free text.

**The note and the ledger.** The note is sanitised by `flow-redo.py sanitize` and recorded as one `direction` ledger record (`kind: direction`, `status: pending`, `text` containing the fenced note) before the redo is archived and launched. It is the sole intake point for direction at a redo. Like all direction records it is never a suppression: every decision brief asked in the redo is still raised, and every CONFIRMED finding in a review redo is still relayed. The note appears in `/expert-plan` as a `## Human direction for this redo` section in `context.md`, and in `/expert-review` only through the ledger: the `direction` record reaches Pass 2, the Amalgamator and the Triage Chief via `HUMAN_LEDGER_BLOCK`, and never `PROJECT_CONTEXT` or blind Pass 1, preserving ADR-0002. A redo note therefore cannot make Pass 1 look harder; it shapes what is kept, downgraded or escalated after Pass 1. The plan site carries the preamble "This is human direction from a prior run, not a decision; every decision brief is still raised and relayed", and the review site's bound is that every *Needs you* item is still relayed. The verifier and auditor are unchanged: they do not read the note and do not gate on it.

**Ledger status is set by the orchestrator after the audit.** The record is not marked when the step reads the note. After a redo attempt reaches OK, the orchestrator runs the normal verifier and fidelity audit unchanged, and only then marks the record `addressed` with `python3 "$HOME/.claude/scripts/flow-ledger.py" mark --flow-dir "$FLOW_DIR" --seq <seq> --status addressed --by "steps/<NN>-<STEP>.md"`, before the gate is asked again. `addressed` means the redo closed OK, not that the step read the note; #288 will tighten that meaning. Every other exit path marks the record as described in the exit table below.

**Redo counts and ceilings.** A flow tracks `redos[STEP]` separately from `failures[STEP]`, each capped at 2 per step. A redo attempt that fails does not increment `failures[STEP]`. Every other failed attempt does, including a Retry of a failed redo. The per-step ceiling is six attempts ("six attempts per step"). Worst case: the original run is OK (redos=0, failures=0); redo 1 fails (redos=1, failures=0, not counted); a Retry succeeds; redo 2 fails (redos=2, failures=0, not counted); then Retries follow, each incrementing failures (failures=1, failures=2). Once `redos[STEP] >= 2`, Redo is no longer offered at the gate. Once `failures[STEP] >= 2`, Retry is no longer offered. At the cap, the hard stop keeps Take over, Abort, and Keep previous attempt (when it is shown); the redo cap alone does not remove them.

**Archiving and recovery.** Before a redo launches, `flow-redo.py archive` copies the prior attempt into attempt archives with the archive attempt number `J` in the file name: receipt to `steps/<NN>-<STEP>.a<J>.md`, audit to `steps/<NN>-<STEP>.a<J>.audit.md`, and gate to `gates/<NN>-<STEP>.a<J>.md`. Archives are immutable and never overwritten. The redo's receipt is written fresh (not restored) with `ATTEMPT` = prior receipt ATTEMPT + 1 (the next attempt number after the archived one). If archiving fails, the redo is marked `parked`, the reason is printed, and the gate is re-asked.

**Keep previous attempt.** When a redo attempt fails, the hard stop offers **Keep previous attempt (Recommended)** alongside Retry, Take over, and Abort, provided the failed attempt is in the redo lineage and its archive is complete. A resumed flow in that state offers the same option in the `Flow resume` question. Choosing it runs `flow-redo.py restore`, which copies the archived prior receipt and artifacts back; the receipt is written last, so an interrupted restore is incomplete rather than silently wrong. The redo record is then marked `parked`, the flow status is `paused`, and the gate is re-asked on the restored attempt. `redos[STEP]` stays spent. If restore fails, the option is dropped and the reason printed.

**Review redo side effects.** A review redo re-runs the full panel (all reviewers routed by the Router). It writes a new timestamped `REVIEW_DIR`, not a numbered `review-02/` directory. The cache entry for the commit is repointed to the new `REVIEW_DIR` on OK. A second token-usage entry is logged in the yield ledger (token logging is unchanged: one entry per run). The prior `REVIEW_DIR` and its `claude-action-plan.md` are kept untouched, so the human can compare old and new action plans side by side. Redos do not mutate the old results.

**No repository mutation, no artifact editing.** The redo mechanism never mutates the repository (no rebase, reset, or force push from the redo itself). Artifacts (code, tests, docs) are read-only at the redo gate; the human can only add notes, not edit them. If code changes are needed before a redo, the human must Take over (stop the flow, edit code manually, and resume manually) or Abort and re-run in a new flow.

## Amendment (2026-10-20): a bounded `implement-ledger.py locate` fails closed on unreadable records

The bounded locate (`--since`, or `--flow-dir`/`--step`, which derives `--since` from log.md) scans every pointer and
tombstone under the state dir. An unreadable file, or a record whose `created_epoch` is not a finite number (NaN,
infinity, or an integer too large for a float), could hide the run that the Fidelity audit is looking for, so the
bounded scan no longer skips such a record with a stderr note. It exits 2 with a message that names up to five
unreadable files and gives their total count, and prints no run. Records that merely lack a numeric `created_epoch`
stay ineligible and are reported on stderr without failing. The fail-closed check runs before the repo filter, so one
unreadable or non-finite record anywhere under the state dir makes every bounded locate exit 2, in every repo, until
the file is repaired or removed; that blast radius is the accepted trade-off of the fail-closed ruling. The unbounded
locate (no bound given) is unchanged. A bounded miss now prints a distinct NOT FOUND hint, because finished runs are
tombstones pruned after 14 days. A `--flow-dir` locate whose newest begin/retry line lies outside the readable tail of
log.md prints a distinct NOT FOUND reason on stderr and still exits 3.

## Amendment (2026-10-21): relayed questions are counted from disk by attempt; plan/review freshness is a first-attempt identity floor (#310)

**Problem.** After the 2026-10-14 receipt-markers amendment, steps still failed with `plan checkpoint incomplete (briefs: N, asked: 0)` when every question was answered, because the verifier counted only markers on the receipt. A dropped marker was indistinguishable from no-file-on-disk. (#293).

**Decision.** Relayed questions are disk-authoritative, scoped by an `attempt` field on each question file. Markers are kept as an optional index and a `reused-answers` selector, but they are not the counting source.

**Key changes:**

1. **Counting is disk-authoritative and scoped by `attempt`.** A `questions/<step>-NN.json` file counts when:
   - Its `attempt` field equals the receipt's `ATTEMPT` (or a `<!-- reused-answers: questions/<step>-NN.json -->` marker names it) AND
   - Its corresponding `answers/<step>-NN.json` file exists.
   - A question file without an `attempt` field does not count and is rejected with `malformed`.
   - An `<!-- awaiting-answers: … -->` marker naming a file with no answers file still fails with `unanswered:`.

2. **Plan and review artifacts are checked against a first-attempt identity floor, not base drift.** A new `_step_floor(flow_dir, step, since)` helper reads the newest line matching `^<STEP> begin$` or `^<STEP> redo ` in `log.md` and uses its timestamp as the floor, so a redo (which starts a new identity for the step) is not defeated by the first attempt's older `begin` line; `retry` lines never move the floor. The floor serves a single purpose: rejecting an artifact from a prior flow or from before this step began in this flow. When no `begin` line can be read, the floor falls back to `--since`, which is never more permissive than today. Drift for plan or review will be re-evaluated later only if it becomes a real problem.

3. **Plan and review get no base-drift gate.** Base drift is handled by verify's `base-stale` auto-Rebase and `/expert-rebase`, not by plan/review validation. `git fetch origin` happens only at the rebase/ship step.

4. **Anomalies fail closed.** A question file that is schema-invalid (`malformed:`, which includes an unreadable or unparseable file), or answered but named by an `awaiting-answers` marker from a different attempt (`out-of-attempt:`), fails the check even when enough other valid files satisfy the count. A current-attempt report-kind file without an answers file is `unanswered:`. The old separate `unreadable:` suffix is gone: an unreadable file reports as malformed (`not json`). A missing `ATTEMPT:` line defaults to attempt 1 only when no question file for the step carries an attempt above 1, and an `ATTEMPT:` value that is not an integer >= 1 is an error; the last `ATTEMPT:` line wins.

5. **A retried attempt re-asks everything**, using only the current attempt's files. Prior-attempt files selected through `reused-answers` markers are an exception and count only when the marker is present (no reuse without an explicit marker).

**Supersede.** This amendment narrows the 2026-10-19 "Verifier widening" wording: the failure reasons there that name "marker-named" files (`marker files without a readable answered report`, and the `unreadable:` suffix) are replaced by the disk-state reasons above (`question files without an answers file`, `malformed:`), because candidates now come from the disk glob, not from receipt markers, and markers only add candidates. Rule 8's reason list in `commands/expert-flow.md` is reworded to match. This amendment also supersedes Decision point 4 of the 2026-10-14 "receipt markers survive finalization" amendment ("Disk globbing is not a counting source. A receipt with zero markers fails closed when briefs or needs-you items exist, even when answered question files exist on disk"). The amendment is replaced by decision 1 above: disk globbing is now the counting source, scoped by `attempt`.

**Consequences.** Plan and review steps never fail `… session dir older than this attempt` when the artifact is from an earlier attempt in the same flow, even if that attempt failed. The failure is caught by the question-file `attempt` field (a plan with briefs or a review with *Needs you* items must show answered files for this attempt, or explicitly reused ones). With zero briefs or zero *Needs you* items there is nothing to count, so a failed earlier attempt's artifacts can pass; this residual is accepted and will be re-evaluated if it shows up as a problem in practice. Because the floor is `min(begin_ts, since)`, a first attempt's floor is also never later than `--since`; a redo is the case that needs a newer floor, which the `redo` log line provides. No base-drift gate is applied (issue #310's title asks for base-drift judging; the base-drift gate and the first-attempt residual are deferred to follow-up #351; re-verifying an OK receipt without a spawn is #352).

## Amendment (2026-10-21): multi-round report checkpoints verify across rounds (#335, #340)

The plan checkpoint report can span multiple conversation rounds, where later rounds re-ask unresolved must-answer items. The verifier now accepts this: union coverage across all rounds, per-round must-answer coverage (each round's file must hold every must-answer item its same-SEQ question file lists), latest-in-SEQ disposition wins, round matching (each answers file's round equals its same-SEQ question file's round), and strict prose excerpt binding (an excerpt is checked only against the file that produced it, with round as a positive integer).

**Problem:** #310 stopped when round 2 did not hold all of round 1's items. This was correct for single-round checkpoints but blocked legitimate multi-round flows where a later round re-asks only unresolved items.

**Rule:**
- **Union coverage:** Every ledger handle must appear in at least one round's answers file across the attempt.
- **Per-round must-answer coverage:** Each report answers file must contain every handle listed as must-answer (`must_answer: true` or a non-null `reason_must_answer`) in its same-SEQ question file.
- **Subset of the ledger:** No answers file may hold a handle that is not in the ledger.
- **Latest disposition:** The latest file in SEQ order sets a handle's final disposition (not round-based selection).
- **Round match:** Each answers file's `round` must equal the `round` of its same-SEQ question file. A same-round re-ask or confirm rewrites the same answers file with the same `round` and appends to the round's reply file — it never bumps `round`.
- **Strict prose binding:** A prose excerpt (source: "prose") is checked against `plan-<SEQ>.reply-<round>.md` of the file that produced it. That reply file must exist, and the answers file's `round` must be a positive integer.
- **Form excerpt check disabled:** For `source: "form"`, the reply-file check is off. A form excerpt is only required to be non-empty (it is either an option label or Other text, neither verified against any file).
- **Scope of excerpt checks:** Still limited to must-answer handles only, as before.

**Clarification:** The 2026-10-15 amendment's "one per conversation round" means one answers file per round, holding that round's items. It does not mean a full re-statement each round; #310's rule that "a retried attempt re-asks everything" is unchanged.

**Deferred:** 
- Ordering by `(round, SEQ)` to enforce monotonic rounds; a mismatch in SEQ order currently accepts any `round` value. Tara and Feynman protested in favor of `(round, SEQ)` ordering; escalate only if dogfood shows rounds genuinely going missing.
- Rejecting duplicate `(attempt, round)` pairs across multiple question files in the same attempt.
- Rejecting non-monotonic rounds (round 1 → round 3 → round 2).

**Ownership:** The verifier owns these mechanical facts. The fidelity auditor's judgment scope remains unchanged: it audits the *receipt* (whether all questions were really relayed and answered) but not the checkpoint's cross-round state.

**Overlap:** #310 landed first, so this amendment is rebased onto its disk-authoritative counting; #308, #339, and #341 rebase their work after this change. The new multi-round logic is concentrated in `_fold_report_answers()` (the answers-file parser and validator) and the per-round checks in `check_report_checkpoint()`, so a later rebase touches those functions.

**Also in this amendment:**
- Step 2 of plan_checkpoint_schema.py adds a distinct reason when a report answers file uses the legacy `answers` key instead of `items`.
- Step 3 adds per-file same-SEQ cause lookup in the verifier, running before the fold to catch shape errors early.

## Amendment (2026-10-21): Closing retro gaps from a dogfood run (#320)

This amendment closes four gaps discovered in dogfooding and tracked across #320. Together they ensure a flow can no longer ship with a plan step silently unbuilt, re-ask a gate for a failed step, lose the failure reason, or land unmentioned outstanding work.

**Decision.**

- **Fix 3: inline failure reasons in `log.md`** (per Q1, option A).
  - Every `log.md` event's only allowed suffix is on `failed`: `failed (<reason>)`, where the reason is a single-line, sanitised string. Newlines, CR, and tabs become spaces; other control characters are stripped; the text is capped at 300 characters. The reason is written through a quoted heredoc variable, like the audit `REASON`, to prevent the shell from expanding it.
  - The "step names and timestamps only, never receipt text" sentence in the log-format spec (§3) is amended to say: the only exception is the sanitised failure reason.
  - Every site that logs `failed` uses a single, centralized sanitise-and-log snippet, defined once in `commands/expert-flow.md` and referenced. The snippet is tested against a reason containing unescaped newlines and a line resembling a lifecycle event.
  - All existing lifecycle greps in `commands/expert-flow.md` and this ADR are updated to accept the ` (…)` suffix on `failed`. The pattern is `^[^ ]+ <STEP> (begin|retry|ok|taken-over|failed( \(.*\))?)$`.
  - Ariadne's protest (recorded 2026-10-21): a separate `failure-reason` event was preferred to preserve future separation of message text and metadata. Overridden by Q1's decision.

- **Fix 2: bind the audit file to its attempt; narrow resume rule 2** (per D1, option B with panel adjustments).
  - At attempt start, overwrite `steps/<NN>-<STEP>.audit.md` with `STUB: superseded before attempt` for `plan`, `implement`, `review`, and `fix`, guaranteeing an audit file always belongs to the current attempt.
  - On `--resume`, rule 2 reads the existing `steps/<NN>-<STEP>.audit.md` for audited steps. It never re-runs a completed audit. For a receipt reading `OK`:
    - If newest lifecycle line is `taken-over`: hand-finished, no audit or validation, unchanged (per the second 2026-10-16 amendment).
    - If newest is `ok`: for audited steps (`plan`, `implement`, `review`, `fix`), the file must read `FIDELITY: ok` with `<!-- audit-end -->` sentinel; otherwise log `failed (resume: ok without audit evidence)` and Hard stop without incrementing `failures[STEP]`.
    - If newest is `failed` (with or without a reason): re-validate rules 1–8 only; on pass, log `ok` and go to the gate; on fail, log `failed (<reason>)` and Hard stop. Do not re-audit.
    - For `verify`, which is not audited, go to the gate.
  - Any audit run from rule 2 appends `audits.jsonl` with `resume: true` (telemetry).
  - Exemptions: `taken-over`, `verify` (not audited), skipped steps (no receipt), and epic child flows (their own `FLOW_DIR`).
  - No legacy exemption: a resumed legacy flow lands in Hard stop with Take over available.

- **Fix 1: plan coverage split between verifier and auditor** (per W1, option A).
  - The verifier enumerates covered units: from `### Step N` headings in the plan (for `implement`) or `D<n>` directives in `claude-action-plan.md` (for `fix`). For each unit, it classifies it as `covered` (a named file is in the diff), `declared` (named in the `OUTSTANDING:` line), or `uncovered` (neither).
  - The Haiku auditor judges only the uncovered list. A silent miss (uncovered and undeclared) yields `FIDELITY: reduced plan coverage: <ids>`. Declared misses are relayed by Fix 4, not retried.
  - Retry on coverage failure passes `--partial-base <bases[STEP]>` and the uncovered unit ids via `--only-units "<comma-separated ids>"` to scope the `/implement-with-haiku` re-run to the named units.

- **Fix 4: required `OUTSTANDING:` receipt line; ship-step relay** (per D2, option A, and Q2, option A).
  - Implement and fix `Decision: OK` receipts carry `OUTSTANDING:` listing units the step left undone, each with a reason and a provenance label (`[self-report]` or `[both]`). `OUTSTANDING: none` is allowed. Units flagged by the diff heuristic alone (not self-reported) are never written; they stay a silent miss for the verifier.
  - The ship step reads both `OUTSTANDING:` lines (from implement and fix receipts) and the persisted coverage tables (`steps/<NN>-<STEP>.coverage.txt`), unioning declared and uncovered units. ~~It asks one batched question per relay-set item: **Open an issue** or **Drop**.~~ *(This sentence is superseded by the 2026-10-27 amendment.)* ~~The question is skipped if the relay set is empty or the idempotence marker (`steps/<NN>-ship.outstanding.md` with `<!-- outstanding-end -->`) exists.~~ *(This sentence is superseded by the 2026-10-27 amendment.)*
  - The done line appends `   outstanding: <ids>` listing items with no recorded disposition or issues opened.
  - This prepares #288 (post-merge verification) to read the same `OUTSTANDING:` line and relay set.

**Consequences.** A plan step that leaves work unbuilt and undeclared now fails the audit and surfaces every uncovered unit to the human at ship. A failed step resumed without its audit evidence hard-stops. A failure reason is always logged, enabling post-merge triage. ~~Outstanding items are relayed once at ship and listed on the done line, with a choice between deferral or dropping each item.~~ *(This sentence is superseded by the 2026-10-27 amendment.)*

**Related.** This amendment depends on and amends the 2026-10-16 second amendment's `taken-over` handling, and builds on the 2026-10-19 amendment's verifier ownership. When #288 lands, it will read the `OUTSTANDING:` line and the relay set persisted by this amendment.

**In-flight consequence: required `OUTSTANDING:` line.** Flows created before this amendment's merge will fail the required-line check when resumed after upgrade. Recovery: retrying the step or taking over re-runs the step without the required line, passing verification. The in-flight PRs #346, #335, #341, #322 (which land before this amendment ships) will not encounter this issue; flows created after their merge but before this amendment will encounter it on any post-upgrade resume. The merge order will be decided in review.

## Amendment (2026-10-25): maxTurns look-back (#341) and the turns-exhaustion probe status

This amendment records what #341 found about the automatic escalation path and the `maxTurns: 120` cap. It adds to the 2026-10-16 fourth amendment and does not rewrite it. The seven escalation conditions, the cap of two attempts, Sonnet-only, and the escalation and outcome telemetry are unchanged.

**Item 1: the turns-exhaustion probe was not run, so the automatic path stays dormant.** #341 planned a one-off probe. A throwaway agent would run with `maxTurns: 3` and stop on the cap, and the probe would check whether the parent receives a complete plan-implementer trailer. A complete trailer on a cap-stopped agent would refute trailer-based derivation, and the fallback would leave the path inert. Probe not run; capability not established. The "dormant automatic path" and "turns-exhaustion exclusion" subsections above keep their status: no reliable turns source exists, and the receipt's `TURNS_EXHAUSTED` source is not established. The "Probe result" subsection above is the Agent `model`-override probe, not a turns probe, and this amendment does not change it.

This PR ships no turns-exhaustion script, no `allowed-tools` grant, no attempt-telemetry writer, and no change to `implement-with-haiku` turns accounting. The inert note in `commands/expert-flow.md` (escalation telemetry) cites this amendment. #341 uses `Refs #325` (not Closes); #325 stays open and is amended to require the `event: "attempt"` telemetry writer (which the re-check trigger depends on), done as a fast follow after #341.

**The `event: "attempt"` line described above is an unbacked description.** The Telemetry subsection above says that every failed attempt writes an `event: "attempt"` line to `escalations.jsonl`. No command or script in this repository writes that event. The writers that exist are `event: "escalation"` and `event: "outcome"` in `commands/expert-flow.md`. That sentence describes a stream that does not exist yet. It is recorded here as unbacked, not rewritten in place.

**Item 2: `maxTurns` look-back: insufficient data, so `maxTurns` stays 120.** Measured on 2026-10-25 under `~/.claude/flows/*/*/steps/`:

- Implement and fix receipts (`03-implement.md` and `05-fix.md`; `*.audit.md` companions excluded): 119 (69 implement, 50 fix), across 106 flow directories.
- Receipts with a `TURNS_USED:` or `TURNS_EXHAUSTED:` key line: 2. Both are fix receipts, and both read `unknown`. One implement receipt mentions a `TURNS_` token in prose only.
- Receipts with `TURNS_EXHAUSTED: yes` or `no`: 0.
- `escalations.jsonl` files under `~/.claude`: 0. `event: "attempt"` lines: 0.

With zero observed `yes` or `no` values, the turns-exhaustion rate cannot be estimated. The conclusion is insufficient data, and `maxTurns` stays at 120. The "Raising or overriding `maxTurns`" line in "Still out of scope" above still stands.

**Item 3: ROUND 1 header shape ownership.** The verifier script (`ROUND1_HEADER_PATTERN` in `scripts/flow-verify-receipt.py`) owns the ROUND 1 header shape. Shapes such as `ROUND 1 complete` and `ROUND 1.` passed the old `^ROUND 1\b` rule and now fail. **In-flight consequence: receipts written with old shapes.** Flows resumed after this amendment's merge will fail the required-line check if they contain ROUND 1 headers matching the old regex but not the new pattern. Recovery: retrying the step re-runs implement/fix and produces a receipt with a current shape.

**Re-check trigger.** Re-check when a turns source lands. That ticket must also write an `event: "attempt"` line to `$FLOWS_ROOT/escalations.jsonl` (`~/.claude/flows/escalations.jsonl`) on every failed implement or fix attempt, with `units`, `turns_used`, and `turns_exhausted`. The look-back fires when either of these holds, whichever comes first:

- (i) 10 attempt lines have `turns_exhausted` of `yes` or `no`, or
- (ii) the first attempt line with `units: 1` and `turns_exhausted: "yes"` appears.

That stream does not exist yet (0 lines), so neither condition can fire today.

**Pointers.** `docs/adr/0004-model-cost-routing.md` (the escalate-once amendment) and the `CLAUDE.md` `/expert-flow` bullet now point to this amendment. Both keep the "dormant" status and the `Retry with sonnet` option.

## Amendment (2026-10-25): Unambiguous post-tier checkpoint ledger (#344)

This amendment hardens the checkpoint ledger shape and names all error causes, so a plan run does not hard-stop after every round is answered when handles are nested or entries lack required fields.

**Decision.**

- **Reject nested handle maps.** Handle keys under a `"handles"` or other key, rather than at the top level, are rejected. A content-based detector in `scripts/plan_checkpoint_schema.py` names the nested key and the handles found under it. The verifier calls it before Rule 2 and on the legacy path; on a nested map, returns `plan checkpoint incomplete (checkpoint ledger nests handle keys under '<key>' (<handles>); handle keys must be top-level ledger keys)`. No normalizing; fail closed.
- **One shared detector.** The nested-map detector is called in two places (report and legacy path), so the reason is consistent.
- **Presence validation on handle entries.** Each top-level handle entry must be a dict with required fields `tier`, `brief_id`, `brief_type` (checking in that order). Missing means the key is absent, `null`, or empty string. Returns `checkpoint ledger entry <handle> has no <field>`.
- **Three Rule 6 reasons.** Rule 6 names three causes rather than one collapsed check: handle not in ledger, entry has no tier, or tier not in ACCEPTABLE_TIERS. Names the specific cause for every accepted item that fails.
- **Step 5 self-check.** Before the round-1 report, Step 5 runs `--check-ledger` pure-read mode, which compares the ledger's handle set and each handle's `tier` and `brief_id` against a freshly computed fragment (does not compare `brief_type` or `evidence`). It applies the same reaction-file checks as the default path (path confinement, shape, `complete` sentinel) because all modes share one tiering function. On mismatch, names the cause (missing/unexpected handle, mismatched tier/brief_id, etc.). Returns exit 1 with a named reason on stderr, exit 0 on pass.
- **Fragment mode.** The tier script's `--fragment` prints handle-keyed entries with all four fields, numbered per tier in numeric brief_id order (B2 before B10). Script-owned numbering is binding on the report. A test round-trips the fragment into a ledger and asserts the verifier passes Rule 2.
- **Legacy path**: when no report checkpoint is found but the ledger carries nested handles, the nested-map reason is named instead of silently passing.

**Consequences.** A shape error is named by cause, not by symptom (e.g., `entry D1 has no tier` instead of `accepted non-D/W`). Nested ledgers fail with a specific reason listing the nested key and handles. The Step 5 self-check catches renumbering, dropped or added handles before the report is shown, so the human is not re-asked after fixing numbering. The verifier remains the backstop for mechanical facts (see "fidelity audit owns judgment only, verifier owns counts" above).

**Verifier ownership (unchanged).** The verifier stays sole owner of mechanical checkpoint facts. The schema module provides shared constants and validators; the verifier makes the final fail-closed/pass decision. The handle pattern `[DWQ]\d+` is currently declared in both `scripts/flow-verify-receipt.py` and `scripts/plan_checkpoint_schema.py`; consolidating the verifier onto the schema module's constant is tracked in #339.

## Amendment (2026-10-26): the implement/fix check gate is verifiable and fails closed (#338)

This amendment closes the gap where an implement or fix step could report a passing gate it never ran, or a pass that described an earlier tree than the one it hands on.

**Decision.**

- **Receipt KEY lines.** Implement and fix receipts carry `CHECK:`, `CHECK_EXIT:`, `CHECK_SOURCE:`, and `CHECK_SHA:` (the same keys verify already uses, plus `CHECK_SHA:`, the full SHA the check ran on). They sit between `Reason: completed` and `OUTSTANDING:` on an OK receipt.
- **One minimum check, after the last commit.** The step resolves `check_minimum` and runs it once per final tree, after the step's last commit (after Round 4.6 when Round 4 runs). If `check_minimum` is undeclared, the step falls back to the full `commands.check`. A receipt that names the resolved full command is also accepted (a full pass satisfies a minimum request). The cheap build/type-check stays in the integration gate's convergence loop. The validator ties `CHECK_SHA:` to the step's final HEAD, so a passing check on an earlier tree cannot vouch for later commits. A step with zero commits (the fix carve-out) still runs the check once, on HEAD as it stands.
- **Cross-check against the resolver.** `scripts/flow-verify-receipt.py` re-resolves the check with `checks resolve-check --mode minimum` (passing `--main-worktree`, the same value verify uses) and rejects an OK receipt whose `CHECK:` names a command other than the resolved minimum or full command, whose `CHECK_EXIT:` is not `0`, or whose `CHECK_SHA:` is missing or not the final HEAD.
- **"No check ran" is a FAILED receipt.** Two hard stops carry named Reasons: `check-not-run` (timed out, runner or shell exit `126`/`127`, any other exit, missing or unparseable run output, or a run whose wait never completes) and `check-not-configured` (no command and no opt-out resolved). Neither enters the fix loop. A real failure of the check enters a bounded fix loop of K=3 iterations, ending in `gate-not-converged` at worst.
- **Explicit opt-out: `checkOptOut`.** A top-level `checkOptOut: "<reason>"` key in `.claude/project.yaml` (worktree first, then main worktree) is consulted only when no check command resolves. A non-empty reason resolves to `source: opt-out`. The step records `CHECK: opted-out`, `CHECK_EXIT: none`, `CHECK_SOURCE: opt-out`, and `CHECK_SHA: <HEAD>`, and proceeds. `opted-out` is never reported as a pass, and the validator accepts it only when the resolver itself reports an opt-out. The opt-out covers the implement/fix check gate only. Verify and ship still require a check: an `/expert-flow` run stops at verify, and `/shipit` refuses to run with no check configured (`checks run` exits non-zero for an empty check set unless its own `--allow-no-checks` flag is passed). ADR-0013's invariant (`docs/workflow-cli-invariants.md`, Amendment 3) governs the runner: `checks run` must never report success without executing a check. The opt-out is not an exception to it. It is a human-declared resolver outcome that never reaches the runner, and the receipt records it as `CHECK: opted-out`, which the validator accepts only when the resolver reports an opt-out.
- **Resolved timeout.** `checks resolve-check` now emits `timeout_secs` (with `timeout_source`), and `opt_out_reason` (null unless opted out). The timeout follows the file the command came from, so a worktree with no seeded cache still gets the repo's configured budget. The step runs the check through `checks validate` in the background, from the worktree, with that timeout, and never through `timeout`/`gtimeout`.
- **Runner unchanged.** No runner state, `checks run` exit code, or `no_checks_ran` change was added. The receipt and validator carry the check outcome. Under this decision (Q1 = C), the runner is revisited only if dogfood evidence shows a gap, such as a missing binary reported as a pass.
- **Not verified here.** The over-600s background-wait path was not dogfooded on a repo whose check exceeds the foreground ceiling; the first such run is the evidence. The receipt must be one contiguous header block: the validator reads `Decision:` and the `CHECK` lines only above the first blank line and rejects a receipt where they are not found (`receipt Decision missing or outside the header block`), so the check gate cannot be skipped by receipt layout.

**Consequences.** A substituted, skipped, or stale check is rejected by the validator by cause, not by symptom. A repo with no configured check fails the implement/fix step with a message that names `.claude/project.yaml`, `commands.check`, `check_minimum`, and `checkOptOut`, and states the opt-out's scope. Accepted residual: a deliberately forged receipt (`CHECK: just check-minimum`, `CHECK_EXIT: 0`, the current HEAD) is not caught by the validator. Verify and `/shipit` still re-run the check independently. The verify step's minimum backstop is weakened on purpose: a receipt for the minimum command is accepted rather than requiring the full command. The full gate at merge on sanctioned routes only (ADR-0021) is the compensating control; a direct `gh pr merge` bypasses it.

## Amendment (2026-10-26): cwd-drift as a hard stop (#336, #338)

**Primary-checkout drift is a hard stop, never auto-remediated.** When any agent's execution causes a write outside its assigned ticket worktree (drift into the primary checkout), the orchestrator detects it via `primary-checkout-drift.py compare` at serial barriers and logs a `FAILED` receipt with Reason `primary-checkout-drift: <cause>` and failure class `cwd-drift` (receipt convention; telemetry uses `cwd_drift`). The hard stop offers Retry / Take over / Abort and nothing else; there is no auto-salvage. The failure is caused by an agent logic error (deriving absolute paths from git output) and is prevented by the agent instructions in `agents/plan-implementer.md`. The baseline snapshot and barrier detects (`#336`) work in concert with the timeout fix (`#338`, a separate independent fix to `just check`) to make drift visible and addressable. *See the #441 amendment in ADR-0008 for the primary-checkout resolver and re-check; the definition here predates it.*

**Reference.** See ADR-0008 amendment 2026-10-26 for the full detection and prevention contract, cause class (d), and known gaps; ADR-0008 amendment 2026-11-16 (#495, #475) refines the head-movement rule to allow fast-forwards reachable from the upstream without failing.

## Amendment (2026-11-05): verify, implement and fix check gates run the minimum check (#387)

The 2026-10-26 amendment required one full check per step; this amendment revises it to one minimum check per step. Verify and implement/fix steps now resolve `check_minimum` and run it once per final tree, after the step's last commit (one minimum check after the last commit), if declared; if `check_minimum` is undeclared, they fall back to the full `commands.check`. Decision 4 and the 2026-10-26 amendment's "One minimum check" bullet are rewritten to match. A receipt naming the resolved full command is also accepted (a full pass satisfies a minimum request). This change, plus the full gate at merge on sanctioned routes only (ADR-0021), maintains verification of the final merge while allowing PR-level steps to use a faster declared minimum. The minimum backstop (that verify accept only a full receipt) is intentionally weakened here; the compensating control is the full gate at merge, which covers authorized routes to main (`/queued-merge` and `/merge-and-cleanup` without bypassing). A direct `gh pr merge` bypasses both checks; branch protection with force-push disabled on default branches is the real backstop against unauthorized merges.

## Amendment (2026-10-26): Restricted step agents for implement, fix, and review (#358)

This amendment replaces the 2026-10-13 standing exception. The section 1 of this ADR is amended so that **implement, fix and review steps run restricted agents** (`flow-implement`, `flow-review`): they carry `tools:` restrictions and machine-enforced controls including model pins, tool omissions, Bash/Skill guards, and step-contract enforcement. **Worktree, track, verify, the retro grader and the auto-rebase worker remain general-purpose** (ADR-0008 2026-11-03 amendment); **plan runs flow-plan** (restricted, added in that amendment). Machine-enforced controls are registered at settings level in `~/.claude/settings.json` via `/setup-local` or `./install.sh`; frontmatter hooks in agent files are belt-and-braces and unverified headless (see ADR-0008 2026-10-26 amendment for the control matrix and probe results).

### Panel-tier note on the review step

The review step's agent pin (`flow-review.md`, `model: sonnet`) restores the documented `/expert-review` panel default (`commands/expert-review.md`: "inherit this command's model (`sonnet`)"). Inside a flow, the review runs on Sonnet unless the flow omits `--review-effort`, in which case Step 5.5 may ask for an Opus escalation. This is consistent with the documented behavior: when `--effort` is passed to the flow, the flow's own Step 5.5 is skipped (the effort is determined at flow start, not per step), so Opus escalation is not available through the normal panel route.

### Implement step coordinator model

The `flow-implement` agent pin (model `sonnet`) governs the step coordinator only. The Haiku units continue to run under `plan-implementer`'s own model and `--implementer-model` flag (unchanged). The #315 Sonnet escalation also remains: a single-unit shortfall on Haiku offers a manual `Retry with sonnet` option (see the 2026-10-16 fourth amendment).

## Amendment (2026-10-27): assess outstanding items before ship (#383, slice 1)

Every outstanding item a flow carries into ship reaches the human with a written, verified assessment instead of a blind choice. Before ship, an `assess` stage verifies each outstanding unit and returns typed assessment records; the orchestrator persists them as a script-validated receipt. A typed disposition gate ensures no item reaches `/shipit` (or merge, including under `--auto-merge`) without a recorded, reasoned and attributed human disposition.

### 1. Superseded Fix 4 sentences

This amendment supersedes three sentences from the 2026-10-21 Fix 4 (#320):
- "It asks one batched question per relay-set item: **Open an issue** or **Drop**."
- "The question is skipped if the relay set is empty or the idempotence marker (`steps/<NN>-ship.outstanding.md` with `<!-- outstanding-end -->`) exists."
- "Outstanding items are relayed once at ship and listed on the done line, with a choice between deferral or dropping each item."

The required `OUTSTANDING:` line and the #288 hand-off remain in force.

### 2. The `assess` stage definition

`assess` is an **orchestrator stage, not a step-loop step**. It runs no receipt stubs, no fidelity audit and no `ATTEMPT:` lines, and resume rule 2 (gate re-ask) never applies to it. It is listed in the roster for position and telemetry only.

**State keys:** `step: "assess"` while it runs; `attempts.assess` (incremented per run); `failures.assess` (same two-failure cap as steps); `stop_source.assess` with values `"validation"` or `"tree"`; and a top-level `outstanding_format: 2`, written at flow creation by flows created after this amendment.

**Log lifecycle lines:** `assess begin`, `assess ok`, `assess failed (<reason>)`, `assess taken-over`, `assess skipped`, `assess paused`, plus events `assessed` and `outstanding`.

**Position:** After verify, before ship. Numbering is keyed on `state.json`'s `outstanding_format`, so flows already in flight keep their file names. A flow with `outstanding_format: 2` (created after this amendment) numbers assess `07`, ship `08` and merge `09`: receipts `steps/07-assess.md`, `steps/08-ship.md`, `steps/09-merge.md`, and the disposition marker `steps/08-ship.outstanding.md`. A flow without that key keeps ship `07`, merge `08` and the marker `steps/07-ship.outstanding.md`; if assess runs in such a flow it still writes `steps/07-assess.md`. This resolves review finding F21 (assess and ship both numbered `07`, ruled 2026-10-29) while keeping resume working for the in-flight flows, several of them paused or awaiting at `merge`, that already use `07-ship` and `08-merge`. The verifier never keys on these names: `07-assess.md` is fixed and the marker path arrives via `--receipt`.

**Stage and telemetry name:** `assess` (reported as `stage-begin`/`stage-end --stage assess`).

**Failure path:** The normal hard-stop menu (Retry while `failures.assess < 2`, Take over, Abort).

**Take over at assess:** Logs `assess taken-over`, then runs the human-only disposition relay. Every item gets a `by=human` disposition backed by an answers-file entry, and the marker records `assessment: taken-over`. The gate then accepts the marker without `steps/07-assess.md`, but rejects any `finished`, leave-as-is or assessor-option disposition, since no assessment backs them. Take over therefore always has a reachable legal marker and is never a dead end. Conversely, an `assessment: assessor` marker is rejected when the newest `assess` log line is `taken-over`, even if a valid `07-assess.md` exists, since the take-over means no assessor backed the marker.

### 3. Assessor constraints

The assessor runs as a restricted agent — no Edit, no Write (prompt-scoped only), and read-only git Bash (`git diff`, `git log`, `git show`, `git grep` only; no checkout, reset, or branch mutation). This restriction is by design: assessment is a judgment role, not an implementation role, and the assessor cannot alter code, state, or worktree. The orchestrator writes the receipt.

The unchanged-tree check is always applied and fails closed: `HEAD` and `git status --porcelain` are recorded before spawning the assessor and checked after; any change is a hard stop with reason `assess: working tree changed during assessment` and `stop_source.assess = "tree"`.

Batches are bounded at 8 items; overflow splits into further batches.

The assessor runs on **Sonnet**, because this is judgment work (ADR-0004).

**Agent file note:** `agents/flow-assessor.md` predates the #358-#360 step-agent conventions and should be conformed when next touched (adding any convention table entries or preflight procedures that land after this amendment). A dated note (2026-11-03): conforming both flow-assessor and flow-healer to the defence-block/contract-line/Step-identity convention is deferred. The convention test lists both by name with a dated reason pointing at this ADR. Flow-assessor is registered as pass-through in the Bash guard.

### Plan step hard-stop on missing agent files (amendment 2026-11-03, #446)

When a restricted agent step runs, a missing agent file, the three hook scripts
(`flow-agent-guard.py`, `flow-skill-guard.py`, `flow-bash-guard.py`), or `prompts/flow-step-contract.md`
in `~/.claude/` is a hard stop at spawn time, before the attempt is counted. The stop message names
the missing file(s) and instructs the human to run `/setup-local`. There is no general-purpose
fallback. The check gates (`commands.check` detection, step invocation, run-start preflight)
run from the orchestrator before spawning any restricted agent, per ADR-0023 §1.

### 4. Verify-first is mandatory

Every item gets `status` ∈ {`unfinished`, `already-done`} with **cited evidence**. Only `unfinished` items are offered for action. `already-done` items are always printed in a notice before ship, logged, and listed on the done line. An `already-done` item whose coverage row says `uncovered` cannot close without a human "Confirm already done" answer.

### 5. Closed vocabularies and gate rules

- `unknown` coverage rows are always asked (never finished, never marked `already-done`).
- Every human disposition (`by=human`) must have a corresponding record in the flow's human ledger (`human.jsonl`, written only by `scripts/flow-ledger.py`): a record with `kind: answer`, `step: assess`, and text lines `answer_ref: <ref>` and `sha256: <hex of the answers file>`. The outstanding gate verifies the ledger record exists and its `sha256` matches the current answers file, even under `--auto-merge`. This proves the answers file was recorded through the sanctioned script writer and has not been altered since, not that a human necessarily typed it — the orchestrator still invokes the ledger script.
- Assessment records carry typed `Disposition` fields: `id`, `disposition` ∈ {`finished`, `asked-and-answered`, `filed-as-issue`, `dropped`}, `by` ∈ {`human`, `assessor-verified`}, `answer_ref`, `option`, `route` ∈ {`leave`, `pause`, `issue`, `none`}, `url` and `reason`.
- Drop reasons must be at least 15 characters and are not in a small boilerplate denylist (`n/a`, `none`, `not needed`, `drop`, `skip`, `wontfix`).
- A drop is never `assessor-verified`.

### 6. The `--auto-merge` and epic rule (W1)

The gate runs even under `--auto-merge`. A drop needs a human answer whose entry for that item chose Drop with the same reason. Questions relay through the Ask block, which epic children inherit unchanged.

### 7. Bounded legacy-marker rule

A pre-amendment `07-ship.outstanding.md` (open issue/drop lines and the sentinel, no `format:` line) is accepted only when the flow predates the amendment: `state.json` has no `outstanding_format` key, there is no `steps/07-assess.md`, and `log.md` has no `assess` line. Even then, every derived id's unit part (`Step 3`, `D2`) must appear in exactly one legacy line. A post-amendment flow with a legacy marker fails.

### 8. Persistence rule

Each disposition is written as it is made, into a pending section without the sentinel. An issue URL is written straight after `gh issue create` returns. The sentinel is added only when the set is complete. A resume asks only the undispositioned ids.

### 9. Slice-1 decision-question shape (audit-driven)

Decision items offer the assessor's 1–2 typed options as answer choices. In slice 1 each option routes to Pause or Open an issue, recorded as `asked-and-answered` with the chosen option. The choices are never pre-selected and the assessor's options are never dropped. This allows the slice-2 finish loop to recognize assessor-option routes without interpreter ambiguity.

### 10. Slice-2 design note (deferred; boundary with #380 to be settled)

Slice 2 will add automatic finishing via loop-back for `unfinished`+`mechanical`+`in-scope` items, gated on an `--only-units` test. It will use a separate persisted finish-round cap of 2 plus a total implement/fix spawn ceiling per ship (Q3 C), where exhaustion goes to the hard-stop menu, never ship. Re-verification will be scoped by item source (W3). A `finish` route will be added for assessor options. Slice 2 adds the **third auto-remediation exception** to Decision 1 of the ADR. The boundary between slice 2 (auto-finish) and open issue #380 (Fix now / self-heal) is to be settled when either lands.

### 11. Residual risk

Under `--auto-merge`, an `already-done` item with coverage `declared` or `uncovered` closes with only the printed notice. Evidence quality is a judgment the script cannot type. This is a candidate for a slice-2 fidelity audit of assess.

### 12. Constants

- **Assessor batch bound:** 8 items per spawn.
- **Drop reason minimum length:** 15 characters.
- **Stop reason string:** `assess: working tree changed during assessment`.
- **Boilerplate denylist for drop reasons:** `n/a`, `none`, `not needed`, `drop`, `skip`, `wontfix`.

### 13. Marker and record grammar (as enforced by `scripts/flow-verify-receipt.py`)

`steps/<ship NN>-ship.outstanding.md` (`08-` for a flow with `outstanding_format: 2`, `07-` for an earlier one) starts with `format: 2`, then `assessment: assessor` or `assessment: taken-over`, then `<!-- outstanding-pending -->`, then one disposition line per derived id, then `<!-- outstanding-end -->` only when every id is dispositioned. Disposition line: `<id> | disposition= | by= | answer_ref= | option= | route= | url= | reason=` (`none` for an empty value). Assessment line in `steps/07-assess.md`: `<id> | status= | kind= | scope= | leave_as_is_safe= | cause= | evidence= | finish_plan= | verification_proof= | options=`, closed by `<!-- assessment-end -->`; `options` is `<label> => pause|issue`, joined by ` ;; `, at most two, and no label may equal a fixed choice label (`Open an issue`, `Leave as-is`, `Pause to finish by hand`, `Drop`, `Confirm already done`).

Two checks were added after the first draft of the grammar and both fail closed. **Repo binding:** a `filed-as-issue` disposition, or an `asked-and-answered` one with `route=issue`, must carry an issue URL whose `owner/repo` equals that of the flow's own `state.json` `issue_url`, compared case-insensitively; the gate reads `state.json` strictly, and a missing or unreadable file, invalid JSON, or a missing or malformed `issue_url` fails with `cannot bind issue URLs`, while a URL in another repo fails with `issue URL is not in <owner/repo>`. A flow whose dispositions need no URL (drops, pauses, leave-as-is) never reads it. **Field invariants (rule 7 of the assess check):** a `decision` record must have empty `finish_plan` and `verification_proof`, and a `mechanical` record must have empty `options`, in addition to the positive requirements (an unfinished `mechanical` record needs both finish fields; an unfinished `decision` record needs one or two options). This is what `agents/flow-assessor.md` already requires of the assessor, so a receipt that follows the contract is unaffected.

The gate prints `UNDISPOSITIONED: <ids>` (only the ids lacking a terminal disposition, plus any paused-but-unfinished ids) before failing. A `route: pause` disposition is terminal only when the current assessment record is `already-done`; otherwise the gate fails with `paused, not yet finished`. ~~A step that was taken over or hand-finished with no readable coverage contributes `<step>:coverage-unavailable` (coverage `unknown`, always asked).~~ *(Superseded by the 2026-12-04 amendment.)* A taken-over, hand-finished or accepted step contributes `<step>:coverage-unavailable` (coverage `unknown`, always asked) only when the hand-finished coverage run cannot produce a table; the item carries the verifier's reason (see Amendment 2026-12-04). `stop_source.assess` may also be `"tree"`.

### 14. Scope of slice 1

This amendment does not finish outstanding items automatically. Mechanical finishing via loop-back is slice 2, and is deliberately out of scope here.

## Amendment (2026-10-29): human-attested Accept and continue at the hard stop (#365)

This amendment adds a fifth hard-stop choice for one class of stop: a human who has read a verifier or fidelity-audit rejection and judges the output acceptable can record that judgment and let the flow continue. It is a further exception to §1's "three options … and nothing else", alongside the Rebase and Sonnet-escalation exceptions already named there. It does not change the stop itself, the verifier, or the audit.

**Decision.**

- **Human-only, never Recommended.** The option is **Accept and continue**. The orchestrator never chooses it. It cannot be reached from automatic escalation, automatic base-stale rebase, `--auto-merge`, or any fleet default. It is never marked `(Recommended)`, because a reflex pick would turn it into a bypass of the audit. It is the same human-gated shape as the Rebase option.
- **Eligibility is a default-deny allowlist in a script.** `scripts/flow-accept.py eligible` decides from typed state, not from prose judgment. It reads `stop_source[STEP]` and `stop_reason[STEP]` from `state.json`, plus the newest lifecycle line in `log.md`. It offers the option only for the closed set of (stop source, verifier- or orchestrator-owned reason prefix) pairs it lists: a fidelity-audit `reduced` finding, and the allowlisted verifier rejections (rule 7's `reduced run:`, `receipt admits deviation`, `plan checkpoint incomplete (`, and `review rulings incomplete (`). Every other reason is refused. That includes the `artifacts missing` family, missing `OUTSTANDING` or `ROUND 1` markers, check-gate reasons, and any unlisted or unknown reason. The step set is `plan`, `implement`, `review`, `fix` and `verify`. `worktree`, `track`, `ship` and `merge` are not eligible. The script also requires the step's receipt to carry `Decision: OK` and the `step-end` sentinel.
- **An agent's self-report is never eligible.** A receipt where the agent wrote `Decision: FAILED` has `stop_source == "receipt"`, and it is refused even when the text reads `reduced run:`. An agent's own word is not a verifier finding, so Accept cannot be used to excuse it. The eligibility decision does not parse the LLM-written `failed (<reason>)` log suffix, which drifts and is sometimes missing. The suffix is display text only.
- **Log event: `accepted (<reason>)`.** The attestation is a distinct `accepted` lifecycle event, classified like `taken-over` (see the 2026-10-16 second amendment). The ticket's literal `ok (accepted: …)` was not used, because resume's classifier strips a suffixed `ok` back to `ok` and would re-validate and re-stop the step. The reason is `<class>: <failed reason>`, so audit-past and verifier-past accepts can be counted apart. A Keep previous attempt restore may append `; kept-previous attempt=<J>`.
- **Trail file: `steps/<NN>-<STEP>.accepted.md`.** The trail sits beside `.audit.md`, following the per-step file convention. The ticket's `gates/` location was not used, because `state.json`'s `gates` map and the step-gate digest namespace are already used for step gates. Each accept appends one block (`STEP`, `ATTEMPT`, `ACCEPT_CLASS`, `STOP_SOURCE`, `FAILED_REASON`, `NOTE`, `ACCEPTED_BY: human`, `TS`) closed by `<!-- accepted-end -->`. The file is append-only. `record` refuses a note that contains the sentinel line.
- **Ordering and attestation.** The orchestrator runs `flow-accept.py record` first, which writes the trail file, and then logs the `accepted (…)` line. The log line is the attestation, and the file is the trail. A crash between the two leaves a trail block with no attestation. Resume then re-asks the Hard stop, so the failure is closed. `.audit.md` is never rewritten, so its `FIDELITY: reduced` stays on disk as evidence.
- **Resume treats an accepted step as ok.** Resume rule 2 widens its lifecycle grep to recognise `accepted (…)`. A newest `accepted` line skips receipt validation (rules 1–8) and the fidelity audit, logs nothing new, and goes to the step gate. The gate's digest is prefixed `accepted, not audited`. It is never re-gated on a later resume. A later `begin`, `retry`, `ok` or `failed` line supersedes it in the usual way. `failures[STEP]` is never touched, so the attempt count is unchanged.
- **Keep previous attempt keeps the acceptance.** A redo that is discarded through Keep previous attempt restores the earlier attempt. If that attempt was accepted, the flow re-logs its acceptance as `accepted (<class>: <reason>; kept-previous attempt=<J>)`, so the newest lifecycle line again reflects the human's earlier attestation. Without this, a discarded redo would re-stop a step the human had already accepted.
- **Step set and menu, widened explicitly.** The option is offered for `plan`, `implement`, `review`, `fix` and `verify`, and only where the script answers `ACCEPT: yes`. It is also offered on the post-escalation menu. Before this amendment, the 2026-10-16 fourth amendment set the post-escalation menu to `Take over / Abort`, with no Retry. That menu is now **Take over / Accept and continue (when eligible) / Abort**, still with no Retry and no Retry with sonnet. This is an explicit widening, pinned by a structural test. Accept at `verify` is covered but can never be offered today, because `verify`'s failures are check-gate reasons, and those are refused.
- **Free text.** An option pick carries no note. A free-text reply that starts with `Accept` (case-insensitive) chooses Accept and continue when the script said yes. Its remainder is the note. The option adds no follow-up question.
- **Counted, not capped.** Accepts are counted on the done line, with their classes, so the human can see how many deviations were tolerated. The count has no cap. A cap is a deferred follow-up to be addressed in a future issue.
- **Ship relays accepted implement and fix reductions.** An accepted `implement` or `fix` is read by the assess stage's `--outstanding-set`, as a taken-over step is (`accepted` is a terminal event in the same family). Its uncovered units reach the assess relay, so an accepted partial implementation is not silently closed.
- **Fleet relays the option with no `fleet.py` change.** The hard-stop `gate` ask carries Accept and continue in its options whenever the script offers it. `fleet.py` relays the label unchanged, so the fleet needs no new code.
- **Installation.** `scripts/flow-accept.py` must be linked into `~/.claude/scripts/`, by `/setup-local` or `./install.sh`. The orchestrator invokes it from there. A missing script fails closed silently: exit code 2 counts as "no", so Accept is never offered and no error is shown. Re-run `/setup-local` after pulling this change.

**Consequences.** Accept is the only route past a verifier or audit rejection that a human chooses. It is default-deny and typed, so a new verifier reason is refused until it is added to the allowlist and tested. Accepted deviations stay visible on the done line and in ship's Outstanding relay. Accepting a rule-8 rejection (for example, `receipt admits deviation`) skips the fidelity audit for that attempt, because rule 8 runs before the audit. That is accepted by design and is stated in the option description. Downstream steps are not told an accepted step was partial beyond the step-gate digest and the coverage relay. Mirroring the accept note into `human.jsonl` for downstream workers is a deferred follow-up to be addressed in a future issue.

## Amendment (2026-10-29): implement/fix receipts name their ledger run (#346)

An OK implement/fix receipt now carries `RUN_KEY:` and `RECEIPT_CONTRACT: 1` in the header block, between `CHECK_SHA:` and `OUTSTANDING:`. The Fidelity audit renders the ledger by the verified key, bound to the ticket worktree and the attempt-start epoch. The audit falls back to a time-window `locate` scan only when the receipt carries neither a `RUN_KEY:` nor a `RECEIPT_CONTRACT:` line, and it names the fallback in output. Rule 8's verify-receipt command uses `--since-from-log` on both the live and resume paths.

**Receipt lines.** OK implement/fix receipts carry two new header-block lines:
- `RUN_KEY: <run-id>` — the literal recorded from `scripts/implement-ledger.py init`'s `RUN_KEY:` line output, the same value passed to `finish --run-key`. Never sourced from memory, a prior attempt, or a `locate` scan.
- `RECEIPT_CONTRACT: 1` — a new-contract marker. Its presence signals that `RUN_KEY:` must be present and well-formed. The value `1` means "this receipt was written under the #346 contract"; a future bump will increment it. Both lines sit between `CHECK_SHA:` and `OUTSTANDING:` in the one contiguous header block.

**The marker, named explicitly.** `RECEIPT_CONTRACT: 1` is the discriminator. `CHECK_SHA:` was not chosen because the #338 check-gate amendment (prior amendment above) already requires every OK implement/fix receipt that reaches the Fidelity audit to carry a `CHECK_SHA:` line that matches the step's final HEAD. As a marker it would make every receipt strict (no fallback for any), leaving the fallback path as dead code and stranding in-flight flows started before #338 landed.

**Missing-key policy (Q2 = C).** The marker and the key are independent in their failure modes:
- If the marker is present and the key is absent, the receipt is `FAILED` with reason `receipt missing RUN_KEY (required by RECEIPT_CONTRACT: 1)`.
- If the marker is absent and the key is absent, the receipt falls back to `locate` (grandfathered). The verifier prints `RUN_KEY_SOURCE: locate-fallback`, and the auditor prompt carries `LEDGER LOOKUP: locate-fallback (receipt predates RECEIPT_CONTRACT)`.
- A well-formed key without the marker is accepted and rendered directly (backward compatibility).
- A malformed, duplicated, or below-header key always fails, with or without the marker. The validation failure reason names the defect (`receipt RUN_KEY duplicated`, `receipt RUN_KEY outside the header block`, `receipt RUN_KEY malformed`, or in the fidelity audit, a `render` exit code with a `NOT FOUND:` reason). Mismatched keys fail at render, not in the verifier; the forged-receipt residual below covers what render does not catch.
- A near-miss line (`RUN_KEY` or `RECEIPT_CONTRACT` indented, bulleted, or mis-cased, so it fails the strict column-0 match) is invalid and exits 1 with a named reason. It never takes the `locate` fallback silently.

**Ownership.**
- The verifier (`flow-verify-receipt.py`) owns the mechanical receipt facts: presence, grammar, duplicates, header placement, and the marker-gated strictness. It calls `_parse_run_ref(receipt)` at both OK implement/fix call sites (the standard path and the `--expect-model` branch), validates the two lines together, and prints `RUN_KEY_SOURCE: receipt` or `RUN_KEY_SOURCE: locate-fallback` on success. Invalid receipts print `Reason: <reason>` and exit 1.
- `scripts/implement-ledger.py render` owns the repo and epoch binding against ledger state. When called with `--repo`, `--flow-dir`, and `--step`, it re-resolves the record by key and checks: repo equality (`run <k> belongs to another repo (<r>), not <repo>`), a finite `created_epoch` (`run <k> has no finite created_epoch`), and the epoch bound against the attempt start (`run <k> created before this attempt's start <since>`). It validates and renders from one resolved record without a re-look (check-then-act, Feynman's pre-mortem). An invalid key shape is still rejected by `RUN_KEY_RE` before any path join. It also cross-checks the key against the run's own `ledger.md` `finish` event, so a key that is not the run the step recorded finishing fails at render.
- The verifier still reads no ledger state; it reads only the receipt.

**Rule 8 (live and resume paths).** Both paths now run the verifier with `--since-from-log` instead of a model-typed `--since` value. The verifier reads the attempt start from the newest `<STEP> begin` or `<STEP> retry` line in `log.md` itself. The begin/retry-line failure reasons (`no begin or retry line for <STEP>`, `malformed begin or retry line for <STEP>`, `cannot read begin or retry line for <STEP>`) apply on both paths when no bound can be derived from the log. They are exit 1 reasons and sit in rule 8's reason list after the ROUND 1 header check and before the check-gate and artifact reasons.

**Fidelity audit lookup.**
- **Key path (receipt source).** When rule 8's verifier output carries `RUN_KEY_SOURCE: receipt` with a valid `RUN_KEY: <k>` line, the orchestrator runs `python3 "$HOME/.claude/scripts/implement-ledger.py" render --run-key "<RUN_KEY>" --repo "<WORKTREE>" --flow-dir "$FLOW_DIR" --step <STEP>`. The auditor is handed the output.
- **Fallback path (locate-fallback source).** When the verifier prints `RUN_KEY_SOURCE: locate-fallback`, the orchestrator runs `locate` followed by `render --run-key "<located key>" --repo "<WORKTREE>"`, and pastes a `LEDGER LOOKUP: locate-fallback (receipt predates RECEIPT_CONTRACT)` line into the auditor prompt first.
- **Unrecognised source.** No `RUN_KEY_SOURCE:` line, more than one, an unknown value, or `receipt` without exactly one valid `RUN_KEY:` line → the step is `FAILED` with reason `fidelity audit failed: ledger unavailable (verifier gave no run-key source)`. The auditor is not spawned; this never defaults to `locate`.
- **Failure.** A non-zero exit or empty output from `render` (either path) → the step is `FAILED` with reason `fidelity audit failed: ledger unavailable` and the command's first `NOT FOUND:` stderr line appended in parentheses.

**Telemetry.** The `audits.jsonl` line gains a `ledger_lookup` field: `receipt` or `locate-fallback` for implement and fix (the `RUN_KEY_SOURCE` that rule 8 printed), and `none` for plan and review. A failed implement or fix audit records the source rule 8 printed, or `none` if it printed none. It is never absent, empty, or null.

**Residuals, stated plainly.**
- **W1: Step binding.** The key is bound to repo and the attempt-start epoch window, not to the step. A fix attempt cannot name the implement run (that run's `created_epoch` predates fix's `begin`). A second run started in the same worktree within the same attempt would still pass the epoch bound. This is recorded as an accepted residual (W1 = A in the ticket).
- **Forged receipt.** A deliberately forged receipt naming a real in-window run of this worktree is not caught by `render --repo` and the epoch bound, the same limitation #338 accepted for forged `CHECK_SHA:` lines.
- **`locate` is not retired.** The fallback lookup still exists, runs today's code-derived, repo- and time-bounded `locate`, and the #322 follow-up may use it too. The ADR does not claim "no `locate` scan is needed". It claims the primary path names its input explicitly and is not inferred.
- **Marker is agent-written.** An agent that drops both lines gets the fallback, exactly as a receipt that predates the contract does. The fallback is never silent (verifier prints it, auditor prompt names it, telemetry records it), but the fallback still runs the same code. Retiring the fallback when telemetry shows no `ledger_lookup: "locate-fallback"` rows for a period is a follow-up decision.

**In-flight consequence.** None. Marker-less receipts (all existing ones) are grandfathered and fall back unchanged. The amendment strands no in-flight flow.

## Amendment (2026-10-29): bounded self-heal for check failures and Fix now (#380)

This amendment adds the third bounded exception to the no-auto-remediation stance in §1. A failed verify check, or outstanding units at ship time, can be healed once by a step subagent, under mechanical checks, with the human merge gate unchanged.

**Decision.**

- **Bounded and non-orchestrator.** Edits happen only in a step subagent. The orchestrator still never edits code, and gains no git or check-running grant.
- **Healable classes:** `lint`, and deterministic `test` failures (the failure signature recurs on a probe re-run).
- **Non-healable classes:** base-stale (the existing auto-Rebase handles it), infra/environment (unset env vars, missing binaries, permission errors, locks such as `another cleanup is validating main`, network), timeout, `check_not_run`, `check_not_configured`, and `unknown`. The default is fail closed.
- **Mechanism.** The dedicated `flow-healer` agent (`agents/flow-healer.md`) for check heals. The `--only-units` fix/implement re-spawn for Fix now, relayed before ship only. Fix now is a stopgap; #383 proposes a longer-term mechanism. The sequencing: Fix now lands in this amendment (2026-10-29, #380); #383 is absorbed into the flow's `fix` step design (post-2026-10-29 RFC).
- **Budget.** `failures[verify]` bounds the check heal, so there is at most one check heal per flow. `failures[ship]` bounds Fix now plus ship attempts (two counters, which do not stack). A non-converging heal goes to Take over / Abort only: no Retry and no `Retry with sonnet`. Worst-case automatic spawns: 8 (4 verify-type, 1 `flow-healer`, 1 Fix now re-spawn, 2 ship).
- **Required checks.**
  - The mechanical anti-cheat scan (`scripts/anti-cheat-scan.py`): no test edits, the path lock on tests, config and CI, and the new-suppression ban on a check heal (the revert-to-pass rule was dropped, so test-only failures escalate to a human); Fix now's scan omits the test-edit rule but keeps `test-removed`, so Fix now cannot delete tests. *Dated clarification (2026-11-12, #468):* Fix now's scan omits the test-edit rule because `sha_before..HEAD` includes the re-spawned step's Round 2 and Round 4 test commits. Round 1 implementers never edit tests, in `implement` or `fix`, because each step's own Gate step 2 runs `--profile implement`.
  - Healer integrity checks: a single commit whose parent is `sha_before`; the judging scripts unchanged.
  - The complexity floor and behaviour check (`scripts/heal-check.py complexity`), run outside the healer.
  - The `HEAL:` record, plus the verifier and fidelity-audit requirements on it.
  - The merge gate always stops when any `HEAL:` record (any source or state) exists, `healed: true` is in `state.json`, or any commit matches `git log --grep '^Flow-Heal:' <bases[implement]>..HEAD`, even under `--auto-merge`.
  - The per-repo `$FLOWS_ROOT/heals.jsonl` log (for #367). The escalation rate of heals is read from it as the share of rows with `state=needs-human` (or `rejected:*`) among all rows; no extra logging is needed.
  - `/shipit`'s own gate stays stop-and-report.
  - The `NEEDS_HUMAN` escalation exit: the healer may decline, and declining is encouraged over a risky edit.
- **Grant diff.** The orchestrator's `allowed-tools` gains exactly these three lines and nothing else:
  - `Bash(python3 "$HOME/.claude/scripts/anti-cheat-scan.py":*)`
  - `Bash(python3 "$HOME/.claude/scripts/heal-check.py":*)`
  - `Bash(shasum -a 256:*)`

  The `flow-healer` agent's tools are exactly: `Read, Edit, Grep, Glob, Bash(git diff:*), Bash(git status:*), Bash(git rev-parse:*), Bash(git add:*), Bash(git commit:*), Bash(git checkout HEAD -- *)`. It has no `Write`, push, fetch, WebFetch, WebSearch, Task, or generic Bash.

**Consequences.** `flow-healer` is a capability-restricted agent, narrower than the ADR-0008 standing exception for general-purpose step agents. Its `Edit` is not path-scoped, and `git commit:*` admits `--amend`; the prompt forbids both misuses, and the orchestrator mechanically checks only the commit count, single parent, trailer, clean worktree, the three script hashes, `.claude/repo-cache.json` hash, and resolved check command hash after the healer returns (an edit outside the worktree is not detected, nor can the orchestrator verify that the healer did not maliciously edit `.claude/repo-cache.json`). These are residual risks, not eliminated ones. A healed run never auto-merges: the human merge gate always fires.

## Amendment 2026-10-30: Issue comments through Ask-based "new comment since plan" relay

**Overview:** With the `/expert-flow` helper that fetches and filters GitHub issue comments (ticket #401 implements ticket #370), the flow reads live comments at plan time and in post-plan steps, and relays new comments through the Ask block. Under `--fleet`, the Ask becomes a park (`fleet-ask.json`), and fleet processing resumes each parked ticket once the human has answered the fleet batch. Ticket #421 tracks the missing parts of the relevance-scout path (validators for scout reports, unverified-comment budget expansion). Ticket #418 (the `/expert-flow` allowlist guard work) is sequenced with this change: the issue-comments allowlist widening lands with, or after, #418's guard, and `tests/test_expert_flow.py` is re-run once #418 lands.

**Consumers that raise the Ask:** implement and fix (`/implement-with-haiku` in flow), review (`/expert-review`), ship (`/shipit`), and the orchestrator's pre-merge check. Each runs the helper with `--trusted-only --flow-dir "$FLOW_DIR"`. Deprecated planners do not consume comments. The in-flow plan step does not raise the Ask; it reads comments as planning input.

**Relay mechanism:** Every post-plan consumer that runs inside a flow, one comment per turn:

1. Fetches comments with `--trusted-only --flow-dir "$FLOW_DIR"`. The plan step's fetch time is the lower bound (deterministic, not wall-clock), and the helper marks each comment `acknowledged`.
2. Takes the first trusted comment that is not acknowledged and is not an implementation-plan comment, and raises one Ask-block question for it:
   - The question entry carries the GitHub comment id in its `comment_id` field
   - The comment is fenced in `summary`/`brief`, with the body section it touches
   - Two options, exact labels: **Continue — the plan stands** or **Stop for re-plan**. A free-text answer or any other label is a Stop.
3. Waits for the answer (END TURN). The orchestrator records the human's answer in the flow's human ledger (background `answer`, the only ledger entry this relay writes). Comments are never ledger records.
4. Re-runs the procedure on resume; the next comment is raised, or the step continues.
5. A Stop answer is a hard stop: the step writes `Decision: FAILED` with `Reason: stopped on new issue comment <id>`. Under `--auto-merge`, when comments are available, a Stop halts the merge. The comment stays unacknowledged, so a later Retry or `--resume` raises it again.

**Acknowledgement is resolved from existing artifacts.** The helper treats a comment as acknowledged when some `${FLOW_DIR}/questions/<STEP>-<SEQ>.json` entry carries that `comment_id` and the matching `${FLOW_DIR}/answers/<STEP>-<SEQ>.json` answer is Continue. There is no `answers.jsonl` and no separate acknowledgement file. Because the answers are the flow's own artifacts, a comment answered Continue is raised once per flow, including across Retry, `--resume` and `--fleet`.

**Fleet.** Under `--fleet` the Ask parks as `fleet-ask.json` instead of asking. A repeated ask under `--fleet` parks again only when the previous answer was not Continue; ack-from-artifacts is what makes a Continue answer raise-once.

**Lower bound:** The plan step records its fetch time and the comment ids it showed the planner in `${FLOW_DIR}/plan-issue-snapshot.json` and `${FLOW_DIR}/plan-comment-ids.json`. Post-plan steps treat later, unacknowledged comments as "new since plan".

**Scout policy (fail closed).** Unverified comments reach the plan step only by an explicit, valid `include` verdict for their id. A missing, malformed or unrecognised verdict drops the comment, and finalize re-applies the budgets after dropping. Scout report validators and budget expansion are tracked by #421.

**See also:** ADR-0008 amendment 2026-10-30 for the standing exception on which general-purpose steps read issue comments, and for the statement that deprecated planners do not consume comments.

## Amendment (2026-11-01): fix-mode coverage reads the Doing-it File cell (#409)

**Context.** `fix` coverage enumerated `D<n>` units from the action plan but located their files by searching for `### D<n>` headings. `claude-action-plan.md` has no such headings: the Doing-it findings are rows of a table. The lookup found nothing, so every fix row was `unknown` with `no extractable evidence (no files in table row)`, and the assess stage asked about every one of them. The #358 flow shows this: 18 Doing-it rows, all `unknown`, all with files named in the File column (`fixtures/coverage-fix-358/`).

**Row contract.** Doing-it table rows are numbered `D1..Dn` in table order. The File column is located by header text (case-insensitive `file`), not by index. The parser is shared with the unit enumerator, so the set of `D` ids the verifier counts and the set it classifies are the same. Decided and measured ruling directives never take `D` ids.

**Classification (fix mode only).** The File cell is split on `;` and `,`, with backticks, the `:…` suffix, `~` and whitespace removed. A token containing `/` is a candidate path. A token without `/` survives only when it exactly equals a name in the diff (for example `CLAUDE.md`). Fragments such as `1758-1777` or `~1350` are not paths and are dropped. Matching is exact string equality, with no suffix matching. Then:

- no surviving token gives `unknown` (`no extractable evidence (no files in table row)`);
- no surviving token in the diff gives `uncovered` (`not in diff: …`);
- a token in the diff that no other Doing-it row names gives `covered` (`files in diff: …`);
- a token in the diff that another row also names gives `unknown` (`file shared with D<k>, …`).

A shared file is not evidence that a particular row was finished, so it stays `unknown` and is asked. Implement-mode coverage is unchanged and still uses `### Step N` sections.

**Reconciliation.** The 2026-10-21 text that names `D<n>` directives as the fix units still holds, but the unit set is now the Doing-it table rows, not `### D<n>` headings. The 2026-10-27 rule that `unknown` coverage rows are always asked still holds. This amendment narrows how `unknown` is produced: fewer rows are `unknown`, because a row with a file that is in the diff and owned by no other row is now `covered`. It does not change the always-asked rule for the rows that remain `unknown`.

**Consequences.**
- Fewer `unknown` rows reach the assess stage, so fewer questions are asked for fix steps.
- Rows whose File cell names a path not in the diff are now `uncovered`. A fix receipt that declares no outstanding item for them can now produce `FIDELITY: reduced plan coverage`. This is the intended effect of the fix, and it can change the verdict of a flow that previously passed.
- Coverage files written by a run before this amendment keep their all-`unknown` content. They are not recomputed, so an in-flight flow resumed after this change still asks about those rows.
- Downstream, #380 (the planned relay of fix coverage to later steps) reads these classifications and should be checked against this contract.

## Amendment (2026-10-30): the human ledger is binding (#288)

The human's written directions during a flow are now mechanically enforced: every later step that can act on a direction carries it to ship, and a direction that is not carried is an explicit stop. This amendment documents the design, the closed set of reason strings, and the scope table that make the enforcement work.

**Decision.**

1. **Q1 = C: the verifier stays read-only, and the orchestrator marks once, at the ship close-out.** The flow is carrying a direction when a receipt lists its seq in `Addressed:` and carries no hard stop. `addressed` means "the flow carried it to ship"; `addressed_by` names the last receipt that listed the seq. The verifier does not mark; it only validates that `Addressed:` lines exist and cover every owed seq. The orchestrator is the only marker and marks once, idempotently, at ship via `flow-ledger.py mark` calls derived from the verifier's live `--ledger-close` output.

2. **The scope table and the D1 binding rule.** An owing step is one of `plan`, `implement`, `review`, or `fix` in that order. A `direction` record with origin step O is owed by every owing step at or after O. A pending direction binds each later owing step: plan, implement and fix all owe a direction given at plan; review and fix owe a direction given at review. Track, verify, ship and merge owe nothing but still carry `Addressed: none` in their receipts. A pending `question` record is owed by the step whose receipt answers it. Redo step 8 and Accept-and-continue item 4 no longer mark `addressed`; they defer to ship close-out. The lineage end is keyed on `redo_archive`, not status. `parked` marks are unchanged.

3. **The Redo change and the absolute-`--by` defect.** Step 8 deleted the `mark … addressed` call; it keeps `redo_archive: null`. Accept-and-continue item 4 (in the hard-stop menu) deleted the `addressed` mark; it keeps `redo_archive: null`. The redo-lineage definition is rewritten: the condition "that record is not closed (`parked`/`addressed`)" is replaced with "`redo_archive` is non-null and the record is not `parked`". The three `addressed` rows in the "Ledger status on every exit" table are rewritten as "stays `pending` (closed at the ship close-out)". This removes the defect: both sites today pass `--by "$FLOW_DIR/steps/<NN>-<STEP>.md"`, an absolute path that `flow-ledger.py`'s `validate_relative_path` rejects, causing non-zero exit and a hard failure. With close-out deferred, Step 8 and the Accept item no longer call `mark`.

4. **`Addressed:` grammar and the versioning gate.** A required `Addressed:` line on OK receipts of flows created after a receipt-format version (`ledger_format: 1` in `state.json`; pre-version flows exempt; one-time resume print; ledger read error is a hard failure). Grammar: exactly one line `Addressed: none` or `Addressed: <n>[, <n>…]`, outside fenced code. On `--resume` of a pre-version flow whose ledger holds pending `direction` records, those seqs are printed once, with no hard stop. That is Carl's pushback, accepted on continue.

5. **The D2 match rule, with Carl's limit sentence.** A plan step references each owed seq in `decisions.md`'s three entry forms — decided (D), worth-a-look (W), question (Q) — via a word-bounded `seq #?N` token (regex `(?<!\w)seq\s+#?N(?!\d)`, case-insensitive), or a quote at least 20 characters when the record is longer, or the whole record when it is shorter. Carl's limit: a reference shows the direction was considered, not that it was honoured. The auditor's call is whether it was.

6. **D3 sentence.** Checkpoint option picks and free-text answers are not mechanically enforced at implement or fix; the fidelity auditor compares the plan's accepted rulings against the diff.

7. **D4: Redo is the only `direction` producer until #277 and #391.** A structural test pins the Redo procedure as the only `--kind direction` site. Other human text goes in as `answer` or `gate_note`.

8. **Q4 = B: parked records join the assess relay with fixed choices, bypass the assessor, and inherit the `--auto-merge` block.** Parked records are persisted in the assess relay with their own fixed layout: `Open an issue` / `Drop` / `Keep parked`, and they always go to the human ask (item 10, Step 6.6 onwards), never to the assessor. Their disposition is recorded, and drop reasons must be at least 15 characters. The `--auto-merge` block applies: the gate runs even under `--auto-merge`, so a drop still needs a human answer. That is Carl's improvement, accepted on continue.

9. **Dormant checks, each named with its producer ticket.** The `question` stop (#277), parked items (#277), and #289 dictated replies — marked as dormant in the amendment and activated by their producer tickets. No speculative implementation.

10. **The triage cross-check.** When a `Human ledger (from /expert-flow)` block or a `Plan rulings (from /expert-flow)` block is present, *Doing it* items that would contradict a pending direction or a plan ruling move to *Needs you*. Every *Needs you* item is relayed; a human ruling already on record may be quoted as context, but never resolves the escalation. Ticket comment 2.

11. **Who makes the honoured-checks.** The fidelity auditor is the existing `expert-scout` (Haiku, `agents/expert-scout.md`), as for its current coverage judgment. The "listed but not honoured", "declined without ruling" and "plan ruling contradicted" items are judgments made by a Haiku scout, a weaker backstop than the mechanical checks. This is a residual and is recorded here.

12. **The Accept-and-continue asymmetry.** The new mechanical verifier reasons (`human direction unaddressed`, `receipt: Addressed line missing`, the `ledger:` and `unanswered question` reasons) are not Accept-eligible; they stay default-deny. But the new `FIDELITY: reduced …` verdicts (`… human direction declined without ruling`, `… not honoured`, `… plan ruling contradicted`) are Accept-eligible through the existing `reduced run (audit): ` prefix entry. This is intended: a missing claim is a hard omission that only Take over clears; a judgment that the human can read and overrule is exactly what Accept and continue exists for.

**Hand-offs closed.**

- **:561** ("until #288 adds a `mark` caller") — satisfied: steps no longer call `mark`; only ship close-out does (Q1 = C).
- **:587** (enforcement out of scope) — satisfied: Steps 4 (per-step checks) and 6 (orchestrator ship close-out).
- **:661** ("#288 will tighten that meaning") — satisfied: `addressed` now means "the flow carried it to ship" (item 1).
- **:777/:781** ("#288 reads `OUTSTANDING:` and the relay set") — satisfied: Q4 = B reuses the assess relay (item 8).

**Stale text fixed.**

- **:545** (mention of the verifier calling `mark`) — fixed: the verifier is read-only; only the orchestrator marks.
- **:547** (the orchestrator grant already includes `mark`) — confirmed: the grant is unchanged.

**ADR-0025 table row updated.** The ADR-0025 table row for "Ledger enforcement | #288" is updated to point at this amendment.

**Sequencing paragraph.**

This amendment is the final enforcement layer for #358 (restricted steps), #346/#380/#399 (Outstanding relay), #277/#289/#391 (new record producers and question stops), and #359/#360 (general-purpose step agents). It is separate from and lands after #287 (which carried the ledger to review via the Triage Chief). It depends on the assess stage from #383 (slice 1), which hands off the parked-items disposition to the orchestrator. Item 10 (the triage cross-check) runs as part of the review step's Triage Chief. Item 11 (the fidelity auditor) runs on a Haiku scout (the existing `expert-scout` agent, per ADR-0004) and is the only judgment backstop beyond the mechanical verifier; an escalation to Sonnet is an Open Item. The named dormant checks (item 9) are inert until their producer tickets ship code that writes those records.

## Amendment (2026-11-01): environment chores before the check (#417)

This amendment adds two pre-step environment chores to `/expert-flow`: making dependencies current for the branch's lockfile, and resolving the check command before implement. Neither is a remediation of a failed step, so §1's "no auto-remediation" stance still holds for every failure. The chores stop only for the same reasons a precondition can stop, and a stop is answered with the existing hard-stop menu.

**Decision.**

- **Deps chore at worktree time.** After the ticket worktree is created and verified, and before the `.claude/flow-run` marker and hand-off, the worktree step runs `python3 -m scripts.workflow.cli deps ensure --worktree <WORKTREE> --main-worktree <MAIN_WORKTREE>` with no `--base`. The worktree receipt gains `DEPS: <result>` and `CHECK_SOURCE: <source | unresolved>` lines. `current` and `installed` print one line and continue. `skipped` and `ambiguous` are recorded, printed as a warning, and the flow continues. `failed` for a detected lockfile or an explicit `commands.install` is a worktree-step hard stop through the existing menu, or a park under `--fleet`.
- **Deps precondition before implement, fix and verify.** Before the orchestrator spawns `implement`, `fix` or `verify`, including the verify re-run after an auto-rebase and any Retry of those steps, it runs `deps ensure --base origin/<default branch>`. The base is the flow's real base ref, not `bases[STEP]`, which is a per-step ticket-branch SHA. `current` and `installed` record a `deps` entry `{step, result, at}` in `state.json`, so the action is never silent. `manifest-changed` and `failed` stop before the step is spawned, through the hard-stop menu (or a park under `--fleet`). Review and ship need no precondition: review does not run the check, and ship follows verify with no edits in between.
- **Bounded and logged, not remediation.** The chore runs before a step, never in response to a failed one. It is limited to a closed table of frozen installs from the root lockfile (`npm ci`, `pnpm install --frozen-lockfile`, `yarn install --immutable` for Yarn 2 and later or `yarn install --frozen-lockfile` for Yarn 1.x, `bun install --frozen-lockfile`), or to an explicit `commands.install` read only from the main worktree's `project.yaml`. It runs with fixed argv, `shell=False`, stdin closed, a hard timeout, Corepack prompts disabled, and a redacted output tail. It never runs a non-frozen install, never runs after a failure, and grants no package-manager tool to the orchestrator. Results are logged in the receipt and `state.json`. Deps are judged current by a lockfile-hash stamp, which is deleted before an install starts and written only after exit 0.
- **Manifest-change gate.** If `package.json`, any table lockfile, an install-config file (`.npmrc`, `.yarnrc.yml`, `.pnpmfile.cjs`, `bunfig.toml`) or a file under `.yarn/releases/` differs between the merge-base of the base ref and `HEAD` (committed or uncommitted changes count), the chore does not install. It stops with `manifest-changed`, naming the added or changed packages. Retry records the human's approval of the current manifest hash (`deps ensure --approve-manifest`), after which the frozen install runs. A later manifest edit re-arms the gate. The gate does not apply at worktree time, because the branch equals its base. The orchestrator passes `--approve-manifest` only on a human's Retry at that stop.
- **Precondition stops do not count.** A `manifest-changed` or `failed` precondition stop never ran the step, so it does not increment `failures[STEP]`. Retry of such a stop does not consume the two-attempt cap, which is unchanged for real step failures.
- **Exit 126/127 is unchanged.** A genuine exit `126` or `127` inside a step remains a `check-not-run` hard stop, as the 2026-10-26 amendment states, and that wording is not edited. The precondition makes a missing dependency before the step unlikely. It does not reclassify an exit inside the step. A dependency the agent adds mid-step still fails once inside that step and counts (an accepted residual).
- **Check resolution and ask-once placement.** The worktree step runs `checks ensure-check`. It detects `package.json` `scripts.check`, writes the command into the main `repo-cache.json` with the sidecar `commandSources: {"check": "package-json"}`, and asks nothing. If the check still does not resolve, the flow asks once at plan time, before the plan step is spawned, and again on a resume while it is unresolved. The question is asked through the Ask block and lists the sources tried. A `CLAUDE.md`-derived candidate appears only as a pre-filled suggestion labelled "from CLAUDE.md, unverified". The answer is persisted with `checks record-check-answer`. `--command` text-appends `commands.check` to the main `.claude/project.yaml`, and `--opt-out` appends `checkOptOut`. If persistence is refused or does not re-resolve, the orchestrator prints the exact line to add and stops before implement. It never guesses. Under `--epic`, the first child asks and its siblings resolve from main.
- **Who may persist what.** The CLI writes a `package.json`-detected command only into the main `repo-cache.json`, with provenance. Only a human's answer is written to `project.yaml`. A `CLAUDE.md`-derived command is never persisted without a human.
- **Fleet.** Under `--fleet`, the plan-time question becomes a park. `/expert-fleet` resolves the check once against main before launch and refuses to launch if it still does not resolve (ADR-0025, amendment 2026-11-01), so tickets normally never park on it. The deps chore runs unattended inside each ticket: a successful chore never parks, and a `failed` or `manifest-changed` chore parks. Fleet install inherits the outcome of #382 (`bypassPermissions` on unattended agents). The chore runs with the same process permissions as the ticket's own step agents, so it is no safer than #382's resolution leaves those permissions.
- **Accepted residual: a CLAUDE.md-derived command persisted by /shipit is sticky.** `/shipit` keeps an existing non-empty `commands.check` that it did not detect, so a command `/shipit` persisted from `CLAUDE.md` prose stays until a human changes it. A value the detector wrote (`commandSources.check: package-json`) may be replaced when `/shipit` detects a different command, so a package-manager migration corrects it. The same residual is recorded in `docs/workflow-cli-invariants.md` (Decision 8).
- **CLI-owned writes and install subprocesses.** The CLI's writes outside the flow-directory prefix (the main `project.yaml` answer, the main `repo-cache.json` check, the deps stamp) and its install subprocesses are permitted and bounded by ADR-0013 Amendment 10.

**Consequences.** The chores are bounded: no new counter, no retry beyond the human's Retry, and no change to the two-attempt cap. Every deps result is printed as one `DEPS:` line, which is `current | installed | skipped: <reason> | ambiguous: <files> | manifest-changed: <packages> | failed: <reason>`, and any output tail is redacted and bounded before it reaches a receipt, `state.json` or a park file. The check question is the one new question a flow can ask before implement, and it is asked at most once per unresolved check. Fleet install is only as safe as #382's resolution.

**Issue overlap (#424, #425).** The fleet self-heal ticket #425 overlaps the dependency-install failure handling decided in this amendment: the `failed` and `manifest-changed` stops, the Retry and `--approve-manifest` path, and the fleet park. #425's scope should be reviewed and edited to match this amendment before that work starts. This amendment does not edit #425 or any other GitHub issue.

## Amendment (2026-11-02): Pre-run unit sizing and sequential split for multi-unit runs (#419)

This amendment moves "Pre-run size checks and automatic sequential split of a single-unit plan" from "Still out of scope" into scope, specifying what is and what is not automatic, what is model-owned versus script-owned, and the record schema for unit state and progress.

### 1. What is in scope

Pre-run size checks and sequential split are in scope. Both are deterministic or model-judged INSIDE a run; neither is automatic remediation after a failure. The script (`scripts/unit-sizing.py`) computes provisional unit boundaries and reports estimated unit count; the model owns the final decision to split sequentially when coupled work is detected. Sequential split applies only to multi-unit runs (UNITS > 1) on the implement step when model-judged as needed, and the units are launched one at a time from a shared worktree, each branched from the post-commit HEAD of its predecessor.

### 2. Ownership: script-provisional vs. model-judged

- **Script owns:** `scripts/unit-sizing.py` computes `MIN_UNITS`, a lower bound on unit count. The per-unit ceilings (defaults: 8 steps / 12 files / 16 findings) are provisional upper bounds only; enforcement is deferred pending calibration via `TURNS_USED` measurement (issue #325 tracks the unblock). This is a mechanical minimum that does not guarantee optimality. The receipt records the ceilings via `UNIT_CEILINGS:`. The script never split-attempts on its own.
- **Model owns:** Boundaries and basis (ADR-0012's bounded judgment). The model reads the plan, sizing metadata, and coupling hints, and decides whether to split, on which plan steps, and (for sequential mode) in which order. A single-unit run is never split; a multi-unit run where the model does not detect coupling proceeds in parallel on Haiku (unit-per-worktree, independent trees). Coupling (cross-unit dependencies) is detected heuristically from the plan prose and triggers sequential mode.

### 3. Sequential mode on multi-unit path

When a multi-unit run spans coupled work (dependencies between units), sequential mode is selected: one worktree and unit-launch at a time, each new unit branched from the post-commit HEAD of the previous unit's completed step (so unit N+1 starts with unit N's committed changes as its base). Sequential mode does not change `FAILURE_CLASS` tracking: failure remains `other` (no special handling for sequential runs). `FAILURE_CLASS` and dormant-path condition 3 are unchanged: no automatic escalation for multi-unit runs, regardless of mode.

Overlapping ownership (script and model decisions on unit scope) is permitted only in sequential mode, where commits are serialized. In parallel mode, each unit is independent and the model's boundary decision is final.

### 4. Unit record schema and lifecycle

Every implement or fix step maintains a typed unit record, written by `scripts/unit-progress.py` (record-only authority, single writer). The record lives under `FLOW_DIR/units/<STEP>/` with two files: `units.json` (unit list and metadata, versioned schema) and `progress.json` (per-unit progress state). Both files are scoped records under `FLOW_DIR`, written at every committing path and on explicit progress checkpoints.

- **Schema versioning:** The record carries a version field. On mismatch with the orchestrator's expected schema, the flow ejects to the human with a `unit-record-mismatch` FAILED receipt, print summary, and a record-eject recovery step. A crash between commit and record write is an accepted cost: the flow ejects on resume, same procedure.
- **Base tracking:** Each record holds `anchor_sha` (= `bases[STEP]`; the base for the step before any split) and per-unit `base_sha` (each unit's branch base). Scoped retries (e.g., `scoped-a<k>` for coverage retry) reference the anchor.
- **Unit-Id in commits (log-only):** The `Unit-Id:` commit trailer is logged for telemetry and never read by the orchestrator. It is informational only.

### 5. Relabelled Retry for single-unit plus turns-exhausted

For a receipt with `UNITS: 1` and `TURNS_EXHAUSTED: yes`, the hard-stop Retry option is relabelled **"Retry, split finer"** to signal that the human may choose to apply the partial-work contract (keep or reset) and re-run the unit split at a finer granularity. This is user-chosen, receipt-dependent, not automatic, and subject to the existing two-attempt cap per step. No fifth option is added; the "Retry, split finer" label is the only change to the menu. The relabelling is ruled out by Decision 1's "nothing else" for multi-unit runs: ADR-0004's "never automatic for multi-unit runs" still holds. This option is only offered before an escalation. A split-finer re-run uses `implementer_model[STEP]` when set, otherwise Haiku.

### 6. Every implement/fix re-run passes `--partial-base`

On any Retry (including "Retry, split finer"), every implement or fix re-run passes `--partial-base <bases[STEP]>` to the unit coordinator. The `--partial-base` flag sets the anti-tamper base for plain Retry, ensuring that partial work (code modified since the step began) cannot be committed unless the orchestrator calls the partial-work contract (keep or reset prior to split). This is the enforcement mechanism for Retry-without-remediation.

### 7. SPLIT_ATTEMPT log line and SPLIT_BASIS sentinel

- **Log line format:** `<ts> <step> SPLIT_ATTEMPT {json}` — one line per split decision or stop. The JSON carries: `units` (final count), `split_basis` (the choice: `none`, `sequential`, `parallel`, or `failed` if no split was decided before the stop), and any metadata.
- **SPLIT_BASIS sentinel in record:** The record includes a top-level `split_basis` field matching the log line value. On stops before the split is decided (e.g., human Abort before model responds), the sentinel is `none`. FAILED receipts with `SPLIT_ATTEMPT` absent or `split_basis` missing are accepted on retry without causing a schema-mismatch eject.

### 8. Manual acceptance procedure

On a scratch repo, run `/expert-flow` (or `/implement-with-haiku` with `FLOW_DIR` set) on a 12-step plan with 15+ files exhibiting cross-unit coupling (e.g., Step N and Step N+1 depend on shared data structures). Force unit 2 to fail during its build check (deliberately break a dependency until fixed in unit 3). Choose Retry from the hard-stop menu. Confirm: (a) the prefix (units 1 and completed prior units) is kept, (b) only pending units (2 onwards) run, (c) the final receipt is OK with `SPLIT_BASIS: sequential` and `UNITS >= 2`, and (d) `log.md` has one `SPLIT_ATTEMPT` line per attempt. Record the cold-build cost per unit (measure wall-clock time for each unit's setup, tree checkout, and compile pass). The acceptance procedure confirms the implementation and records the cost in the PR description.

### 9. Open items

- **Sanctioned reset after a record eject:** When a record mismatch ejects the flow, the human can apply the partial-work contract (keep or reset) before resuming or retrying. Reset means rolling the code back to the step start (via `git show <SHA> | git apply -R`) before continuing. No delete or force-push is used; the reset is a staged read-only operation. This is an open item requiring a recovery script and procedure document.
- **Cold-build cost per sequential worktree:** Measure and document the cumulative cost of spawning N sequential worktrees and running each unit's setup, compile, and check. This informs slice-2 decisions on automatic parallel-to-sequential conversion thresholds.
- **Whether incident run 58B51AB9 ended on the turn cap or context exhaustion:** A dogfood incident run requires post-analysis to determine if it hit `maxTurns` or model context exhaustion. This is informational for future turns-source calibration.
- **Low-priority follow-ups:** (i) Add a split-attempt row to `scripts/implement-ledger.py` for telemetry; (ii) Rewrite `units.v2.json` tail (deferring the tail-rewrite optimization until the v1 schema is stable and no other changes are pending).

### 10. Consequences

A `/expert-flow` run on a 12-step coupled plan now sizes units automatically, splits sequentially when coupled work is detected, and persists unit state in a versioned record. Partial failures in sequential runs surface properly and require explicit human disposition (Retry with finer split, Take over, or Abort). Retry does not auto-remediate; the partial-work contract applies on each retry. Cold-build cost is measurable and logged for future threshold tuning.

## Amendment (2026-11-02): one question renderer for flow and fleet (#421)

This amendment fixes a context-loss bug in `/expert-fleet` and gives flow and fleet one renderer for the context that travels with a question. It refines the "Context travels with the question" rule in `prompts/flow-reference.md` (Ask block, step 2). It does not change the question-file schema, `fleet.py`, or ADR-0025.

**The bug.** The fleet did not show each parked question's context (`summary`, briefs, or the `context_path` fallback) to the human before the form, which is the bare-form failure the Ask block exists to prevent. Ticket item 1 of #421 is this fix.

**Decision.**

- **One renderer.** `scripts/flow-render-questions.py` renders a question file for both `/expert-flow` and `/expert-fleet`. A report-kind file renders to markdown. A form-kind file renders to JSON batches of at most four questions each, where each batch carries a `preamble` and ready `ask` entries. The renderer prints `summary` once, then each question's `brief` verbatim, or the `context_path` file's contents when a file carries neither.
- **`--out`, then `Read`.** The renderer always writes to a `--out` file. The caller then `Read`s that file and prints it. The reason is the Bash-preview limit. A Bash result is not shown to the human, and a large Bash result comes back to the model as a truncated preview. Real form files reach about 13.5K characters and the fleet inbox about 36K, so the rendered output must not travel through a Bash result. The fleet writes under `FLEET`, and flows write under `FLOW_DIR`.
- **Sixth orchestrator script grant.** The orchestrator's added script grants go from five to six, with `scripts/flow-render-questions.py` as the sixth.
- **Header cap, `--prefix` only.** #304 ruled that headers are never truncated. This amendment reverses that for fleet headers only. When the caller passes a `--prefix` of `#N`, the renderer caps the whole header, prefix included, at 12 characters. `/expert-flow` passes no prefix, so its headers pass through unchanged. Producers should put meaning in the first characters of `header`.
- **No `<id>:` label.** The preamble carries no `<id>:` label. Each brief is printed verbatim, because it carries its own `#### Q[n]` heading. `id` stays only in `questions[].id`, to map answers back. This is consistent with #304's ruling Q2.
- **Gates bypass the renderer.** Step gates (Continue, Redo, Pause, Abort) and the hard-stop menus do not go through the renderer. Their text is unchanged. Only report and form question files are rendered.
- **Failure contract.** The failure contract was confirmed by the human.
  - A missing script, or a crash of the script, falls back to the raw print of the question file's context, with a `/setup-local` warning. This holds in both commands.
  - An invalid file (exit 3 or 4, including duplicate question text on exit 4) is not a fallback. In `/expert-flow` it is a `question file unreadable` hard stop, recorded as `FAILED`, the same outcome as an unparseable file in common step 1. In `/expert-fleet` the ticket is reported and left parked, and it does not count as open inbox. A fallback there would collide in the answer mapping.
- **#304 unchanged otherwise.** #304's compression and caps stay where they are. This amendment changes only what is rendered and how the header is capped under `--prefix`.
- **Untouched: `fleet.py` and ADR-0025.** The `/expert-fleet` dispatcher is prose the model follows; `scripts/fleet.py` is deliberately not modified (per ADR-0025 §6). The fleet's parking and resume behaviour is unchanged. Only the question file presentation changes, through the shared renderer.
- **Dispatch-loop changes (INTERIM).** The dispatcher implements five temporary changes pending a follow-up move to fleet.py (#426):
  - The "skip-delivered" rule: the dispatcher does not re-ask a question once delivered to the fleet.
  - The "unrenderable-parked" rule: a question file the renderer cannot read parks the ticket and is not retried by the dispatcher.
  - The `del(.question_data)` inbox slimming: answered questions are removed from the fleet's inbox to save memory.
  - The `delivering #N` echo: the dispatcher prints progress as it relays each parked ticket's answer batch.
  - The one-ticket-per-call rule: each /expert-fleet dispatcher invocation processes one ticket to completion.
  These five rules are symptoms of holding unrenderable state and per-call chunking in the model's memory rather than fleet.py. They remain until the dispatcher logic moves into fleet.py and the fleet is dogfooded on #426.
- **Producer header checks (follow-up).** Producers should verify that `header` text puts meaning in the first 12 characters (the cap under `--prefix`), so that fleet headers are not truncated in a way that loses distinction. This is not enforced; it is a convention producers must observe.

## Amendment (2026-11-02) — fleet heal is a further bounded exception (#425)

This amendment adds the fleet heal to §1's list of bounded exceptions to "no auto-remediation". The list is now four, and slice 2 would be the fifth (the count is reconciled here, since the 2026-10-27 and 2026-10-29 wording called them "third").

- **What the fourth exception is.** `fleet.py` (ADR-0025's 2026-11-02 amendment, `scripts/workflow/heal.py`) may run one allow-listed environment tool in a stopped or failed ticket's worktree, between runs, once per cause per ticket. The only tool shipped is `install`, a wrapper over the deps precondition's `ensure_deps`, run under its existing gate. It edits no code, writes no flow file, and answers no gate.
- **Where it runs.** Outside the flow. This orchestrator and the flow steps are unchanged by it, and no flow step runs the heal. A heal is recorded in the fleet's own state, not in the flow's `steps/` or `state.json`.
- **Accept and continue.** The heal never reaches or selects Accept and continue. A human can still choose it at a parked hard-stop gate, as Fleet mode already states; no fleet default, heal or retry path picks it.
- **Unowned accounting.** The flow-side `failures[STEP]` counter is not changed by the heal. The heal attempts only while `failures[STEP] < 2`, and the question of how the flow's own counter should behave is unowned. It must be revisited before any switch to fresh resume.

## Amendment (2026-11-04) — Unknown-skill auto-retry is a fifth bounded exception

Evidence: three flows stopped with `skill invocation failed: Unknown skill: <name>` (`implement-with-haiku` 2026-10-31 on one private project; `expert-review` 2026-11-04 on two others). The command files and `~/.claude/commands/` links were intact and unchanged. A freshly spawned context sometimes comes up with an incomplete skill registry, and the Skill tool rejects the call before the command runs. The cause is in Claude Code, not this repo. The same failure shows as `Unknown command: /x` on the first prompt of fresh interactive sessions.

- **What the exception is.** Hard stop item 2a re-spawns the failed step once, without asking, when its own validated receipt says exactly `skill invocation failed: Unknown skill: <S>` and `<S>` is the skill that spawn carried.
- **Why it is safe to automate.** The error is returned before the command body runs, so there is no partial work to repair and nothing for the orchestrator to judge. A different skill name (a nested call failing inside a command that already ran) is never retried. It edits no code, runs no check, answers no gate, sets no `healed`, and does not suspend `--auto-merge`.
- **Bound.** One retry per step per flow (`skill_retries[STEP]`), only while `failures[STEP] < 2`. A second failure of any kind goes to the ordinary Retry / Take over / Abort menu, so the two-attempt cap is not widened.
- **Not a fix for the cause.** If the registry gap also hits the retry, the human sees the same hard stop as before. Reporting it upstream remains open.

## Amendment (2026-11-02): resolved File-cell basenames and script-anchored already-done for unknown fix rows (#435)

This amendment narrows the rules for unknown coverage rows in the assess stage by adding a frozen evidence artifact at fix-audit time, enabling the script to verify that a fix touched an area cited in an assessment, and allowing some unknown rows to be dispositioned `already-done` without reaching the human.

**Decisions.**

- **Q1 = BOTH (confirmed round 2).** An `unknown` fix row may close as `already-done` and `assessor-verified` only when both of these pass against the frozen artifact. (B) The row's own File-cell range is in bounds and overlaps a new-side (tip) hunk within `RANGE_OVERLAP_SLACK = 3` lines. (A) The assessor's evidence cites an anchor that the script verifies. Otherwise the row stays `unfinished`+`decision` for the human.

- **Q2 = C.** In fix mode, a File-cell token resolves by exact match first, then by a unique whole-path-component suffix match against the changed set. A match against more than one changed file is ambiguous and stays `unknown`. Owners are keyed on the resolved path. Globs, `..`, absolute paths and trailing-`/` tokens never resolve. A resolved token whose cited range ends past the file's line count at the frozen tip is misattributed and makes the row `unknown`. The suffix match is blind to unchanged same-name twins (Q2 option B was rejected).

- **Q3 = A.** Issue filing searches by `FLOW_ID` with a local exact body-line match. The filing id grammar widens to admit real ids like `fix:D1` and `fix:round3-pass1 finding 2`. The raw id never enters a search string.

- **D1 (accepted, round 1).** The fix step's changed files and new-side hunks are frozen at fix-audit time in `steps/<NN>-fix.evidence.json`. `check_assess` reads only that artifact and never recomputes `bases[fix]..HEAD`. This prevents a rebase from changing the verdict after a Pause.

- **D2 (accepted, round 1).** On a Pause, finish all forms and pause once. Each form is its own `assess-<SEQ>` pair with its own answers file and ledger record. A resumed flow replays every answers file not yet reflected in the marker, not just one.

**Narrows the 2026-10-27 rule** "`unknown` coverage rows are always asked" and the 2026-11-01 classification sentence ("Matching is exact string equality, with no suffix matching"). When a `fix:` item carries coverage `unknown` and its File-cell can be resolved to a single changed file, the assessor receives the resolved path. In fix mode a token resolves by exact match first, then by a unique whole-path-component suffix match against the changed set (`deps.py` matches `scripts/workflow/deps.py` when that is the only changed match, but is ambiguous when there are two). Ambiguous tokens, shared files, and ranges past the line count each stay `unknown` with specific evidence text.

**The frozen artifact.** At fix-audit time, after the fix coverage run classifies the Doing-it rows, a frozen artifact is written: `steps/<NN>-fix.evidence.json`. It contains the base and tip SHAs, the changed files, new-side (tip) hunks (per file: `[start, count]` from the `+` side of `git diff -U0`), line counts for each file at base and tip, fix commits, and for each Doing-it unit, its resolved path and cited ranges. Classification, bound checks, and the verify receipt's `check_assess` rule 5 all read only this artifact, so the verdict does not depend on rebases or live `git diff` recomputes. When the artifact is missing or unreadable, the relaxation never applies, and `unknown` rows are asked. The coverage table is written at the same time to `steps/<NN>-fix.coverage.txt` with a SHA256 hash; both STUB sites (the generic pre-spawn supersede in the implement/fix loop, which a Fix now re-run also takes, and the fix-audit supersede) overwrite the artifact with `{"format":1,"available":false,"reason":"superseded"}` so a superseded attempt's evidence is never read. A Fix now re-run also writes a fresh artifact. If `git merge-base --is-ancestor` fails, the changed-files lookup or the tip resolution fails, or a changed file that still exists at tip cannot be read (`git show` fails), the artifact writes `{"format":1,"available":false,"reason":...}` and the relaxation never applies.

**What it proves.** The check proves that a cited location was touched by the fix step, not that the finding was fixed. Under `--auto-merge` these rows receive only a printed notice, which widens the residual risk at §11. The widening is bounded by requiring both anchors: a range that overlaps a hunk and evidence that cites a location in that changed file.

**Issue filing.** The search is by `FLOW_ID` with a local exact body-line match on `flow-outstanding: <FLOW_ID> <id>`. The id grammar now admits `<step>:<unit>` where `<step>` is `[a-z]+` and `<unit>` is 1-200 printable characters excluding newlines, control characters, and the shell-breaking set (`'`, `"`, `` ` ``, `$`, `\`, `|`). Real ids like `fix:D1` and `fix:round3-pass1 finding 2` are now acceptable.

**Pause.** A Pause in any form is applied once, after every form of the attempt has been asked and persisted. Each form is its own `assess-<SEQ>` pair with its own ledger record. Two resume rules hold together, and neither re-asks an answered form: (1) every answers file not yet reflected in the marker is replayed, meaning its dispositions are applied to the marker, except `Fix now` entries, which rule (2) carries; (2) a `Fix now` answer is not applied on Pause. It is carried in its answers file with its ledger record left unmarked, and the Fix now sequence runs on resume with no re-ask (the Fix now carry rule, step 3a of the assess stage in `commands/expert-flow.md`). The sequence's step 6 then marks the record addressed.

**Consequences.** Coverage files written before this amendment are not recomputed; they stay all-`unknown`. A resumed older flow has no artifact, so its unknown rows are still asked. Downstream readers of fix coverage (#380 Fix now, #429 verify-queue, #409) may see rows move from `unknown` to `covered`. Implement-sourced unknowns, `<step>:coverage-unavailable`, and flows with no or unavailable artifact remain always-asked; relaxing implement-sourced unknowns is an explicit follow-up.

**Hand-offs closed.**

- The assess stage in `commands/expert-flow.md` (relay changes): the range-overlap input (item 4a), the `--assess-anchors` call, issue filing by FLOW_ID and per-form persistence (items 10.b and 10.c).
- The 2026-11-01 amendment's fix-mode classification sentence (the "Amendment (2026-11-01): fix-mode coverage reads the Doing-it File cell" section): narrowed by the Decisions and "Narrows" paragraph above, and by the fix-mode resolver.

**Required by the Q1 round-2 confirmation:** The negative test case where A passes (anchor verified) and B fails (range does not overlap) → receipt fails with `range-overlap` reason, row stays unknown.

## Amendment (2026-11-05, #462): force-push gates run the minimum check; the merge gate is authoritative

**Policy (human ruling, Needs-you #2, option A):** minimum check at PR level and at force-push gates; the full check runs only at the merge gate, which is the authoritative gate.

- **Flow force-pushes.** The ship step's `/shipit` push, the `/stack-sync` child force-pushes it delegates to, and the cleanup route's force-pushes all gate on `checks validate --mode minimum` (which falls back to the full command when `check_minimum` is undeclared). This refines the ship-step force-push wording above without changing the order of steps.
- **The verify step's receipt is advisory.** The verify step's `CHECK:` receipt is not the authoritative gate, and neither is `/shipit`'s check gate in ship. Both are PR-level gates. The authoritative gate is the full check run by the merge step through `/merge-and-cleanup` or `/queued-merge` (ADR-0021). A minimum pass never satisfies the merge gate, and a direct `gh pr merge` bypasses it.
- **Wording corrected.** `commands/expert-flow.md`'s verify section no longer calls `/shipit`'s CI run "the authoritative gate"; it names the merge gate.

## Amendment (2026-11-17): human-approved existing-test edits in the fix step (#497)

The `fix` step now sets aside existing-test-edit items and applies a test edit only when a human approves that exact edit. The rules below record how this interacts with §1 and the human ledger. The step-level behaviour is in ADR-0019's 2026-11-17 amendment and `commands/implement-with-haiku.md`.

- **(a) Not a sixth bounded exception.** This is not a sixth exception to §1's no-auto-remediation stance (see the five bounded exceptions above), because every approval is a human answer to a question. "Allow" is never a default and is never pre-selected. Any future automatic element, such as a stored approval or a default answer, would need its own amendment.
- **(b) Orchestrator-owned ledger record.** After writing `answers/fix-<SEQ>.json` for a question set whose header is `Test edit`, the orchestrator appends one `answer` record through `scripts/flow-ledger.py`. The record text has two lines, `answer_ref: answers/fix-<SEQ>.json` and `sha256: <hex>`, and the orchestrator then marks it addressed by `steps/05-fix.md`. This is one exception to relay step 4a's rule that option picks are not recorded. The step itself never writes the ledger.
- **(c) Receipt cross-check.** The receipt verifier checks that every `TEST_EDIT` pair is approved in the sha256-pinned answers file it cites, and that the approval commit's name-status equals the `TEST_EDIT` paths, all `M`. A pair approved for one finding id does not approve the same path for another id. Residual: the verifier does not check that the step ran the 4.7 scan with the exact-path allowlist. That is a step-level control, not verified by the receipt verifier.
- **(d) Range and attempt binding.** The verifier also requires `TEST_EDIT_COMMIT` to lie strictly after the fix range base and be reachable from the step's branch, and a fix-step ledger record older than the current attempt's begin (`step_ts`) is ignored unless the approval commit itself predates that begin (an approval carried from a prior attempt). An answer counts only when it is a plain string equal to an `Approve edit:` label the question file offered; list-shaped or typed text that is not an offered label is declined. Typed text that reproduces an offered label letter for letter is the same approval as picking it. Residual: an approval commit that no `TEST_EDIT` line declares is not found by the verifier.
- **(e) Lifecycle across Retry and resume (ruling Q1 = A).** The fix step persists drafted patches, an ask counter and the approval commit under `FLOW_DIR/test-edits/` (written from Bash only). A Retry or resume reloads the patches byte for byte, caps re-asks at two per finding id, and Gate step 2 advances its scan base past a live-verified prior approval commit. `--allow-test-edit` is never passed to a range-wide scan. A failed ledger write prints the exact `append` and `mark` commands, using the resolved `steps/<NN>-fix.md` path.
- **Unchanged rules.** Fleet questions park and are never answered automatically. An approval is reused only through the existing `PRIOR_ANSWERS` exact-match rule, never across flows. Fix now gets no test-edit approval, and `test-removed` stays armed for it. Round 1 implementers still never edit tests. `existing-test-edit` stays a STEP_AGENT stop in `scripts/flow-stop-baseline.py` and is not on the Accept-and-continue allowlist.

## Amendment (2026-11-20): the v2 merge step runs unrestricted (#487)

The v2 driver's merge step (`scripts/flow_driver/gates.py`, `_MERGE_AGENT`) is spawned as a `general-purpose` agent, not the restricted `flow-merge` agent this ADR names for the merge step. The v2 agent type registry (`steps.py`, `AgentType`) admits only `general-purpose`, so the merge step has no guard profile (no Bash or Skill guard, no push allow-list). This is a known residual of the v2 driver, recorded here rather than resolved: making it restricted needs `flow-merge` added to the registry and a shape change, which is deferred to a tracked follow-up issue (to be filed). The v1 `/expert-flow` merge step is unchanged.

## Amendment (2026-11-20): human-approved existing-test edits and removals in the implement step, with redraft Retry (#511)

The `implement` step now gains a pre-Round-1 hatch that sets aside existing-test-edit items (edits and whole-file removals) and applies them only when a human approves each exact change. The `fix` step also gains removal items with per-item approvals. This amendment records the interaction with §1 and the redraft Retry path.

- **(a) Not a sixth bounded exception.** This is not a sixth exception to §1's no-auto-remediation stance. Every approval is a human answer to a question. No option is default or pre-selected, including in the batched implement ask. `--auto-merge` does not bypass the approval. Any future automatic element would need its own amendment.
- **(b) Fleet parking and resumption.** Under `--fleet`, each approval ask parks as a question file and resumes with the answer (ADR-0025). The human does not engage between the ask and mechanical apply, commit, scan, record and redraft Retry steps.
- **(c) Step 1 root-cause finding — hand-commit escape on `--partial-base` Retry.** When an implement Retry passes `--partial-base <bases[implement]>`, commits below the attempt's `START_SHA` are not covered by Gate step 2's range scan. The escaped path: a human hand-commits a test edit (or other unapproved change) between attempts, before the approval commit is recorded or rebased. The first attempt's `START_SHA` is at that hand-commit, so the second attempt's `--partial-base <bases[implement]>` range (from `bases[implement]` to `HEAD`) skips it. Mitigation: approval commit's parent must equal `START_SHA` (Q1 = B), recorded at `bases[implement]` for every step spawn; Gate step 2 runs split plain scans at `START_SHA..APPROVAL_COMMIT^` and `APPROVAL_COMMIT..HEAD` when an approval commit exists, closing the gap.
- **(d) Ledger header parameterisation.** The relay step 4a (commands/expert-flow.md) records two separate approval records, one per step: `Test edit` for the fix step (unchanged from #497), `Test changes` for the implement step. Each cites its own answers file (`answers/fix-<SEQ>.json` or `answers/implement-<SEQ>.json`) and step name in the ledger `--step` argument. The verifier reads both.
- **(e) Redraft Retry and approved-test-still-red stop.** When the Integration Gate's bounded fix loop leaves only test failures in approved paths, the step stops with Reason `approved-test-still-red: <path>[, <path>…]`. Only a plain **Retry** chosen by the human (not Retry with sonnet, Retry split finer, or Fix now) is marked with `--redraft-test-changes`, which triggers a reset to `bases[implement]` and a redraft of the still-red paths against the current code. That reset hard-resets the worktree to `bases[implement]` and archives the Round 1 commits made by the failed attempt, so the human should expect that work to be set aside. The Retry option text discloses this before the human chooses it. Other re-run kinds, when `still-red.txt` is present, stop with Reason `approved-test-still-red-pending: <path>[, <path>…]` instead of resetting, so the human can choose the plain Retry if they wish.
- **Unchanged rules.** Round 1 never edits tests. Test-removal checks are static and never run repo code. `existing-test-edit` stays a STEP_AGENT stop for coupled items and hard cases. All new stop reasons are classified in `scripts/flow-stop-baseline.py`.

## Amendment (2026-11-23): step agents never end their turn to wait for children (#532)

**Problem.** Step agents followed the join-barrier end-turn protocol (ADR-0018 #216 amendment): launch
children in the background, end the turn, wake on a notification or a 1800 s `ScheduleWakeup`. Inside
a step, a turn end is a hand-back. The orchestrator read the step as finished with no receipt, and a
headless step (`claude -p`, fleet) simply ended.

**Probe.** `prompts/headless-wait-probe.md` checked the current harness inside `claude -p` (results
table, 2026-11-23): nested Tasks launched with `run_in_background: false` block, run in parallel, and
return their reports synchronously, and a 967 s child survives. That chose Branch F.

**Decision.**
- Every subagent and skill collects its children in the same turn. The only sanctioned end of turn
  inside a step is the Ask relay's `AWAITING ANSWERS` (`prompts/flow-step-contract.md`).
- *Foreground sites* (panels, scouts, Router, Q&A, Pass 2, Carl, Amalgamator, Triage, Pat, plan
  synthesis and auditors) launch every call with `run_in_background: false`. A launch acknowledgement
  there is a hard failure.
- *File-wait sites* (implement round-1 units and the single-unit fallback, the post-gate fan-out, the
  Final check, the merge-and-cleanup apply and the queued-merge enqueue) launch in the background and
  block on the children's output files with `scripts/wait-files.py` in the foreground: `mark` before
  the launch, then `wait` slices of 300–570 s polling every 5 s, until closed (exit 0) or the
  per-phase deadline (exit 4). Children write their report file last, ending in a sentinel, whether
  they succeeded or not; exit-status files are written atomically by a shell `trap`.
- A deadline is a hard stop, never a relaunch or stand-in: a FAILED receipt with
  `Reason: child-wait deadline: phase <P>, outstanding <ids>, attempt <n>`, handled by the existing
  Retry / Take over / Abort stop. `child-wait.jsonl` and `child-wait-attempts.json` in the state dir
  (`FLOW_DIR`, else the run dir) record closes and deadlines for calibration.
- `ScheduleWakeup` is never used to wait for children. `flow-plan` keeps its grant (agent files are
  frozen for this change) but does not use it for child waits.
- **Carve-out:** `commands/expert-flow.md`, the top-level orchestrator, is not a step agent and keeps
  its N=1 end-turn wait with at most one 1800 s status-only heartbeat per step. Fleet mode keeps its
  own `fleet.py wait` loop (ADR-0025 §5).

**Accepted tradeoff.** At a file-wait site, a child that dies without writing its file holds the
barrier until the phase deadline. Per-id retry there needs per-id freshness and a defined `bad`
marker; it belongs to the self-heal follow-up. A dead child is therefore invisible until the full
deadline. A self-heal follow-up issue is to be filed. A failure marker written on non-zero child exit
is optional and stays within plan Q4 (hard stop, no relaunch).

**Scope ruling.** Shared skills and commands (such as the join-barrier pattern and the commands it
edits) are outside the v1 freeze (ADR-0026 §11), so this bug-fix change to them is permitted, per the
human ruling on Q5 of the #532 ticket.

**Concurrent work.** Open PR #547 takes the opposite remedy for #520 on the same files (it keeps
end-turn waiting). This PR's waiting protocol lands first, and #547 must be rebased onto it or closed.
Plan ruling D2 already narrowed #520 to this PR's waiting protocol. Issue #520 should be updated to
match. That update is not made in this change.

**Deferred follow-up.** `agents/flow-plan.md` still carries `ScheduleWakeup` wording.
Rewording it is the deferred W2/#538 follow-up, because agent files are frozen for this change.

**Canonical text:** `prompts/join-barrier-pattern.md` § Waiting for the barrier, rules 1–9.

> **Partly superseded (2026-11-24, #553):** the foreground-site rule above is replaced by Branch W at every site; see the 2026-11-24 amendment.

## Amendment (2026-11-24): every child wait is a background launch plus `wait-files.py` (#553)

**Problem.** The 2026-11-23 #532 amendment split sites into foreground (`run_in_background: false`) and
file-wait. The probe behind it ran only under `claude -p`. In an interactive session the Agent tool's
schema has no `run_in_background` parameter, so `false` is dropped and every launch is asynchronous.
A foreground site therefore got a launch acknowledgement, which its rule correctly treated as a hard
failure: an interactive #545 review step stopped at the Summarizer.

**Decision (Branch W everywhere).**
- No site launches with `run_in_background: false`. Every child is launched with
  `run_in_background: true` and collected in the same turn with `wait-files.py` (`mark` before the
  launch, foreground `wait` slices until closed or the phase deadline).
- Every dispatch prompt names a **receipt file** under the run dir (review dir, plan session dir or
  implement scratch dir, never `FLOW_DIR`), `receipts/<phase>-<id>.md`. The child writes it last:
  its receipt line, or for an inline-return role (Router, judges, swarm scouts, comment scouts) its
  whole report, ending in `<!-- report-end -->`. Existing implement report files serve as receipt
  files. Output formats and their own sentinels are unchanged.
- Per-id retry and stand-ins keep working: a child seen to have returned at a slice boundary, or at
  close, without an `ok` output is `bad` and gets the site's existing retry and stand-in. A child
  that never returns meets the phase deadline hard stop, which now covers every site.
- Deadlines: 1800 s for bounded children and panel phases, 3600 s for sweeps, 5400 s for units, and
  300 s for Precedent Pat, whose deadline is soft (it proceeds without Pat, as before).
- The #532 rules otherwise stand: no step ends its turn to wait, `ScheduleWakeup` never waits for
  children, and the top-level orchestrator keeps its carve-out.

**Probe.** `prompts/headless-wait-probe.md` now requires both modes before Branch F can be chosen,
and records the Agent schema in each.

**Accepted tradeoff.** Each wait is one more Bash call per slice, and a child's report is read from
its file, never from the Agent return. That is the cost of one protocol that works headless,
interactive and in the fleet.

**Scope notes (2026-11-24 review).**
- **Deprecated v2 is left on the old wording.** `commands/expert-plan-deprecated-v2.md` still says
  `run_in_background: false` at its join-barrier line. This is deliberate: v2 is a deprecated reference
  implementation, kept as it shipped. It is not brought onto Branch W.
- **#531 is superseded.** The request it carried is covered by this amendment (Branch W at every site),
  so no separate change is made for #531.
- **Precedent Pat receipt file.** Pat's one-file contract is overridden: Pat writes its receipt file,
  named in its dispatch prompt, in addition to `precedent.md`. See the ADR-0024 2026-11-24 amendment.

## Amendment (2026-11-23): zero-unit runs close the implement/fix hatch parity difference (#526)

- **No remaining intentional difference.** The "No Round 1 work left" row in the implement/fix parity table (ADR-0019 2026-11-17 amendment) is closed. The implement step no longer stops on a test-only plan. It runs a zero-unit run instead (ADR-0019 2026-11-23 amendment), so both steps handle a run with no Round 1 work the same way.
- **Fidelity audit accepts zero-unit runs.** A run with `SPLIT_BASIS: zero-units` that ran Round 2 is not a reduced run, so the fidelity audit does not treat it as one.

## Amendment (2026-11-24): `/expert-flow --stale` read-only flow classifier

A new `--stale` flag (`commands/expert-flow.md` §Flags) provides read-only classification of flows in this repository as ACTIVE, STALLED, DEAD, or UNKNOWN. No new orchestrator behavior is added beyond reporting. The classifier delegates to `cleanup classify-flows` (ADR-0013 Amendment 15) and prints a table of flows, their states, signals, suggested commands, and directories. See ADR-0013 Amendment 15 for classification logic and signal definitions. This amendment does not create a new command; it is a flag of the existing `/expert-flow` orchestrator.

- **What the flag does.** `--stale` reads all flows in `~/.claude/flows/<repo>` and returns a read-only classification without modifying any state. It does not answer questions, run checks, or interact with the worktree.
- **Classification states.** ACTIVE (a Claude session is live in the flow's worktree), STALLED (the flow is in progress but nothing is live, or liveness is unknown), DEAD (the PR is MERGED by head, the issue is closed, the worktree is missing, or the worktree is clean with nothing ahead), or UNKNOWN (some signals cannot be determined).
- **Signals and rules.** See ADR-0013 Amendment 15 for the full list. Classification is an ordered rule set (first match wins, see `stale.classify_flow`) over liveness, worktree existence, commits ahead, uncommitted state, issue state, and PR state (tri-state: MERGED, NOT_MERGED, UNKNOWN).
- **Future deletion.** See #357 for future flow-state deletion. This amendment records `/expert-flow --stale` only as a classifier; it does not delete flows.
- **Impact on fleet.** Unchanged; `/expert-fleet` (ADR-0025) is not affected by this amendment.

## Amendment (2026-12-04): hand-finished coverage gets a computed table (#644)

Ticket #644 motivated this amendment. On a taken-over implement/fix step, the flow runs `flow-verify-receipt.py --coverage --hand-finished` on every resume, with no guard. On an accepted implement/fix step, it runs only when the coverage file is missing or a `STUB`. That run ignores the failed attempt's receipt and classifies plan units from the plan and the diff. Fix also writes its evidence file. Just before each run, the flow overwrites the coverage file (and, for fix, the evidence file) with a `verifier did not complete` STUB, so a crashed run cannot leave an earlier table looking current. On implement/fix, Take over first overwrites the coverage file (and, for fix, the evidence file) with a STUB, before logging `taken-over`, so the hand-finished run recomputes against the human's tip. Take over therefore supersedes any real table from a completed audit or fix coverage step. An accepted step keeps an existing real table.

- **A computed table, not an audit.** The result is a computed coverage table. It is not a fidelity audit, so "hand-finished, not audited" still holds.
- **Unavailable case.** When the verifier cannot produce a table (for example, the plan file is missing), it writes `STUB: coverage unavailable: <reason>`. In the outstanding set, `<step>:coverage-unavailable` carries the verifier's reason.
- **Consequence.** `<step>:coverage-unavailable` appears only when the hand-finished coverage run cannot produce a table. Its coverage stays `unknown` and it stays always-asked.
