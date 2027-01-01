# Flow v3: plan

Status: built on branch `feature/v3-flow`; experimental, not yet run on a real ticket (see REPORT.md). Later decisions are recorded in ADR-0027 to ADR-0031
(the shared registry, hold, shutdown, the suitability check); the stop classes are listed in section 5. v1 (`/expert-flow`) and v2 (`scripts/flow_driver/`)
stay untouched and keep working.

## 1. What this is for

One ticket goes from issue to merged PR with the human deciding only what a human should decide:
purpose, architecture, behaviour, and the merge. Everything else either heals, is answered by a
recorded principle, or is decided by the step and reported.

The spirit, in the owner's words: experts plan it, cheap background agents implement it, experts
review it, cheap agents fix it, then it ships and merges through a gate that is smart, healthy, and
merges one at a time.

**No feature parity and no backwards compatibility with v1 or v2.** Anything not listed in section 3
is out. v3 reuses whatever v1 and v2 code is worth reusing, and may change or break that code to do so.
This repo has one user; target repos are migrated to v3's config (section 9) rather than v3 bending
to old layouts.

## 2. The three rules that make it simple

1. **Python runs the flow. Models only do work.** A Python driver owns the state machine and launches
   every step itself as a bounded headless call (`claude -p`). No model reads prose to decide what
   happens next.
2. **Steps return data, and the driver keeps all of it.** Every call uses `--json-schema`. The driver
   reads `structured_output` and writes the record itself, so no model hand-writes a receipt that then
   needs verifying. Nothing is thrown away: section 8 lists what is kept so any decision can be
   audited later.
3. **Facts come from the driver, not from a model's say-so.** The driver runs the check command and
   reads the exit code. The driver reads `git` for what changed. A step saying "tests pass" counts
   for nothing. A flow's own spec tests are measured on their own, by exit code, and the driver
   never routes on the text of check output; that text is only shown to workers and the human.

Verified on this machine (Claude Code 2.1.332, subscription login, no API key):

- `claude -p --output-format json --json-schema <schema>` returns a JSON **array of events**. The
  last element with `type == "result"` carries `structured_output`, `session_id`, `is_error`,
  `subtype`, `num_turns`, `total_cost_usd`, `duration_ms`, `permission_denials`.
- A step can return `status: needs_answers` with questions, and a later
  `claude -p --resume <session_id>` with the answers continues with full context.
- `--permission-mode dontAsk` with `--allowedTools` lets a step edit files and run allowlisted
  commands unattended. A command outside the allowlist is denied and reported in
  `permission_denials`; it does not hang.
- Always redirect stdin (`< /dev/null`), or the CLI waits 3 seconds for input.

Not yet verified (the build must probe these early, see section 11): behaviour when several headless
calls run in parallel against subscription limits, and the exact error shape of a usage-limit hit.

## 3. Scope

In:

- One ticket, end to end, in its own worktree: plan, plan verification, implement, check, review,
  fix, re-review, ship, merge.
- Many tickets at once (run by Tower), with one inbox for everything that needs the human
  (section 10).
- Per-repo process: each repo declares its own install, checks, and merge procedure (section 9).
- Answers in the human's own words: a typed or dictated reply is interpreted, saved verbatim, and
  recorded as decisions with reasons (section 6).
- Expert planning (several isolated experts, then synthesis).
- Implementation and fixes by cheap models, with automatic escalation to a stronger model.
- Spec-blind tests, written before the code exists.
- Blind-first review across every reviewer lens, then verification, then triage.
- Batched question relay with context, through a resolver that asks the human only what needs a human.
- Principles (recorded, human-approved) and a decision log that proposes new principles.
- Bounded self-heal for environment and work failures.
- Hard stops that always record a reason and the command to resume.
- A human merge gate, then a serialized merge that tests the exact tree that lands.
- Cost and time per step, read from each call's own result.

Out (not built; may come later):

- Stacked branches, the big-stones pre-pass, automatic epic decomposition.
- Coworker PR review mode, redo gates, step gates, the assess stage, v1 state compatibility.
- The old token-yield tracking (`reviewer-yield.py`) and Precedent Pat's prediction logging. Their
  purpose is covered by sections 6 and 8.
- Any force-push. v3 never force-pushes (see section 7.8).

## 4. Layout

```
scripts/flow3/
  __main__.py      entry: python3 -m scripts.flow3 <subcommand>
  cli.py           init | doctor | run | inbox | answer | say | resume | status | merge | principles
  repoconfig.py    read and validate the repo's flow.yaml (section 9)
  detach.py        launch a driver as a detached process
  record.py        the audit record: step records, journal, decision records (section 8)
  voice.py         interpret a free-text or dictated reply into answers and directions (section 6)
  driver.py        the state machine: one pure function (state, event) -> (state, action)
  state.py         flow directory, atomic state.json writes under a lock, events.jsonl
  runner.py        the only place that launches `claude`; parse, retry, budget, limits
  schemas.py       JSON schemas for every step's output
  prompts.py       loads prompt templates from prompts/flow3/ and fills them
  questions.py     the resolver (section 6)
  principles.py    read principles files, append decisions, propose principles
  heal.py          failure classification and bounded recovery (section 5)
  checks.py        run the project's check command, capture and trim output
  gitops.py        worktree, commit, diff, push, protected-path checks
  provider.py      `github` (gh) and `local` (bare remote, for tests) issue/PR/merge operations
  mergegate.py     section 7.8
  steps/           plan.py implement.py review.py fix.py ship.py
prompts/flow3/     one markdown template per call type (not commands; never argument-substituted)
commands/flow3.md  thin slash command: start the driver, show questions, pass answers back
tests/test_flow3_*.py
docs/v3/           this plan, the kickoff, progress, and the morning report
```

Python 3.10+, standard library plus PyYAML (already a dev dependency, used only to read
`reviewers/index.yaml`). Fully annotated; `scripts/flow3` is added to `mypy.ini`.

Reuse by import where it fits and is small: `scripts/workflow/checks.py` (check command
resolution), `deps.py` (frozen install), `worktrees.py` (layout), `fsutil.py` (atomic writes). If
reusing one drags in v1 concepts (receipts, flow ledger, merge queue), write the 50 lines fresh
instead.

State lives in `~/.claude/flow3/<repo>/<issue>-<slug>/`:

- `state.json`: current step, attempt counts, session ids, branch, PR, flags.
- `events.jsonl`: append-only; one line per call (model, cost, duration, turns, outcome), per check
  run, per heal, per question and answer, per stop.
- `questions.json` and `questions.md`: the open batch, when there is one (machine and readable forms).
- `stop.json`: when stopped. Class, reason, evidence path, resume command.
- Everything in section 8: calls, step records, the journal, human input, decisions.

## 5. Stops and healing

A flow stops for a human decision, the merge gate, or a failure that survived its heal budget. Every stop
carries exactly one class from `STOP_CLASSES` (`scripts/flow3/types.py`). Finishing a step
is never a reason to stop. A stop offers actions from a closed table (`scripts/flow3/stop_actions.py`), and
`flow3 recheck` runs the fast check again on a stopped flow and records the result without resuming it (#1398). A `flow3 shutdown` parks flows with the same `held` class, and Tower resumes those
without a release (ADR-0030).

The stop classes, all of them, as `STOP_CLASSES` lists them today:

- `limit`, `runner`, `environment`, `conflict`, `check`, `implement`, `permission`, `protected`, `base-red`,
  `budget`, `merge-contended`, `merge`, `dependency`, `config`, `human`: failures and gates, as the table below and section 7 describe.
- `held`: a human hold, or a shutdown, covers the flow (ADR-0029, ADR-0030).
- `split`: a plan too large for one ticket. The human chooses to split it, and the flow finishes on purpose;
  its sub-tickets carry the work.
- `not_fit`: the suitability check judged the ticket not something to run in flow3 (experiment,
  investigation, or human action). A deliberate non-failure stop: never healed, a person's decision to
  run it anyway or remove it (ADR-0031).

Flow status `waiting_human` (`FLOW_STATUSES` in `scripts/flow3/types.py`) is not a stop class. It is set when a
human step is open at the gate the flow has reached (ADR-0032), and Tower shows "your turn" for it. A person's
errand, never a failure: nothing heals it, and only the person's action on the step (done, drop, or a confirmed
Claude session's done) or confirming the panel moves it on. Only `before_build` steps block the build gate; a
`before_merge` step blocks the merge gate; steps-only blocks the build gate on every open step.

Driver results for human steps (`scripts/flow3/driver.py`): a `worktree` stage that finishes with
`steps_only` set is done and ends the flow (`Action('finish')`); a `merge` stage that finishes with
`human_steps` set is a `merge_gate` stage, so Merge stays off until every open step is done or dropped.
Pasted results are kept out of events, journals, receipts and every external write (ADR-0032). The rules for
when the panel is asked and who may complete a step are in ADR-0033: no model call, heal or resume completes a
step; only the person, or a Claude session running `step done --confirmed` after the user's yes, does.

Every failure is classified by `heal.py` before anything else happens:

| Class | Examples | Automatic response | Then |
|---|---|---|---|
| `limit` | usage limit, rate limit, overloaded | wait with backoff (up to a configurable ceiling, default 6h) and retry the same call | stop `limit` |
| `transient` | call timed out, CLI crashed, empty or unparseable result | retry once in a fresh session | stop `runner` |
| `schema` | output did not match the schema | resume the same session once with the validation error | stop `runner` |
| `environment` | missing dependency, stale install, missing tool | the repo's install command once, re-run; its tracked, non-protected changes (for example a rewritten lockfile) are committed by the driver and recorded | stop `environment` |
| `base-stale` | branch behind base, conflicts | merge base into branch; on conflict one resolver call. Ship runs no check inside a conflicted merge; it proves the ticket's tests and then the fast check right after it | stop `conflict` |
| `check-flaky` | a test fails then passes on immediate re-run | re-run once (with the default `check.confirm_red: auto`, only when the output names no failed test, lint or type error; never when `false`); record the flaky test name | continue |
| `check-known` | the tree already has a result for this command, green or red | reuse it and journal the tree; no run | as the recorded result |
| `check-work` | lint, type, or test failure caused by the change | the flow's own spec tests are settled first, by the judge (section 7.4); a lint, type, or other test failure then goes to a fixer call with the trimmed failure (cheap model), re-check; second round on the stronger model | stop `check` |
| `unit-shortfall` | an implementer or fixer ran out of turns before finishing its unit | a turn-cap stop that committed new in-bounds work continues on the same model, up to `SHORTFALL_CONTINUATIONS` (3), within `hard_usd`. Escalates to the stronger model at most once, only for a no-progress turn cap or a `partial` status; continuations after an escalation stay on that model. If the continuations run out while each attempt is still making progress, the stage stops with `unit-shortfall` and does not escalate. When every file in the unit is present, the stage verifies (check, or the spec_tests confirm call) instead of continuing. That check is consulted only after a turn-cap stop and after the partial work is committed, and it must not raise. A directory or glob unit never satisfies it, so it always uses its continuations or the escalation. `blocked` is never retried | stop `implement` once the continuations and the escalation are spent, or once the continuations run out with progress (a fixer's unit instead leaves its findings open, decision 29) |
| `blocked` | a worker says it cannot do this from where it is, and names what it needs | never a stronger-model retry. A file outside the unit: hand on to the unit that owns it; an existing source file no unit owns is added for one attempt and listed at the merge gate (#923). An environment change: the install once. A shell command: no heal, the plan or task is at fault (stop `implement`; `flow3 say` to drop or move the run step, then resume, or abandon and re-plan). A human decision: no heal | stop `environment`, `implement` or `human`, naming the need and quoting the worker. The stop records the structured block (`needs`, `what`, the blocked spec files, the worktree, HEAD and a worktree fingerprint). An `other_file` stop resumes only when the worktree changed, or with `resume --release` (decision of 2026-12-07 below) |
| `config` | a ticket with test files when `check.tests` is not set; a ticket test file that no `check.tests` command covers; a judge verdict that the spec tests could not be run at all | none. The first two are found from file names, before a test is written and again before a unit, a check or a fixer is paid for; the last ends the judge round with no fixer | stop `config`, naming the files and the `flow3 tests-command` line that saves the missing command |
| `denied` | a step needed a tool outside its allowlist | no retry | stop `permission`, naming the command |
| `cleanup` | worktree removal or local update fails after the provider confirms the merge | retry once | finish the flow as merged, with a warning |
| `protected` | a step changed spec-test files or files outside its unit | revert those paths, retry once with the rule restated | stop `protected` |
| `held` | a human hold, or a shutdown, covers the flow | parks before the next stage; a human hold is never auto-resumed; after `flow3 startup`, Tower resumes shutdown-parked flows with `resume --auto` (ADR-0030) | stop `held`; for a human hold, resume with `flow3 release`, which also resumes any uncovered held flow an earlier release left stopped and exits 1 if one fails |

These routes release a spec-test file to a fixer. Each applies to that one attempt only, and neither ever
covers a path in `protected_paths`, which stays protected:

- (a) a "fix" answer on a risk card (section 7.6, decision 53) releases the named file for the one fix
  unit it was released for.
- (b) `resume --release` on an implement stop whose `blocked.needs` is `other_file` releases the blocked
  spec files for the one stage attempt that the resume starts. The flag is applied and cleared under the
  run lock, and it is cleared when that attempt ends (done, stop or error), but persists across a park
  so the blocked worker can resume with the file still released (stored in `fix_progress.resume_released`,
  separate from the fix-stage release). The release ends at the next dirty stop (decision of 2026-12-07 below).
  Only the blocked unit or role may edit the released files (N1).

**Decision, 2026-12-07 (blocked-fixer recovery, #716).** A blocked `other_file` implement stop
can be left in a loop: the human resumes without an edit, and the same fixer block recurs. So a resume
of such a stop is refused when HEAD and the worktree fingerprint (tracked and untracked changes) are
unchanged since the stop, and the refusal is shown in flow3, Tower and the CLI. The refusal does not
apply to `limit`, `merge-contended`, `environment` or `human` stops. A stop without recorded state (written
before this change) resumes with a notice. `--release` is the way forward when the fixer itself must edit
the file, and the release is the change: a plain resume is refused when HEAD and the tree are unchanged, but a
`--release` resume is not refused for an unchanged tree. It is refused only when the same files were already
released for this stop and nothing changed in the worktree since. Only
the flow's spec files named by the stop can be released, a `protected_paths` match is always refused, and
the release is one attempt, not a stored state. Item 4 (least-privilege scope) requires that only the blocked
unit or role may edit the released files, never other workers in the stage or the check fixer; this is tracked
in the separate `fix_progress.resume_released_role` key so the fix-stage release (if any) is never confused
with the resume release.

**Decision, 2026-12-07 (release ends at a dirty stop; merge-gate re-ship; protected files marked).** A
spec-file release (`resume --release`) ends at the next dirty stop: when the worktree is dirty between steps,
the flow stops and asks, and the release does not carry into that stop. `--release` must be given again; it is
accepted on that stop only where the stop is an implement-stage "other file" stop, the same rule as any release. A resume on a dirty worktree is refused until `--commit`. A `resume --commit`
that creates a commit at the merge stage re-runs ship and returns to the merge gate, so the merge gate always
judges the committed tree. A spec test whose author call stopped is re-authored on resume. Protected files
are marked in the commit prompt, never blocked, with one exception: after a dead driver (a running flow, a stopped agent, or the `dead_driver_edits` marker, decision 74), `--commit` refuses a dirty tree that holds them and lists them, because a dead driver's agent may have written them without the check. Tower can commit and release together (`commit_release_resume`).

Each automatic response is bounded as written and recorded in `events.jsonl` with what it did. A stop
writes `stop.json` and prints one screen: what failed, the evidence file, what was already tried,
and the exact resume command. `flow3 status` shows the same. A stop with no recorded reason is a bug
and a test asserts it cannot happen (every `Stop` action requires a non-empty class and reason).

**The repair step and the freeze on main (#1509, ADR-0034).** A full check that fails at merge is not a stop. The
merge stage hands off to the `merge_repair` step, which holds all the repair code. The step compares the failure
with the base (names of failing tests, when a test file fails on both sides), stops as `base-red` when main is the
cause, otherwise repairs in at most two rounds, and returns to the merge gate, where you must choose merge again.
When a round changed a file that decides how checks run, it asks you (`protected` without a yes); a round's edits to
spec-test or protected files are dropped as out of bounds with no question; other existing tests it edited are
judged, and a weakened one is reverted with a `protected` stop. A red default branch
sweep freezes main: only the marked fix ticket (`main-check --fix-ticket N`) and a `--while-red` merge may merge; other
flows pause as `base-red` when their fast check fails on main's failure, and keep working otherwise. A green check
lifts the freeze. `check.sweep_every: 0` turns it off. Section 12 maps last month's real hard stops onto this table.

## 6. Questions, principles, and learning

### The resolver

Steps do not ask the human. They return `questions[]` in their output, each with: `id`, `question`,
`context` (what the step was doing and why it matters), `options` (each with consequences),
`recommended`, `kind`, `reversible`.

`kind` is one of:

- `purpose`: what the thing is for, who it serves, what "done" means.
- `architecture`: boundaries, data shape, ownership, a new dependency, anything other code will lean on.
- `behaviour`: a user-visible choice the ticket does not settle.
- `risk`: weakening or deleting a test, a destructive or irreversible operation, security posture.
- `detail`: naming, placement, export style, error wording, internal structure.
- `fact`: something that can be checked by reading code, running a command, or reading docs.

The resolver handles each question in this order and records every outcome:

1. **Fact:** settled in this order: the repo first; then the ticket body and its comments; then the plan.
   Each answer cites its source (`repo`, `ticket_body`, `comment` or `plan`) and a quote, and the driver
   checks the quote with `verify_quote` against that source; an answer whose quote does not match is not
   an answer. A scout answer with no source, or an unknown one, is not settled either. A fact the repo,
   the ticket and comments, and the plan do not settle is not asked as a plain question. At `spec_tests`,
   `implement` and `fix` it is a design decision shown as a **proposal card**: accept, accept with changes,
   or leave untested (at `spec_tests`) or revisit plan (at `implement` and `fix`). That card is always shown,
   at any trust level. At the plan and review stages a fact stays a plain card; proposals are not offered
   there (a non-goal of #613). A proposer's parts that come from the ticket or the plan must quote that
   source; a part without a matching quote is downgraded to a guess. A proposer failure caused by the
   runner gives a labelled degraded card and a `proposal_failed` event, not a stop. Every stop from
   the proposer other than a runner stop is re-raised and still stops the flow (`_propose` raises unless `exc.cls == 'runner'`). Failed proposals are
   not cached.
   A shape the ticket spells out (field names, flag names, message wording) is copied word for word into
   the plan's `interfaces`, citing the ticket or comment; the plan synthesis and auditor prompts require it.
2. **Driver:** some questions are the driver's own bookkeeping (which unit owns a file, what runs first,
   a tool a worker lacks). The driver settles these by its rules and never shows them.
3. **Principle (only at `questions.trust: normal`):** one call reads the principles files and the
   question. If a principle clearly decides it, the answer is that principle's, cited by id. The call must also be able to say
   "no principle decides this" and "a principle applies but this case looks like its `revisitIf`".
4. **Detail with no principle (only at `normal`):** the step's recommended option is taken and
   recorded as `assumed`.
5. **Consensus (only at `questions.consensus: apply`, plan only):** when every live stance view favours one
   option, the card carries no driver panel flag, there are at least 3 live views with Contrarian Carl included,
   and no view criticises the option or marks it as needing human review, the panel answers the question (decision 63).
   It never answers a `risk` or `purpose` question, a question touching a protected path, a beyond-ticket or
   file-it question, a test-change approval, a fact proposal, or a question whose `reversible` is not explicitly
   `true`. A question id the human overruled in this flow is never answered by the panel again; if the overrule log
   cannot be read, the panel's agreements are shown, not applied.
   Consensus never pre-empts must_ask, fact, driver, principle, assumed or epic.
5a. **Reuse of the human's earlier answer in this flow (#1118).** A question about a finding that repeats one
   whose card the human already answered (`repeat_of`) takes that answer by rule, as a `reused` answer naming
   the earlier question, when the earlier option is one of this question's, neither question is `risk` or
   `purpose`, and the new finding is no more severe than the one answered (a finding that grew worse is asked
   again; when either severity is unknown the rule still applies). This is the only way a driver-built
   `must_ask` card is reused. Any other question of a reusable kind that is not `must_ask` may be settled by
   the epic matcher reading this flow's answers (off with `questions.epic_answers: off`); a failed read or
   matcher call is no answer. A merged card is never reused. Each reuse writes an `answer_reused` event.
5b. **Low stakes, with a checked basis (`questions.stakes: low`, the default; #1118, #1117).** Two things must
   hold. The review step marks a question `low_stakes` only when every finding behind it is low or nit severity,
   names a file this ticket changes and is not security-flagged, and the question is not `risk` or `purpose`.
   And it carries a `basis` the driver has checked (`stakes.verify_basis`): the human's own earlier answer, a
   project or personal principle (never a seeded one), or a 1 to 20 line quote of a pattern already in a cited
   file at the merge base (every quoted line must be there). Only the basis lines that pass are kept, as
   `basis_verified`; severity alone settles nothing, and a question with no verified basis goes to the human.
   One that has both takes the recommended option as a `driver` answer with `settled: low_stakes` and its basis
   as the reason. Every answer settled this way is listed at the merge gate with its basis, where the human can
   overrule it. `questions.stakes: off` turns this off.
6. **Everything else (`purpose`, `architecture`, `behaviour`, `risk`, or a `revisitIf` hit):** goes
   to the human. `risk` questions lead with the risk.

`questions.trust` in the repo config is `low` (the default) or `normal`. At `low`, steps 3 and 4 do
not answer a judgment question: it becomes a card, with the principle named and shown as the
recommendation, or the step's own recommendation when no principle applies. Facts are still checked
by a scout, driver bookkeeping is still never shown, and risk and purpose always go to the human.
`normal` is the resolver exactly as written above.

A principle may answer an `architecture` or `behaviour` question only when it decides it directly.
A principle never answers a `risk` or `purpose` question. Nothing in the resolver hides a review
finding: principles shape answers to questions, not which findings are reported.

The step is resumed in its own session with all answers, however they were reached.

### What a question looks like

The human may come back to a question hours later with no memory of the ticket. Every question is a
card that stands on its own, and the driver refuses to show one with a missing part (the step is
resumed once to supply it):

- **Ticket and stage:** which ticket, one line on what it is for, and where the flow is.
- **The decision:** one sentence, in plain words.
- **Why it has come up:** what the step was doing when it hit this, with the file or behaviour concerned.
- **Why it matters:** the card's `impact`, one sentence in business terms on what changes for the human
  depending on the answer. Every card-writing prompt asks for it, but it is not required yet: a card
  without one is still shown. A reader that needs one line (`questions.card_impact`) falls back to the
  card's `risk`, then its `outcome`, and labels which one it used.
- **What you get under the recommendation:** the short summary a reader needs first, before the options.
- **What changes under each option:** each option may carry `impact`, one line in business terms on what the human
  gets or risks under that option, shown before what changes. What changes in the app or codebase under each option,
  what it costs, and whether it can be undone later. `consequence` stays literal about what the driver will do.
  An option may also carry `affects`, `[{issue: int, how: str}]` (the shape Tower's ticket reads), shown as
  `Affects #N: how`: the other tickets that option would change. Only the first plan synthesis is given the sibling
  block. The driver keeps an entry only when its issue is in the flow's saved sibling set (epic, depends-on, and the
  open issues and PRs, read once per flow) and is not this ticket, at most 5; it drops the rest and journals them
  once per card. This guarantees the named ticket exists in that set, not that it is relevant. A card is not
  re-filtered after it is built. A malformed `affects` entry is a schema mismatch like any other field: the reply is
  resumed once, then the step stops.
- **What the experts think:** opens with a post-round summary (who moved, who still dissents, and the
  open point). Then each expert's argument for the option it favours, its criticisms of each option it
  rejected (what goes wrong under that option), and, after the rebuttal round, its reply to the strongest
  opposing point and whether it held or moved. Dissent stays visible rather than averaged away.
- **What we decided before:** principles that bear on it and earlier human answers on the same theme,
  each with its date, ticket, and the reason given then. Shown as context; never pre-selected. Identical earlier
  answers show as one line with a count. Duplicates are collapsed before the five-row cap, so the cap shows
  distinct reasons.
- **Recommendation**, and what happens to the rest of the flow while this waits. It carries `why_this`
  (the reason for the choice), `relied_on` (which expert arguments and criticisms decided it), the
  accepted costs (which criticisms it accepts as real), the remaining dissent, and what would change it.

The panel parts (the post-round summary, criticisms, replies, and the recommendation's `relied_on`,
accepted costs, dissent and what would change it) are required only on cards that went through a
rebuttal round (section 7.2, step 4a, or section 7.5, step 4b). Other cards carry the one-line expert views as before. With
`questions.panel_stances` on, every card carries one view per seated expert and Carl from the stance pass
(section 7.2, step 4a): a view with its own argument and criticisms, or a typed `no_stance` view that says why the
expert gave no stance. The card says how many experts answered, shows a `needs_human` reason as a line, and, where
no live stance favours the recommendation, says so.

Review cards also carry `recommendation_reason`, the reason for the recommendation, including the strongest
dissent. If the model gives none, the driver fills one in. Review cards always show a dissent line. When no
expert disagreed, it reads "No expert disagreed with this."

**Merged cards.** Review cards that raise the same gap become one card. The card has `covers`, the list of
findings it covers, each with its id, lens and title. One answer applies to all of them. Replying `split` (free
text, or `<card id>: split`) re-asks each covered finding as its own card. A merged card is never auto-answered,
not by a principle, an epic ruling or a driver default. The decision ledger gets one row per merged card,
so a repeated question is not over-counted. Each covered finding's outcome lives in the review round's
`answers`, and `overrule` acts on the card's row only, a documented limit. A `split` reply writes no ledger
row; the round keeps the covered ids in `split_groups`. The risk and the stakes of a merged card list every
member's own text, and each option's business impact is restated for all of the findings. A risk paragraph shared by two
or more cards in one batch is shown once at the top of the batch file, and each of those cards says so in a
line.

Questions are batched per stage: one batch after planning, one after review, and more only if fixing
raises something new.

### Answering in your own words

An answer is free text. The human can pick options, or talk: paste a dictated transcript that covers
several questions, argues with the framing, and adds instructions nobody asked about.

1. The reply is saved verbatim first (`human/<timestamp>.md`), before anything interprets it.
2. One call (`voice.py`) reads the reply against the open cards and returns, per question: the answer,
   the reason in the human's own words (quoted), and a confidence. A line `<card-id>: <option-id>` or
   `<card-id>: <words>` names its card, so it needs no such call. It also returns **directions**:
   anything said that is not an answer to a card ("and stop adding wrappers around everything").
3. The interpretation is shown back in a few lines. Confident items proceed immediately. Only
   an item the call could not place, or a contradiction, is asked again.
4. Each answer becomes a decision record (section 8). Each direction is binding on every later step
   of that flow, is shown at the merge gate with how it was honoured, and is a candidate principle.

A typed answer is the decision. It is never silently dropped, and it never silently grants anything:

- At a gate, and wherever an issue would be filed, typed words grant nothing. A **follow-up card** quotes
  them, says "This is what we're going to do instead: ...", and offers `go_ahead` beside the original options.
- On review and fact cards a clear reading is followed. An unclear one changes nothing and raises a
  **check card**, "Is this what you meant?".
- Everywhere else the step receives the words as the decision. An agent that doubts them raises a new
  question that quotes them; it does not override them.
- In an epic, typed words with no option chosen appear on similar cards as context and are never applied.
- `free_text_answers.jsonl` in the flow keeps each typed answer and what became of it.

`flow3 say <flow> "<text>"` gives a direction at any time, not only when asked. It reaches the next
step that starts; a running step is not interrupted.

### Principles

Two files, both plain markdown, read whole by the models that need them:

- Project: `docs/principles.md` in the target repo (committed; path configurable), or, when the repo has
  none, `~/.claude/claude-helpers/<owner>.<name>.principles.md`.
- Personal: `~/.claude/principles.md`.

Either file can be a link into a private profile repo, which holds the personal principles, the
project principles and the per-source modes. The link layout and the profile commands are in ADR-0028.

Project wins on conflict. Format:

```markdown
# Goal
One paragraph: what this project is working towards. Every plan is checked against it.

## P-strong-types: Prefer strong types
Statement: Make illegal states unrepresentable; no stringly-typed values across module boundaries.
Spirit: Catch mistakes at the boundary so later code can trust what it receives.
Revisit if: The type would cost more ceremony than the mistake it prevents.
```

Principles are a lens the work is done through, not law: every use is cited, listed at the merge
gate, and can be overruled there. `Revisit if` says when a principle should be reconsidered; it never
switches the principle off by itself. Only the human edits the file, and nothing is written to it unless the human has approved that principle. An agent that notices a possible principle raises it with the human; `flow3 profile add` (ADR-0028) runs only for a principle the human has accepted, and it writes that one principle to the personal or project file and commits it. `flow3 principles init` writes a starter file from a short
interview (goal first), seeded with the themes in section 12.

### Learning

Every resolved question is appended to `~/.claude/flow3/<repo>/decisions.jsonl`: the question, kind,
theme tags, options, the answer, who answered (`human`, `principle:<id>`, `assumed`, `fact`, `driver`, and
`reused:<earlier question id>` for an earlier answer in the flow taken again), the reason (for a low-stakes answer,
its verified basis), and a pointer to the verbatim source. This log is what "what we decided before" on a question
card is drawn from, by theme match, and it is the answer to "what did I decide, and why".

`flow3 principles suggest` reads that log and proposes principles where the human answered the same
theme the same way at least three times, or overruled an `assumed` or principle answer at the merge
gate. Each proposal shows the answers it came from. The human accepts, edits, or drops each one.
Nothing becomes a principle without that. The driver mentions pending suggestions in the merge gate
summary (one line); it never interrupts a flow to propose one.

## 7. The steps

Model defaults are in one table in `scripts/flow3/config.py`, overridable per repo in
`.claude/flow3.json` and per run by flags.

| Role | Default model |
|---|---|
| plan selector, plan experts | sonnet |
| Contrarian Carl's pass, plan synthesis | opus |
| spec-blind test author | sonnet |
| implementer, fixer | haiku, escalating to sonnet |
| review scouts | haiku |
| North Star scouts (`north_star_scout`, three per run, plan and review) | haiku |
| full reviewers, Contrarian Carl's review pass, verifier | sonnet |
| Code Rot Cody, Consistency Checker (marked haiku in the index) | haiku |
| triage | opus |
| resolver, fact scout | sonnet / haiku |
| PR text | haiku |

### 7.1 Worktree

The driver creates the ticket worktree and branch from the base, runs the repo's install command (not a
frozen install: its tracked, non-protected changes are committed by the driver, see INTERFACES.md
"Current resume behaviour"), and runs the check once on the base plus any commit the driver's install made (for example a rewritten
lockfile). A red base is a stop (`base-red`) before any model is spent: the flow cannot tell its own
failures from inherited ones otherwise. A `base-red` after a driver install commit may come from that
commit rather than from the base; `git show` of the driver commit is the place to look.

### 7.2 Plan

1. The driver reads the issue, the principles, and a file map. The issue's comments are read too and handed
   to the experts, the synthesis and the auditor as comments, apart from the body (decision 51); the driver picks and
   quotes them (scripts/flow3/comments.py).
2. One selector call (`plan_selector`) reads the ticket and every reviewer whose `contexts.plan` is set
   in `reviewers/index.yaml`. It first states what the ticket puts at stake, as `stakes` (what breaks if it is wrong, who
   would notice, how hard it is to undo), then seats every expert with a strong voice on it. It is
   never told to prefer fewer. The driver enforces a floor of three and a ceiling of seven domain
   experts. North Star Nick and Contrarian Carl are always seated and sit outside that count. The
   seating, with the reason for each seat and whether the selector or the driver chose it, is saved
   and shown to the human. Each expert runs isolated, in parallel, read-only, and returns structured
   advice, risks, questions, and what it found beyond the ticket. Nick is also given a snapshot of the
   repository's open issues and pull requests (github provider only; timestamped, and refreshed when more
   than an hour old). Before Nick is called, three Haiku North Star scouts run, one per lens (`adrs`, `docs`,
   `in-flight`). Each returns the sources it read, related entries with quotes, and what it could not read; the
   driver checks every quote against its source. A scout that could not be used is **blind**. That is not the
   same as **empty**, which is a scout that ran and found nothing. Each blind lens is listed under Worth a look
   (`North Star Nick's <lens> scout was blind (<reason>)`), and Nick judges the plan without that source. The
   stored final plan is stamped with a fingerprint, which the review stage uses for its reuse rule (7.5, step 2).
2a. Contrarian Carl runs after the others (`plan_carl`, on opus) with all of their advice in front of
   him, and challenges it. His advice goes to the synthesis with the rest, and he takes part in the
   rebuttal round like any other seat.
3. Synthesis returns the plan: goal, non-goals, **units** (each with files it may touch, steps,
   acceptance criteria), the **test spec** (behaviour to prove, written against public interfaces),
   the public interface signatures, and merged questions. It also returns `settled` (every expert
   question it settled without asking, and every disagreement it resolved itself), `worth_a_look`
   (risks and doubts that are not decisions), and `beyond_ticket` (what the experts found that the
   ticket does not ask for). The driver, not a model, checks the accounting: an expert question id
   that is neither asked nor listed as settled is shown to the human under "Worth a look".
3a. **Beyond the ticket.** The panel never decides scope. The same bug in a sibling place is fixed in
   the same change and listed as decided. Anything wider becomes a card the driver builds, which no
   principle or default may answer: fix it here, file it as its own issue, or leave it, each with its
   cost or risk. When the human picks "file it" the driver files the issue itself, at once, and the
   record carries its number. If filing fails the draft is kept in the flow directory and the record
   says it is not filed.
3b. **Above the cards** the human always sees three lists: who advised and why, what was decided
   without them, and what is worth a look. The same lists are in the plan's step record.
3c. **A plan that needed no answer still stops once** and asks whether the work should start
   (`questions.confirm_plan`, default true). "Continue" starts the work with no further call. Anything
   else is taken as words to revise the plan with, and the question is asked again. A plan for which
   the human already answered a card is not stopped a second time.
4a. **Rebuttal round (between synthesis and question resolution).** Experts stay isolated in pass 1: each
   writes its view without seeing the others. Whether a question is split is decided mechanically, not by
   a model, from the `expert_views` `favours` values: a question is split when the seated experts favour
   different option ids, or when a `favours` value matches no option. Each seated expert with a view on a
   split question gets one `plan_rebuttal` call covering all its split questions, then one synthesis resume
   (`synthesis-panel`) takes the replies and returns the updated views. The round runs at most once per
   question id and content (text plus option ids) on every synthesis batch. A question whose text or options
   change counts as a new question and may get one new round. It never runs on auditor questions, and is bounded by `MAX_REBUTTAL_CALLS`
   (`(MAX_EXPERTS + 2) * MAX_QUESTION_ROUNDS`; decision 61). Results are saved by question id and reused on re-entry, so a
   resumed stage does not spend the calls again. Agreement settles nothing by itself; see decision 63. This follows the
   blind-first, two-pass pattern of `docs/adr/0002-blind-first-two-pass-review.md`: independent views first,
   then a second pass that sees the disagreement. The driver derives hold/moved from the expert's favoured
   option before and after the round; the expert's own stance word is advisory. Auditor questions are
   excluded because the round is called only from the synthesis path, never from the audit path.
   **Stance pass (opt-in, `questions.panel_stances`, decision 62).** With it on, a stance pass feeds
   `expert_views` before classification: each seated expert and Carl gives one isolated stance on every fresh
   question, then split detection runs on the live views with `recommended` as one more party, and the round
   stays narrow (it calls only experts with a live view on a split question). With `questions.consensus: show` (the default),
   a card with panel agreement shows the marker "Panel agrees N/N[, K gave no stance]" but the question still goes to the human,
   except on 1 in 8 questions (a deterministic hold-out on flow and question id), which get no marker so the trial measures
   unanchored agreement. The marker shows on plan and review cards; only plan answers are applied.
   With `questions.consensus: apply` (plan only), consensus answers the question and skips the card (decision 63).
   The visibility rule extends to stance calls: the plan report has a "Stance pass" section (calls
   made and skipped, who did not answer, turns, cost), and each round writes a journal line. The prompt shows
   no recommendation, so a stance is the expert's own. An expert that gave no stance is a `no_stance` view
   (typed by `absent_reason`); `absent` stays the word for an expert who missed the rebuttal round and whose
   stance still stands, so it still counts and still favours its option. A question on which no expert gave a
   usable stance keeps the synthesis's own views and is classified as with the flag off (journaled). When a
   repair call rewrites a stance card, the driver re-attaches the stance views and checks each `favours`
   against the repaired options; one that names no option becomes `no_stance` and the drop is journaled. Review
   runs the same pass after triage, then the review rebuttal round on split questions (section 7.5, step 4b).
5. Questions go through the resolver. Synthesis is resumed with the answers and returns the final plan.
6. **Verification.** One independent auditor call, which did not take part in planning, checks the
   final plan against the ticket, the answers, the directions, and the principles: does it do what
   was asked, does it honour every answer, is anything in it a decision nobody made. Gaps go back to
   synthesis once; a gap that is really an unasked question goes through the resolver.
7. The driver validates the plan mechanically: every unit names files, units' files do not overlap
   unless ordered, every acceptance criterion maps to a unit, the test spec is not empty unless the
   plan declares the change untestable and says why.

### 7.3 Spec-blind tests

Before any implementation exists, a test author gets the test spec and interface signatures only and
writes the tests. Blindness is structural: the code is not there to read. The driver commits the
tests and records their paths as protected. The tests are first run after the last unit, alone
(section 7.4), so the driver knows by exit code whether they are red.

Before the test author is called, the driver matches every planned spec test file against
`check.tests` (section 9). When `check.tests` is not set, or is a mapping and a file matches no pattern, the flow
stops as `config` with nothing spent, and the stop gives one command per uncovered file kind that
saves the missing entry. This is a comparison of file names, with no model call. **A catch-all pattern (`*`) matches every file and disables the fit check:** use specific patterns (e.g. `*.ts` / `*.tsx`) to let the fit check stop a spec test of an unmapped kind before any test is written.

**Which files are the ticket's own tests** (#1164, `work.ticket_test_files`): the spec test files, plus every test
case file the flow's commits added or changed since the base. A helper, a fixture, `conftest.py` or a runner under
`tests/` is not a test case file. This one set is what `check.tests` runs in implement and in fix.

**One record per tree.** Each run of the whole set on a clean tree is saved in the flow's `ticket_tests` data under
that git tree id: green or red, the files, and the command. A later stage reads that record to tell "passed on this
tree" from "never passed", and does not take a result from another tree as its own.

**Uncollected files are reported, never a stop.** The driver compares the ticket's Python test files with pytest's own
discovery rules (`pytest.ini`, `pyproject.toml`, `tox.ini` or `setup.cfg`, else the defaults) and journals each file
the full suite would never collect, with the reason. A file of another language, or a config that cannot be read, is
recorded as not checked.

### 7.4 Implement

Units run in order (file-disjoint units may run in parallel in a later version; not now). Each unit
is one implementer call on the cheap model with its unit, the interface, and the protected paths.
After each unit the driver inspects `git`: files outside the unit or inside protected paths are a
`protected` failure; otherwise the driver commits. Then the driver runs the check (section 5 handles
failure).

After the last unit the stage runs in this order:

1. **Run the ticket's own tests alone**, with `check.tests` (section 9). The exit code says whether they are red.
2. **If red, the judge goes first, before any fixer.** The verdict is *code wrong*, *test wrong*,
   *spec wrong*, or *tests cannot run*. Tests cannot run (no test in the files started: the runner
   does not handle this kind of file, or the command is wrong): a `config` stop at once, with no
   fixer and no round spent, because a red that came from the command says nothing about the code. Code wrong: one fixer call with the judge's reason, then the spec tests run again.
   Test wrong, and the edit tightens or corrects without weakening: the judge's edit is applied and
   recorded, then the spec tests run again. Test wrong and the edit weakens or removes an assertion,
   or spec wrong: a `risk` question to the human, leading with the risk. There are at most two judge
   rounds, then a `check` stop that says what the judge found. The judge may name the spec test files its
   verdict is about; only spec files count, and none named means all of them. A human answer resets the
   round count, and a resume after the cap stop starts a fresh budget.
3. **Only when the spec tests are green does the fast check run.** A red there goes to the fixer as
   before. A blocked fixer there is a plain stop, with no route to the judge.

When `check.tests` is not set and the ticket has test files, the stage stops as `config` before the first unit
and prints the `tests-command` line to save. The fast check is never read as a result for the ticket's tests. The
stage also does not finish until those tests have passed on the tree it hands on. The driver never decides the
route from the text of check output.

The flow3 judge may apply a non-weakening `test_wrong` edit to a spec test unattended. This diverges
from ADR-0019, where "spec was wrong" is reserved for a human. Weakening edits and spec-wrong verdicts
still go to a human card. The judge's rules are in `prompts/flow3/judge.md`.

The judge's non-weakening `test_wrong` edit is exempt from `questions.trust` (PROGRESS decisions 47 and
48, 2026-11-29). At `questions.trust: low` the judge still applies it unattended when it self-reports
`edit_weakens: false`. Trust scopes only the question resolver in section 6. The reason: a non-weakening
edit is a correction toward the ticket, and it is recorded in `test_edits`. The caveat: the exemption
relies on the judge's own `edit_weakens` self-report.

### 7.5 Review

1. **Sweep.** Every reviewer with a `review` context (all of them, including the ones v1 only ran
   when named) is covered by about six scout calls, each holding four or five lenses and the same
   diff. A scout returns, per lens, candidate findings with file and line, or "nothing". A follow-up
   round on a diff of 60 changed lines or fewer has no sweep (`SMALL_DIFF_LINES`, decision 53).
2. **Promote.** Lenses with candidates get a full blind reviewer call with the persona file and the
   diff. Code Rot Cody, the Consistency Checker, Security Sage and North Star Nick always get one,
   whatever the scouts found; Nick also gets the snapshot of open issues and pull requests. Reviewers
   do not see each other's output or the scouts' candidates from other lenses. On a first-round diff of
   300 changed lines or fewer (`LIGHT_DIFF_LINES`, #945), or a follow-up diff of 60 or fewer, seats are limited to the always-on lenses plus the three lenses with the most scout
   candidates; the candidates of the unseated lenses become findings, so the verifier still sees them
   (decision 53).
   **North Star scouts.** Nick's three scouts are reused unless the merge-base has moved or the stored plan has
   changed, including plan-interface addenda from answered cards. The reuse key is the merge-base sha and the
   plan fingerprint saved with the plan. A rerun saves the new key before the scouts are called, and shows Nick
   what changed (the new and gone entries per lens, with the reason). Review gets the scouts' quotes only, without
   the `touches` commentary. The open-work list is timestamped and refreshed when it is over an hour old. A blind
   lens is retried; after two failed attempts it is raised at the merge gate under "North Star lenses Nick could
   not read". This is a reuse rule, not a freshness guarantee against main. Before review the merge-base changes
   mainly after a red check, when `heal.sync_base` merges the base in. A main that moved without that does not
   force a rerun, so the scouts may judge the change against an older main.
2a. **Contrarian Carl, after the others.** One call (`review_carl`) reads the diff and every finding
   the others returned. He adds what they walked past and names the findings he thinks are wrong,
   with his reason. A disputed finding carries that reason to the verifier, the Triage Chief and the
   record. Carl is not one of the swept lenses.
3. **Verify (the second pass).** One or two skeptic calls check every finding against the code,
   Carl's included: confirmed, refuted, or needs measurement.
4. **Triage.** One call sorts confirmed findings into *doing it*, *needs you*, *needs measurement*,
   *deferred* (with a reason and a kind), plus the gut check across findings. Before the verifier, the same
   defect reported by several lenses in one round is collapsed to one finding (`finding_dedupe`, #1053), and a
   finding that is the same defect as one from an earlier round records `repeat_of` (#1118), so the human's
   earlier answer can be reused (section 6, step 5a) and the merge gate lists the defect once. The same bug in a
   sibling place is *doing it*, not deferred. *Needs you* items become questions and go through the
   resolver.
4a. **No silent deferral; where findings go (#981, #1118, #1117).** Every confirmed finding is placed by scope
   and severity (`review_route`; USING.md "Where review findings go" has the full rules):
   - A finding in this ticket's own change, or one the ticket requires, is fixed here.
   - A finding beyond the ticket that is high, critical, of unknown severity or security-flagged gets no
     card and goes on the sign-off list (below) after a search: first an exact match against what this flow filed and
     the open follow-up issues, then a likely title match against every open issue, confirmed by a small model call. A
     match files nothing, is noted on the matched issue and is recorded (`matched: true` or `"likely"`). With no exact
     match, an issue found by title only or through a duplicate card is recorded but not queued, because the card did not
     show it. A high or critical
     finding raises an ALERT (`followup_alert`) at the top of status, the inbox and the merge gate. If filing
     fails, the draft is kept and listed as not filed.
   - A beyond-ticket finding that is medium or low goes on the repo's low tracker, with no alert (creating
     a missing tracker needs a yes; when the tracker cannot be updated it stays a card).
   - A security finding of any severity on a repo that is not known to be private (public, visibility unknown,
     or no remote) is never filed: it becomes a `private_security` card only the human answers (fix it here,
     the recommendation; file it privately later; leave it), which blocks the merge until answered.
   - A deferred item the triage gave no scope gets one when it names files: `beyond` when none of them is in
     this ticket's change, otherwise `own_change`, marked `scope_inferred`. With no merge base it fails closed to `own_change`. The
     merge gate lists the inferred scopes ("Scope inferred by the driver").
   Every deferred finding still in the ticket's scope, and every finding the triage left out, becomes a card
   only the human may answer: fix it here, file it (start now, blocked by this ticket, or for later), or leave it, with the cost of fixing and the risk of
   leaving. The one exception is a deferral of kind `non_goal`, which restates a non-goal the human already
   accepted in the plan. The triage must name that non-goal by its number, and the driver checks the number
   against the plan: a deferral that names no real non-goal gets a card like the rest. When the human chooses to file, the
   driver runs the same search, checks for a card it says it duplicates, and files the issue itself only when neither
   exists, recording its number;
   if filing fails the draft is kept and the record says it was not filed. At most eight such cards per round,
   worst severity first; the rest stay deferred with a reason that says they were not asked, and are listed at
   the merge gate. *Needs measurement* items whose command the driver can run safely (read-only, inside the
   worktree) are run and resolved; the rest are listed at the merge gate.
4b. **Stance pass (opt-in, `questions.panel_stances`, decision 62).** After triage, each promoted reviewer
   and Carl gives one isolated stance on every *needs you* question. Code Rot Cody and the Consistency
   Checker get no seat: they are mechanical roles with no position to take. Each prompt shows the findings
   behind the questions (detail, suggestion, and the verifier's status and evidence), the seat's own
   findings this round as its own advice, and no recommendation. The views replace the card's single-lens
   view; a card on which no expert gave a usable stance keeps the views it would have with the flag off, and
   the fallback is journaled. A panel against the recommendation is flagged on the card and in the journal.
   **Review rebuttal round (split-only, `questions.panel_stances`).** A question is split when its live views
   favour two or more option ids, or one favours a non-option; the recommendation is not a party. Each seat that
   holds a live view on any split *needs you* question gets one call (`review_rebuttal`), covering all of that seat's
   split questions, that shows the other experts' live views. Each seat holds, moves, or withdraws. A withdrawal is a `no_stance` view with `absent_reason: withdrawn`
   and is shown on the card as "withdrew from `was`". A seat that missed the call keeps its earlier view as `absent`
   and it still counts. If every expert withdraws, the card's outcome says so and its reasoning cites a withdrawn
   expert's argument with no option. Panel cards are not merged (step 4c) and are not consensus-eligible. The round
   costs one `review_rebuttal` call per seat that holds a live view on any split question, covering all of that seat's
   split questions, per review round. It is journaled and reported as "Round N: rebuttal".
4c. **Merge cards.** After triage, overlapping *needs you* cards are merged. A small matcher call proposes
   groups of finding ids. The driver accepts a group only when every member has the same kind, option ids and
   recommended option, and their file sets connect through overlaps (#1118; two cards naming no file count as
   overlapping). Same-defect findings already reach this step as one card (step 4). CRITICAL and security
   findings are never merged. The round records
   `cards_before_merge` and `cards_after_merge`. See "Merged cards" in section 6.

### 7.6 Fix

*Doing it* findings are grouped into fix units and implemented like 7.4 (cheap model, protected
paths, driver-owned check). Then one verify call confirms each finding is addressed in the new diff.
Unaddressed findings get one more round, then are listed at the merge gate as open.

The fix stage also runs the ticket's own tests alone after its fast check (`work.check_ticket_tests`,
section 7.4 step 1), once per fix attempt, whatever `check.per_unit` is. A red one gets one fixer round, then a
`check` stop (decision 53). With test files and no `check.tests` the attempt stops as `config` before any check.

A spec-test file may be edited by a fix unit only when it is released to that unit: a finding that names
a spec test releases that file for its one fix unit, with no card (#1067). Unless the human answered "fix", the
release is automatic and an edit that would weaken the test (a test removed or renamed, fewer assertions, a new
skip) is put back, leaving the finding open at the merge gate. A release never covers a path in
`protected_paths`, which stays protected (decision 53).

The human's answer to a fixer's question also releases a spec test, for the edit they approved (#624). Only a human
answer does this. After the unit, a judge call compares the edit with the approval, and an edit that goes beyond it is
put back in the same way.

Then the review runs again on the fix diff only, because fixes introduce their own problems. On the full path that
later round is one `fix_review` call (sonnet) on the delta since the last round with 10 lines of context, plus Security
Sage when a fixed finding was security-flagged or the delta touches a file a security finding named; no sweep, promote
or Carl (#1117). The reviewer is not shown the targeted findings; a fix the fix verifier ruled not addressed comes
back as a finding of its own ("Not fixed yet: ..."). Then verify and triage as usual. A later round on the light path
(a send-back) keeps the small follow-up panel (decision 53). New *doing it* findings get one more fix round. The loop is capped at
one review round after the first (#1117), or at the first round alone when that round read 300 changed lines or fewer
(the light path, #945; the decision is recorded on round 0 and never recomputed). The last review round is followed by a fix round that is not reviewed
again (the check gate still runs); anything still open is listed at the merge gate.

**The sign-off list (#1290).** The driver files, starts and queues nothing the human did not say yes to. What it would
have filed alone (a planner's or reviewer's recommendation with no card, an answer a model settled, a new low tracker)
goes on a list in flow data `signoff` (`scripts/flow3/signoff.py`). It is asked once, at the merge decision or at an
early stop, never by a new stop in the middle. `merge --merge` and `abandon` are refused while an item has no choice. The
human picks start now, blocked by this ticket, for later, or leave, for each. Every filing goes through one helper
(`scripts/flow3/followups.py`), which saves its intent first, so a resume neither files twice nor queues twice. "Start
now" puts the issue in Tower's queue; the driver launches no second flow. A listed item that showed its match may queue it. `questions.file_signoff: false` (outside file
only) restores filing without asking.

**The must-do list (#1176).** Some items must not ship unseen. The driver keeps them in flow data `mustdo`
(`scripts/flow3/mustdo.py`), one item per thing, each `open`, `fixed` or `dispositioned`:

- `answer`: a finding the human answered `fix` on;
- `sendback`: one point of a send-back note. The note is split without a model: bullet or numbered lines are one
  point each, else each line, else each sentence. Points get ids `sb<N>-<i>`;
- `cap`: a critical or high finding of the last review round that is still not fixed when the review rounds run out.

An item is `fixed` only when the fix verifier says so; the verifier rules on each send-back point as it does on a
finding. A send-back is handled only when every one of its points is closed, not when its fix unit commits.

Before ship, and after any fix round a send-back drove, the fix stage asks one card if any item is still open. It
lists the open items and offers: try again (one more fix round on them; a note given with it becomes new send-back
points), file a follow-up issue, blocked by this ticket (recommended) or for later (the item records the issue), leave as-is (a reason is required; a choice without one
is asked again), or take over by hand (the flow stops with the worktree and the `resume <issue> --commit` command).
Every option except try again records a disposition on each open item; try again asks again if items stay open. A
review round that is the last one routes to fix while any item is open, so the card is always reached.

### 7.7 Ship

The driver commits, pushes, and opens the PR through the provider, following the repo's config. One cheap call writes the title
and body from the plan and the diff. If the branch is behind base, base is merged in and the check
re-run first.

Ship proves the ticket's own tests before the fast check. If they are red, a fixer gets one try, and only for fixes
that agree with the spirit of the change and its recorded architectural decisions. If the tests then go green within
those limits, ship goes on. If they stay red, or a fix would break those limits, ship stops `check` (resumable) and
does not fix again. Each proof writes an evidence record (tree, command, files, reused or not, and whether the
fixer changed the code). The fast check runs after the ticket tests are green. Ship does not run the full check;
that is the single full check at merge.

### 7.8 Merge

The merge gate is one screen for the human: what changed, check result, findings fixed and open,
what was deferred and why, the must-do list (one line per item: fixed, open, or how it was dispositioned with
its reason), every decision that was `assumed` or answered by a principle (overrule
any of them here), cost and time. Options: merge, send back with notes (returns to fix), finish (one more fix round on Sonnet over every open fix item, not reviewed, or finish by hand), stop. Reviews are capped but fixing never is: a review after a send-back that finds things to fix still gets its fix round (#1176).

After approval, `mergegate.py`:

1. Takes the repo's shared merge line, the same one the merge queue and /merge-and-cleanup use, keyed by the git common dir; waits in arrival order, at most 30 min, then merge-contended.
2. Fetches. If base moved, merges base into the branch (conflicts: section 5, `base-stale`).
3. Runs the repo's **full** check on that exact tree, plus any `pre_merge` commands the repo declares.
   A tree that already passed the full check is not checked twice (keyed by the git tree id).
   The full check's output is scanned for the ticket's test files. Its states include `seen` (named in the output),
   `assumed` (a green run whose output names no test files at all: the suite runs every test in it, so the ticket's
   tests are taken as passed; the tooltip says the name was not explicitly seen, and the hint says printing test file
   names lets the flow confirm them), `unchecked` (the output is empty, unreadable or too long to scan: it could not be
   checked), and `missing` (other test files are named but not this ticket's). The scan is stored as `suite_scan` in the merge data.
   After a merge repair, the ticket's tests are run again on the repaired tree before the gate goes on.
   If the full check fails, the stage hands off to the `merge_repair` step (#1509) and does not merge:
   - `merge` + `{'repair': True}` → `merge_repair`;
   - `merge_repair` + `{'again': True}` → `merge_repair` (another round or pass);
   - `merge_repair` + `{'merged': True}` → `merge` (the PR was merged by hand);
   - `merge_repair` + `{}` → `merge_gate` (the branch is green; the human chooses merge again).
   The step never merges, never approves a head and never changes the expected head. Main's own failures stop it as
   `base-red`. Before any merge, `main_red.merge_block` refuses a merge while main is red, unless the flow is the
   fix ticket or `merge_override.while_red` is set.
4. Pushes (a normal push; the branch only moved forward) and merges the way the repo declares: by
   default a squash-merge with the head commit pinned, so what merges is what was tested; or the
   repo's own merge command (section 9), run under the same line. If base moved during the check, repeat from 2, at most
   three times, then stop `merge-contended`.
5. Confirms the provider reports the PR merged, removes the worktree, releases the line. The worktree and
   branch are kept, with a warning naming the commits, when they hold a commit the gate did not judge. Hand
   commits found on a resume are shipped back to the gate; on an already-merged PR they refuse the resume.

Because base is merged in rather than rebased, v3 never rewrites pushed history and needs no
force-push. The shared helper reaps a dead holder's ticket. After a merge this stage performed (not a resumed, already-merged PR), flow3 records the new main sha as base-verified, best effort: a failed write is journaled, not fatal.

## 8. The record, cost, and time

Nothing a flow produces is deleted. The flow directory is the audit trail:

- `calls/<n>-<role>/`: for every model call, the exact prompt sent, the raw result, the structured
  output, and the session id (the full transcript stays recoverable through it).
- `steps/<nn>-<name>.md`: a readable record of each step, **rendered by the driver** from the
  structured outputs: what the step was given, what it produced, what it decided and why, what was
  healed. Because a model does not write it, there is nothing to verify it against.
- `journal.md`: the flow as a story, appended as it happens. One short entry per event that matters:
  questions and how each was resolved, heals, escalations, stops, the merge.
- `human/`: every reply and direction, verbatim, with its interpretation beside it.
- `decisions/`: one record per decision: the card as shown, the answer, who decided (the human, a
  principle by id, an assumption, a checked fact), the reason, and what it changed downstream.
- `checks/`: full output of every check run, with the tree id it ran against.

`flow3 why <flow> <decision or file path>` answers "why was this done" from that record: the decision,
its card, the verbatim reply, and the step that acted on it.

**Spend.** Every call reports `total_cost_usd`, `duration_ms`, and `num_turns`; the runner logs them
with step, role, and model. `flow3 status` and the inbox show cost and elapsed time per ticket, per
step, and a running total for the day. A repo sets a soft budget per ticket (default 15 USD): crossing
it adds a line to the inbox and does not stop the flow. A hard ceiling (default 40 USD) is a stop
(`budget`) between stages: a stage that started under the ceiling runs to its end, including after a
park or a resume, and may go over it by up to 25%; past the ceiling plus 25% it stops before its next call. The next stage that needs a model call stops. A person can
raise the ceiling for one ticket stopped on `budget` with `flow3 raise-budget` (#1398); it is kept in that flow's own
data (`budget_raise`), the higher of it and `budget.hard_usd` applies to that flow only, and `flow.yaml` is not edited. On a subscription these are notional figures; they are still the honest measure of which
steps are expensive. Per-call limits (turns, wall clock) are in the config table.

**Speed.** Experts run in parallel, reviewers run in parallel, tickets run in parallel. Mid-flow
checks use the repo's fast check; the full check runs once, at merge. A tree that already passed is
never re-checked. No step waits on a human unless it is one of the three stop reasons.

## 9. Each repo declares its own process

Repos differ: how dependencies install, what the fast and full checks are, how a merge is done and
what must run before and after it. v3 reads one file per repo. It looks outside the repo first, at
`~/.claude/claude-helpers/<owner>.<name>.flow.yaml`, then at a committed `.claude/flow.yaml`; the outside
file wins whole, so a repo you do not own needs nothing checked in or ignored. `flow3 init` writes the
outside file unless `--in-repo` is passed:

```yaml
base: main
provider: github            # or: local
install: pnpm install --frozen-lockfile
check:
  fast: just check-minimum   # mid-flow
  tests: pytest {files}      # runs named test files; {files} becomes absolute, shell-quoted paths
  full: just check           # at merge; the authority
  timeout_secs: 900
merge:
  method: squash             # squash | command
  command: just merge {pr}   # used when method is command; must leave the PR merged
  pre_merge: []              # extra commands on the tested tree, e.g. a schema preflight
  post_merge: []             # e.g. a deploy trigger; failure is a warning on a merged flow
protected_paths: []          # never edited without a risk question (migrations, lockfiles, ...)
principles: docs/principles.md
questions: {trust: low}      # low (default) | normal; see section 6
budget: {soft_usd: 15, hard_usd: 40}
models: {}                   # overrides for the table in section 7
```

- `flow3 init` writes this file for a repo by detecting what it can (justfile targets, package
  scripts, lockfile type, an existing `.claude/project.yaml` or `repo-cache.json`, an existing
  merge script) and asking about the rest once.
- `check.tests` lets the driver run a ticket's own tests alone and know by exit code whether they
  are red. A ticket with test files stops as `config` until it is set. `doctor` warns `WARN tests: check.tests is not
  set`, with the `tests-command` line, when the key is missing; the warning does not fail it. It warns a second
  time, `WARN tests: check.fast ... does not look like it runs tests`, only when `check.tests` is unset and `check.fast` does not look like it runs tests.
  Under `doctor --checks`, it runs the command once with `{files}`
  blank (a missing program shows as exit 127); without `--checks` it prints a skip note, not a warning.
- `check.collect` is optional and takes `{files}`, which is filled with one absolute, shell-quoted path per
  run (one run per file). Exit 0 means the file is collected. Ship runs it and it only informs: the result is
  shown, and it never blocks a merge.
- `check.tests` is one command, or a mapping from a file pattern to a command for a repo with tests
  in more than one language. The first pattern that matches a spec test file gives its command.
  `{files}` becomes the file paths and `{names}` the files' names without the extension, for a
  runner that selects tests by name. With one command the driver cannot tell that a file is in a
  language the command does not run, so `doctor` prints a note recommending the mapping.
  **A catch-all pattern (`*`) matches every file and disables the fit check:** section 7.3 details the effect and recommends specific patterns.
  `flow3 tests-command PATTERN COMMAND` adds or replaces one entry, keeps the rest of the file, and
  keeps an existing doctor pass.
- `questions.trust` is `low` or `normal` (default `low`); section 6 says what it changes.
- Trust and budget keys are read only from the outside file. A committed `.claude/flow.yaml` cannot
  widen trust or raise budgets: `questions.trust`, `epic_answers`, `confirm_plan`, `file_signoff`, `consensus`,
  `comments.trust_org_members`, and `budget` soft/hard above the built-in defaults are clamped to the
  safe values (`trust: low`, `epic_answers` no higher than `suggest`, `confirm_plan` and `file_signoff` on, `consensus`
  `show`, `trust_org_members` off, budgets capped at the defaults). `flow3 doctor`, `flow3 run` and
  Tower's ticket start warn loudly about each ignored key, and say where to put it to use it. Commands
  and `protected_paths` are still read from the committed file, with a warning. A ticket's own raise
  (`flow3 raise-budget`, section 8) is a person's command recorded in the flow's data, not a config key. `.claude/flow.yaml`
  and the principles file are always protected from agents, whatever the config says.
- `flow3 doctor` proves the file works before any ticket runs: installs, runs both checks on the
  untouched base, and dry-runs the merge procedure as far as it safely can. A repo that fails doctor
  cannot start a flow.
- When `merge.method` is `command`, the repo's own procedure runs inside v3's lock, after v3's
  full check on the exact tree. v3 then confirms with the provider that the PR is merged rather
  than trusting the command's exit code.
- Where a repo's old process cannot be expressed this way, change the repo, not v3.

## 10. Many tickets and the inbox

A flow is one process with its state on disk, so running many is thin. Tower (`docs/tower/USING.md`)
queues tickets, orders them by their requirements, launches one driver per ticket in its own worktree, shares
answers within an epic and retries `limit` and `merge-contended` stops.

- All calls from all flows share one cap on concurrent model calls (file-based slots, default 6), so
  six tickets cannot stampede the usage limit. A `limit` failure in one flow makes every flow back off.
- A ticket that needs the human parks: it writes its batch and exits. The others keep going.
- `flow3 inbox` is the one place the human looks: every ticket's state, cost, and elapsed time, and
  everything waiting, grouped as questions, merge gates, and stops, oldest first. Answering resumes
  that ticket in the background.
- The slash command `/flow3` is the comfortable front end to the inbox: it shows the cards, takes a
  typed or pasted spoken reply for one ticket or several at once, runs the interpretation, and hands
  the answers to the driver. It contains no flow logic.
- Merges still happen one at a time in the repo's shared merge line, each tested on the tree that lands.

