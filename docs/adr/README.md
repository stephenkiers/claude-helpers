# Architecture Decision Records

This directory documents the key design decisions behind claude-helpers. They serve two purposes:

1. **For humans** — understand *why* the system is shaped the way it is before you fork and change it.
2. **For North Star Nick** — the `north-star-nick` reviewer reads these ADRs (wired via
   `.claude/reviewers/north-star-nick-local.yaml`) to check changes against documented decisions.

ADRs are decisions, not law. If you fork this repo and want to go a different way, that's the whole
point — but update or supersede the relevant ADR so your fork stays legible to the next reader (and
to North Star Nick).

## Index

- [ADR-0001: Progressive disclosure of experts](0001-progressive-disclosure.md)
- [ADR-0002: Blind-first, two-pass review](0002-blind-first-two-pass-review.md)
- [ADR-0003: Tagger-based reviewer routing](0003-tagger-routing.md) — amended by ADR-0003.2
  (single-judgment Router replaces the keyword tagger + confirm-gate; see the Amendment section
  in that file)
- [ADR-0004: Model cost routing (Haiku for mechanical work)](0004-model-cost-routing.md)
- [ADR-0005: Context cascade](0005-three-layer-context-cascade.md) — amended by ADR-0007 (a fourth
  layer; the heading dropped "Three-layer" but the filename is kept for inbound links); amended again
  with `preferences.yaml` as a global user-preference lens; amended again with local-state gitignore
  guidance for `.claude/project.yaml` and `reviewers/*-local.yaml` (issue #165); its pointer to the
  ADR-0024 curated carve-out (working-tree reads, display-only) is recorded in its 2026-10-25 amendment
- [ADR-0006: Reviewer output-format carve-outs](0006-reviewer-output-format-carve-outs.md) — amended
  by ADR-0007 (additive fields are not carve-outs)
- [ADR-0007: Triage and decision memory](0007-triage-and-decision-memory.md) — amends ADR-0004
  (Triage Chief tier), ADR-0005 (fourth context layer), and ADR-0006 (additive fields); carries its
  own Amendment recording the dogfooded rulings; its escape-hatch amendment points to the ADR-0024
  curated carve-out (working-tree reads, display-only)
- [ADR-0008: Machine-enforced agent guardrails](0008-machine-enforced-agent-guardrails.md) —
  destructive prose constraints on autonomous agents get a PreToolUse hook, not just a sentence
- [ADR-0009: Peer review and shared panel](0009-peer-review-and-shared-panel.md) — the blind-first
  two-pass panel extracted to a shared prompt consumed by both `/expert-review` and
  `/expert-review-coworker`; peer review is collegial and omits Triage Chief — amended by ADR-0015
  (draft review posting crosses the no-auto-post line only at the draft layer); amended again to
  narrow the no-write-to-a-repo-you-don't-own line for the reviewer's own local context files
  copied into PR-review worktrees (issue #165)
- [ADR-0010: Worktree clone layout](0010-worktree-clone-layout.md) — the default-branch checkout
  lives at `<repos-root>/<repo>/worktrees/<default-branch>`, not at the repo root; siblings created
  by `/track-and-start` live alongside it; detection keys off the parent directory being named
  `worktrees` — cross-referenced by ADR-0011 (stacked-PR layout model)
- [ADR-0011: Stacked-PR layout model (single-driver vs per-branch)](0011-stacked-pr-layout-model.md) — when `gh stack sync` is safe or fatal depends on whether all stack branches are driven from one working copy or checked out in sibling worktrees; reverses PR #55's blanket ban by correctly routing based on detected layout
- [ADR-0012: /stack-sync — layout-routed stack sync](0012-stack-sync.md) — the layout-routed **sync** mirror of ADR-0011's layout-routed push: single-driver delegates to `gh stack sync`, per-branch collects descendants from the worktree-cache and `gh pr list` detectors and walks them bottom-up — order verified (not ordered) by `git merge-base --is-ancestor`; the `.stack.parentBranch` cache feeds detection only, never ordering — and rebases each via a generalized Restack-a-child block; unknown layout fails closed; per-branch force-push is gated on one confirmation plus the repo check gate
- [ADR-0012: Effort ladder and PR mode for `/expert-review`](0012-effort-ladder-and-pr-mode.md) — a manual `--effort 1–5` ladder (swarm → full panel) plus a positional GitHub-PR-URL mode that folds coworker review into `/expert-review`; deprecates (not deletes) `/expert-review-coworker(-beta)` and records effort 1's deliberate non-blindness — amended: default effort (tiers 2-4) is now heuristic-derived from `effort-heuristic.yaml` rather than a flat 4; amended again: a Haiku Effort Scout (bounded, downward-only judgment) runs ahead of the mechanical LOC/file-count math, per a narrow exception recorded in ADR-0004
- [ADR-0013: Deterministic workflow CLI](0013-deterministic-workflow-cli.md) — a provider-neutral Python CLI in `scripts/workflow/` replaces prose-interpreted logic in `/track-and-start`, `/shipit`, and `/cleanup`; Phase 1 provides read-only primitives (worktree/stack/project detection, cache validation, checks discovery); Phases 2-4 migrate mutations; fail-closed unknown detection on every operation; forbid per-project runtime configuration (forks edit the CLI directly); faithfully port ADR-0010/0011 logic verbatim with no reinterpretation
- [ADR-0014: Docker Compose project isolation](0014-docker-compose-project-isolation.md) — every repo with `docker-compose.yml`/`compose.yml` must export `COMPOSE_PROJECT_NAME` scoped per repo+worktree to prevent collisions between repos' `main` worktrees; migration recipe for existing volumes documented in `prompts/worktree-reference.md`
- [ADR-0015: Leave PR comments as pending draft review](0015-leave-pr-comments-draft-review.md) —
  posts an expert-review's curated findings as a pending (draft) GitHub review; never auto-submits.
  Amends ADR-0009's no-auto-post line by crossing it only at the draft layer.
- [ADR-0016: Usage and yield telemetry](0016-usage-yield-telemetry.md) — retroactive ADR for the
  opt-in local JSONL telemetry log; session-scoped state-file correlation (verified safe
  sequentially, not yet under concurrent subagents); privacy allowlist; no built-in cost-report
  views by design — the raw log is made Claude-queryable instead, so cost can be weighed against
  yield in a discussion rather than auto-optimized; amended with per-subagent token accounting and
  the `/implement-with-haiku` usage gate; note that ADR-0019 (content-driven pause checkpoints) is
  independent and separately branded
- [ADR-0017: Portable tone/style guide (style-guide.json)](0017-style-guide-cascade.md) — a
  two-layer cascade for capturing and sharing personal PR comment tone; separate from ADR-0005's
  reviewer-context cascade; `/generate-style-guide` auto-discovers tone from review history with
  human confirmation before writing (continues ADR-0007's confirm-before-write pattern for
  `decisions.yaml`, which was itself always human-confirmed, not reverted for being unconfirmed)
- [ADR-0018: Parallel planning with checkpoint-based isolation](0018-parallel-planning-checkpoint-architecture.md) —
  `/expert-plan-v2` as a parallel-only alternative to v1, with subagents writing checkpoint files
  instead of accumulating context in the orchestrator; amended with Plan Mode guard logic
- [ADR-0019: Content-driven pause checkpoints](0019-content-driven-pause-checkpoints.md) — an
  opt-in `--pause-at` flag for `/implement-with-haiku` enabling pause-for-confirmation at four
  named step boundaries (gate, fanout, round4, summary); independent of ADR-0016's usage gate
  (data-driven vs. content-driven); off by default (backward-compatible with non-interactive
  callers); clean-stop with no rollback when declined
- [ADR-0020: Expert Plan v3 — focused panel with two-level effort ladder](0020-expert-plan-v3-focused-panel.md) —
  a leaner planning alternative alongside v2, combining v1's cheap main-thread orchestration with v2's genuine per-expert isolation
  and a mandatory consistency check; two effort levels (2 = baseline + consistency check, 3 = + independent auditor);
  Sonnet main-thread shell + per-step Opus dispatches for judgment work; invocation-ID-suffixed paths fix v2's collision bug
- [ADR-0021: Local merge queue](0021-local-merge-queue.md) — serialized per-repo merge queue testing every PR against the
  exact base it lands on, with unverified-main detection and force-push carve-out; status is Accepted (partial) — documents
  planned features not yet implemented (Claude hand-off, resume subcommand, cleanup consumption, fetch retry); amends ADR-0013
  with a mutation-allowlist exception note
- [ADR-0022: /expert-spike — resumable research spikes with a persisted knowledge base](0022-expert-spike.md) — a
  stateful sibling of `/research-swarm` with resumable stages, no model pin in frontmatter, a third sanctioned subagent write
  prefix (`${PROJECT_ROOT}/spikes/`), and a web-only researcher agent with query-sanitization rules
- [ADR-0023: /expert-flow — lifecycle orchestrator with a question relay](0023-expert-flow.md) — one
  command runs plan → track → implement → review → fix → verify → ship → merge as subagent steps; steps relay their
  `AskUserQuestion` sites through files (`prompts/flow-reference.md`), state lives on disk and resumes, failures are
  hard stops with no auto-remediation, epics run sequentially; amended by the 2026-10-15 amendment
  (plan checkpoint becomes a report and a conversation, with prose reply and reaction passes); amended by the 2026-10-16 amendment
  (a fourth hard-stop option `Retry with sonnet` for manual escalation on single-unit implement/fix shortfalls; automatic escalation is dormant until a turns source exists, and is Sonnet-only, never Opus); amended by the 2026-10-29 amendment
  (#380: bounded self-heal for lint/test check failures and Fix now via the `flow-healer` agent; any heal forces the human merge gate)
- [ADR-0024: Precedent Pat — a prompt-the-human digest of past answers](0024-precedent-pat.md) — Status Accepted; amended (#297): curated layer;
  exercises the ADR-0007 escape hatch with a display-only pipeline role that surfaces past answers and citations beside
  pending questions without suppression; triage never reads it
- [ADR-0025: /expert-fleet — Parallel epic execution via headless dispatcher](0025-expert-fleet.md) — Status Proposed;
  a layer over `/expert-flow` running independent tickets in parallel as headless processes, batching questions to the
  human via `fleet-ask.json` parks; records the merge-gate split (code + prose enforcement) and known gaps; amended with
  landing preparation (POC base 8e97cbf ported onto main with re-pointed cross-references, two follow-up issues, and
  ADR-0023/ADR-0019 pointers); amended by the 2026-12-09 amendment (flow3 fleet path removed, Tower named as successor, not yet validated on a real ticket)
- [ADR-0026: /expert-flow v2 — a deterministic Python driver with a disk-only step boundary](0026-expert-flow-v2-driver.md) — Status Proposed;
  extends ADR-0013 and supersedes ADR-0023 for the loop, state write protocol and resume cascade, keeping its relay, receipt, ledger
  and five-exception contracts; a closed verb set with a disk-only boundary, single-writer state under a non-blocking flock, and
  driver-side ship and merge checks; v2 flows under `flows-v2` and v1 never adopted; lands with the #477 Layer 0 under parent #456
- [ADR-0027: Shared ticket registry](0027-shared-ticket-registry.md) — Status Proposed; one `tickets.json` per repo owned by `scripts/flow3/tickets.py`, written under flock with a bounded wait (`RegistryBusy` when it runs out); Tower writes only through it; amended by ADR-0030 (Tower also updates its own repo's entries in the shutdown record).
- [ADR-0028: Profile repo — a private, per-user principles store](0028-profile-repo.md) — a private
  git repo holding personal and per-project principles, linked into `~/.claude` and the config home;
  one write gate with `include` / `principles-only` / `exclude` modes; commit and push are separate, and
  push fails closed unless the GitHub remote is private; GitHub only for now; `--check` reports drift
- [ADR-0029: flow3 hold — a human pause on in-flight flows](0029-flow3-hold.md) — Status Proposed; a `held`
  stop class (the fourth stop reason in PLAN section 5), one atomic file per scope under `$FLOW3_HOME/<repo>/holds`,
  epic membership resolved when read, the engine stage-boundary check as the sole guard, human-only placement,
  overlapping-scope release, and pause kept separate; amended by ADR-0030 (Tower resumes shutdown-parked `held` stops
  without a release; human holds unchanged)
- [ADR-0030: flow3 shutdown — park at a stage boundary, resume through Tower](0030-flow3-shutdown.md) — Status
  Proposed; a shutdown record separate from holds, parking only between stages, a manual `flow3 startup`, resume by
  a live Tower, and no process is ever killed; tracks parking within a stage as a follow-up; amends ADR-0027 (Tower
  writes the shutdown record) and ADR-0029 (shutdown-parked `held` stops resume without a release)
- [ADR-0031: flow3 suitability check — `not_fit` as a deliberate non-failure stop](0031-flow3-suitability-check.md) —
  Status Proposed; a model check at flow start returns fit, not_fit, has_human_steps or unsure; `not_fit` is a
  person-bucket stop (never healed, like `held` and `split`); human-only check cards apply only to the judged text
  hash; declined tickets stay as rows until removed; `run-anyway` is bound to the judged text hash
- [ADR-0032: flow3 human steps — errands a person does before the build or the merge](0032-flow3-human-steps.md) —
  Status Proposed; a step is a real-world errand that is done only when the person brings back the result; blocked
  is `waiting_human` with its own kind; results stay local and fenced; steps-only closes the issue and waits for
  every step; edits never release a gate; only the person or a confirmed Claude session marks a step done, never a
  model call; amends ADR-0031 (errand tickets offer steps, and the `has_human_steps` card is replaced)
- [ADR-0033: flow3 human steps — when the panel is asked, and who may mark a step done](0033-flow3-human-steps-panel-and-confirmation.md) —
  Status Proposed; refines ADR-0032: a checklist-only body is decided in code and always asks the panel, a listed
  checklist asks it only when the check calls it an errand or cannot tell, and the answer holds for the ticket text
  it was given for; only the person or a confirmed Claude session (`--confirmed`) may mark a step done, never a model
  call; flow3 cannot verify the yes, and this is not a security boundary
- [ADR-0034: flow3 merge repair step, shared record of a red main, freeze and fix ticket](0034-flow3-merge-repair-and-main-freeze.md) —
  Status Proposed; a full check that fails at merge hands off to a separate `merge_repair` step (compare with main, two
  rounds at most, the check-file question, then the gate again); one shared record of a red main freezes merges except the
  marked fix ticket and `--while-red`; amends ADR-0021 (the #792 sweep)

## Format

Each ADR uses: **Status**, **Context**, **Decision**, **Consequences**.

**Amending an ADR.** A later decision that revises an earlier one adds an `## Amendment — <summary>
(ADR-NNNN)` section to **both** ADRs — a pointer forward on the amended ADR and the substance on the
amending one — rather than rewriting the original Decision. The original stays legible as what was
decided *then*; the amendment records what changed and why. A cross-reference in this index's entry
flags that an ADR has been amended. Retitle an ADR's heading if a superseded word becomes misleading
(as ADR-0005's "Three-layer" did), but never rename the file — inbound links depend on it.
