# Flow v3: build progress

If this session restarts: read this file first, then continue from the first unit not marked accepted.

## Units

| # | Unit | State | Commit |
|---|---|---|---|
| 0 | Probes (`docs/v3/probes.md`) | accepted | (with interfaces commit) |
| - | Shared interfaces: `types.py`, `config.py`, `schemas.py`, `docs/v3/INTERFACES.md` | accepted | (with interfaces commit) |
| 1 | `runner.py` + fake `claude` binary | accepted | 60a79ce4 |
| 2 | `state.py`, `driver.py`, `engine.py`, `record.py`, `cli.py` skeleton | accepted | e4a78535 |
| 3 | `repoconfig.py`, `checks.py`, `gitops.py`, `provider.py` (local), doctor (init CLI lands with unit 10) | accepted | ed1c552c |
| 4 | `heal.py` | accepted | 892ae847 |
| 5 | `questions.py`, `voice.py`, `principles.py` | accepted | db264af0 |
| 6 | `steps/worktree.py`, `steps/plan.py` + prompts | accepted | fd56a1c4 |
| 7 | `steps/spec_tests.py`, `steps/implement.py`, `steps/work.py` + prompts | accepted | f79b6c4c |
| 8 | `steps/review.py` + prompts | accepted | c5a0a67d |
| 9 | `steps/fix.py`, `steps/ship.py`, `mergegate.py`, `provider.py` (github) | accepted | c11536dd, 47fc91cb |
| 10 | `fleet.py`, inbox, `commands/flow3.md`, `why`, `principles init`, docs | accepted | 47fc91cb |
| - | Whole-flow integration test (`tests/test_flow3_integration.py`, real CLI and stages, fake binary) | accepted | 3580c2d7 |
| 11 | End-to-end sandbox runs (records and transcript in `docs/v3/e2e/`) | accepted | c6690aa8 to 5b17a79d, records in the commit after |

## Section 12 coverage (each row must have a test)

| Row | Covered by |
|---|---|
| Machinery (bad structured output) | `tests/test_flow3_heal.py`: schema and transient tests |
| Environment (base behind, check timeout, cleanup after merge) | `tests/test_flow3_heal.py`: base-stale, environment (timeout, missing dependency), cleanup tests |
| Work failed (fix loop, partial unit) | `tests/test_flow3_heal.py`: check-work and unit-shortfall tests |
| Test-edit approval | `tests/test_flow3_implement.py`: existing-test edit judged, weakening edit reverted and asked as a risk question, approve and decline paths |
| No reason recorded | `tests/test_flow3_heal.py` final tests; `tests/test_flow3_driver.py` stop construction |
| Genuine (prerequisite not merged) | `tests/test_flow3_worktree.py`: dependency not merged stops with class `dependency` |
| Questions: principle / fact / detail / human | `tests/test_flow3_questions.py`: resolver order tests |

## Decisions the plan did not settle

1. **Model overrides live in `.claude/flow.yaml` `models:` only.** The plan names both that key and a
   separate `.claude/flow3.json`; one file is simpler. The key `"*"` overrides every role (used to
   keep sandbox runs on `haiku`).
2. **Healing lives in `heal.py`, not `runner.py`.** `runner.run` is one launch; `heal.call` wraps it
   with the section 5 budgets. The plan lists "retry" under the runner; this keeps every bounded
   response in one module with one test file.
3. **An `engine.py` module** holds the impure loop around the pure `driver.step`, so the driver stays
   a pure function as the plan requires.
4. **A `context.py` module** carries the per-flow context (`Ctx`) handed to stages.
5. **Stages:** `worktree, plan, spec_tests, implement, review, fix, ship, merge_gate, merge, done`.
   Plan verification is inside the plan stage; re-review is the review stage run again.
6. **Probe findings that changed the design** (see `probes.md`): a call can report `subtype: success`
   with `is_error: true`, so classification reads `is_error` and `terminal_reason` first; a permission
   denial does not fail a call, so `permission_denials` is checked on every result; a real
   usage-limit hit could not be reproduced, so `limit` is classified from three independent signals.
7. **The `local` provider stores issues and PRs inside the bare remote** (`<origin>/flow3/`).
8. **"What the experts think" on a card** may hold a single view from the step that asked, when the
   question did not come from a panel (an implementer's question has no panel behind it).

9. **A crashed flow can be resumed.** `resume` on a flow whose status is still `running` re-runs the
   stage (stages are re-enterable); `engine.run_flow` holds a per-flow lock so a live run is never doubled.
10. **Merge hook keys are `merge.pre_merge` / `merge.post_merge`** as PLAN section 9 writes them.
11. **Doctor's merge dry run** is limited to what is safe: for `method: command` it checks the
    command's program exists; it never runs the merge command.
12. **`heal.write_call`** wraps a writing call with the path rule, partial-work keeping, one escalation
    and the commit, so implement and fix share one code path. Stages never call `runner.run`.
    *Amended by 60 (a turn-cap stop that makes progress continues on the same model; the one escalation is for a no-progress turn cap or a `partial` status).*
13. **Risk and purpose questions never go to the principle resolver** (no model call at all): they
    always reach the human.
14. **Stage data shapes and the shared `steps/work.py` helper** are fixed in `INTERFACES.md`
    ("Stage contracts") so units 6 to 9 could be built in parallel.
15. **Send back from the merge gate** is a saved direction plus `data.sendback`; fix turns it into one
    fix unit, then review runs on the fix diff and the flow ships again.
16. **Branch name** is `flow3/<issue>-<slug>`; the plan stage allows two question rounds before it
    stops; review measurements run only commands on a read-only allowlist.
17. **Spec tests that are red before the last unit** are expected (later units make them pass): the red
    result is recorded as deferred and only the final unit runs the fixers and the judge.
18. **The judge gets one call per unit.** Superseded by 46/47 (2026-11-29) for spec-test routing; `heal.py` `_local_missing_only` still routes on output text. `code_wrong` gets one extra fixer a tier up; `test_wrong`
    that does not weaken is applied by a fixer limited to the failing test files; anything that weakens
    a test goes to the human as a risk question.
19. **A file the edit judge does not rule on counts as weakening** (fail closed).
20. **Ship appends `Closes #N`** to the PR body; the merge lock is one file per repo with a small info
    file beside it naming the holder. (amended by 71)
21. **The prompt is passed after `--`.** The real binary read a prompt that followed `--tools` as a
    value of that option (found by the first real sandbox run; the fake binary did not care).
22. **A red spec test is work, not environment.** Superseded by 46/47 (2026-11-29) for spec-test routing; `heal.py` `_local_missing_only` still routes on output text. A failing check whose output names a protected spec
    file is classified `check-work` even when it looks like a missing import (the module the test
    imports is the thing the units are about to write).
23. **Spec tests go in new files only.** When the plan names a test file the base already has, the
    spec tests stage sends the author to a sibling file (`<stem>_spec`), so an existing test is never
    edited without the edit judge. Implement drops protected paths from unit file lists and from
    `existing_test_edits`. Found by the first real run: the plan put new tests in the existing test
    file and the implementer was told both to edit it and never to edit it.
    Amendment (#709): the protected paths dropped from a unit are split. A spec test already written by the
    spec_tests stage is not the human's to change: a unit left with only such files is marked done and
    journaled "satisfied by the spec tests", with no stop. A unit left with no files after dropping the
    driver config, the principles file or a repo protected path (all matched ignoring case) stops, in dependency
    order, and the stop records the unit in `handed_to_human`. The human makes the change by hand, commits it in
    the worktree and runs `resume`; only a commit that changes those files marks the unit handled. Units already
    in `done_units` are only filtered. Each dropped (unit, file) pair is journaled once. When no unit is left to
    run, the spec tests are still measured and a red goes to the judge; a fixer is never started with an empty
    allow-list, and the flow stops instead.
24. **A finding in a protected file is left open, not sent to a fixer.** The fix stage strips protected
    paths from each finding's files; a finding with nothing left is recorded as blocked and shown open
    at the merge gate. Found by a real fleet run: the fix unit listed a spec test as both allowed and
    protected and the ticket parked on a risk card nobody could act on.
25. **A spec test that imports a library that is not installed is a missing dependency.** Superseded by 46/47 (2026-11-29) for spec-test routing; `heal.py` `_local_missing_only` still routes on output text. Decision 22
    now applies only when the missing module is the project's own (a file in the worktree or a planned
    file). The test author prompt tells the author to follow the existing tests and add no dependency.
    Found by a real run: the author wrote a `pytest` test in a sandbox without pytest, and two fixer
    rounds and a judge were spent on a file none of them may edit.
26. **The merge gate lists every unfixed finding.** It read only the last fix round, so findings from
    the last allowed review round (whose fixes never run) showed as "Open: none", including two the
    human had answered `fix`. They are now listed, the human-answered ones marked, with a pointer to
    send back. Running a fix for a human `fix` answer in the capped round would change the review loop
    the plan fixes; that question was in REPORT and is settled by decision 31.
27. **The local provider reads a PR as merged once its head is on base.** A repo's own merge command
    pushes without telling the provider. Found by the command-merge run, which merged and then stopped.
28. **A resumed merge stage never runs the merge again when the PR is already merged.**
29. **A fixer that cannot finish leaves its findings open for the merge gate.** In the fix stage an
    unfinished unit after the one escalation no longer stops the flow: the work that was done is
    checked and kept, the verifier rules per finding, and the rest shows as open at the gate. The
    implement stage still stops (for implement see decision 44). Found by the fleet run, where the
    remaining work sat in protected tests. *Amended by 60 (continuations come before this applies).*
30. **A worker's question that names a protected path is a risk.** Whatever kind the step gave it, the
    driver sends it to the human and no principle or default answers it. Found by the fleet run: a
    fixer asked to lift protection for a test file, called it a detail, and its own recommendation
    was taken as `assumed`. The path rule still reverted the edit, so nothing protected changed.
    Only the question and its options are read, not the context, which often cites a spec test.
31. **A `fix` you ask for in the last allowed review round is run.** Decided by the human after the
    build (REPORT question 1). One more fix run handles only the findings the human answered `fix`;
    the fix stage's per-finding verifier and the check still run; the flow then ships with no further
    review. Other findings from that round stay open at the gate. A send-back is unchanged. Covered
    by tests, not yet by a real run. Protected test findings stay as they are (REPORT question 2).
32. **The base is assumed green.** Decided by the human during the first real-repo trial
    (FEEDBACK entries 1 and 4). `doctor` proves the config and the install in a fresh checkout and no
    longer runs the checks; `doctor --checks` does. The worktree step no longer checks the untouched
    base unless `flow.yaml` sets `check.base: true`. Cost of the change: a base that is already red
    now shows up as a red check after implement, and fixers are spent on it before the flow stops.
    The mid-flow checks (after implement, after each fix round) are unchanged and still need a
    cheaper `check.fast` to be cheap.
33. **The driver formats before it commits.** Found by the first real-repo trial: the repo's commit
    hook rejects unformatted files, a model wrote one, and the driver's commit failed as a `runner`
    stop. `flow.yaml` takes an optional `format` command; when set, the driver runs it in the
    worktree before every commit it makes. A failing format command is recorded as an event and the
    commit is still tried.
34. **A repo can have the driver's commits skip its commit hooks.** Decided with the human during the
    same trial. Spec tests are written before the implementation, so they are red and often do not
    typecheck; a commit hook that typechecks rejects them by design. `commit_hooks: false` in
    `flow.yaml` (default `true`) makes the driver commit with `--no-verify`. Only the driver's own
    commits on the flow branch are affected; the checks after implement and fix and the full check at
    the merge gate still decide. The human's reasoning: the flow already handles what the hook checks.
35. **A risk question without risk text is shown, not refused.** Found by the first real-repo trial: an
    implementer asked permission to edit a file outside its unit, marked the question a risk, and left
    the risk text empty. The driver stopped the flow as a `runner` failure with no way to answer. Now
    the card carries a stated fallback ("the step that asked did not say what would no longer be
    protected") plus the step's own reason, and reaches the human. A card missing anything else still
    stops.
36. **A change that belongs in another unit's file is handed on, not asked about.** Found by the first
    real-repo trial (FEEDBACK entries 8, 10, 11). A worker that needs a change in a file outside its
    unit describes it in a new `elsewhere` field and returns `done`; the driver keeps it, journals it,
    and puts it in every later unit's prompt. It is no longer a question for the human and no longer
    makes the unit `partial`. Not built: turning a reverted out-of-unit edit into a handoff
    automatically, and a check that every handoff was picked up.
37. **A red check on a branch behind the base merges the base first.** Found by the first real-repo
    trial (FEEDBACK entry 12). Before the flaky re-run and the fixer rounds, the driver fetches, and if
    the base has moved it merges it in with the existing base-stale heal, then re-runs the check.
38. **A tree is measured once per command, red or green (#571).** Green results were already cached
    across flows. Red results are now recorded per flow (`check-reds.json` in the flow directory) and reused:
    the journal line names the mode, the command and the tree, and a `check_reused` event carries the
    full tree. Reds are per flow, never shared, because a red can come from that worktree's
    environment. They are forgotten when the install heal runs and when a stopped flow is resumed,
    since both mean something outside the tree may have changed. One deliberate exception to "never":
    a fresh red is run once more before a fixer is paid for, to catch a flaky test. That is the only
    repeat, and `check.confirm_red: false` removes it. `doctor` says so when `check.fast` and
    `check.full` are the same command.
39. **The check runs once per stage, not once per unit (#571).** *Amended by 47.* Implement runs the fast check after
    its last unit and fix runs it after its last fix. `check.per_unit: true` restores the old
    behaviour. The cost: with one check at the end, a red cannot be pinned on one unit, so the fixer
    may edit the files of every unit in the stage. Protected paths are still off limits.
40. **"I cannot do this from here" is an outcome, not a shortfall (#572).** *Amended by 47.* A worker returns
    `blocked` with what it needs (`shell`, `other_file`, `environment`, `human`), the thing itself and
    its reason. The driver commits any partial work, never retries on a stronger model, and routes on
    the need: `other_file` becomes a handoff to the unit that owns the file (a stop when no later unit
    does); `environment` runs the install once and stops as `environment` if that changes nothing or
    there is no install; `shell` stops as `environment` naming the command; `human` stops as `human`.
    Every stop quotes the worker's reason. In the fix stage a blocked fix does not stop the flow: the
    finding stays open and reaches the merge gate, because the other fixes are still worth landing.
    *Amended by #699: `shell` now stops as `implement` — the plan or task asked for a run; the fix is to drop or move that step with `flow3 say <issue>` and resume, or abandon and re-plan.*
41. **Only a question a person alone can answer becomes a card (#570).** The resolver now returns
    `who` (`human` or `driver`) and, for `driver`, a kind: ownership, ordering, tooling or fact.
    Ownership and ordering are settled by a fixed rule (the worker stays inside its unit and describes
    the change for the unit that owns the file), tooling by the rule that the driver runs commands and
    workers do not, and a fact goes to the scout. Each is journalled with source `driver` and never
    shown. Two limits on purpose. The classifying call is only added when a unit worker asked the
    question and no principles file would have caused a resolver call anyway, so plan questions do
    not cost an extra call. And the driver also catches the case without the model: an option that
    asks it to reorganise units, or to run something by hand, is one it cannot carry out. On a
    question that is not a risk, that settles it by the same rule. On a risk or purpose card, the card
    goes back for repair once and then stops as `runner`; it never reaches the inbox. A shown card
    that names a unit carries a **Terms** line saying what the unit is and which files it covers.
    Found while writing the tests: the option matcher treated the dot in `src/other.py` as the end of
    a sentence, so an option naming a file never matched. Fixed.
42. **The plan may not settle an expert's judgment question on its own (2026-11-27, from the human).**
    On a second trial the synthesis took an expert's recommended option on a scope question, moved the
    other option to a non-goal, and the auditor passed it; the human never saw the choice. The human
    wants every question that is not straightforward shown with its options, recommendation and
    impact until the driver has earned trust. Two changes. The synthesis prompt now says an expert's
    question is asked unless it is a detail, a fact verified in the code, or decided by a principle,
    and that delivering less than the ticket's acceptance criteria is a `behaviour` question. The
    auditor is now shown the experts' questions (still not their advice) and reports any that was
    settled silently as an `unasked_question`, which becomes a card by the existing path. Details
    still take the recommendation (the rule in `questions.py`), and facts still go to a scout. This
    is enforced by prompts and one extra input, not by code that compares question ids; if a trial
    shows it leaking, the next step is a `settled` list in the synthesis output that the driver checks.

43. **The failure a fixer or a human is shown is the failed tests' own blocks.** `checks.trim` strips
    colour codes, takes the lines around each failed-test line first, gives what room is left to
    other failure detail, and keeps a shorter tail. The budget is 12,000 characters, up from 6,000.
    Before this, lines that merely contained the word "error" won, and on a noisy suite every one of
    them came from a passing test. A stop for a red check now names the failing tests.
44. **A blocked check fixer in implement no longer lets the stage finish (amends decision 40).** Superseded by 46/47 (2026-11-29) for the routing; the stage-finish rule is kept as amended there.
    Decision 40 left the red "for the merge gate", and the second trial paid for a full review of
    work whose tests did not pass. Now: when the fixer needs a file it may not edit, or a person, and
    the red names this flow's own spec tests, the judge is called at once, with no second fixer
    round. Judge-routable means need `other_file` only, and only when the fixer's `what` names a
    failing spec test file; a `human` need is always a card. A `test_wrong` verdict that does not
    weaken the test is applied by a fixer allowed to edit that file; a weakening one, or `spec_wrong`,
    is a risk card. In every other case the stage stops with the fixer's need and reason. A recheck that has gone green lets the stage proceed, except for a `human` need, which is raised anyway. The fix
    stage is unchanged: a blocked fix leaves its finding open, because the other fixes are still
    worth landing.
45. **Test data must pass the project's own validation.** The test author is told to read the type,
    schema or validator behind any payload, fixture or mock before writing it, and to ask a `fact`
    question (answered by the scout, never shown) when it cannot find one. The judge is told that a
    test whose setup the real code rejects is `test_wrong`, and that correcting setup so the same
    assertions run is not a weakening. A `fact` question the scout cannot answer falls back to a card
    (see prompts/flow3/test_author.md). This is prompt text, so it is not enforced; decision 44 is the
    net under it.
46. **Spec tests are measured on their own, by exit code, and nothing routes on check-output text
    (2026-11-29).** A repo's `flow.yaml` may set `check.tests`, the command that runs named test
    files, with `{files}` replaced by absolute, shell-quoted paths. The driver runs the flow's spec
    tests alone and knows by exit code whether they are red. Trimmed output is shown to workers and
    the human and never decides a route. This retires the text matching of decision 22 (a red naming a
    spec file is work), decision 25 (the missing-library test) and the routing half of decision 44
    (comparing a fixer's `what` with failed-test lines) for the spec-test route. Some output-text
    matching remains: `heal.py` `_local_missing_only` still reads output text to tell a missing project
    file from a missing dependency, so the supersession is of the routing, not of every match. That comparison failed on a third trial
    because the runner printed paths relative to a subfolder. `doctor` notes when the key is missing and, under `doctor --checks`, runs
    the command once with `{files}` blank (a missing program shows as exit 127).
    *Amended by 53 (small ticket): spec tests also run alone after each fix round, not only once at the check.*
47. **The judge goes before any fixer when spec tests are red (2026-11-29; amends decisions 18, 40
    and 44).** After the last unit the spec tests run alone. If red, the judge decides first.
    `code_wrong` gets one fixer call with the judge's reason; `test_wrong` with a non-weakening
    correction is applied; a weakening edit or `spec_wrong` is a risk card. At most two judge rounds,
    then a `check` stop that says what the judge found. Only when the spec tests are green does the
    fast check run, and a blocked fixer there is a plain stop with no route to the judge. Without
    `check.tests`, the fast check runs first with no fixer, and a red with spec tests present goes to
    the judge first. Decision 18's rule that the judge sits after the fixers is replaced, and decision
    40's handling of a blocked fixer no longer reaches the judge. As built: the `code_wrong` fixer runs
    one model tier up, as in decision 18. Answering a risk card with "keep the test" goes straight to
    one code-fixer round, then measures again. A resume after a stop at the round cap clears the counter.
    The judge may name the spec files its verdict concerns (`test_files`); only spec files count. With
    no `check.tests`, a fast-check red naming no spec file goes to the fixer without a judge call. The spec-test run is not cached, since it costs seconds. With
    `check.per_unit` and spec tests in the flow, no check runs before the last unit (amends decision
    39): a red there would have no owner yet. A red caused by a missing module that is the project's
    own file is check work for the judge or fixer, not an environment heal.
    *Note (2026-11-29): the judge's non-weakening `test_wrong` edit is not governed by `questions.trust`
    (decision 48). At `low` it is still applied unattended when the judge self-reports `edit_weakens: false`;
    a weakening edit, or a spec that looks wrong, goes to a risk card. Reason: a non-weakening edit is a
    correction toward the ticket and is recorded in `test_edits`. Caveat: this relies on the judge's own
    `edit_weakens` self-report.*
    *Amended by 52 (tests_cannot_run): a fourth verdict, `tests_cannot_run`, stops before any fixer and spends no round.
    Amended by 53 (small ticket): spec tests also run alone after each fix round (`work.check_spec_tests`).*
48. **`questions.trust: low | normal`, default `low` (2026-11-29, from the human; amends decisions
    13, 41 and 42).** At `low`, a principle or a step's recommendation never answers a judgment
    question: it is a card, with the principle named and shown as the recommendation. Facts are still
    checked by a scout and driver bookkeeping (decision 41) is still never shown. Decision 13 is kept:
    risk and purpose always go to the human. Decision 42's prompt-only rule becomes a driver rule.
    `normal` is the resolver as PLAN.md section 6 first described it. Fewer cards is reached by
    opting in to `normal`, not by default.
    *Amended by 63: a unanimous panel may answer a judgment question under a separate opt-in
    (`questions.consensus: apply`, plan only); a mechanically checked consensus is a distinct trust source.*
    *Note (2026-11-29): `questions.trust` scopes only the question resolver. The judge's non-weakening
    `test_wrong` edit is exempt (decision 47): it is applied at `low` too, when the judge self-reports
    `edit_weakens: false`. Reason: it is a correction toward the ticket and is recorded in `test_edits`.
    Caveat: it relies on that self-report.*
49. **The implement stage is tested by scenarios and promises (2026-11-29).** Five fixed scenarios
    cover it: a spec test wrong; code wrong; both wrong; an existing test broken; lint red. Each
    asserts three promises: the stage ends green, at a card, or at a stop that names its cause; no
    fixer runs while spec tests are red and unjudged; no routing depends on the text of check output.
    A new special case must be added as a scenario, not as another patch to the stop table.
50. **A per-repo check queue, one setting for both layers (2026-11-30).** *Amended by 55: there is now a per-repo file, and a repo with no setting queues at 1. Amended by 56.* Many sessions run a repo's
    check at once in different worktrees, and the checks thrash the machine. `check.max_concurrent` in
    `flow.yaml` limits concurrent checks per repo; both flow3 (`checks.run`) and the workflow layer
    (`execute_check`) read that one setting through `scripts/workflow/check_queue.py`, so there is no
    second place to configure. The queue fails open: a fault in it runs the check without a turn, because
    a broken queue must never block a merge. The only staleness rule is pid liveness: a ticket whose
    process is gone is dropped, with no timeouts or heartbeats to tune. Reentrancy is by environment
    variable: a check that starts another check inherits `CLAUDE_CHECK_QUEUE_HELD` and does not queue
    again, so a recipe that calls the queue cannot deadlock on itself. `install` and `format` are not
    queued: they do not run the repo's check or tests. The wait is taken before the clock starts, so it
    never counts toward `check.timeout_secs`.
    The local merge queue's gate steps take a turn too (`run_gate_step`), before the step's own timeout
    starts; its setup steps do not. A scratch checkout made by clone, not by worktree, has its own git
    directory and so its own queue.
    **Shared setting and coupling (#448):** There is one shared setting for both flow3 and the workflow layer.
    The stable workflow-layer tools (`checks validate`, `/shipit`'s check, the ADR-0021 merge gate) read `check.max_concurrent`
    from the repo's flow3 `flow.yaml` (or from environment overrides `CLAUDE_CHECK_MAX_CONCURRENT` and `CLAUDE_CHECK_QUEUE_MAX_WAIT`),
    so a repo that does not use flow3 must write a `flow.yaml` or set the environment variable to limit its checks. This
    coupling is deliberate and is revisited if flow3's configuration moves. Issue #448 tracks the per-repo part
    (implemented here); #448 stays open for the machine-wide limit and watchdog.
51. **The planners read the issue's comments, as comments (2026-11-30, from the human).** The provider
    returns comments beside the body, oldest first, hidden and empty ones dropped. The driver decides
    which comments the planners see and how they are framed, in `scripts/flow3/comments.py`; the planners still
    decide what each shown comment means for the work.

    Trust: a project member is GitHub's owner or collaborator. An organisation member counts only when the repo's
    flow.yaml sets `comments.trust_org_members: true` (off by default). This follows ADR-0008's 2026-10-30 trust tier.

    Kept from v1 (`scripts/workflow/issue_comments.py`): the `## Superseded Plan` and `## Implementation Plan`
    markers, copied rather than imported and pinned equal by a test until #579 removes v1. A member's superseded-plan
    comment hides itself and every older comment; only the newest member implementation plan is shown, labelled
    "earlier plan", as background.

    Changed on purpose: every comment body is quoted line by line, and each driver header ends in a tag drawn fresh
    for each read, so a comment cannot forge a header; an earlier plan is background, not the plan; member weight is
    bounded: a member's comment that narrows scope is still asked as a behaviour question, with the comment quoted as
    the recommended option, and the auditor checks the same rule.

    Dropped on purpose: v1's scouts; re-reading comments at implement, fix and ship (`say <issue> TEXT` is the
    channel once the plan is made); acknowledgement tracking.

    Caps: 30 comments per group (members, others) and 6000 characters per comment, with a 30000-character total
    filled newest-first, members first; each count of hidden comments is shown to the planners. These keep the block
    well inside a planning prompt.

    The block is read once per flow, saved, and reused on re-entry, so the synthesis and the auditor see the same
    comments numbered the same. The plan record lists how many were shown and hidden and when they were read.

    Open: "a non-member comment is information only" is still a prompt rule; a driver check that the plan did not
    follow a non-member comment is a follow-up.

    The router does not get comments, and `Depends on` lines are still read from the body only. Implementers and
    reviewers work from the plan, so a comment reaches them only through it.

    - #576 (the side-by-side v1/v3 run) should compare comment handling too.
    - #580 (the rename) should carry comment handling across with the rest.
55. **Every repo queues its checks at limit 1 by default; a per-repo file holds the limit (2026-12-02, amends
    decision 50).** *Amended by 56.* This amends decision 50 in two places. Decision 50 says "so there is no second place to
    configure", and that sentence is overridden: there is a second place, a per-repo file. It also says "a repo
    that does not use flow3 must write a `flow.yaml` or set the environment variable to limit its checks. This
    coupling is deliberate and is revisited if flow3's configuration moves", and that sentence is overridden too:
    a repo that uses neither now queues at 1 with no setup. The file is `<config home>/<owner>.<name>.repo.json`,
    holding `{"check": {"max_concurrent": N}}`, where the config home is `$FLOW3_CONFIG_HOME`, else `claude-helpers`
    beside `$FLOW3_HOME` (`$FLOW3_HOME/../claude-helpers`, when `FLOW3_HOME` is set), else `~/.claude/claude-helpers`.
    `check-queue.py limit [N]` reads and writes it. The check-queue state directory follows the same config home, so
    a shell whose `FLOW3_HOME` has a parent other than `~/.claude` (and that sets neither `FLOW3_CONFIG_HOME` nor, for the queue directory, `CLAUDE_CHECK_QUEUE_DIR`) gets a new queue directory: waiters already in the old directory at upgrade fail open.
    An explicit `--max` or caller-supplied limit is recorded on the ticket as 'override'.
    Why the file exists: `flow.yaml` is only read when the repo has one, and a valid `flow.yaml` must carry
    `check.full` (the `check.full: required` ConfigError raised when repoconfig loads flow.yaml), so a repo that
    wants a limit and no flow3 config could not have one. The file needs no `check.full`.
    Precedence: `CLAUDE_CHECK_MAX_CONCURRENT` > `flow.yaml` `check.max_concurrent` > the per-repo file > 1.
    `flow.yaml` wins over the file when both are set and disagree; `doctor` prints the effective limit, its source,
    and a note of the disagreement.
    Snapshot rule: a check reads the limit once, when it joins the queue, and its ticket records the limit and its
    source. A change to a setting applies to later arrivals only; a waiter keeps the limit it enqueued with.
    Fall-through rule: a source that cannot be used (a bad environment value, an unparseable `flow.yaml` or file, a
    bad value) prints one stderr line and the next source applies. A bad source never blocks a check. A repo with no
    `origin` remote has no per-repo file, so `limit N` exits 2 there, and the limit comes from
    CLAUDE_CHECK_MAX_CONCURRENT or flow.yaml, else the default 1.
    Opt-out: `CLAUDE_CHECK_MAX_CONCURRENT=0`, or 0 in the file, runs checks without a turn.
    Shared repo identity: `scripts/workflow/repo_identity.py` holds `config_home()` and `repo_key()`, the one place
    that derives `<owner>.<name>` from `origin`. flow3 delegates to it, so flow3 and the workflow layer agree on the
    file's name. The module is stdlib only and never creates directories.
    Scope: this per-repo default does not deliver #448's machine-wide limit or its watchdog. Those stay open under
    #448. The per-repo part of #448 is what this decision makes the default.
52. **`check.tests` may be a mapping from file pattern to command, and a missing or unusable command is
    a `config` stop with the fix in it (2026-11-30, from the human; amends decision 47).** Four parts. (a) Before the test
    author is called, every planned spec test file is matched against the patterns; a file with no
    command stops the flow with nothing spent. (b) The mapping, with `{names}` for runners that select
    tests by name. (c) `flow3 tests-command PATTERN COMMAND` saves one entry, keeps comments and an
    existing doctor pass, so the gap is filled once and remembered. (d) A fourth judge verdict,
    `tests_cannot_run`, stops before any fixer and spends no round. Reason: a trial repo's one command
    ran only its frontend tests, so a ticket with Rust spec tests would have been measured with the
    wrong runner, judged as code or test wrong, and patched twice before a misleading stop. Not
    built: a scout that proposes the command and a card to approve it; the stop already names the
    exact line to run, and a human who knows the repo writes the command faster than a model guesses
    it. Known limits: the one-command form allows no fit check (doctor prints a note); a name filter
    that matches nothing exits green in cargo; a saved command is not run until `doctor --checks`.
53. **Less waste on a small ticket (2026-12-02, from the fourth trial run; amends decisions 46 and 47).**
    *Decisions 46 and 47 carry the matching "Amended by 53" notes.*
    The first run that went from issue to merge took 152 minutes for a 38-line change. Five changes, each
    sized to the diff or removing a repeat:
    - *Spec tests after fixes.* The fix stage runs the flow's spec tests alone beside its fast check
      (`work.check_spec_tests`): one fixer round on a red, then a `check` stop. This is what lets a repo make
      `check.fast` a lint and type check with no tests, so the suite is paid for once, at the merge gate.
    - *Review sized to the diff.* At 60 changed lines or fewer (`SMALL_DIFF_LINES`), the panel is the
      always-on lenses plus the three with the most scout candidates. Notes for the unseated lenses become
      findings, so the verifier still sees them. A follow-up round on a small diff has no scout sweep.
    - *The draft plan is kept.* The synthesis returns a draft plan beside its questions. When every answer
      is the recommended option, a human added no words, and no direction arrived since, the draft stands
      and the second synthesis call (38% of that run's spend) is not made.
    - *A finding against a spec test has an owner.* It becomes a risk card ("fix" or "leave"). On "fix" the
      fix unit may edit those spec files, for that unit only; `protected_paths` from `flow.yaml` is never
      released.
    - Rejected: re-running only the failed tests of a red check. It needs the driver to read test names out
      of check output, which decision 46 removed. Flaky reds under load are answered by decision 55's
      `check.max_concurrent` instead.
    - Not done: a notification when a flow parks. Most of the run was waiting for the human, but that is a
      separate feature.
54. **`abandon <issue>` (2026-12-02).** A stopped flow nobody will resume stayed in `status` and the inbox
    for good. `abandon` moves its directory to `<flow home>/_abandoned/<repo>/`, under the flow's run lock.
    It moves and never deletes, takes only a stopped flow, and leaves the worktree and branch alone, since
    removing those is the human's call. A new `run` for the issue reuses that worktree and branch, so
    the output gives the `git worktree remove` and `git branch -D` commands for a fresh start.
    Abandon re-checks "stopped" under the run lock, so a resume cannot change the flow between the check and the move.
    *Amended by 76 (#1513): abandon takes any flow with no live driver.*
56. **Stored grants and merge-gate priority (2026-12-03, amends 50 and 55).** *Amends decisions 50 and 55 in
    the queue's ordering; their limits and fall-through rules stand.* A granted ticket is recorded as `granted`
    and is never revoked, so a running check is never demoted. Waiters are granted in the order (priority desc,
    file name), with FIFO among equal priority. Priority is `gate` (1) or `normal` (0). A waiter grants only
    itself, against its own recorded limit. Legacy tickets (neither `granted` nor `priority`) count as running if among the
    first N by name, N being the ticket's recorded limit, or the repo's resolved limit when it has none; a
    ticket with `priority` but no `granted` is waiting; that fallback is temporary, tracked in https://github.com/stephenkiers/claude-helpers/issues/626,
    and old-code processes may still over-start during rollout. Gates can starve ordinary checks; this is accepted.
    The lock order is merge lock, then check slot. Both wait lines end with a `behind <label> in <worktree>`
    clause when something is ahead. The "Interim risk" paragraph in ADR-0021 is replaced by its amendment.
    *Amended by #1131 (2026-12-15): inside each class the check queue orders by score (priority, carried card
    boosts, 35 points per 120 s waited), and any up-to-date poller grants head tickets; model-slot bands also
    become score ordering. See the ADR-0021 #1131 amendment.*
57. **Auto-resume and the answered heal are bounded, named cases in the stop table (2026-12-03).** A
    fleet is run as one epic (since removed in #787; see `docs/tower/USING.md`). Answers given in a fleet are rulings, and one matcher
    call may reuse a ruling for the same question in another ticket. `questions.epic_answers` sets this:
    `suggest` (the default, decision 58), `apply`, or `off`. A `risk` or `purpose` question is never answered this way.
    The sweep re-checks open cards only against rulings they have not seen, with at most eight matcher
    calls per supervisor pass. The supervisor resumes a `limit` stop after 15 minutes and a
    `merge-contended` stop after 2 minutes, once per stop and at most twice per ticket for each class. A
    failed matcher call is tried again after 60 seconds, at most 5 times for one state of the ledger. An
    answer in the human's own words is never applied to another question. It sends `answered` to a parked ticket whose
    questions are all answered after a 60 second grace period, at most twice per batch. A supervisor
    started by a human `resume` or `merge` lingers 30 seconds. None of these answers a card from anything
    but a ruling, merges, or edits a worktree. This is an addition to the stop table, made as named,
    bounded cases.

58. **The matcher suggests by default; overruling warns and re-opens nothing (2026-12-03, from the human).**
    Decision 48 keeps a model from answering judgment questions at `trust: low`, and no record amended it,
    so `questions.epic_answers` now defaults to `suggest`: the card is shown with the earlier answer on it.
    `apply` stays opt-in, and the trial is the evidence that would justify making it the default. Overruling
    an origin answer supersedes its ruling but changes no other ticket: it prints the tickets already
    answered from that ruling with their `overrule` commands, and the board marks such answers "based on a
    superseded ruling". Re-opening downstream answers was rejected: it would reverse answers silently in
    tickets that may be past that step.
    *Amended by 63: a consensus answer is never a fleet suggestion; it is answered autonomously and listed
    separately on the merge gate and the board with its own overrule line.*
59. **Fact questions are settled from sources, else a proposal card; the accepted shape goes into the
    plan (2026-12-02, from the human, ticket #613; numbered 53 on its branch).** Amends PLAN §6 rule 1
    (the old rule was "a fact is never asked"). Each choice:
    - Order: the repo first, then the ticket body and its comments, then the plan. Each answer cites its
      source (`repo`, `ticket_body`, `comment` or `plan`) and a quote; `verify_quote` checks the quote
      against that source, and a non-matching quote is not an answer. A scout answer with no source, or an
      unknown one, is not settled. A fact none of these settle is not a plain question: at `spec_tests`,
      `implement` and `fix` it becomes a proposal card.
    - Proposal card: a design decision defined nowhere is shown as a card with the options accept, accept
      with changes (needs text), and the third option, leave untested or revisit plan. The card is always
      shown as a card, at any trust level.
    - Third options: `leave_untested` at `spec_tests`; `revisit_plan` at `implement` and `fix`. Proposals
      apply to `spec_tests`, `implement` and `fix`. At the plan and review stages a fact stays a plain card
      (propose off; a non-goal of #613).
    - Proposer sourcing: a proposer part taken from the ticket or the plan must quote that source. A part
      whose quote does not match is downgraded to a guess.
    - Risk: every `spec_tests` card offering `leave_untested` is kind `risk`, including the degraded one.
    - Degraded and stops: `_propose` re-raises every stop from the proposer other than a runner stop
      (`if exc.cls != 'runner': raise`), and that stop still stops the flow. Only runner failures degrade to a
      labelled degraded card with a `proposal_failed` event. Failed proposals are not cached.
    - Accepted shapes: go into the plan's interfaces as a marked addendum, each item ending
      "(added at <stage>, question <id>)". The addendum is rendered for the test author, the implementer,
      the fixers, the reviewers and triage. Addendum keys are `stage:qid:digest:unit`, where `stage` is the
      stage that asked, `qid` is the question id, `digest` is the first 10 hex characters of the sha1 of the
      card's decision text (the question text for a fact card; "Proposed answer for: <question>" for a
      proposal card), and `unit` is the owning unit or empty for a card with no unit (the key then ends in
      `:`, e.g. `stage:qid:digest:`). A re-run replaces or removes a card's addendum by this key. On re-entry
      resolve drops under both forms, the plain question text and the "Proposed answer for:" form. A
      reworded question leaves its old addendum in place (a known limit).
    - Shorthand: `settled_from` names where a scout found a fact: `repo` (the code), `ticket_body`, `comment`
      or `plan`. With proposals on, a fact settled from the ticket body, a comment or the plan adds an
      addendum. So does a human accepting (accept, accept_changes or provide) a card that came from a fact.
      A re-run replaces the addendum by key, or removes it when the fact no longer amends. The reason: facts
      settled from the ticket body, a comment or the plan are not visible in the repo, and the test author
      sees only the plan interfaces, so they are copied there. A fact settled from the repo is already visible
      there, so it adds no addendum.
    - Ticket shapes: any field name, flag name or message wording the ticket spells out is copied word
      for word into `interfaces`, citing the ticket or comment. The plan synthesis and auditor prompts
      require this. The auditor reports a missing one as a `plan_gap`. Reason: the test author sees only
      `interfaces` and `test_spec`, so a shape left out there is never tested.
    - Events: `fact_settled`, `proposal_shown`, `proposal_failed`, `proposal_answered`.

60. **A turn-cap stop continues while it makes progress; a stronger model answers only a no-progress
    turn cap or a `partial` status (2026-12-03, #612; amends decisions 12 and 29; cites ADR-0004).**
    Decision 12 escalated once on any shortfall. ADR-0004's 2026-10-16 implementer amendment covers a
    single-unit implement/fix shortfall, is never automatic for multi-unit runs, and rests on the rationale
    that the task exceeds what Haiku can reliably do. It describes a dormant `/expert-flow` path: it would
    re-run that single unit once on Sonnet if turn exhaustion did not cause the failure. Its automatic path
    is dormant until a turns source exists. We read that rationale as meaning a stronger model answers a
    capability shortfall, not a lack of turns; this is decision 60's reading, not ADR text. Decision 60
    adopts that same cause-based logic for flow3's `heal.write_call`; it is decision 60's own extension,
    and ADR-0004 does not mandate it. `heal.write_call`
    now routes a shortfall by its cause:
    - A turn-cap stop that committed new in-bounds work continues on the same model, up to
      `SHORTFALL_CONTINUATIONS` (3), within `budget.hard_usd`.
    - Escalates to the stronger model at most once, only for a no-progress turn cap or a `partial`
      status; continuations after an escalation stay on that model.
    - If the continuations run out while each attempt is still making progress, the stage stops with
      `unit-shortfall` and does not escalate.
    - When every file in the unit is present (`heal.allowed_status`), the stage verifies instead of
      continuing: by `check`, or for spec tests by the confirm call (`CONFIRM_TURNS`, 12). The caller
      passes this as `done_when`, evaluated only after a turn cap and the commit, and it must not raise.
      A directory or glob entry never counts as present.
    - `blocked` is never retried (decision 40).

    Decision 29 is amended in one place: the fixer also gets continuations before its unfinished unit
    counts as done. Only after those are spent, and the one escalation where it applies (no progress or
    `partial`), do its findings stay open for the merge gate. If the continuations run out while each
    attempt still makes progress, the stage stops with `unit-shortfall` and does not escalate.

    Spec tests (`steps/spec_tests.py`): the test author is called once per file, progress is kept per file
    (`data.spec_tests.done`, each entry `confirmed`), and the confirm call checks each file is complete
    before the stage moves on. A spec row with no test_file goes to the first per-file author call only, so
    it is written once.

    Not done here: plan-time unit sizing (planning units small enough to finish in one call) is deferred
    to a follow-up issue. This decision changes only what happens when a unit runs out of turns.

61. **Plan questions get a rebuttal round between synthesis and resolution (2026-12-02, from the human).**
    Four answers to the design questions, then the human's direction on what a card shows. (a) Narrow:
    the round runs only on split questions, not on every question. (b) All-synthesis: it runs on every
    synthesis batch, not just the first. (c) Per-expert: each seated expert with a view on a split
    question gets one `plan_rebuttal` call covering all its split questions, not one call per question.
    (d) Before-resolve: the round runs before the resolver sees the question. The round itself: experts
    stay isolated in pass 1; whether a question is split is decided mechanically from the `expert_views`
    `favours` values (different option ids, or a value that matches no option); then one synthesis resume
    (`synthesis-panel`) takes the replies. Agreement never settles a question, and the resolver order and
    decision 48 are unchanged. Cost bound: at most `MAX_REBUTTAL_CALLS = (MAX_EXPERTS + 2) * MAX_QUESTION_ROUNDS`
    rebuttal calls per plan stage, and never on auditor questions. Visible: the plan step report has a
    "Rebuttal rounds" section (questions split and unanimous, calls made and skipped, turns, cost, who
    moved), and each round writes a journal line. Reuse: results are saved by question id and reused on
    re-entry, so a resumed stage does not repeat paid calls. The human's direction, binding on the card:
    each expert's own argument and its criticisms of the options it rejected are shown on the card, and the
    recommendation cites which of them it relied on. The driver derives hold/moved from the expert's favoured
    option before and after the round; the expert's own stance word is advisory. Auditor questions are
    excluded because the round is called only from the synthesis path (`_deliberate`), never from the audit
    path. Skips: an expert who is not in the plan roster is a skip, not a failed call, so it is not charged
    (before this change it was charged as "not answered"). A skip is one of the codes in `types.ABSENT_SKIPS`
    (`roster`, `cap`, `prompt`), and it is uncharged. Only a `FlowStop` with `resumable=True` is retried on
    resume, up to `MAX_RESUMABLE_ATTEMPTS` (2) counted attempts per expert per round. Every resumable stop of that
    expert's call counts, whether or not the call used any turns (a zero-turn stop is counted too, so it cannot
    repeat forever). Only a stop about the run is never counted: a usage limit or the budget (`RUN_LEVEL_CLASSES`).
    After the cap, and for any other stop, the expert is recorded as `call` (its call failed). The card
    maps each code to plain words through `types.absent_text`. A saved round that holds the old `skipped:`
    text is normalised to these codes on load. Pattern: blind-first, two-pass (ADR 0002).
    *Amended by 63: a unanimous panel may answer a plan question under a separate rule and opt-in.*

62. **An opt-in stance pass puts every seated expert's view on every open question (2026-12-05, #684).**
    Behind `questions.panel_stances` (default `false`, one bool for plan and review). With it off nothing
    changes: no call, no state key, no journal line. With it on, after synthesis (plan) or triage (review),
    each seated expert and Contrarian Carl is asked once per batch for a stance on every open question:
    `favours`, `why`, one criticism per rejected option, and an optional `needs_human` reason. The calls are
    isolated: the prompt holds no other expert's view, Carl included. Plan runs it as a "stances" mode of the
    rebuttal engine, saved in `d["stances"]`; review makes a thin resumable call saved in the round's own
    `current.stances`. One shared converter in `questions.py` (`stance_views`) turns the replies into views.
    One fingerprint (`_fingerprint`, which ignores `expert_views`) keys the saved stances. An expert that
    failed, or omitted a question, or named no option, is a typed absent view (`absent_reason`), never
    agreement and never an invented `favours`. On plan, `recommended` counts as one more party in split
    detection, so a panel that agrees against the recommendation opens a rebuttal round, which then sees only
    the live views (the absent ones are put back on the card afterwards); on review, a panel against
    `recommended` is flagged on the card and in the journal and nothing else changes. Decision 61 stands:
    agreement among stances never settles a question, and unanimous and unchecked questions still go to
    `questions.resolve`. `needs_human` is display only (the card line and a journal line each time it fires);
    it never sets `must_ask`. Review gets stances only, with no rebuttal round (a follow-up issue, filed with this PR). Cost: one call
    per seat and Carl per batch, bounded by the roster, counted apart from `MAX_REBUTTAL_CALLS`; turns and
    cost are journaled and shown in the "Stance pass" report section. Second-order cost: with stances on, more
    questions split, and a split calls every answering seat in the rebuttal round, so that round is larger
    than before.
    Amended after review (2026-12-06): the stance prompts (plan and review) no longer show `recommended`. A
    view whose expert gave no stance is `no_stance`; `absent` keeps its old meaning (missed the rebuttal round,
    earlier view and `favours` stand), so a stance expert who misses the rebuttal round still counts and is not
    shown as giving no stance. A question with no live stance view falls back to the views it has with the flag
    off, and the fallback is journaled. A repair of a stance card re-attaches the stance views and checks them
    against the repaired options. Review seats leave out Code Rot Cody and the Consistency Checker, and review
    prompts carry each finding's detail, suggestion and verifier status and evidence, with the seat's own
    findings as its own advice. The resumable-retry policy is shared (`scripts/flow3/retry.py`). Merge order
    with #680: #680 lands first. Review stances are keyed by finding id; #680 merges cards, so whichever of the
    two lands second re-keys the stance views by card id, and `_reason`/`_dissent` read `live_views`. No
    merged-card stance test is added here, because merged cards do not exist on this branch.
    *Amended by 63: a unanimous panel may answer a plan question under a separate rule and opt-in (consensus
    is an independent rule that runs before the human, using the stance views as its input).*
    *Amended by 73: review now has a rebuttal round, behind the same flag, for split needs-you questions only.*

63. **Panel consensus answers a plan question (2026-12-06, from the human; the driver's rule and listing #693).**
    When a panel unanimously favours one option, with Contrarian Carl included, and the mechanically checked conditions below all hold, the
    panel answers under a separate opt-in (`questions.consensus: apply`, plan only; default `show` marks
    agreement but does not answer). The rule: all live stance views favour one option X;
    `recommended == X`; the card carries no driver `panel` (no rebuttal round ran); 3+ live views with Carl;
    no live view criticises X; no view marks `needs_human`. Denominator (D4): live views only; `recommended`
    is never counted; a `no_stance` view is shown separately ("Panel agrees N/N, K gave no stance").
    Trust source (D2): a mechanically checked, unanimous, Carl-included panel, independent of `questions.trust`
    and listed at the merge gate and epic board with an overrule command (the existing generic one; lane B
    unchanged). Config boundary (D7): fallback to in-repo `.claude/flow.yaml`, which could opt itself into apply
    (doctor names the path). Trial log (D9): every eligible card's decision row gets `consensus_pick` (option
    id or null) and `consensus_voters` (list of names), whether the panel agrees or not. Fingerprint (D10):
    plan uses a stance-only fingerprint (question text, option id/label/consequence) to detect stale saved stances;
    the shared rebuttal-round fingerprint is unchanged. Residual: correlated injection via planted question text
    is mitigated by the kind allow-list (architecture/behaviour/detail only) and reversibility (explicit true),
    with every answer listed at merge (a human backstop). Follow-ups (D12-D13, out of scope): review apply
    (#706, after #691/#680), grouping cards for fast approval (#708, done), fallback trust widening (#709, including a
    runtime check of a branch-local `.claude/flow.yaml`), `cli.py` `_apply_set` support (#707).
    *Amendment (2026-12-06, from the #693 review; unattended run, recommended options taken):*
    - The guards trust fields the synthesis call declares about its own question: `kind`, `reversible` and the paths
      it names are model-declared. A planted or mis-framed question can be framed so all of them pass, and the
      stance views read the same framing, so their agreement is correlated with it. The merge-gate and board listing
      is the backstop for that residual. The per-option `reversible: false` rule in the plan was dropped: the schema
      carries `reversible` on the question only, so the per-option check could never fire.
    - Overrules key on (flow, question id), not on the batch, because `overrule` takes only the question id. A
      question overruled in a flow is never answered by the panel again in that flow; the gate and the board hide
      overruled answers. When the decision log cannot be read, resolve fails closed (shows the agreements, applies
      none) and the gate and board show a note.
    - Trial data: rows recorded before this amendment are anchored (the marker always showed beside a Recommendation
      naming the same option). From here, 1 in 8 questions is held out (no marker, by hash of flow and question id,
      as Precedent Pat does) and every decision row records `consensus_shown`. `apply` is justified when, on the
      held-out rows, the human picks the panel's option at least 95% of the time over at least 40 agreeing questions,
      with no overrule of an applied answer that changed the shipped behaviour.
    - Fixed in #708: a `recommended_differs` split row now logs the panel's unanimous pick in `consensus_pick`
      (it used to log null), together with `consensus_split`.
    - `panel_decided` should become a field of #694's structured gate summary, not a separate text section.
    - `consensus_seats` and the review-stage marker read the review stance views, so #680's re-keying must cover them.
    - The stance fingerprint now normalises whitespace and case in each consequence, so stances saved before this
      change are re-asked once; a re-ask caused only by a changed consequence is journaled.
    *Amendment (2026-12, #708):*
    - Grouped approval exists: `approve-panel` answers every open card the panel agreed on (or all but those named
      after `except`). Grouped answers are the human's, with `answered_in_group: true`, not `consensus`.
    - Held-out cards are never grouped, and cards stay in place, so the `apply` evidence is still the held-out rows
      only and the threshold is unchanged.
    - `apply` evidence wording: an agreeing question is a row with a non-null `consensus_pick` and a null or missing
      `consensus_split`. A split row with a non-null `consensus_pick` does not count (rows before #708 never had a
      pick on a split).
    - `answered_in_group` is diagnostic: it lets the trial compare grouped and single agreement on shown rows.
    Cross-references: 48, 58, 61, 62.
    *Amendment (2026-12-06, #709; from the human)*: resolves D7. The in-repo fallback is clamped in
    `repoconfig.load` (option 1, chosen over a base-ref comparison, a doctor failure, and a base-ref read). When
    `config_source(repo_root)` is `in_repo`, trust-widening keys are reset to safe values and the ignored ones are
    recorded. The fallback is read from `repo_root` (context.py:39), not the ticket worktree, so the real paths
    are a foreign branch checked out at `repo_root` and a merged ticket carrying its own `flow.yaml` edit. The second is
    closed at its source by always protecting `.claude/flow.yaml` (`work.protected_paths`). The loud WARNs are in
    `doctor` and at run start (`run` and `fleet start`), per the human's direction. Key table (TRUST_WIDENING):
    `questions.trust` → low; `questions.epic_answers` apply → suggest; `questions.confirm_plan` → true;
    `questions.consensus` → show; `comments.trust_org_members` → false; `budget.soft_usd` and `budget.hard_usd`
    capped at the defaults. Still open, filed as follow-ups: command keys and `protected_paths` still read from
    the in-repo file (#729); the doctor re-check on resume (#741); config audit in the flow record (#734); and the
    RepoConfig consensus invariant (#738).

65. **The plan panel gets its experts back (2026-12-03, from the human, after ten audits of v3 runs).** The
    audits found one pattern: experts raised the right things and the plan buried them (questions settled
    silently, advice turned into a non-goal, findings deferred and never filed). What changed in the plan
    stage: (a) `plan_router` is replaced by `plan_selector`, which states the ticket's impact first and
    seats every expert with a strong voice, with no instruction to prefer fewer; floor three, ceiling
    seven domain experts, Nick and Carl outside the count; the seating and each reason are saved and
    shown. (b) Contrarian Carl has a real seat again: one `plan_carl` call on opus after the others, with
    all of their advice. (c) The seed principle `P-smallest-change` is replaced by `P-sibling-fix`:
    "Fix the same bug in a sibling in the same change. Anything wider is a question for the human.
    Experts never decide scope themselves." Existing principles files are not rewritten. (d) Each finding
    wider than the ticket is a driver-built card (fix here, file it, leave it) that nothing but the human
    may answer; "file it" makes the driver file the issue at once. (e) Cards say who backs the
    recommendation and who is against it, computed from the experts' favoured options. (f) "Who advised,
    and why", "Decided without you" and "Worth a look" are always written above the cards and in the step
    record; the driver itself lists any expert question the synthesis neither asked nor settled, with no
    extra model call. (g) A plan with no question for the human still stops once and asks whether to
    continue (`questions.confirm_plan`, default true; single-ticket flow, a fleet may group these later).
    Not restored yet, said plainly: Nick gets the in-flight snapshot but not his three Haiku scouts;
    Precedent Pat is not wired in (cards still show earlier decisions from the decision log); the review
    stage is unchanged and is the next change (the four always-run reviewers, Carl after, the second
    pass, and no silent deferrals). Cost: one more opus call per plan and up to four more expert calls.
    *Amended by 72: the three Haiku scouts are restored, which closes the "not restored yet" line about Nick's scouts above.*

66. **The review gets its always-run reviewers, Carl and honest deferrals back (2026-12-03, from the human).**
    The second half of decision 65. (a) Code Rot Cody, the Consistency Checker, Security Sage and North Star
    Nick get a full reviewer call in every first round; the two the index marks haiku run on a new role
    `reviewer_mech`. Nick gets the in-flight snapshot. (b) Contrarian Carl runs after the others
    (`review_carl`, opus, the same tier as the plan's `plan_carl`: one rule for Carl in both stages, since he
    makes one judgment call per stage), sees their findings, adds his own and disputes
    the ones he thinks are wrong. The verifier is the second pass and rules on his findings too. (c) No
    silent deferral: every deferred or untriaged finding is a driver-built card (fix, file it, leave) that
    only the human answers, except kind `non_goal`. "File it" files the issue through the same code the plan
    stage uses. Cap of eight cards a round, worst first, the rest marked as not asked. (d) The fixer prompts
    no longer say "smallest change": fix in full, and fix the same mistake in a sibling place in the same
    files. (e) The PR text is told the counts across all rounds, is forbidden to claim nothing remains, and
    the driver appends its own list of every finding the change does not fix. Known gaps: a re-ship does
    not rewrite the body of a pull request that already exists; a small follow-up round keeps only Sage,
    Nick and Carl. (The third gap, an unchecked `non_goal` label, is closed by decision 67.) Cost: three more reviewer calls and one Carl call per first
    round, and more cards.
67. **The driver checks the two labels that let a finding skip the human (2026-12-03).** (a) Review: the
    triage sees the plan's non-goals numbered (`N1`, `N2`, ...) and a `non_goal` deferral must give that
    number in `non_goal`. `_check_non_goals` accepts it only when the number is in the plan and puts the
    non-goal's own words in the reason; otherwise the item becomes `not_worth_it` and gets a card. (b) Plan:
    a `settled` entry with basis `principle` must name, in `evidence`, the id of a principle in the
    principles file. One that does not is listed under Worth a look, so the human sees it before the work
    starts. Both checks are plain Python. Known gap: the driver checks that the label points at something
    real, not that the non-goal or principle truly covers the finding; the quoted words are there so the
    human can judge that.

68. **A card carries an `impact` line: why the answer matters (2026-12-05, from the human; #676).** Every
    card-writing prompt asks for `impact`, one sentence in business terms on what the human gains or risks
    depending on the answer, not what the code does. `build_card` copies it, the markdown card shows it as
    "Why it matters", the rebuttal round may rewrite it (`_MODEL_FIELDS`), and a repair reply that leaves it
    out keeps the original's. The driver-built spec-test card carries a fixed impact line. It is optional:
    `card_missing` does not require it yet, so a card without it is still shown. For readers that show one
    impact line (Tower), `questions.card_impact` falls back to the card's `risk`, then its `outcome`, and
    labels the source; the markdown card shows only a real `impact`, since it already shows risk and outcome.
    Per-option business impact and merging overlapping cards are #639, not this decision.

69. **Review cards merge overlaps and explain the recommendation (2026-12-05; unattended; #639).** At review, cards
    that raise the same gap become one card with a `covers` list, and one answer applies to all of them. A
    matcher call proposes the groups. The driver accepts a group only when the findings share kind, options,
    recommended option and files, and never merges CRITICAL or security findings. A reply of `split` re-asks
    each finding. Merged cards are never auto-answered and get one ledger row per card. Each option may carry
    an `impact` line. Review cards carry `recommendation_reason` with the strongest dissent, or "No expert
    disagreed with this." Identical "What we decided before" rows collapse to one line with a count, and a
    risk shared by several cards in a batch is shown once. The round records `cards_before_merge` and
    `cards_after_merge`. The claim "never merges a distinct decision" is mitigated, not proven: the structural
    check, the per-finding titles on the card, `split`, and the no-auto-answer rule are the guards. The
    finding-level "same thing" key is not built here; #667 is where a shared helper should go.

70. **Options name the tickets they affect (2026-12-05; unattended; #679).** An option may carry `affects`, the other
    tickets it would change, shown as `Affects #N: how`. The sibling set (fleet, depends-on, open issues and PRs)
    is saved in flow data, computed once per flow and never refreshed. The open list comes from a new
    `Provider.list_open`, not `in-flight-snapshot.py --bodies-out`: the script reads the wrong repo, ignores the
    provider and the fake-gh seam, and the bodies file is about 28k unread tokens. Only the first synthesis prompt
    gets the block (the auditor is a possible follow-up). `filter_affects` runs in `_card_option`, fails closed, and
    `resolve` journals the drops once per card. The guarantee is membership only: the ticket is in the saved set and
    is not this one, not that it is relevant. A malformed `affects` entry is a schema mismatch, so it is resumed
    once and then stops the step. `_prompt_question` is left unchanged because it feeds only the scout, proposer
    and resolver prompts, not the inbox or batch file (a deviation from the issue text). `merge_question` is also
    unchanged; review cards never carry `affects` (`review.py` copies only id, label, consequence, impact and
    needs_text before the card is built), merged or not. Close that gap when review gets a sibling block. Tower rendering is left to lane B.
71. **One merge line (2026-12-03, #608 PR4; amends ADR-0021 and decision 20's flow3 lock; restates decision 56's lock order).**
    The merge queue, flow3 and the direct route (`/merge-and-cleanup`) take one ticketed line per repo, under
    `<git-common-dir>/merge-queue` (`tickets/` and `merge.lock`), implemented once in `scripts/workflow/merge_line.py`.
    flow3's private `~/.claude/flow3/<repo>/merge.lock` is removed. This amends decision 20. Lock order is merge
    line, then check slot, as decision 56 states; checks run inside the line use gate priority. Two human decisions,
    recorded as given: (a) **no holder limit.** The 30 min deadline covers waiting for the line only; the check, gh
    and command timeouts and the 1800 s check-slot fail-open bound the holder. (b) **base-verified under the literal
    rule.** After a confirmed flow3 merge with `_base_moved` false, flow3 writes `base-verified/<new main sha>` for
    both merge methods. It means flow3's full check passed on the branch tip that merged, and it trusts that nothing
    else moved main between the merge and the fetch. Harden it later if a problem is seen. Evidence is one private
    repo. Required before merge: spec-blind tests and an adversary pass (not yet done as of this entry). ADR-0021's 2026-12-03
    amendment has the details (re-entry env, D4 refusal, mixed-version window).

72. **North Star scouts are back in the plan and the review, with a reuse key and fail-open handling (2026-12-09, #782; closes the scouts line of decision 65).**
    - Three Haiku scouts (`north_star_scout`, one per lens: `adrs`, `docs`, `in-flight`) run before Nick in the plan,
      and again in the review when needed. Each returns the sources it read, related entries with quotes, and what it
      could not read. The driver verifies each quote against its source and drops any that do not match.
    - Blind is not empty. A lens whose scout could not be used is blind, with its reason. A scout that ran and found
      nothing is empty. Blind lenses go under Worth a look in the plan.
    - Reuse key. Review reuses the scouts while the merge-base (`git merge-base origin/<base> HEAD`) and the plan
      fingerprint are unchanged. The fingerprint is of the stored final plan (`flow data('plan')['plan']`, never the
      synthesis), so answered plan-interface addenda count as a change. A rerun saves the new base sha and plan hash
      before the scouts are called, and shows Nick what changed per lens. This is a reuse rule, not a freshness guarantee
      against main: before review the merge-base moves mainly through `heal.sync_base` after a red check.
    - The open issues and pull requests list is timestamped (`Open issues and pull requests as of <made_at> UTC`) and
      refreshed when it is more than an hour old.
    - Fail open. A scout failure does not stop the plan or the review; its lens is blind and the flow goes on. A
      resumable stop is re-raised, so the stage can be resumed rather than silently swallowed. In review a blind lens is
      retried, and after two failed attempts (`NORTH_STAR_REVIEW_ATTEMPTS`) it is raised at the merge gate under
      "North Star lenses Nick could not read".
    - Review gets the scouts' quotes only, without the `touches` commentary.

73. **Review gets a rebuttal round for split questions (2026-12-09, #691).** The review stage's counterpart to
    decision 61's plan round, and the rule that decision 62 left for a follow-up. (a) It runs only when
    `questions.panel_stances` is on (decision 62), and only after the stance pass. (b) It covers only
    `needs_you` questions whose live stance views are split: `questions.stance_split` is true when
    `live_views(q)` has two or more views and they favour two or more option ids, or one favours a value
    that is not an option. (c) The recommendation is not a party to the review split. Unlike plan (decision 62),
    a panel against `recommended` does not open a round. (d) An expert may withdraw: a `favours` of `''`
    becomes `no_stance` with `absent_reason: 'withdrawn'` (`types.ABSENT_WITHDRAWN`, not a skip code), and the
    withdrawal is journaled and reported. (e) Split cards are not merged and are not consensus-eligible.
    Decision 63 (consensus) reads plan only, so a review split card never gets `consensus_pick`; this is the gap
    #706 (consensus apply at review) must close. (f) One round, with no call cap beyond one call per seat per review
    round. Decision 61's `MAX_REBUTTAL_CALLS` does not apply here; a call cap for review is #724. (g) Views that
    stay with the card are `hold`, `moved`, `absent`, or a withdrawal. `questions.reattach_stance_views` keeps those
    on a panel card, with `origin` and `needs_human` carried over. (h) The driver builds the card's reasoning:
    `review._panel_reason` relies on one backing view (a hold or moved view favouring the recommendation, else any
    live view favouring it). If none backs it, the reasoning gives triage's reason and cites one opposing view's
    criticism of the option it criticised, or that view's argument. The strongest opposing view goes to `dissent`.
    If every expert who gave a view withdrew, it cites a withdrawn expert's argument with option ''. The other
    experts appear in the card's expert list. The card needs a non-empty outcome, `why_this`, `relied_on`, and `would_change_if`, and
    `dissent` and `open_point` when `hold`/`moved` views favour two or more options. The journal and report
    ("Round N: rebuttal") record the counts, moves and withdrawals.

74. **A dead driver's protected edits are refused by --commit, whatever the status (2026-12-10, from the human; direction r0-10).**
    Protected files (the spec tests and `protected_paths`) are normally marked in the commit prompt, never blocked. The
    exception: a dead driver's agent may have written them without the check, so a `--commit` that would commit them is
    refused, and the files are listed. The refusal applies when the flow was running, when `--commit` stopped an agent
    of a dead driver, or while the `dead_driver_edits` marker is set. The marker is set by any resume that finds the flow
    running (the run lock is held, so the driver is dead). A plain resume stops no agents, so the marker is what keeps
    the refusal in force after that resume has moved the flow to stopped. It is cleared once the tree is clean. The
    refusal says how to keep the files (commit them by hand) or discard them (revert them). A merge-stage command of a
    dead driver is refused, not killed (it may be merging the PR), and the PR state is read again after any stop.

75. **Parent answers reach split children through a local split record and a rulings group (2026-12-17, #1144).**
    When a plan is split, the parent's answers seed each child. The split writes a local record,
    `<tickets dir>/splits/<parent>.json` (`split_record.py`), that lists the children, the decided text, the
    inherited rulings and the directions. Each child's plan stage seeds its own answer list from that record, so a
    child starts with the parent's answers already in place and does not ask them again. The record and the rulings
    are written after every child is filed and linked, not before, and are retried when the parent is resumed; a
    child should not be run until the parent stops with `split`. A child whose record is not there yet inherits
    nothing, and that is not cached, so a later run looks again.
    The same rulings (not the gap answers, which are about one ticket each) are also written to the split group's
    ledger by `epic_rulings.backfill`. The group is the parent's own live epic group when one owns the parent, else
    `epic-<parent>`. Backfill skips any flow, question, answer and answer text that is already active, so a resumed
    split does not write them twice.
    The epic matcher reads those rulings like any group ruling. Under `questions.epic_answers: suggest` (the default)
    a matching parent answer shows as a suggestion on a child's card; under `apply` it can answer a child question
    of the same kind, but never a `risk` or `purpose` question. Split siblings share one rulings group, so an answer
    given in one child can be offered in another. Decisions 57 and 58 are otherwise unchanged; the overrule warning
    names the sibling tickets (decision 58).
    Once Start on the parent's card has made the parent an epic (#1145), Tower's sweep re-checks split siblings
    against new rulings like any other epic group. Nested parts (a part split again) keep the outer epic's rulings
    group, found by following split parents up to the outermost live epic that owns them. That group's member list
    (`epic_rulings.group_doc`) holds every unfinished split part at any depth, so the sweep, the sibling list and the
    overrule warning see them.
    Dependency lines: both providers now read `Depends on` and `Blocked by` through `provider.dependency_numbers`,
    which skips fenced code and accepts only issue references after the keyword. A line that mixes in other text
    is not a dependency.

76. **Only two ways forward: pause or abandon (#1513, from the human; amends decision 54).** Decision 54 let
    `abandon` take only a stopped flow. Now "putting away" is the same thing as running `abandon`, and it takes any
    flow with no live driver: a stopped flow, a question, a merge gate or a dead driver. `abandon` shows what is
    dropped before it moves anything. A flow that was not stopped needs `--yes` when not at a terminal, and
    `--drop-steps` can only be run by the person. Leftover agents are stopped. Pausing stops a flow so it does no
    further work and keeps it to come back to later. Abandon is the other way: the flow's record is moved, not
    deleted, and the ticket is not relaunched. The worktree, branch and pull request are left in place (see
    "Abandon" in the front door and USING.md): the human chose to keep them when asked (U10-Q1), so a new run
    starts on the abandoned work. `abandon` closes the issue only when asked to: a yes at its terminal prompt, the
    `--close-issue` flag, or the unticked "Also close issue" box in Tower (the human chose "Ask in Tower too"). Both
    name the tickets that closing would let start. A failed close leaves the flow put away and is reported.

## Spend (notional USD, real model calls)

| What | Cost |
|---|---|
| Unit 0 probes (14 haiku calls) | 0.01 |
| Unit 11 sandbox flows (8 flows, 5 finished, 3 abandoned early runs) | 1.22 |
| Unit 11 hand-fed `why` probes (3 resolver or scout calls) | under 0.01 |

These are the figures the binary reports per call. The orchestrating session and the agents that
wrote the code are not in this table.
