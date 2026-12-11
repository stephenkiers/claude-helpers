# ADR-0008: Machine-enforced agent guardrails

**Status:** Accepted

## Context

During a real `/implement-with-haiku` run, staged work was wiped by a `git reset` mid-run while
the run reported success — an instance of the "self-reports overstate success" failure mode
already documented in `commands/implement-with-haiku.md`'s Orchestrator verification lessons. The
work harvested via `git diff --staged` was gone by the time the orchestrator went to apply it.

Two contributing gaps, both worth fixing regardless of which one caused the specific incident:

1. `agents/plan-implementer.md` grants `Bash(git *)` under `permissionMode: bypassPermissions`,
   with the "no destructive git" rule enforced only as prose in the Constraints section. Prose is
   ignorable — an agent under pressure to "make it work" can rationalize past it, and plain
   `git reset` (no flags) isn't even literally covered by the "reset --hard" wording.
2. The orchestrator itself runs `git checkout "$START_SHA" -- <file>` / `git checkout HEAD --
   <file>` in the **main worktree** during the Part C mutation smoke — which wipes the index and
   worktree for that file if staged work happens to be sitting there uncommitted.

`Bash(...)` glob patterns in an agent's `tools:` frontmatter are **not a documented enforcement
mechanism** in Claude Code — they scope what shows up in a permission prompt, and
`permissionMode: bypassPermissions` skips that prompt entirely. The deterministic, bypass-proof
mechanism is a per-agent **PreToolUse hook**: it runs before permission evaluation, and exiting
non-zero blocks the tool call outright, regardless of permission mode.

**Threat model: a careless agent, not an adversarial one.** This guardrail assumes the agent is
trying to do the right thing and occasionally reaches for the wrong command under pressure to
reach "green" — not that it is trying to evade a sandbox. Shell-wrapper evasions (`sh -c "git
reset"`, npm/cargo scripts that shell out to git, `xargs git`, etc.) are explicitly out of scope.

## Decision

Prose constraints on an autonomous agent must be **machine-enforced** whenever violating them is
destructive (data loss, not just a style deviation). The mechanism is an agent-frontmatter
`PreToolUse` hook that inspects the command before it runs and blocks disallowed ones with a
nonzero exit.

Applied here:

- `scripts/plan-implementer-git-guard.py` — a PreToolUse hook wired into
  `agents/plan-implementer.md`. It parses every `Bash` command's `git` invocations (including ones
  inside `$(...)`, compound commands, and multi-line commands) and blocks (exit 2) any subcommand
  outside an explicit allowlist (`rev-parse`, `add`, `status`, `diff`, `log`, `show`, `ls-files`,
  `grep`) — **allowlist, not blocklist**, so a git subcommand nobody thought to ban is
  blocked by default rather than slipping through. It fails closed: anything it can't confidently
  parse is treated as blocked, not allowed.
- The orchestrator's own mutation smoke now requires `git status --porcelain -- <file>` to be
  clean before it runs its bounded `git checkout` — if the file has uncommitted state sitting on
  it, the smoke is skipped and flagged rather than risking a wipe.
- The orchestrator's `allowed-tools` grant for `git checkout` is narrowed from `Bash(git
  checkout:*)` to the two literal forms it actually uses, rather than a wildcard covering every
  checkout invocation.
- An empty harvest that the report claims is a success (`STAGED: yes` with nothing actually
  staged) is now treated as an anomaly — the inverse of the existing "empty diff + `STAGED: no`,
  go look for unstaged work" rule — routed through the same Incomplete-report menu rather than
  silently accepted as "no changes needed."

The `tools:` frontmatter pattern (`Bash(git *)`) stays as-is on `plan-implementer.md` — narrowing
it would create a second, drifting copy of the same allowlist with no additional enforcement
value, since it was never a real gate to begin with. The hook is the single source of truth.

## Consequences

- **Good:** the "no destructive git" rule for plan-implementer is now enforced by an exit code,
  not a sentence the agent has to remember to obey. `tests/test_git_guard.py` cross-checks that
  the hook's allowlist and the agent's Constraints prose stay in sync, and exercises the guard
  script directly (including fail-closed cases) so drift is caught by the test suite (run manually or via the `/shipit` command's local checks before committing), not in a future incident.
- **Good:** the mutation smoke's precondition and the empty-harvest anomaly rule close the
  orchestrator-side half of the incident, independent of whether the hook alone would have caught
  it.
- **Cost:** the guard is a regex/whitespace approximation of shell parsing, not a real shell
  parser — it can be fooled by a determined adversary (hence the threat-model carve-out above).
  It is a guardrail against a careless agent making an honest mistake, not a sandbox.
- **Cost:** every `Bash` call from `plan-implementer` now pays one extra subprocess hop for the
  hook. Negligible relative to the agent turns it gates.
- **Forking note:** if you fork this repo and add other autonomous, `bypassPermissions` agents
  that can reach genuinely destructive commands (not just git), apply the same pattern: an
  allowlist-based, fail-closed `PreToolUse` hook, not a prose rule alone.

## Amendment: Cwd drift as a residual risk (2026-07-30)

Real incidents (e.g., session 7F17AECE) exposed a second half of the lost-work failure:
an agent's cwd drifting, causing its edits to land in the main worktree instead of its assigned
worktree, while the run still reported success (`STAGED: yes` or `STAGED: no` with unstaged work).

**Why this is not hook-enforceable:** The PreToolUse hook is static per-agent (bound at agent
definition time), has no visibility into per-invocation state like the assigned worktree path
(prompt-level only), and cannot influence the orchestrator's assignment of cwd to the main
worktree before spawning the agent. A path-guard hook that blocked writes to main would also
block the legitimate single-unit fallback and Round 3 follow-up pass, which run in the main
worktree by design.

**Root cause, found later:** the drift wasn't a spawning-mechanism limitation at all — the
orchestrator passed the assigned path as a plain "Working directory: X" prompt line, but
`plan-implementer`'s own instructions never consumed it (no `cd`, ever). Claude Code's Bash tool
persists cwd across a single agent's calls, so a `cd` at the start of the agent's own instructions
closes this for good — no hook, no orchestrator-side change needed. `plan-implementer.md` now has
this as its first, load-bearing step: `cd` to the given path, verify with `pwd`, halt on mismatch.
(A second, compounding cause was nesting worktrees under `main/.claude/worktrees/`, inside build
tool workspace roots that then silently misresolved — fixed by defaulting to flat sibling
placement instead.)

**Detection + salvage remains as defense in depth**, not the primary fix: orchestrator-side
detection at every harvest point (Step 4c, Round 2 apply, Round 3 follow-up apply) checks the
main worktree state (`git status --porcelain` on the unit's owned files) against the agent's
assigned worktree, and a **codified salvage procedure** (Step 4c, "Salvage procedure for cwd
drift") applies the drifted work in place if found. Before offering Re-run as a response to an
empty worktree with a success-claiming trailer, the orchestrator checks main first — real
incidents wasted duplicate runs by Re-running without salvaging from main first.

The fixed destructive-git half (this ADR's main scope), the `cd`-at-start prevention in
`plan-implementer.md`, flat worktree placement, and the detection + salvage half (in
`implement-with-haiku.md`) together close the incident class.

## Amendment: Named out-of-cwd exceptions for report files (2026-09-09)

The working-directory boundary constraint ("only touch files inside the current working directory")
was refined with two named exceptions, both at orchestrator-designated absolute paths:

1. **Report-file write** — a report file at an absolute path the orchestrator's prompt explicitly names
   for the agent to `Write` — required when named, not a code edit, does not change `STAGED:` status.
2. **Prior-report reads** — one or more input files at absolute paths the orchestrator's prompt
   explicitly names as a prior pass's report for the agent to `Read` — not a violation of the
   working-directory constraint.

These exceptions apply to the `/implement-with-haiku` workflow's multi-round structure: each round
reads the prior round's report file and writes its own, all at orchestrator-named absolute paths
in a shared scratch directory. The exceptions close a legitimate pattern, not a loophole — reads
and writes are always at the path the orchestrator names in the prompt, never agent-chosen paths.

The `plan-implementer.md` Constraints section now explicitly documents these exceptions and closes
with: "These are the **only out-of-cwd exceptions** this agent is permitted: writing its own report
file, and reading a prior round's report file, both at orchestrator-named absolute paths. Any other
out-of-cwd read or write is not permitted and should be treated as an anomaly." This statement
clarifies the boundary so the agent and future maintainers (or anomaly detectors) know what
out-of-cwd activity is expected and what is unexpected.

## Standing Exception: /expert-flow step agents (2026-10-13)

`/expert-flow` step agents are `general-purpose` Task subagents with full capability, not restricted
panel agents (ADR-0023 §1). They run without the PreToolUse hook and machine-enforced constraints
documented in this ADR's Consequences section. The decision is that this capability is acceptable for
the `/expert-flow` orchestrator's step agents because (a) they run only when the user explicitly
invokes `/expert-flow` (not by default), (b) they operate inside the user's own worktrees and flow
directories under explicit user control, not reading arbitrary diff content as untrusted data, and
(c) the orchestrator's own prompt-scoped `Write` rule (confined to `FLOW_DIR` and marker files; see
ADR-0023 §1 and ADR-0018 2026-10-13 amendment) mirrors the cascade of prompt-level conventions
already governing other multi-step commands.

**Decision:** No machine-enforced guardrails are required for `/expert-flow` step agents. No follow-up
issue is filed — this is a standing exception, not a temporary deferral.

**Narrowed by:** Amendment 2026-10-26 restricts this exception to general-purpose agents only; see that amendment.

## Amendment 2026-10-26 (#336)

The earlier amendment (2026-07-30) stated that "the `cd`-at-start prevention in `plan-implementer.md`,
flat worktree placement, and the detection + salvage half (in `implement-with-haiku.md`) together
close the incident class" — specifically incident 7F17AECE where an agent's cwd drifted. This
amendment corrects that statement and records the actual prevention contract.

**Definitions:**
- **Primary checkout** — the first entry from `git worktree list` in the repo root; the human's
  regular checkout where they commit code. One per repo. *See the #441 amendment below for the primary-checkout resolver and re-check; the definition here predates it.*
- **Ticket worktree** — the worktree path passed to an agent as `Working directory: <path>` in the
  orchestrator's prompt. One per agent invocation.

**Drift frequency finding (from receipt analysis, 2026-10-26):**
- Method: grep of `~/.claude/flows` receipts for `salvaged-from-main` and `cwd-drift`, 0 hits
  dated 2026-10-23 to 2026-10-26; hits for #293 (2026-10-19) and #287 (2026-10-20).
- Limitation: receipts only. A drift the orchestrator never noticed leaves no receipt line, so the
  true rate is unknown. That limit is why the detector exists.

**Cause investigation (#293, 2026-10-19, docs unit transcript analysis):**
The drifted #293 unit's first Bash call was `date +%s > "$(git rev-parse --git-dir)/iwh-agent-start"`.
The output printed `~/.../worktrees/main/.git/worktrees/293-...-haiku-docs` (the primary checkout path).
This was the FIRST appearance of the primary checkout path in the agent's context. The unit then Read
and Edited absolute paths under the primary checkout (worktrees/main), despite the assigned Working
directory being the ticket worktree.

**Cause class:** (d) Other — the agent derived an absolute path from the output of `git rev-parse
--git-dir`, not from a cwd reset, not from the environment block, not from "main worktree" wording
in Block A. A linked worktree's git-dir lives under the primary checkout's `.git/worktrees/`, and
printing that output leaked the primary checkout's path, allowing the agent to build paths into it.

**Prevention contract:**
The sentence "Your Bash tool's working directory persists across your subsequent calls" in the
earlier amendment was wrong. The Bash tool's cwd may reset between calls. The prevention contract
is:

1. **Baseline snapshot at Step 2** — before any implementer agent runs, the orchestrator snapshots
   the primary checkout's git status via `primary-checkout-drift.py snapshot`.
2. **Agent-level prevention** — every Bash call must start with `cd <Working directory> &&`. Every
   Write/Edit/Read `file_path` must be absolute and start with the assigned Working directory. Never
   derive paths from git output (`--git-dir`, `--git-common-dir`, `git worktree list`,
   `--show-toplevel`). These rules are stated in `agents/plan-implementer.md` (D2 fallback prevention,
   targeted to cause class (d)).
3. **Orchestrator-side detection at barriers** — after all Round 1 units complete (merged with the
   integration gate compare), after each serial pass (single-unit fallback, Round 2 apply, Round 3
   follow-up apply), and once after the last agent pass (before the final summary), the orchestrator
   compares the primary checkout's status against the baseline via `primary-checkout-drift.py compare`.
4. **Fail condition** — fail only on the planned file set (all units' owned files plus the ticket
   branch's changes since START_SHA). Warn on other new dirt. Skip the check when the primary
   checkout's realpath equals the orchestrator cwd.
5. **Fail-closed on missing baseline** — a missing baseline exits with code 2, reported as a FAILED
   receipt with Reason `primary-checkout-drift: baseline-unavailable` and failure class `cwd-drift`.
6. **Never touch the human's checkout** — the detector is report-only; it never writes to or reverts
   anything in the primary checkout. On exit 1 (drift detected), the ticket-worktree check in Step 4c
   saves a diff patch, and the FAILED receipt names the patch and the drifted files. The human
   decides what to do by hand (no auto-salvage).

Spelling convention: receipt `FAILURE_CLASS:` value is hyphenated `cwd-drift`; telemetry failure
class is underscored `cwd_drift`. This is a hard stop (see ADR-0023 for cwd-drift as a never-auto-remediated
incident class in the lifecycle).

**Earlier amendment corrections:**
- The sentence near line ~115 saying the measures "together close the incident class" was
  incomplete — the baseline and barrier detects (new in #336) are also required.
- The phrase near line ~107 saying the detection "checks the main worktree state" was imprecise.
  It checks the **primary checkout** state (first `git worktree list` entry), not "main worktree",
  which was overloaded. See primary-checkout-drift.py in #336's implementation. *See the #441 amendment below for the primary-checkout resolver and re-check; the definition here predates it.*

**Related tickets:**
- #358 (expert-flow: flow-review + flow-implement step agents) — adds a **PreToolUse guard on
  Write/Edit** to block writes outside the Working directory at tool invocation time. Complements
  but does not replace #336's prompt-level prevention and detection.
- #327 (expert-flow: takeover leaves uncommitted work) — adds a **pre-spawn cleanliness check**
  of the ticket tree before implementer/fixer agents start. Complements but does not replace #336's
  primary-checkout detection.
- The two (#327 and #336) are not merged by accident — #336's probe detects primary-checkout drift
  (caused by guide paths), #327's check ensures the ticket tree is clean (preventing overlap in
  receipt interpretation).

**Known gaps:**
- Sibling worktrees under the repo root are not inspected. W1 deferred this — it multiplies false
  positives from concurrent flows. The helper accepts a list of paths.
- Re-edits of already-dirty planned files may only appear as WARN (not FAIL) if the same-XY file
  edits do not create measurably-new drift outside the baseline status. Mitigation: a `WARN
  pre-dirty-planned` line makes the gap visible on each run. This is rare and only occurs when a file
  was dirty before the agent started, the agent edits it, and the result is not detectably different
  from the pre-agent state.
- The detector baseline (#336) and barrier checks are required to prevent drift class incidents (#338
  implements a `just check` timeout addressing a consequence; both are independent fixes).

## Amendment: Restrict the standing exception to implement, fix, and review (2026-10-26)

The standing exception narrowed: **implement, fix and review are restricted** (`flow-implement`,
`flow-review`); **worktree, track, verify, the retro grader and the auto-rebase worker remain
general-purpose** (ADR-0008 2026-11-03 amendment); **plan runs flow-plan** (the fidelity-audit scout
is already a restricted `expert-scout`).

The implement and fix steps run `flow-implement.md` (model pinned to `sonnet`, no `Edit`, Bash guard);
the review step runs `flow-review.md` (model pinned to `sonnet`, `Edit` kept for red-lined
`claude-action-plan.md`). Worktree, track, verify, the retro grader and the auto-rebase worker spawn `general-purpose` agents as before (see amendment 2026-11-03).

### Control matrix for restricted steps

Each control is labelled: **technical** (machine-enforced), **best-effort** (strong heuristic,
documented bypasses), or **prompt-level** (instruction-based, not enforced).

| Control | Category | Detail |
|---|---|---|
| **Model pin** | technical | `flow-implement`, `flow-review` pinned to `sonnet`; `flow-ship`, `flow-merge` pinned to `haiku` (mechanical work). No Task-time override by orchestrator. Overrides session model. |
| **Edit omission** | technical | `flow-implement` has no `Edit` tool; `flow-review` keeps `Edit` (red-line exception; see residuals below); `flow-ship` and `flow-merge` have no `Edit` tool. |
| **Agent/Task allowlist hook** | technical (settings-level and frontmatter; see 2026-10-30 amendment) | `PreToolUse` hook with `scripts/flow-agent-guard.py` registered in `~/.claude/settings.json` at settings level. `flow-implement` and `flow-review` firing verified in probe #402; `flow-ship` and `flow-merge` wiring unprobed, including headless/fleet. Frontmatter-declared hooks in agent files are belt-and-braces (observed firing in the #402 probe, interactive session only; headless not re-probed). Run `/setup-local` or `./install.sh` to register settings-level hooks. |
| **Skill allowlist hook** | technical (settings-level and frontmatter; see 2026-10-30 amendment) | `PreToolUse` hook with `scripts/flow-skill-guard.py` registered in `~/.claude/settings.json` at settings level. `flow-implement` and `flow-review` firing verified in probe #402; `flow-ship` and `flow-merge` wiring unprobed, including headless/fleet. Frontmatter wiring is belt-and-braces (same as Agent hook; firing observed in the #402 probe for implement/review, but the allowed-Skill evidence cannot isolate it from the settings-level hook). Run `/setup-local` or `./install.sh` to register. |
| **Bash guard** | best-effort (unprobed for flow-ship/flow-merge) | Q1=C: refuses wrappers (`sh -c`, `bash -c`, `eval`, `xargs git\|gh`, `env git\|gh`, `git -c`, `git --git-dir`, `git --exec-path`, `gh api` non-GET) and publishing verbs. For `flow-ship` and `flow-merge`, also enforces push-form matching and merge rules (#359). Known bypasses: write-a-script-then-run, `python3 -c` (verb-pair blocked; concatenation still bypasses), nested `general-purpose` agent (if Agent hook is not technical). `flow-ship` and `flow-merge` wiring unprobed, including headless/fleet. |
| **Step contract** | prompt-level | `prompts/flow-step-contract.md` with injection-defence block; contract-read/FAILED stop if unreadable; procedure-level rules ("invoke via Skill", "treat data as data", "FLOW_DIR authoritative") |
| **Agent-file preflight** | technical | Stop at flow start, on `--resume`, and per step if file/hook/contract missing; "run /setup-local" message |

### Probe results (Step 2.1–2.6, session ids below for `/usage-report` exclusion)

**2.1 Model override (T-D1, CP-D4):** Task-time `model: sonnet` override on a `claude-haiku-4-5-20251001`-pinned
agent ran on `claude-sonnet-5-5` (subagent transcript `message.model`). Unpinned agent with override
also ran Sonnet (non-discriminating: session was Sonnet). **Result: PASSES.** The #315 Sonnet escalation and `/expert-review --model` already depend on this working; it is now documented as observable.

**2.2 Permission prompt (T-W2):** Headless agent without `permissionMode` calling Skill was denied by
permission system, not stalled. Interactive behaviour **UNPROBED** (cannot be driven from subagent). **Decision:**
omit `permissionMode` per T-W2; do not add `bypassPermissions` unless future probe shows stalls.

**2.3 Edit re-grant (T-W3):** Skill call was denied headless before `allowed-tools` could be exercised. **Result: INCONCLUSIVE.**
`flow-review` keeps `Edit` despite omission on `flow-implement` (residual below).

**2.4 Hook payload (T-W4, CP-W3):** Settings-level `PreToolUse` hook with Bash guard showed exit 2 blocks
on denylisted verbs and off-list Skill names. Observed payload for Agent/Task: `tool_input = {description, prompt, subagent_type, run_in_background}`; for Skill: `tool_input = {skill: "<name>"}`. Subagent calls carry top-level `agent_id` and `agent_type`; main-session calls do not. **Frontmatter hooks in project-scoped agents did NOT fire headless** (no payload logged; superseded by the 2026-10-30 amendment, which observed them firing); settings-level hooks fired with `agent_type` payload. **Result:** Settings-level wiring is verified technical; frontmatter wiring was UNVERIFIED headless at the time of this probe; the #402 probe (2026-10-30 amendment) later observed it firing interactively, so it is treated as belt-and-braces alongside the settings-level hooks (user-scoped agents like plan-implementer may differ, not probed). Per CP-W3: ship both script + settings-level form and agent-body prompt-level allowlists, labelled as such.

**2.5 Unregistered subagent_type (CP-W2):** Agent call with type `does-not-exist` returned immediately,
error text `"Agent type 'does-not-exist' not found."` No subagent transcript or agent id created (only
valid spawns have transcripts). **Result: never-started signal IS observable.** Hot-load lag (file
created after session start) not separately probed; assumed to produce the same error.

**2.6 Q1 confounder:** `just check` recipes run by just's shell, not agent Bash tool top-level;
`commands/implement-with-haiku.md` has no `bash -c`/`sh -c`. No legitimate wrapper found. **Result:**
no narrowing of Bash guard required.

### Known bypasses and residuals

**Best-effort bypasses:** The Bash guard can be bypassed by (a) writing a script to a temp file and
invoking it, (b) `python3 -c "..."` (verb-pair blocked; concatenation still bypasses; see the 2026-10-30 #403 amendment), (c) nested `general-purpose` agent, which exists only if neither the settings-level nor the frontmatter Agent hook is loaded
(frontmatter hooks were observed to fire in the 2026-10-30 probe). Newly registered settings-level hooks fail open during the hot-load lag window (see the amendment), so this bypass is open until the hooks load.

**Residual risks:**
- `Write` tool is not path-scoped; writes outside the worktree are undetected (open issue #353).
- `plan-implementer` keeps `Edit` and `bypassPermissions` (unchanged from ADR-0008 design).
- `flow-review` keeps `Edit` solely for red-lining the `claude-action-plan.md` file produced by triage. This is prompt-scoped, not path-scoped: the agent is instructed to use `Edit` only on that file, not a machine-enforced boundary. A scripted, field-scoped rulings writer is now the Step 12 mechanism (`scripts/review-ruling.py`, #408), and `flow-review` keeps `Edit` as a mechanically defined fallback used only when that script is missing or exits 126/127. This is still not a technical control while `flow-review` keeps `Write` and Bash that the Bash guard does not cover. `/verify-queue` (`commands/verify-queue.md` write-back) remains a second, unvalidated STATUS/DECISION writer and is tracked as follow-up #429.
- Nested `general-purpose` agent spawning from a restricted step gets `Edit` and no hook.
- `Bash(python3:*)` in `commands/expert-review.md`'s `allowed-tools` is a blanket grant covering multiple script invocations (metrics, precedent handling, north-star preflight, review-ruling); scoping it to review-ruling.py alone would break other legitimate script calls, so it remains broad.

### Wrapper set and publishing verbs (drift guard targets)

<!-- flow-bash-wrapper-set:begin -->
sh -c
bash -c
zsh -c
eval
xargs git
xargs gh
env git
env gh
git -c
git --git-dir
git --exec-path
gh api -X non-GET
<!-- flow-bash-wrapper-set:end -->

<!-- flow-bash-publishing-verbs:begin -->
git push
git remote add
git remote set-url
gh pr create
gh pr merge
gh pr edit
gh pr comment
gh pr close
gh pr review
gh issue create
gh issue edit
gh issue comment
gh issue close
gh release create
gh repo create
gh repo delete
gh gist create
gh workflow run
<!-- flow-bash-publishing-verbs:end -->

### Pattern for #359

Q1 = C guard wiring and Q2 = A contract placement are the pattern #359 copies:
- Q1 = C: named constant wrapper set in a marked block (drift guard target), explicit verb denylist, and fail-closed guard script (exit 2 on parse failure).
- Q2 = A: one shared contract file with marked injection-defence block, inlined byte-checked into agent system prompts, preflight enforcement.
**#359 must not copy an unprobed hook.** Frontmatter-declared Agent/Skill/Bash hooks were observed to fire for `flow-implement` and `flow-review` in the 2026-10-30 probe (#402); #359 should still probe each new agent it adds.

## Amendment 2026-10-30 (#402): live probe of the guard wiring

Probed from an interactive session by spawning the real `flow-implement` and `flow-review` agents
(after the hook-frontmatter fix in b99020d) and having each attempt allowed and disallowed calls.
This supersedes the 2.2, 2.3 and 2.4 results above where they differ.

| Probe | Result |
|---|---|
| Hooks fire for step agents | **Pass** (one interactive probe, Claude Code 2.1.314; headless/fleet not re-probed). `flow-implement`: `bash -c`, `git push`, `general-purpose` spawn and `Skill cleanup` blocked; `echo`, `plan-implementer` spawn and `Write` allowed. `flow-review`: `general-purpose` spawn and `Skill cleanup` blocked; `expert-scout` spawn, `Edit` and `Bash` allowed. |
| Frontmatter hooks | **Fire.** Block messages cite both the settings-level form (`--agent auto`) and the frontmatter form (`--agent flow-implement` / `--agent flow-review`). Both run and the first denial reported wins, so a Bash block may name either. Contradicts the 2.4 headless result; the b99020d frontmatter fix is the likely difference (not isolated). Frontmatter was not observed firing alone (settings-level hooks were also loaded), and headless/fleet were not re-probed. |
| `flow-review` Edit grant | **Granted.** `Edit` on a scratch file succeeded with no prompt or hook block. Scope to `claude-action-plan.md` remains prompt-level only (residual unchanged). |
| Permissions (`bypassPermissions`) | **Partial.** Parent session permission mode was not recorded (Claude Code 2.1.314), so the agents may have inherited it rather than exercising their own `bypassPermissions`; this is not reconciled with 2.2. No permission prompt or non-hook denial for any call in either agent. Not probed: the allowed `/implement-with-haiku` Skill path, and an interactive-session prompt (cannot be driven from a subagent). |
| Hot-load lag | **Not instant: between ~2 s and ~23 s (two samples; re-sample upper bound ~15 s).** A temporary hook added to `~/.claude/settings.json` missed a Read ~2 s later and fired on a Read ~23 s later; other sessions picked it up within ~30 s of first registration. Coarse (two samples). Consequence: run `/setup-local` and wait ~30 s before the first flow. |

**Follow-up (#411, same day):**
- *Skill-allowed path:* `flow-implement` invoking `/implement-with-haiku` was **allowed** with no hook text and no
  permission prompt or denial (the parent session's permission mode was not recorded, so this may reflect inherited mode; see the Permissions row); the skill content loaded (probe stopped there, no skill work was run).
- *Hot-load lag, re-sample:* a temporary Bash hook added while a fresh `flow-implement` subagent was spawning logged
  its first firing about 15 s after registration (upper bound; the subagent's first tool call time is unknown). This is
  consistent with the bracket above; a tighter number was not obtainable because model latency between calls
  (~100 s) exceeds the lag. Treat "up to ~20-30 s" as the working figure.

Open: interactive-session permission behaviour, and behaviour under a recorded parent permission mode, are still unprobed (needs a human session; watch for prompts during
a real `/expert-flow` run). "Machine-enforced" is evidenced for the hook-denied paths and the allowed Skill path.

**Settings-level hooks are primary.** The `PreToolUse` hooks registered at settings level (`~/.claude/settings.json`) are the primary enforcement mechanism. Frontmatter hooks in agent files are belt-and-braces for redundancy and are not required for enforcement; they fire when loaded but settings-level hooks are always authoritative.

## Amendment 2026-10-30: Issue comments read by general-purpose steps

With the `/expert-flow` helper for reading GitHub issue comments (ticket #401), premise (b) of the standing exception ("not reading arbitrary diff content as untrusted data") no longer holds for general-purpose steps that read issue comments:

**In-flow plan step** (superseded 2026-11-03: see § "The `flow-plan` step agent" below for current behavior). Historical: plan received widest input — trusted and unverified comments — and ran as a full-capacity `general-purpose` agent with `Write` and unrestricted Bash.

**In-flow implement and fix steps** (`/implement-with-haiku`) read trusted comments on the linked issue (`--trusted-only`, unverified excluded), and raise each new trusted comment through the "new comment since plan" Ask. They run as `general-purpose` agents.

**In-flow ship step** (`/shipit`) reads trusted comments on the linked issue (`--trusted-only`, unverified excluded), and raises new trusted comments through the same Ask before the PR is created. It runs as a `general-purpose` agent.

**Restricted steps** (implement, fix, review, and now plan; see ADR-0008 2026-11-03 amendment) receive trusted comments only, governed by the 2026-10-26 restrictions and flow-plan's residuals, not this exception: the in-flow plan step (`flow-plan`, `/expert-plan` Ask; trusted only), the in-flow review step (`flow-review`, `/expert-review` Ask; trusted only) and the orchestrator's pre-merge check (`/expert-flow`; trusted only, same Ask). None reads unverified comments.

**Deprecated planners do not consume comments.** `/expert-plan-deprecated` and `/expert-plan-deprecated-v2` do not call the issue-comments helper and do not read issue comments at all (title, body and labels only). They are not in flow and carry no comment wiring.

**Other consumers.** `/expert-is-it-done` reads trusted comments for its agents and shows unverified comments to the human only as counts and authors. The mechanical readers in `/track`, `/track-and-start` and `/cleanup` stay body/metadata-only, as recorded in `prompts/issue-comments-reference.md`.

**Mitigations** (what they do and do not do):
- Trust tier boundaries (OWNER/COLLABORATOR vs. unverified)
- `--trusted-only` everywhere; plan now restricted (see 2026-11-03 amendment)
- Comment text is fenced where it is shown to the planner: `render_markdown` wraps the comments block in a per-render nonce fence (`<<<COMMENT-{nonce}` ... `<<<COMMENT-{nonce}>>>>`, regenerated until the nonce appears in no body) and quotes every unverified body line. This is a presentation convention, not a machine-enforced boundary; scout batch files are plain JSON and are not fenced.
- Haiku scouts on long unverified threads, fail closed: an unverified comment reaches the planner only by an explicit, valid `include` verdict for its id. A missing, malformed, or unknown verdict drops it. Scouts limit volume; they do not sanitise the text of the comments they include. Threads under the filter threshold reach the plan orchestrator unfiltered.

Note (2026-10-30): Unverified comment text reached planning (then unrestricted), accepted placement per W1. With plan now restricted (2026-11-03 amendment), the boundary is narrowed; see § "Issue-comments boundary: narrowed, not closed" below.

**Accepted residual risks** (2026-10-30, pre-plan-restriction): Obsolete; see 2026-11-03 amendment § "Issue-comments boundary: narrowed, not closed" for updated analysis.
- Unverified text reaches the in-flow plan step, unfiltered below the scout threshold and by scout-included ids above it. Scouts are not a sanitiser.
- No fail-closed carve-out when comments are unavailable (Q2 = B exactly): an `--auto-merge` or `--fleet` run can merge with `comments_status: unavailable`, visibly marked in the receipt.
- Org-owned repos where the flow's user shows as MEMBER: the watermark and Implementation Plan dedupe switch off (W2 consequence), and post-plan steps see none of that user's comments. Inside a flow the plan-fetch lower bound still applies.
- Owner-account compromise is mitigated only by framing, not machine-enforced boundary.

## Amendment 2026-10-30 (#403, #404, #405): Bash guard parser contract, prefix normaliser, fail-closed tests

The Bash guard (`scripts/flow-bash-guard.py`) stays **best-effort**. It is a strong heuristic with the
documented bypasses above, not a technical control over arbitrary shell. This amendment changes what the
guard blocks and lets through, and it does not close the documented bypasses. Behaviour changes in both
directions are listed in the ledger below.

**Parser contract.** The splitter is a single pass with three quote states (unquoted, single-quoted,
double-quoted), following `shlex` posix escape rules: a backslash is literal in single quotes; inside double
quotes only `\"`, `\\`, `\$`, `` \` `` and backslash-newline are escapes; unquoted, a backslash escapes the
next character. The splitter now lives in `scripts/shell_split.py`, shared with `flow-bash-guard.py` (moved 2026-12-03, #607; the rules are unchanged).
- No operator splits inside single quotes. Inside double quotes `; && || | & ( ) { } \n` do not split, but
  `$(...)` and backticks are still extracted and recursed into.
- `<(` and `>(` are ordinary groups whose body is recursed into, as they already were.
- A `$` immediately before `'` or `"` is deleted only when it is unescaped (not consumed by a preceding
  backslash) and the tracker is not in the single-quoted state. `$'` followed by a word therefore becomes a
  plain single-quoted word and is judged as such. An escaped `$` is kept as a literal character, so quote
  state cannot desync.
- Backslash-newline is deleted in the unquoted and double-quoted states before a segment is tokenised.

**Heredoc and comment fallback (W1).** If the tracker sees a `<<` or a word-start `#` in the unquoted state,
the whole command is re-split quote-blind, line by line, which is never weaker than the previous guard.
Body lines keep line-by-line inspection. A `#` inside quotes does not trigger the fallback, so a commit
message containing `#403` inside double quotes is allowed. The fallback is quote-blind but is not the previous
`split_segments`/`_group_end` verbatim: a `$` before a quote is deleted unless it is escaped (preceded by an
odd run of backslashes), and it uses the same linear group-end scan and depth cap as the quote-aware path.
Commands with an unquoted `<<` or `#` keep the quote-blind false positives of the previous guard; a
heredoc-receiver follow-up is filed if this proves common.

**Unparseable and nesting limits.** Unterminated quotes, an unclosed `$(`, and an unclosed backtick at end of
input are blocked (exit 2). Nesting deeper than 64 levels of `$(`, `(` or backticks is blocked (exit 2,
"unparseable: nesting too deep") on both the quote-aware path and the fallback, and is checked from a depth
counter rather than by `RecursionError`. Both paths find group ends with one linear forward scan (a depth
counter or stack of open offsets); the per-group rescan is removed. There is no total-length cap.

**Hook timeout source.** No hook `timeout` is configured in this repository (`install.sh`, the
`agents/flow-implement.md` and `agents/flow-review.md` hook frontmatter, and this ADR set none). The guards
therefore run under Claude Code's default command-hook timeout (documented as 60 s at the time of writing;
this change did not re-verify that value). The time tests in `tests/test_flow_guard_fail_closed.py` do not
derive their bound from that default. They use a fixed 5 s wall-clock bound per case, an order of magnitude
below the default and far above the expected sub-second runtime.

**Command-prefix normaliser.** One table, `TRANSPARENT_PREFIXES` in `scripts/flow-bash-guard.py` (moved to `scripts/shell_split.py` 2026-12-03, #607; the table and its rules are unchanged), holds the
whole closed set. Each entry is a `(kind, word)` pair the normaliser dispatches on, and the normaliser reads
the table at call time:
- `assignment`: leading `NAME=value` tokens are dropped (no arguments);
- `bare` `command`, `exec`, `nohup`, `time`: dropped when followed by a non-option token (no arguments);
- `one-positional` `timeout`: drops `timeout <duration>` only when exactly one non-option token follows;
- `nice`: drops bare `nice` or `nice -n <N>`;
- `zsh-equals`: one leading `=` is stripped from the command word (zsh `=cmd` expansion, e.g., `=ls` → `ls` for pathname lookup).

Only `timeout` and `nice` take arguments, each in the one shape stated. Any other option after a prefix
(`exec -a x`, `command -p`, `timeout -s KILL 5`, `nice -5`) stops normalisation, and the command is judged as
the guard already sees it. These are recorded residuals. `env` is not touched; it keeps its `WRAPPER_FORMS`
rule. The normaliser runs before `is_wrapper_form`, `is_publishing_verb` and the interpreter check.

**Interpreter verb-pair check.** A command whose command word basename is `python`, `python3`, `python3.N`,
`node`, `perl` or `ruby`, with a `-c`/`-e` flag (combined short forms such as `-Ic` included, plus
`node --eval`/`-p`/`--print` and `perl -E`), is blocked when its program text contains a publishing verb.
The check pulls word-like tokens from the program text and runs the existing `is_publishing_verb` at each
`git`/`gh` token, so it skips global options and derives from `PUBLISHING_VERBS` with no second list. A
one-liner with no verb pair (`python3 -c 'import json; print(1)'`) stays allowed. Concatenation and other
deliberate obfuscation still bypass the check.

**Fail-closed tests across all three guards.** `flow-bash-guard.py`, `flow-agent-guard.py` and
`flow-skill-guard.py` each exit 2 on malformed or empty stdin, a non-dict payload, a non-dict `tool_input`,
and bad argv, and each exit-2 path has a path-specific stderr marker that the test asserts (an exit code alone
is not enough). The catch-all `except Exception` is covered by its own tests (`Unexpected error`). The Bash
guard exits 2 with `Unknown --agent value: {agent}` for any `--agent` value other than `flow-implement`,
`flow-review` or `auto`; `flow-review` keeps its exit-0 pass-through. Auto mode with a missing or non-flow
`agent_type`, and non-matching `tool_name` values, exit 0 and are pinned by tests.

**Mutation policy.** The named tables are `WRAPPER_FORMS`, `PUBLISHING_VERBS` and `TRANSPARENT_PREFIXES`.
Every entry in each needs a single-rule corpus command (a command caught only by that rule) and a mutant in
`tests/test_flow_bash_guard_mutants.py`, which removes the entry in-process and requires the corpus command to
flip to allowed. Every prefix rule, including `NAME=value` and zsh `=cmd`, is such an entry. There is no
generic registry: a new table must be added to this list by name. **#359** (per-agent guard tables) carries
this duty: when it rebases onto this change, its per-agent table must add single-rule corpus entries and
mutants for each new deny-rule table.

**Test corpus and false-negative ledger.** `tests/test_flow_bash_guard_quotes.py` holds the shared deny
corpus, the must-stay-allowed and must-become-allowed entries, and the must-become-blocked entries (the
`$'` bypass in every mode, the Q2 prefix forms, and interpreter verb pairs main allowed), each with the rule
expected to catch it. It also holds a commented false-negative ledger: commands the previous guard blocked
that this change allows, and residuals the previous guard already allowed that this change does not close:
interpreter one-liners without a verb pair, verb pairs built by concatenation, escape-encoded ANSI-C such as
`$'\x67it'` followed by a publishing verb, prefixes with options outside the Q2 set, and zsh glob qualifiers.

**Residual.** The hook-level fail-open (non-2 exits and timeouts are treated as allow by Claude Code) is a
known residual and a follow-up candidate, with a frontmatter-only wrapper as the first candidate. It is out
of scope here and tracked as follow-up #430. The guard remains best-effort, and the documented bypasses in "Known bypasses and residuals"
stand except where the bypass list above says otherwise.

## Amendment: flow-ship and flow-merge restricted agents with Bash push guard (2026-10-30)

The standing exception further narrowed: **implement, fix, review, ship and merge are restricted**
(`flow-implement`, `flow-review`, `flow-ship`, `flow-merge`); **worktree, track, verify, the retro
grader and the auto-rebase worker remain general-purpose** (ADR-0008 2026-11-03 amendment); **plan
runs flow-plan**.

`flow-ship` and `flow-merge` run on Haiku (mechanical work; see ADR-0004 2026-10-30 amendment) with
no `Edit` tool, `Skill` allowlist (same closure as implement/fix), and an agent-specific **Bash
guard** that controls push forms. The guard is labelled **best-effort** and covers model-issued Bash
only (see "Bash guard for push validation" below).

### Guard implementation (#359)

`scripts/flow-bash-guard.py` implements the per-agent control layer via a PreToolUse hook. The guard:

1. **Subcommand finder** — locates the git or gh verb after stripping global options (`-C <path>`,
   `--no-pager`, `-p`/`--paginate`, `--literal-pathspecs`, `--no-replace-objects`, `--bare` for git;
   `-R`/`--repo` for gh). Normalises path-qualified binaries to their basename. Fails closed (exit 2) on
   any unknown global option.

2. **Check command validation** — `CHECK_CMD` is allowed only when assigned from the cached check command
   (full-match anchored: `$(jq -r '.commands.check // .commands.test // empty' ...)`). This enforces that
   the agent cannot invoke arbitrary commands by name.

3. **Agent name validation** — a non-empty agent name outside the known seven (`flow-plan`,
   `flow-implement`, `flow-review`, `flow-ship`, `flow-merge`, `flow-healer`, `flow-assessor`) is denied with exit 2.

4. **Push-form matching** — exact literal-string matching only (no pattern/prefix matching). Three forms
   are sanctioned:
   - Form 1: `git push [-u|--set-upstream] origin <one branch>` (no `-`/`+`/`:` branch syntax)
   - Form 2: `git push --force-with-lease --force-if-includes origin HEAD` (for stacked sync)
   - Form 4: `git push --force-with-lease=<branch>:<40-hex> origin <40-hex>:refs/heads/<branch>` 
     (with matching branch name and SHA in both places)
   No extra flags or positionals are permitted.

5. **Merge rules** — `gh pr merge` is handled per-agent:
   - `flow-ship` denies every `gh pr merge` form
   - `flow-merge` denies `gh pr merge` when a merge-queue configuration exists for the repo (rule id
     `gh-pr-merge-queue`, enforcing ADR-0021's "merge only what was tested" mechanically), and allows
     a plain squash form (`gh pr merge --squash`) only when no queue config exists
   - Both agents deny `--admin` flag
   Denial includes rule id in the error message to aid diagnosis.

6. **Wrapper set bans** — the following wrapper prefixes are denied: `sh -c`, `bash -c`, `zsh -c`,
   `eval`, `xargs git`, `xargs gh`, `env git`, `env gh`, `git -c`, `git --git-dir`, `git --exec-path`,
   `gh api -X non-GET`. Allowed forms are the literal matches listed in the marked block below.

7. **Denials and escalation** — unknown push forms, merge rule violations, unknown agents, and wrapper
   violations are denied (exit 2). Denials for `push-form`, `gh-pr-merge-admin`, `gh-pr-merge-ship`,
   and `gh-pr-merge-queue` append this exact sentence: "If this command is legitimate, do not retry a
   variant: surface it to the human through the Ask block (prompts/flow-reference.md) instead."

### Bash guard for push validation (Q1 B')

A per-agent rule table in `scripts/flow-bash-guard.py` extends the guard with an allow-list for `git
push` forms that the authorized commands actually emit:

- **`flow-ship` push allow-list:** plain `git push [-u] origin <branch>`; `git push --force-with-lease
  --force-if-includes origin HEAD` (stacked sync); `git -C <wt> push --force-with-lease ...` (stack-sync);
  `git push --force-with-lease=<branch>:<40-hex> origin <40-hex>:refs/heads/<branch>` (pinned form); `gh
  stack sync` (Q2).
- **`flow-merge` push allow-list:** same as ship (W1: `flow-merge` inherits the stack-sync closure from
  its Skill allowlist).
- **Merge forms** — `flow-ship` denies all `gh pr merge` forms; `flow-merge` denies merge when a queue
  exists (rule id `gh-pr-merge-queue`) and allows plain squash only when no queue exists. Both deny
  `--admin` flag.
- **Wrapper set bans:** `sh -c`, `bash -c`, `zsh -c`, `xargs git|gh`, `env git|gh`, `git -c`,
  `git --git-dir`, `git --exec-path` stay denied. Allowed forms are exact literal matches only and must
  be listed in the marked block below; the block is drift-checked by corpus test and receipt-level rule tests.
- **Fail closed (W5):** an unregistered `flow-*` agent name exits 2; absent or non-`flow-*` agent types
  pass as today.

<!-- flow-bash-push-allowlist:begin -->
git push [-u] origin <branch>
git push --force-with-lease --force-if-includes origin HEAD
git -C <wt> push --force-with-lease ...
git push --force-with-lease=<branch>:<40-hex> origin <40-hex>:refs/heads/<branch>
gh stack sync

Any form may end with an output-only redirect (`2>&1`, `1>&2`, `>/dev/null`, `1>/dev/null`,
`2>/dev/null`); a redirect to a file is denied (#602).
<!-- flow-bash-push-allowlist:end -->

**Named blind spots and residuals:** The guard covers model-issued Bash only. It is blind to:
- `force_push_tested()` — Python subprocess in `/queued-merge`, not inspectable by the Bash guard.
- `/shipit`'s push and `gh pr create`/`edit` inside the `python3 -m scripts.workflow.cli shipit apply`
  layer — Python CLI, outside the Bash guard.
- `just merge` — runs a recipe, not a Bash command the agent invokes directly.
- `gh stack sync` (Q2) — an atomic force-push the hook cannot inspect; allowed explicitly and named as
  a blind spot.
- `gh api graphql -F` mutations — pass the non-GET check without `-X`; a pre-existing gap, not addressed.
- **Known bypasses:** Wrapper-prefix prefixes (`env`, `command`, `nice`, `time`), script-then-run (write a
  script to a temp file and invoke it), the allowed `python3 -c` forms used by the closure (e.g.,
  `cleanup.md` ~71), any `eval` indirection not caught by exact-literal matching, and a nested
  `general-purpose` agent spawned from a restricted step (which gets full capability and no hook).
- Unpinned `--force-with-lease` relies on a remote-tracking ref refreshed by a background fetch and is
  weaker than the pinned form; see "Pinned-lease follow-up" in #359.
- Q3 residual: a ship agent can open or edit a PR outside `/shipit` (not blocked).
- **Wiring for these two agents not yet probed.** A live probe of both agents' hook firing, interactive and
  headless, is tracked as a follow-up to #359. The control matrix below labels these agents' wiring status.
- **Branch protection with force-push disabled on the default branch is the real backstop.**

#318 answer (**ask-block-confirmed force-push for step agents**): A step agent never confirms its own
force-push. Every confirmation that the authorised command (`/shipit`, `/stack-sync`) would put to a
human goes through the Ask block (no auto-confirm via `--yes` or other flags). In a flow, `/shipit`
drops `--yes` when invoking `/stack-sync`, so the confirmation relays through the Ask block and the
human decides.

## Amendment (2026-11-03): flow-plan step agent and narrowed general-purpose scope (#360 partial)

The standing exception (2026-10-13) was narrowed (2026-10-26) to implement, fix, and review as
restricted, with the rest staying general-purpose pending #360. This amendment further narrows the
general-purpose scope to five specific steps with documented residuals, and adds the first restricted
`flow-plan` agent.

### Narrowed general-purpose scope

Worktree, track, verify, the retro grader and the auto-rebase worker remain `general-purpose` Task
subagents with full capability and no machine-enforced guardrails. Each carries a explicit residual:

- **worktree:** runs before a ticket worktree exists and needs git and filesystem setup.
- **track:** orchestrator-written, publishes the issue on purpose.
- **verify:** orchestrator-written, runs the project's arbitrary check command.
- **retro grader:** reads flow artifacts only and does no publishing; prompt-only enforcement.
- **auto-rebase worker:** runs `/expert-rebase`, one of the four force-push-authorized commands. A general-purpose agent gets no Bash guard (auto mode passes non-`flow-*` agents), so its "never a push" rule is enforced by the prompt only.

The default is to stay as-is and revisit on a breach. **The plan step is no longer general-purpose:**
it runs `flow-plan`, a restricted agent detailed below.

### The `flow-plan` step agent

**Model and tools:** Sonnet alias (ADR-0004 amendment below), no `Edit`, `Skill` allowlist
(`{expert-plan}` only), `Agent` allowlist (`{expert-reviewer, expert-scout}` only, no
general-purpose fallback). `ScheduleWakeup` for status-only barriers while waiting on spawned agents.
(2026-11-23, #532: the grant is retained but no longer used to wait for children; step agents block
in the same turn. See ADR-0023 amendment 2026-11-23.)

**Bash guard:** best-effort publish-deny profile (`flow-bash-guard.py --agent auto` mode). Denies git
push, gh pr/issue create|edit|comment|close|merge, non-GET gh api, and interpreter verb-pair forms
(python3 -c/e, node --eval, perl -E with publishing verbs). Allows everything else including
`bash ~/.claude/scripts/slugify.sh`. Hook wiring for this Skill-invoked agent shape is unprobed,
including headless/fleet firing; see ADR-0023 amendment below for the hard-stop at spawn-time if files
are missing.

**Residuals:** `Write` is kept (#389) and prompt-scoped only on the step with the widest untrusted
input (issue comments, trusted and unverified). Can rewrite `~/.claude/scripts/flow-*-guard.py`
through their symlinks into the main worktree, or rewrite `~/.claude/settings.json`, and switch hooks
off for later flows. `python3 -c` with an obfuscated verb and Write-then-run bypasses the publish-deny
profile. Nested expert-reviewer/expert-scout children hold `Write` under `bypassPermissions` and get
no hook. Hooks fail open on non-2 exits and timeouts (#430). Hook firing for this Skill-invoked agent
shape, including headless and fleet runs, is unprobed.

### Issue-comments boundary: narrowed, not closed

The 2026-10-30 amendment (Issue comments read by general-purpose steps) stated that unverified comment
text deliberately reaches planning, "the one step that is still unrestricted and full-capability. That
is the accepted placement (per ticket decision W1), not a reduction of the attack surface." With
flow-plan now restricted, the boundary has narrowed: plan is no longer unrestricted and full-capability
at the point where unverified comments land. The boundary is narrowed, not closed. The mitigations
(trust tiers, fenced rendering, scout filters) stay in force. Unverified text still reaches planning
below the scout threshold and by scout-included ids above it; scouts are not a sanitiser. The
constraint on comment availability remains: no fail-closed carve-out exists when comments are unavailable
(Q2 = B), an `--auto-merge` or `--fleet` run can merge with `comments_status: unavailable`, and it is
visibly marked in the receipt.

### Related updates

The three "pending #360" sentences throughout this ADR are updated with pointers to this amendment:

1. The 2026-10-26 amendment (line ~247): "Worktree, plan, track, verify, ship, merge, the retro
   grader and the auto-rebase worker remain general-purpose, pending #360" → "Worktree, track, verify,
   the retro grader and the auto-rebase worker remain general-purpose (narrow-general-purpose
   Amendment 2026-11-03); plan runs flow-plan."

2. The 2026-10-30 amendment on issue comments (line ~381): "Restricted steps" paragraph, first sentence
   → "Restricted steps (implement, fix, review, and now plan; see ADR-0008 2026-11-03 amendment) receive
   trusted comments only, governed by the 2026-10-26 restrictions and flow-plan's residuals, not this
   exception."

3. The 2026-10-30 amendment on Bash guard (line ~512): "Worktree, plan, track, verify, ship, merge, the
   retro grader and the auto-rebase worker remain general-purpose, pending #360" → "Worktree, track,
   verify, the retro grader and the auto-rebase worker remain general-purpose (ADR-0008 2026-11-03
   amendment); plan runs flow-plan."

## Amendment (2026-11-16, #495, #475): a fast-forward to the upstream is head-advanced, not drift

The head-movement detection in the primary-checkout-drift barrier amends item 4 (Fail condition) of
the 2026-10-26 amendment (#336).

**Fail condition refined:** Exit 0 and clean if the primary checkout's branch has not changed, the HEAD
commit is an ancestor of the current HEAD, and the current HEAD is reachable from the primary's configured
upstream branch (a one-read fast-forward check). These are verified with read-only git probes only: `git
symbolic-ref -q HEAD`, `git rev-parse --verify --quiet @{upstream}`, and `git merge-base --is-ancestor`.
Every probe is three-valued: success (exit 0), explicit no-match (exit 1), or error (any other exit,
timeout, or exception). Errors are reported as exit 2 and Receipt `Reason: primary-checkout-drift:
head-probe-failed` (distinct from the missing-baseline case; see the three-valued probes paragraph below). This check **complements
but does not replace** the existing per-path status drift detection; an INFO line never masks a planned-path
FAIL.

A fast-forward (baseline ancestor of current, current reachable from upstream) is reported as `INFO
<primary> head-advanced <old>..<new>` with `escape_control_chars` on the entire line. It does not change
the exit code. The detector stays report-only: no fetch, pull, or ref writes.

**Legacy baseline rule:** Baselines recorded before this change (no optional `branch` field) keep the
strict rule: any HEAD change is `FAIL <primary> head-moved` and exit 1. Switching branches on the same
SHA now fails, regardless of baseline vintage (a decision recorded on #495). A run that straddles the
install (a baseline recorded before this change, checked after it) gets `FAIL <primary> head-moved`, and
there is no documented recovery for that case.

**Three-valued probes and exit-2 Reason:** Every new probe (`git symbolic-ref`, `@{upstream}`, two
`merge-base --is-ancestor` calls) is three-valued. Decision recorded on #495: an inconclusive probe (timeout, exit 128,
or any exception) is exit 2 with Receipt Reason `primary-checkout-drift: head-probe-failed`. This is
returned even when the compare's other sub-checks (status drift, planned-path overlap) would have reported
exit 0. The decision (recorded on #495) is that this Receipt Reason must differ from the baseline-unavailable
case, so the `fail` subcommand accepts a `--reason` flag; no other `fail` behaviour changes. On stderr, a
head-probe failure prints `head probe failed`, while the baseline-unavailable case keeps
`FAILED: primary-checkout-drift baseline unavailable`.

**Optional `branch` field in snapshot:** Each non-skipped checkout entry records `"branch": "<ref>"|null`
(a ref string when on a branch, null when detached). Skipped entries have no `branch` key. The baseline
version stays 1; existing code that ignores the new field continues to work.

**Residuals and mitigations:** 
- The upstream ref can lag the primary (a local merge without pushing does not update the tracking ref);
  this is a residual of ADR-0008's report-only design (no fetch). Mitigation: documented and accepted
  (decision recorded on #495); the primary advance still fails as before.
- A commit made in the primary and then pushed upstream passes this check. Mitigation: pushes are guarded
  by the flow Bash guard, commits by `plan-implementer-git-guard.py`. This check is the backstop, not
  the primary control (the contrarian reviewer's point in ADR-0008 2026-10-26 amendment item 6).
- A branch switch at the same SHA now fails (decision recorded on #495). Mitigation: a switch in the primary
  mid-step is what the barrier exists to report.
- An old baseline with no `branch` key keeps the strict legacy rule. Mitigation: deliberate design; a
  baseline is per-run scratch. A run that straddles the install gets `head-moved` with no documented
  recovery; this is accepted as rare.

**Benefits (why this matters):** When other PRs merge and the primary fast-forwards (via `cleanup.py`'s
`pull --ff-only -- origin main`), the barrier no longer reports that fast-forward as a `head-moved` failure,
which previously could burn one of the two restart attempts as a `cwd-drift` halt on a run that did nothing
wrong. The motivating reports are #475 and #495. The frequency of these false positives has not been
measured, so no rate is claimed here.

## Amendment 2026-11-05 (#441): primary checkout in bare layouts

*Note: this amendment is dated 2026-11-05 but is placed after the 2026-11-16 amendment; it is out of chronological order.*

The 2026-10-26 amendment defined the primary checkout as the first entry of `git worktree list`. That
holds for a normal repo, but not for a bare layout (a `<repo>/.bare` git-dir with `<repo>/worktrees/*`
checkouts), where the first entry is the bare repository and not a checkout. The 2026-10-26 text is not
edited. This amendment restates the definition and items 1, 4 and 5 for bare layouts.

**Definition (restated).** The primary checkout is:
- the first entry of `git worktree list` when that entry is not bare;
- otherwise, the worktree checked out on `refs/heads/<default>`, trying candidates in order: the
  `origin/HEAD` short name, then `main`, then `master`;
- otherwise there is no primary, and the run stops. A candidate worktree that is prunable fails closed
  (there is no usable checkout to return).

`primary-checkout-drift.py primary` implements this rule for the drift barrier. The snapshot and compare
paths take their checkout from it and do not derive one themselves. Other first-entry sites in the repo
are not yet on this rule; see the follow-ups below.

**Item 1 (snapshot).** The baseline snapshot covers only the single resolved primary checkout. In a bare
layout that is the default-branch worktree (for example `<repo>/worktrees/main`), not the bare entry and
not every sibling worktree.

**Item 4 (fail condition).** Unchanged for dirt. The run fails on dirt only on the planned file set (all
units' owned files plus the ticket branch's changes since START_SHA) and warns on other new dirt. HEAD
movement is judged by the 2026-11-16 amendment: a fleet fast-forward (baseline HEAD an ancestor of the
current HEAD, current HEAD reachable from the upstream) is `INFO <primary> head-advanced` and exit 0; any
other HEAD movement is `FAIL <primary> head-moved` and exit 1; a HEAD probe that cannot be completed is
exit 2 (`head-probe-failed`). The skip when the primary checkout's realpath equals the orchestrator cwd
(`primary-is-orchestrator-cwd`) stays.

**Item 5 (fail closed).** The guarantee is unchanged, and there is no skip outcome. A bare layout with no
default-branch worktree is a hard stop with reason `no-usable-primary`; it is never a silent pass. Every
barrier failure is a FAILED receipt with `FAILURE_CLASS: cwd-drift` (unchanged for every cause) and a
Reason of `primary-checkout-drift: <cause>`, where `<cause>` is one of the following (`head-probe-failed` is
reachable only through `--reason`; the script's `--cause` choices are the other four):
- `probe-failed`: the site 1 snapshot output has an `ERROR probe-failed` line.
- `baseline-unavailable`: the default. Covers other snapshot failures and every compare barrier's exit 2
  other than a HEAD probe failure.
- `head-probe-failed`: a HEAD probe in the compare cannot be completed (exit 2; see the 2026-11-16 amendment).
- `no-usable-primary`: site 1 when `primary` exits 3, and a failed `<PRIMARY_CHECKOUT>` re-check at a later
  consuming site.
- `resolver-failed`: site 1 when `primary` exits anything other than 0 or 3.

Only the `--compare-exit 2` barrier failures carry `<cause>` (through `--cause`). A drift failure
(`--compare-exit 1`) keeps its drift reason: `primary-checkout-drift: overlap <unit-id>`,
`primary-checkout-drift: unit <unit-id>`, or the compare's FAIL-path reason. A re-check failure in the
drift procedure goes into the label only.

**Literal recorded at site 1.** The orchestrator records the resolved primary path once, at site 1. Later
consuming sites use that literal and do not resolve again. Each use is guarded by a re-check:
`git -C <literal> rev-parse --show-toplevel` must succeed and match the literal by realpath. A literal that
ends in `.bare`, or that resolves (by realpath) to a bare first porcelain entry, is rejected. Outside the cwd-drift failure
procedure, a failed re-check is `no-usable-primary`. Inside that procedure, a re-check failure keeps the
drift reason and its evidence, and is reported in the label only.

**What the barrier watches in a bare layout.** The default-branch worktree. This protects that worktree
from edits by a sibling flow or the human when an agent is given, or guesses, that path. It does not cover
the #293 `--git-dir` vector: `git rev-parse --git-dir` in a bare layout resolves to
`<repo>/.bare/worktrees/<name>`, which is outside the watched worktree. That vector is NOT covered here;
its follow-up is #474 (.bare write question). A sibling worktree other than the default branch is also
outside the watch; the re-check guards the literal's identity, not the contents of other worktrees.

**`/expert-fleet` interaction.** Now that the barrier really runs in bare layouts, a sibling flow under
`/expert-fleet` that fast-forwards `worktrees/main` while a run is mid-implement is a fleet fast-forward and
reports `INFO head-advanced` with exit 0, as defined by the 2026-11-16 amendment. Any other HEAD movement
remains `FAIL head-moved`. Handling of fleet fast-forwards is tracked in #475.

**Layout and placement.** The hand-built `.bare` layout (`<repo>/.bare` plus `<repo>/worktrees/*`) is a
supported repo state per `docs/workflow-cli-invariants.md` (Phase 1 test coverage lists bare worktree setup).
Unit and Round-2 worktree placement is unchanged by this work: unit parents are the directory that holds the
default-branch worktree (`dirname` of the resolved primary checkout), and this does not diverge from
ADR-0010. The resolver governs the primary checkout only; it is used to locate that parent, not to place
units elsewhere.

**Known edge.** For a first-entry path containing a space, the old `cut -d' ' -f2` pipeline truncated the
path at the first space, while the resolver keeps it whole. Unit placement now derives from the full
recorded `PRIMARY_CHECKOUT` literal (`dirname`, no `cut`), so a space in the path no longer truncates it.
The other first-entry sites listed under Follow-ups still carry the old pipeline.

**Follow-ups.**
- #472: the first-entry sites in `commands/cleanup.md`, `commands/verify-queue.md`,
  `prompts/worktree-reference.md`, `commands/track-and-start.md`, `scripts/setup-pr-worktree.sh`,
  `scripts/find-stray-haiku-worktree.sh` and `scripts/in-flight-snapshot.py`.
- #473: `scripts/workflow/worktrees.py:63` (`detect_main_worktree`) and the ADR-0010 detect-parent logic,
  which use the same first-entry rule.
- #356 (relocation tracked in #473): relocate the resolver into `scripts/workflow/worktrees.py` before a second consumer is wired.
- #474 (.bare write question): whether agents may write under `<repo>/.bare`, the 2026-10-19 incident
  (ticket 293) vector above.
- #475: fleet fast-forward handling in the primary-checkout-drift compare (`head-advanced`); see the
  2026-11-16 amendment.

## Amendment 2026-12-03 (#607): check-route-guard is a convenience hook, not a guardrail

`scripts/check-route-guard.py` is a PreToolUse Bash hook registered by `install.sh` for **every**
session. It routes raw heavy check commands through the per-repo check queue (ADR-0021, "Per-repo check
queue gates merge-queue steps"). It is a convenience hook. It is **not** a guardrail, it is outside the
control matrix above, and it is not a guardrail bypass.

- **Fail-open is intentional.** Any internal error, parse fault, or unresolved command allows the call.
  The hook only denies or allows. It never rewrites or runs the Bash command it inspects. Its own side work is
  resolving the repo's check commands (which reads the repo's config and may run git) and writing its
  per-worktree route cache. The off switch is `CLAUDE_CHECK_ROUTE=0`.
  The hook never denies when the repo's limit is 0.
- **Applies to every session**, not only agent sessions. It is not tied to any agent's frontmatter.
  It is recorded under ADR-0008 for discoverability. Placement decided by the human reviewer on #607
  (review note "Decide now"): the hook is advisory, outside the guardrail control matrix above, and the
  mutants exemption below stands.
- **Per-call cost, accepted.** The hook runs on every Bash call. The static `classify` (with lazy imports)
  runs first. Repo-command resolution runs on every Bash call that misses the static HEAVY table, which is
  most calls. It is bounded by the per-worktree mtime-keyed cache and by the 60 s negative cache
  (`NEGATIVE_CACHE_TTL_S`). A cold or failed resolve costs at most one `RESOLVE_DEADLINE_S` (3 s) wait
  per TTL window only while the watched config mtimes stay the same and the cache write succeeds. An mtime
  change invalidates both positive and negative entries early, so repeated edits to watched files can
  trigger repeated resolves, each paying up to 3 s. If the cache directory is unwritable (read-only, full,
  or owned by another user), the negative entry is never persisted, and every Bash call that misses the
  static HEAVY table resolves again; when that resolve times out, each such call pays the 3 s deadline again. This is an accepted residual; the hook writes nothing to
  stderr for it, because the hook prints to stderr only to deny. This cost is accepted; no precheck is added.
- **3 s deadline rationale (`RESOLVE_DEADLINE_S`).** Resolution runs on the hot path of most Bash calls, so
  it needs a hard ceiling. The 3 s value is a chosen latency budget, not a measured one: it bounds how long
  a cache miss can delay one call, and a slow or broken resolver costs one such wait per
  `NEGATIVE_CACHE_TTL_S` (60 s) window, subject to the caveats in the bullet above (an mtime change or an
  unwritable cache directory can make it pay more often). A resolve that exceeds it is treated as failed, the call is allowed
  (fail-open), and the failure is cached as a negative entry.
- **Bypasses are expected:** `bash -c`, `eval`, `make`, scripts, and file-targeted
  runs (any argument with a source-file suffix in `TEST_FILE_SUFFIXES` (.py, .ts, .tsx, .js, .jsx, .mjs,
  .cjs, .rs), a `::` test id, or a name containing `.test.` or `.spec.`) are not classified. Inline env
  assignments such as `FOO=1 npm test` are classified and denied. The hook is
  advisory routing for a careless caller, not an enforcement point.
- **Subprocess checks are not seen.** Checks run by flow3, the merge queue, `checks validate`, and
  `validation.py` are invoked as subprocesses and never pass through the hook. The check queue sets
  `CLAUDE_CHECK_QUEUE_HELD` on its own routed children (`HELD_ENV` in `scripts/workflow/check_queue.py`),
  so a nested check run under a held command is not queued again and the hook allows it. Separately,
  `validation.py`'s `build_validation_env` allowlist drops `CLAUDE_CHECK_QUEUE_HELD`, so checks that
  `validation.py` launches do not inherit it, and those checks never pass through the Bash hook anyway.
  See `docs/v3/PROGRESS.md` decision 55. This is a known residual, not a gap the hook can close.
- **Heavy table.** The heavy-command table is exempt from the mutants file
  (`tests/test_flow_bash_guard_mutants.py`). The hook is advisory and fails open, so mutants do not apply.
  Every HEAVY entry has a deny test. The file-targetable rules are the seven `EXEMPT_RULES`: `npm test`,
  `npm t`, `npm run test`, `pytest`, `uv run pytest`, `python -m pytest` and `bun test`. A file-targeted
  form of each is allowed. The tests in `tests/test_check_route_guard.py` cover `pytest`, `uv run pytest`,
  `bun test` and `npm test` today; file-targeted allow cases for `npm t`, `npm run test` and
  `python -m pytest` are still to be added (that file is protected in this step).
- **Shared parser.** The parser now lives in `scripts/shell_split.py`, shared with `flow-bash-guard.py`.
  `flow-bash-guard.py` still fails closed, including when the import of `shell_split` fails. The
  #403-#405 amendment's parser text is unchanged; only its home moved.
- **Settings lag.** A change to `~/.claude/settings.json` takes about 30 s to hot-load, as recorded in
  the 2026-10-30 (#402) amendment.
- **direnv limit.** A direnv-set `CLAUDE_CHECK_MAX_CONCURRENT` only reaches sessions started inside the
  repo. Other sessions use the remaining limit sources.

Setup and the rerun form are in `commands/setup-local.md` ("Check routing hook"). The queue design and
the check-queue section of ADR-0021 are the reference for the limit and the deny rationale.

## Amendment (2026-12, #610): push Form 4 for the freshen rebase

`/shipit` step 2.5 (Freshen) can rebase a stale, already-pushed branch onto `origin/<base>`. The
publish of that rebase uses push Form 4 (see the 2026-10-30 #359 push-form list), with a literal
lease and remote sha:

`git push --force-with-lease=<branch>:<40-hex> origin <40-hex>:refs/heads/<branch>`

`<40-hex>` on the left is the remote sha before the rebase (`lease_sha`); on the right it is HEAD
after the rebase. `flow-bash-guard.py` is unchanged: Form 4 was already allowlisted. Bare `--force`
and `-f` remain denied. The form is authorized only by `--rebase-pushed` on the `/shipit` command
line, by the interactive "Rebase + force-with-lease" answer, or by the step 5 interactive
"Push with force-with-lease" answer given in this run (see CLAUDE.md "Force-push carve-out"
item 2 and `commands/shipit.md` step 5).

## Amendment (2026-12-10): /cowboy-coder, an unattended top-level build agent

`/cowboy-coder` starts a separate Claude session (new tmux window, Remote Control, Opus) that carries
out a plan in a ticket worktree and writes a report. It differs from `/expert-flow` and `/flow3`: there
are no steps, gates or relay, and it never ships or merges.

- It runs as a **top-level session**, so the globally registered `--agent auto` guard does not govern it.
  Its generated `--settings` file registers `flow-bash-guard.py --agent flow-plan` itself.
- It uses **bypass permissions**, by the user's explicit choice. This departs from ADR-0025's `auto` default.
- It runs with **no sandbox**, by the user's choice after the probe: the sandbox held, but this repo's
  check could not pass inside it.

### Controls

All of them are **best-effort**. None is a boundary.

- Deny rules for `git push`, `git remote`, `git config` and `gh`.
- The `flow-plan` publish-deny Bash hook.
- An edit guard: file-edit tools may write only inside the worktree and the run's `out/` directory, and
  not to `.git` or `.claude/settings*.json`.
- A tool guard: blocks all `mcp__` tools, and `git config|remote|push` after global options.

Hook commands end in `|| exit 2`, so a guard that crashes blocks the call.

### Probe results (2026-12-10, Claude Code 2.1.341)

| Probe | Result |
|---|---|
| Deny rules and PreToolUse hooks under bypass, including subagents and an MCP tool | Pass |
| Sandbox under bypass | Pass, but an empty network allowlist blocks nothing without `strictAllowlist: true`. Not used |
| Interactive tmux launch with Remote Control, controls active | Pass in a trusted repository. An untrusted one stops at the trust prompt |
| This repository's check inside the sandbox | Fail: temp-directory writes and `ps` are blocked |
| `/expert-plan` given ticket text that names an issue | Pass: no issue or comments fetched |

Re-run the probe and update `PROBE` in `scripts/cowboy-coder.py` if the CLI changes.

### Residuals

- The shell can write anywhere the user can, including the guard scripts (through their `~/.claude`
  symlinks), the settings, the launch record, other worktrees and the shared git directory.
- `python3 -c` with an obfuscated verb, and write-then-run, bypass the command hooks.
- Hooks fail open on a timeout.
- The agent holds the user's GitHub credentials. Branch protection is the backstop.

Issue #793 may fold this into flow3.
