# Using Flow v3

Flow v3 takes a ticket through worktree, plan, spec tests, implement, review, fix, ship, the merge gate and
merge, using headless `claude -p`. It stops only when it needs you. This page is the operator's guide. The
design lives in `PLAN.md` and `INTERFACES.md`.

Run everything as `python3 -m scripts.flow3 <command>` from the claude-helpers checkout, or through the
`/flow3` slash command from any project. State lives under `$FLOW3_HOME` (default `~/.claude/flow3`).

## First time in a repo

```
python3 -m scripts.flow3 init --repo-root <project>
python3 -m scripts.flow3 doctor --repo-root <project>
python3 -m scripts.flow3 principles init --repo-root <project>
```

Nothing has to be checked into the project or added to its `.gitignore`. `init` writes the repo config to
`~/.claude/claude-helpers/<owner>.<name>.flow.yaml` (`--set KEY=VALUE` overrides a field, `--force` rewrites,
`--in-repo` writes `.claude/flow.yaml` in the project instead, for a config you want to share). When both
exist, the file outside the repo wins whole; the two are never merged. `principles init` writes
`~/.claude/claude-helpers/<owner>.<name>.principles.md` the same way (`--in-repo` writes the path `principles:`
names, and a principles file in the repo wins). `$FLOW3_CONFIG_HOME` moves the directory. `doctor` proves the
config parses and the install works in a fresh checkout of the base; `run` refuses until it has passed. It
does not run the checks: the base is assumed green. `doctor --checks` also runs them on the untouched base,
and `check.base: true` in `flow.yaml` runs the fast check on the base at the start of every ticket. The full
check runs at the merge gate. `principles init` asks for a goal and themes and writes
the starter principles the experts read.

**Throwaway folders and leftovers.** flow3's temporary folders (merge, doctor, tests-command and main-check runs) carry
an owner lock. Each `doctor` run, and each `run`, `start` or `resume`, removes the ones whose owner has died, together
with their worktree registration. An orphaned install or check command gets its check timeout and is then stopped, but
only when flow3 can fully re-verify it as the process it recorded; otherwise it is left alone and a warning is printed.
A command is covered by a placeholder from just before it starts until it is recorded, so a folder whose owner dies in
that gap is still kept; the placeholder lapses after the command's timeout plus 60 seconds.
Unmarked folders left by older versions are listed on every sweep and `doctor` run (count, total size, oldest age) and
are deleted once untouched for 7 days. Every flow3 temp folder in the current temp directory is checked, whichever repo made it. Folders under a different `TMPDIR` are found only if this repo has a worktree registered inside them.
For those folders outside the current temp directory, the 7-day deletion does not apply while they hold user work. Such a folder is kept and warned about, not deleted, when a worktree registered in it is locked (git's own `initializing` lock from an interrupted `git worktree add` does not count), has uncommitted or untracked changes (checked even when `status.showUntrackedFiles` is off), or cannot be checked. A folder that holds entries flow3 does not make is kept the same way. A folder whose checkout is already gone is deleted, and its stale registration is pruned. A folder whose setup probe fails, or whose worktree listing fails during a sweep, is kept and reported. The warning names the remedy: unlock or commit the work first, or delete the folder by hand.

The principles files can also be links into a private profile repo (`profile setup`, `profile check`).
`profile add` writes a principle only after the human has accepted it, and nothing is added without that.

**Recommended check shape.** Keep `check.fast` (run mid-flow, at implement, fix and ship) to static checks
(lint, types), let `check.tests` run the ticket's own test files, and let `check.full` run the whole suite once,
at the merge gate:

```yaml
check:
  fast: "just lint && just typecheck"   # static only
  tests: "pytest -q {files}"            # the ticket's own tests
  full: "just check"                    # the whole suite, at merge
```

`init` proposes this shape when it can: a `justfile` with `lint` and `typecheck` recipes gives
`just lint && just typecheck` (a `check-minimum` recipe still wins), `package.json` scripts `lint` and `typecheck`
give `npm run lint && npm run typecheck`, and a `Makefile` `lint` target gives `make lint`. With nothing static
to find, `fast` equals `full` and the file's comments state the shape. `doctor` prints `note check.fast ... looks
like it runs a test suite` when `check.fast` differs from `check.full` but names a test runner or a target that
conventionally runs tests (`pytest`, `npm test`, `go test`, `make test`, `just check`, `tests/run_all.py`, ...);
when the two are the same command it prints only the existing same-command note.

`check.full` runs the whole suite once, and it runs when you choose merge, after the gate, not before it. So the gate
screen does not show the suite-scan result. The result appears in the merge step record and in Tower's flow detail.
The suite's output usually names the test files it ran. When the ticket's own test files are named there, the result
reads `seen`. When a green full suite is readable and names no test files at all, the result reads `assumed passed`: the
suite is supposed to run every test in it, so a green run is taken to include the ticket's tests. Its tooltip says the
test passed but its name was not explicitly seen. Its hint says that printing test file names in the suite's output
lets the flow confirm them. When the output is empty, unreadable or too long to scan, the result reads
`could not be checked`, with the reason in its tooltip and a hint that the flow could not read the output. When other
test files are named but this ticket's are not, the result is `missing` and the warning stays. A `missing` warning
does not stop the merge; it tells you the output shows the suite ran something else.

When every test in a ticket test file was skipped (seen in the output of pytest or Vitest, at ship or in the full
suite), the result reads `skipped` and names the file. It is a warning only and does not stop the merge. The gate's
ticket-tests row names such files too. Output that does not say which tests were skipped cannot show this.

Two keys shape how the implement stage and the cards behave:

```yaml
check:
  fast: just check-minimum
  tests: pytest {files}     # runs named test files; {files} becomes absolute, shell-quoted paths
questions:
  trust: low                # low (default) | normal
  epic_answers: suggest     # suggest (default) | apply | off: see Linked tickets
  file_signoff: true        # true (default) | false: see Issues waiting for your yes
  confirm_plan: true        # true (default) | false
  panel_stances: false      # false (default) | true: see Questions
  consensus: show           # show (default) | apply: see Questions
  stakes: low               # low (default) | off (quoted or not): see Questions
```

`check.tests` may also be a mapping, for a repo with tests in more than one language:

```yaml
check:
  tests:
    "*.ts": "npm test -- {files}"
    "*.tsx": "npm test -- {files}"
    "*.rs": "cd crate && cargo test -- {names}"
```

The first pattern that matches a spec test file gives the command that runs it. The `{files}` placeholder becomes the
file paths (absolute, shell-quoted), and `{names}` becomes the files' names without the extension (for a runner such
as cargo that selects tests by name). For Rust unit tests inside `src`, a name filter selects tests: `cargo test --
{names}` runs only tests matching those names. For integration tests in `tests/*.rs`, use `--test {names}` to select
the test binary. A filter that matches nothing exits green (so a spec test the filter misses looks like it passed).
**Important: a catch-all pattern (`*`) matches every file, so the fit check never stops a spec test of another kind;
use specific patterns like `*.ts` / `*.tsx` instead.** You do not have to edit the file by hand: `python3 -m
scripts.flow3 tests-command '*.rs' 'cd crate && cargo test -- {names}' --repo-root <project>` adds the entry first,
keeps a one-command `check.tests` as the `*` entry, leaves the rest of the file alone and keeps an existing doctor
pass. When the flow.yaml is a committed `.claude/flow.yaml` in the repo, `tests-command` edits it in place and leaves
the working tree dirty; commit the change. When a ticket plans a spec test file that no pattern matches, the flow
stops before any test is written and prints that command with the pattern filled in; save the command and resume. `tests-command` then runs the repo's install command (if set) and then the saved tests command, once, on a clean base, filled in with one existing base file that matches the pattern (the first one in git's order); it never runs `check.fast` or `check.full`. If no base file matches the pattern, the tests command is skipped and the output says it was NOT run and not validated; the save still succeeds and the exit code is 0. It exits 1 if a run fails. A pass shows only that the command starts on that file and the base is green; it does not prove the command selects your spec tests. The command stays saved either way. `--no-check` skips that run. With
the one-command form the driver cannot make that comparison, so a ticket in a second language is only caught later,
when the judge reports that the tests could not be run. Known limits: a name filter that matches no test still exits
green in cargo, so a Rust spec test file that is not wired into the crate with a `mod` line reads as passing; and the
saved command is not run by `doctor` until you run `doctor --checks` (`tests-command` itself runs it once, as described above).

`check.tests` lets the driver run the ticket's own tests alone and know by exit code whether they are
red. **A ticket with test files stops as `config` when `check.tests` is not set**, and the stop prints the
`tests-command` line to save; `doctor` prints `WARN tests: check.tests is not set` with the same command, without
failing. The ticket's own tests are the spec test files plus every test case file the flow added or changed since the
base; helpers, fixtures, `conftest.py` and runners do not count. They run on their own after the last implement unit
and once per fix attempt, and each result is recorded for the git tree it ran on. The driver also journals any of the
ticket's Python test files that pytest's discovery rules would never collect, so a test the full suite skips is seen;
that is a report, not a stop, and test files in other languages are recorded as not checked.

**After upgrading (#1164).** Before, a repo without `check.tests` had the fast check stand in for the ticket's tests.
Now a flow already running in such a repo stops the next time it reaches implement or fix, if the ticket has test
files. To continue, save the command the stop prints, for example `python3 -m scripts.flow3 tests-command '*.py'
'pytest -q {files}' --repo-root <project>`, then `python3 -m scripts.flow3 resume <issue>`. No finished work is lost.

`doctor` also warns when
check.tests is unset and check.fast does not look like it runs tests (`WARN tests: check.fast ... does not look like it
runs tests`), since then no check before the merge gate runs any tests. `doctor --checks` runs each distinct `check.tests` command once, with
`{files}` and `{names}` blank, in steps named `tests`, `tests-2`, and so on, but only under `doctor --checks`, the same flag as the other check runs; without it `doctor` prints
a skip note (no warning) and the command is not run. When it runs, a red suite is a doctor failure, and a program
that does not exist shows up as exit 127. The `{files}` placeholder is already substituted shell-quoted, so do not
put quotes around it, and do not place it inside any quoted span or next to a quote. Quotes around or inside the
placeholder (`pytest "{files}"`, `sh -c "pytest {files}"`) are a config error: the file fails to parse and doctor
reports it. A pipe, `;` or `&&` in the
template can hide the test command's exit code, so avoid them; `doctor` warns on each. At `questions.trust: low` a
principle or a step's recommendation never answers a judgment question: you get a card, with the principle
named and shown as the recommendation. Expect more cards than before. Facts are still settled for you, in this
order: the repo, then the ticket and its comments, then the plan. A fact none of those settle becomes a
proposal card, which is always shown, at any trust level. Its options are accept, accept with changes, and
leave untested (at spec tests) or revisit plan (at implement and fix). The driver's own bookkeeping is still never shown. Set `normal` once you trust the answers it would have
taken. When a spec test turned out to be wrong and the judge corrected it, the journal carries a judge note
with the verdict and the edit; a correction that would weaken the test is a card instead. That judge edit is
exempt from `questions.trust`: at `low` a non-weakening correction is still applied unattended, on the judge's
self-report `edit_weakens: false`.

`check.collect` is optional. It is a command with a `{files}` placeholder, which the collection check runs once per
test file the flow added, from the worktree root. `{files}` becomes one absolute, shell-quoted path, so do not quote
it. Exit 0 means the full suite runs that file. Exits 1 to 125, and 128, mean it does not. A timeout, a missing program (126 or
127), or a command killed by a signal (any exit above 128, such as 137) means the check could not tell. A command that can fail for its own reasons should exit 126 in that case, so the result reads as could not tell. Without the
key the result is `not checked`, never `collected`. For a runner that globs only top-level `tests/test_*.py`, use this
YAML single-quoted value:

```yaml
check:
  collect: 'for f in tests/test_*.py; do [ "$f" -ef {files} ] && exit 0; done; exit 1'
```

Do not use `pytest --collect-only {files}` as the check: a runner given a path explicitly usually collects it anyway,
so the check would pass for files the suite never runs. Ship runs `check.collect` on the ticket's test files and it
only informs: the result is shown, and it never blocks a merge.

The judge may name which spec test files its verdict is about; only files that are spec test files count, and a
verdict naming none of them is about all of them. A judge round is spent once its action has committed, and at
most two are spent between human answers. A human answer resets the count. If the stage stops at that cap, resuming
the flow also starts a fresh budget instead of re-raising the same stop. The fast check runs
only once the ticket's tests are green, so its red (lint or types) goes straight to the code fixer. If an answered
"apply" card cannot land its edit, the stage stops, the edit is recorded as not applied and the card is not asked again.

`questions.trust` takes `low` (the default) or `normal`. `doctor` prints `note questions.trust is low (default)`
when the key is unset or set to `low`, or `note questions.trust is normal` when it is set to `normal`. At `normal` a principle or
the step's recommendation answers a judgment question, as PLAN.md section 6 describes.

`questions.confirm_plan` takes `true` (the default) or `false`. At `true` a plan that needed no answer from you
still stops once and asks whether the work should start; answer `plan-confirm: continue`, or say what to change
in your own words and the plan is revised and shown again. Set it with `init --set questions.confirm_plan=false`.

`plan.split_over_units` takes a whole number, 5 by default; `0` turns it off. When a valid plan has more units than
this, the synthesis proposes a split into smaller tickets and a card asks `split` or `continue`, before the
`plan-confirm` card. At `split` the flow files each part as a new ticket, links it as a sub-issue of the original, and
writes a `Depends on:` line for each part it must follow; then the flow stops, and you start the parts from the parent's card on the Board (Start queues every open part).
At `continue` the flow goes on as one ticket and does not offer the split again. If the synthesis cannot propose a
split that passes the check (every unit in one part, no part over the limit, dependencies in order), no card is
shown: the journal says why and the flow goes on as one ticket.

```yaml
plan:
  split_over_units: 5       # 5 (default) | 0 (off)
```

### Split tickets

The split option's consequence says it: the tickets carry your earlier answers, and you may get one round of
questions about gaps before they are filed.

**What a child body contains.** Each part's body is its own piece of the work, followed by the heading
`## Already decided (do not ask again)`, which lists all of the parent's settled answers and directions (the same in
every part), plus any gap answers asked about that part only. The body also has Work, Tests, Interfaces, a list of the
sibling tickets, and Goal sections. The body carries a `Depends on:` line only when the part must follow another part.

**The readiness round.** After you choose `split` and before the first ticket is filed, the flow shows the composed
ticket texts to a fresh check session that looks for gaps: a question a part cannot start without. Each gap becomes a
card with id `split-ready-<ticket>-<n>`, under the waiting tag `split_ready`. Your answers are folded into the affected
bodies, for one round only; there is no second check. If the check fails or returns output it cannot use, the tickets
are filed anyway, and the journal and the stop reason record that the tickets were not checked.

**Parent answers in child runs.** The parent's answers seed each child. The split writes a local record,
`splits/<parent>.json` under the tickets directory, that lists the children, the decided text, the inherited rulings
and the directions. Each child's plan stage seeds its answer list from that record, so the child does not ask again
what you already answered; the qa rows for them read `source: parent`, `by: you, on #<parent>`. Risk and purpose
answers are carried only to the same question.
The record and the rulings are written after all the tickets are filed and linked, not before, and are retried when
the parent is resumed. So do not run a child until the parent stops with `split`. A child planned before its record
exists inherits nothing, and that is not remembered, so it looks again on its next run.
The same rulings also go to the split group's ledger: the parent's own epic group when a live epic owns the parent,
otherwise `epic-<parent>`. A resumed split does not write them twice. The matcher reads them like any group ruling, so
they can be suggested on a child's card, or, with `questions.epic_answers: apply`, answer a child question of the same
kind. Siblings share that group. Once Start on the parent's card has made the parent an epic, Tower's sweep re-checks split siblings like any other epic group. When another live epic requires the parent, the group is the outermost such epic's, and its members include the parts at any depth (finished ones left out), so its sweep re-checks them too.
See PROGRESS.md decision 75, which also says how this relates to decisions 57 and 58.

**The edited-section card.** When an inherited answer section is edited by hand before the child plan runs, the card
(waiting tag `inherit_edit`, card id `plan-inherit-edit`) asks you to confirm it, with the options `edited` or `saved`.

**Reading a split from Tower.** The flow detail carries `split_children`, the list of children (always present, empty
when there are none), and `split_complete`, which is `true` or `false` once a split was chosen and `null` when none was.

**Dependency lines.** A `Depends on` or `Blocked by` line counts only when it is followed by issue references and
nothing else, for example `Depends on: #12, #14`. It is read outside code fences only. Any other text on the line
means it is not a dependency. Both providers read these lines the same way.

`questions.panel_stances` takes `false` (the default) or `true`. At `true`, after the plan is written and after the
review is triaged, each seated expert and Contrarian Carl gives its own stance on every open question, so a card
shows one view per expert (an expert that gave none is shown as giving no stance, with the reason). The experts
are not shown the recommendation. A question on which no expert gave a usable stance keeps the views it would
have with the flag off, and the journal says so. In review, Code Rot Cody and the Consistency Checker give no
stance. On a plan, a question where the stances differ, or none favours the recommendation, goes to the rebuttal round as before; with `questions.consensus: show`,
a card with panel agreement shows "Panel agrees N/N[, K gave no stance]" but the question still goes to the human.
A `needs_human` reason an expert gives is shown on the card and written to the journal. It costs one call per seated expert plus Carl per batch, and the rebuttal round gets larger
because a split now calls every expert that gave a stance. In review, each seat that holds a live view on any split question gets one
`review_rebuttal` call per review round, covering all of that seat's split questions: each expert holds, moves, or withdraws after reading the others.
That adds at most one call per seat per review round, on top of the stance calls. Plan turns and cost are in the plan report's "Stance pass"
section; review turns and cost are in the review report's "Round N: stance pass" and "Round N: rebuttal" sections; both are also journaled. Set it with `init --set questions.panel_stances=true`.

`questions.consensus` takes `show` (the default) or `apply` (plan only). At `show`, when every live stance view
favours one option, Contrarian Carl is included, and no view marks it as needing human review, the card carries a
marker ("Panel agrees 3/3") but the question still goes to you. One question in eight (picked by a hash of the flow
and question id) gets no marker, so the trial log can compare your answers with and without it; the decision row's
`consensus_shown` says which. The marker shows on plan and review cards; only plan answers are applied (review apply is
#706).

When an open card is eligible for the group (marked (shown, not held out, not a split), not overruled, not excluded because earlier overrules could not be read, and not merged), `show` opens questions.md with a count line: "<N> the panel agreed on, <M> need you."
When two or more agreeing cards are open, they are listed at the top under "The panel agreed on these", and the reply
`approve-panel` records the panel's pick on each as your answer (source human, `answered_in_group: true`). `approve-panel
except Q3` leaves Q3 open (ids ignore case). An id that is not an open question makes the group approve nothing, and the
reply says which id. A `Q3: b` line answers Q3 your way. Held-out, split, overruled, merged, and cards whose earlier overrules could not be read are never included,
and mixing the token with free text does not apply it. The group line is exactly `approve-panel` or `approve-panel except <id> ...`;
anything else (`approve panel`, words after the ids) is read as ordinary words. Your words are never cut or dropped from what is read.
When a reply mentions the token but the group was not applied, a card showing the panel's agreement takes the panel's pick
only from your own `<id>: <option id>` line (reading your words can still choose a different option). Grouped approval works at both plan and review for those cards. A decision row's `consensus_split` gives the split reason; a `recommended_differs` split now logs the panel's
unanimous pick in `consensus_pick`. At `apply`, the panel answers the question
directly and skips the card, with the answer listed at the merge gate under "Decided by the panel" and on the epic
board; the answer source is `consensus` and can be overruled with the same command as an epic answer. Apply requires
`questions.panel_stances: true` and is checked when the config is parsed. How to turn on `apply` depends on what config the repo already has. If it has no customised config in either place (no hand-edited `.claude/flow.yaml` and no outside file), run `init --set questions.panel_stances=true --set questions.consensus=apply` (add any other `--set` keys you need); `apply` without `panel_stances` is refused and nothing is written. `init` writes a fresh file from detection, and an outside file wins over `.claude/flow.yaml`, so do not use `init` when either file is customised: protected_paths, budget, models and merge hooks you set there would be silently dropped (with `--force`, the same happens to an existing outside file). If the outside file `<config home>/<owner>.<name>.flow.yaml` already exists, edit it by hand. If it does not exist but `.claude/flow.yaml` is customised, copy `.claude/flow.yaml` to the outside path first, then delete every key you do not want to grant (everything in the outside file takes effect, including the command keys), then set `questions.panel_stances: true` and `questions.consensus: apply` under the `questions` key. The merge gate shows each panel answer with its voters and an `overrule` command naming the other options. An
overrule is keyed on the flow and question id, so the panel never answers that question again in the flow; an
overruled answer drops off the gate and the board. If the decision log cannot be read, the gate and the board say so,
and the panel's agreements are shown, not applied. Trust-widening keys take effect only from the outside file
`<config home>/<owner>.<name>.flow.yaml`. These keys are `questions.trust`, `questions.epic_answers`, `questions.file_signoff`,
`questions.confirm_plan`, `questions.consensus`, `comments.trust_org_members`, `budget.soft_usd` and
`budget.hard_usd`. An in-repo `.claude/flow.yaml` (on a branch you check out, or one a ticket merged) is
reset to the safe value for each of them: trust goes to `low`, `epic_answers` `apply` becomes `suggest`
(`off` stays), `confirm_plan` and `file_signoff` are forced on, `consensus` goes to `show`, `trust_org_members` to `false`, and
the budgets are capped at the defaults. `doctor`, `run` and `resume` print a `WARN` naming each key
that was ignored. To move a key, copy `.claude/flow.yaml` to the outside path, then delete every key you do not want to grant: everything in the outside file takes effect, including the ignored keys listed here and the command keys. The outside file replaces the in-repo one entirely, and `init` writes a fresh file from detection (with or without `--force`), so copying keeps your edits and `init` does not. Agents can never
edit `.claude/flow.yaml` or the principles file in a ticket. Command keys from an in-repo file still run as
written; that gap is open (#729).

`questions.stakes` takes `low` (the default) or `off` (#1118); an unquoted `off`, which YAML reads as false, means
`off` too. At `low`, a review question can be settled without a card, but only when two things hold (#1117):

- It is eligible: every finding behind it is low or nit severity (a `minor` finding counts as low), names a file
  this ticket changes, and is not security-flagged, and the question is not a `risk` or `purpose` question.
  Security, risk and purpose questions are never low stakes, and a question with no finding behind it is never
  low stakes.
- The Triage Chief cited a basis for the recommendation and the driver checked it: an answer you gave earlier
  (never one the driver, a principle, the panel or a reuse gave), a project or personal principle by its id (never
  a seed principle), or a quote of 1 to 20 lines that is in a named file as it was at the merge base (a pattern
  that predates this ticket). Severity alone settles nothing: an eligible question with no checked basis is asked.

The driver then takes the recommended option and records it as its own answer, with the basis as its reason. Every
answer settled this way is listed at the merge gate with its basis, where you can overrule it. `off` sends every
such question to you. The key does not widen trust (an in-repo file can only make it stricter), so it is read
from either file.

Above the cards of a plan you always see who advised and why, what was decided without you, and what is worth a
look. A finding wider than the ticket comes as its own card only when the plan recommends fixing it here. The card has
the five choices in "When a filed issue runs"; if you choose to file it, the driver files the issue and the plan record
carries its number. Choosing to start it now warns when the issue is about files this plan also changes. A finding the
plan recommends filing raises no card and is not filed yet: it goes on the list in "Issues waiting for your yes" (or,
when an open issue already tracks it, is noted there). One it recommends leaving is left. The plan record's "Found
beyond the ticket" section says which happened to each. The starter principles no longer
include "smallest change that meets the ticket". A repository whose principles file was written before
2026-12-03 still has `P-smallest-change` in it: replace it by hand with `P-sibling-fix` ("Fix the same bug in a
sibling in the same change. Anything wider is a question for the human. Experts never decide scope themselves.").
`doctor` warns (it does not fail) while the retired `P-smallest-change` is still in either principles file.

Model overrides: `models.reviewer` does not reach the reviewers the index marks haiku. Those run on the
`reviewer_mech` role, so change them with `models.reviewer_mech` (or `models: {"*": ...}`).

The fast check runs once after the last unit of implement and once after the fixes, not after every unit;
`check.per_unit: true` in `flow.yaml` brings the per-unit run back, which is only worth it when the fast check
is cheap. When the flow has spec tests, `check.per_unit` does nothing before the last unit, because a red there
could be a spec test waiting for a later unit. A check is never run twice on the same tree: a result, green
or red, is reused, and the journal says
which tree it was keyed on. A pass of the full check (`check.full`) on a tree also counts as a pass of the fast check
on that tree, and the journal names the full command; a fast pass never counts for the full check, and a full red
says nothing about fast. The one exception is a fresh red, which is run once more before a fixer is paid
for, to catch a flaky test; `check.confirm_red: false` turns that off. Resuming a stopped flow forgets its red
results, so whatever you changed by hand is measured again.
`check.confirm_red` defaults to `auto`: that re-run happens only when the red output names no failed test, lint finding or type error (a crash, an unexplained exit, a timeout); `true` always re-runs, `false` never does.
When the red was not re-run (skipped, or reused from an earlier run) and a fixer round then commits nothing, the tree is unchanged, so the check is run
fresh once instead of reusing the red: a pass there is recorded as a flaky test (`check-flaky`) and the flow goes on,
and a second failure is reused by any later round on the same tree.

**Keeping a small ticket cheap.** The costly things in a run are the checks and the review, so the driver
sizes both to the change:

- Make `check.fast` a lint and type check with no tests in it, and set `check.tests`. The ticket's
  own tests run alone after implement and again after every round of review fixes, by exit code, and the
  whole suite runs once, in the full check before the merge gate. A fast check that also runs tests pays for
  the same tests several times. A red in the spec tests after a fix gets one fixer round, then stops the flow.
- A ticket whose first review reads 300 changed lines or fewer gets the light path (#945): a smaller
  review (the lenses that always run, plus the three lenses the scouts found most for, then Contrarian Carl
  after them), one review round, one fix round that is not reviewed again (its check still runs), then ship.
  What the scouts found for the lenses left out still becomes findings, and the verifier still checks every
  finding, so nothing a scout saw is dropped. The decision is made once, from the first round's diff, and
  recorded on that round, so a resume never recomputes it. The review record says the ticket took the light
  path and what was skipped. A send-back from the merge gate works as on any other ticket. The 300-line limit
  is `LIGHT_DIFF_LINES` in `scripts/flow3/config.py`; it is not a repo setting.
- Within one review round, findings that name the same file and the same defect are merged into one before
  the verifier runs (`scripts/flow3/finding_dedupe.py`, #1053): the first keeps its id, lists the others in
  `merged` and takes the worst severity, and the merge gate shows it once as `(also r1-7, r1-9)`. A critical or
  security finding merges only with an exact copy. The round record keeps `dedupe` with the `raw` and
  `distinct` counts.
- Any other ticket gets at most three review rounds. The last review round is followed by a fix round that
  is not reviewed again (its check still runs), so every doing-it finding gets a fixer before the merge gate.
- A follow-up review round on a small diff (the fixes from the round before) runs Security Sage and North
  Star Nick, then Contrarian Carl, with no new scout sweep. Nick is briefed by three North Star scouts, one per
  lens (`adrs`, `docs`, `in-flight`). Before the plan, a scout that could not be used is shown as
  `NORTH STAR BLIND: <lens> scout could not be used (<reason>)` and listed under Worth a look. "Blind" is not
  "empty": a scout that ran and found nothing says so. Review reuses the scouts unless the merge-base or the
  stored plan has changed; if they have, Nick is shown what changed. A lens that still cannot be read after two
  attempts appears in the merge gate section "North Star lenses Nick could not read". The open issues and pull
  requests list is dated, and refreshed when it is over an hour old.
- When the plan synthesis asks questions, it also returns the plan it would write if every question got its
  recommended option. If you choose the recommended option on every card, with no words of your own and no
  new direction, that draft is the plan and the synthesis is not called a second time. Any other answer goes
  back to the synthesis as before.

The lenses that always run in a first review round are Code Rot Cody, the Consistency Checker, Security Sage
and North Star Nick. Contrarian Carl runs after them in every round, reads what they found, adds what they
missed and disputes what he thinks is wrong; his reason is shown beside the finding.

**Where review findings go.** The Triage Chief marks each finding with a scope: `own_change` (this change
caused it), `required` (the ticket cannot be done without it) or `beyond` (a real problem outside this
ticket), and says whether fixing it would widen the pull request. The driver then decides, not the model:

- Own-change and required findings are fixed in this pull request, and so is a high or critical finding that is
  not beyond the ticket, and a low-severity fix inside files the pull request already changes that does not widen
  it. A finding beyond the ticket is never fixed for its severity alone.
- A high or critical finding beyond the ticket (or one of unknown severity) gets no card and is not filed yet: it goes
  on the list in "Issues waiting for your yes". Before listing it, the driver searches every open issue: first for an exact match (an issue this flow
  already filed in any round, or an open issue whose follow-up marker has the same key, made from the finding's
  file and title), then for a likely match (an open issue whose title shares enough words with the finding's title, with a bonus
  when it names the finding's file, and which a small model call then says is the same problem; an unsure answer counts
  as not the same). On either match nothing new is filed; a note that the problem came up again is added to the matched
  issue, which needs no yes. The record says `matched` or `likely`. Titles that looked close but were not the same
  problem are shown beside the finding. A filed issue ends with a follow-up marker (the flow, the pull request, the severity, the files and
  the key). Each high or critical finding waiting for your yes, filed, matched or not filed raises an ALERT: it is listed at the top of
  `status`, of the inbox and of the merge gate ("ALERTS: high/critical findings filed as follow-up issues"), with
  the issue it went to. A filing that fails keeps a draft in the flow's `followups/` folder and is alerted as
  NOT FILED; the flow does not stop.
- A medium or low finding beyond the ticket, or a low one that would widen the pull request, goes on the repo's
  low-severity tracker issue ("Low-severity review follow-ups"), with no card and no alert. The tracker is one
  standing issue per repo: a checklist, one line per finding (its title, file, flow and pull request), each line
  keyed by the finding's file and title, so the same finding raised again by any flow adds nothing, even after
  its line is ticked. Creating the tracker needs your yes, as one item
  on the sign-off list that holds the lines; adding lines to a tracker that exists does not. Its number is kept in
  `<config home>/<owner>.<name>.low-tracker.json`, and adds are serialised by a lock beside it. Tick or delete
  lines on a low-hanging-fruit day. A finding already tracked exactly as an open follow-up issue is not added,
  and its reason names that issue. The merge gate's deferred list shows "added to the low-severity tracker #N"
  or "already on the low-severity tracker #N". When the tracker cannot be updated (the provider fails, the body
  would grow past 60,000 characters, or the edit does not read back after one retry), the failure is journalled
  and those findings become cards as before; the flow does not stop.
- A security finding beyond the ticket (a security lens, flag or category) of any severity on a repository that is
  not private (public, of unknown visibility, or with no remote) is never filed, since an issue would publish an unfixed vulnerability. It is
  put to you as a card instead, recommending you fix it in this pull request; the other options are "File it
  privately later" (listed at the merge gate as yours to report privately) and "Leave as-is". This card is
  never merged with another, never settled on low stakes and never answered by reuse. On a private repository a
  security finding is filed like any other high one.
- A deferred finding the triage gave no scope gets one from the driver when it names a file: `beyond` when every
  file it names is outside the files this pull request changes, `own_change` otherwise. With no merge base the
  pull request's files are not known, so inference fails closed: the finding is `own_change` and fixed here,
  never filed. Each inferred scope is marked, and the merge gate lists them under "Scope inferred by the driver"
  so you can check the guesses. A deferred finding that names no file becomes a card as before. A plan non-goal
  stays deferred as before.

When you choose to file on a deferral card, the same search runs first, and a card that says it
duplicates another ("Duplicate of r0-1", "File it together with r0-5") is recorded against that card's issue
when it is filed, so no second issue is filed. A filed body has each finding id replaced by its issue number
(`#N`), or marked "(not filed)", and carries the same follow-up marker. The merge gate's deferred list shows
"filed as #N" or "already tracked as #N".

Beyond-ticket high and critical findings are not fixed here, and the alert is how you hear about them (#1117). Since
#1290 they are not filed without you either.

Each such card has the five choices in "When a filed issue runs". A card that covers several findings files each one
and says how many issues that is. A round asks at most eight of these, worst first; any
beyond that are listed at the merge gate as deferred and not asked. The pull request body ends with a list,
written by the driver from its records, of every review finding the change does not fix. A pull request that
already exists keeps its old body when the flow ships again.

A review finding that names some of the flow's own spec tests raises no card: its fix unit may edit those spec
test files (with any source files it names), and they are protected again as soon as the unit ends. Once the
fixer is done, each released spec file is compared with its content at the unit's start. If a test was removed
or renamed, an assertion was dropped or a test is newly skipped, the file is put back (the unit's other edits are
kept) and the finding reaches the merge gate open, with the reason "spec test edit reverted". The fix record
and the merge gate name the spec files a fixer did edit this way. A path listed under `protected_paths` in
`flow.yaml` is never released.

You can also approve an edit to one of the flow's own spec tests by answering a fixer's question (#624). The option
says in plain words that it lets the fixer edit that protected test, and such a question is always yours: no
principle, default, panel or earlier answer can settle it. The file is released to the unit that asked, until it
ends (a park keeps it), and to a second attempt at the same finding. You may answer in your own words: flow3
reads whether they approve the edit, and if it cannot tell it asks once, "May the fixer edit <file> to <change>?". An
answer that is still unclear counts as no. After the fixer, the edit is compared with what you approved. A check you
agreed to drop stays dropped; an edit that drops one you did not mention is put back, the unit's other edits are
kept, and the finding reaches the merge gate open with the reason. The merge gate lists each such edit with the
question it came from and what you approved.

`check.max_concurrent: <n>` in `flow.yaml` limits how many checks of this repo run at once on this machine.
Many sessions in different worktrees can each start a check that is itself parallel, and several at once make
timing tests fail. Every check waits for a turn: the queue is per repo, shared by all of its worktrees, and waiters are
granted in grant order (class, then score). Time spent waiting does not count against `check.timeout_secs` or the reported duration. Installs and
format runs are not queued. A repo that sets no limit anywhere runs one check at a time (limit 1). The same limit
applies to the checks that `/shipit`, `checks validate` and the other `/expert-flow` tools run, and to the local
merge queue's gate steps. A check typed directly into a shell is not queued, unless the repo's own recipe calls
`python3 ~/.claude/scripts/check-queue.py run -- <command>`. `python3 ~/.claude/scripts/check-queue.py status`
shows what is running and waiting, with each repo's label (`--all` for every repo). A running check shows `running`
in the first column; waiters show `waiting #N` in grant order; a gate step's label ends with `gate`.

`check-queue.py run --priority gate -- <command>` queues a check with merge-gate priority, so it is granted ahead of
ordinary (`normal`) waiters. Priority orders the waiting line only: a running check is never demoted, and a grant, once
given, is never revoked.

Inside a class (gate, normal, low) waiters are ordered by score, highest first (#1131). A flow3 check of a ticket
(its checks, heals and merge-gate commands) carries the ticket's score: its effective priority, plus the boosts its last
answered card had when you answered it (age, quick return, kind, broken merge; see the inbox score), plus 35 points for
every 120 s it has waited, with no cap. The priority is re-read from the ticket registry every 5 s while the check waits,
so a priority change shows within one refresh. A check with no ticket (`/shipit`, `checks validate`, the merge queue's
gate steps) counts as priority 30 plus its wait. Equal scores go to the earlier arrival. Waiting always adds points, so
a low check is never passed for ever; the bound and a worked example are in ADR-0021's #1131 amendment. `status` prints
` score N` after each waiting check's label. Each grant is logged as a `granted` event in the queue's `events.jsonl`, with
the waited seconds, the score parts and the runner-up, so the wait rate can be measured later.

`python3 ~/.claude/scripts/check-queue.py move <ticket-file> --to front|up|down` moves one waiting check. The ticket
file name is the `[<file>]` that `status` prints after the label. It runs under the queue lock, refuses a ticket that is
gone, already running, or an old-format ticket (exit 2 with one line), and writes only the optional `band` and `order`
fields; `priority` and `score` are never changed, and a moved ticket is marked `moved` in `status`. Only the moved check
changes place: since unmoved checks sort by score, which changes as they wait, the move also pins the checks of its band
ahead of it (they get `band` and `order` and show as `moved` too). Moved and pinned checks stay first in their band; later
checks sort by score behind them. Moving a check past a gate check puts it in the gate band, and past the last gate check
out of it. `--enqueued T` guards against a reused file name; without it the time is read from the ticket. Each move is logged
as a `moved` event (with a `pinned` list), and the queue also logs a `done` event with `ran_secs` and `at` when a check finishes.

The limit is the first of these that is set:

1. `CLAUDE_CHECK_MAX_CONCURRENT` in the environment.
2. `check.max_concurrent` in the repo's `flow.yaml`.
3. The per-repo file `<config home>/<owner>.<name>.repo.json`. Its content is `{"check": {"max_concurrent": 2}}`. The
   config home is `$FLOW3_CONFIG_HOME`, else `claude-helpers` beside `$FLOW3_HOME` (that is, `$FLOW3_HOME/../claude-helpers`,
   used when `FLOW3_HOME` is set), else `~/.claude/claude-helpers`.
4. 1.

The check-queue state directory (`check-queue/` under the config home, or `$CLAUDE_CHECK_QUEUE_DIR` when set) follows the
same config home. So a shell whose `FLOW3_HOME` has a parent other than `~/.claude` (and that sets neither `FLOW3_CONFIG_HOME` nor,
for the queue directory, `CLAUDE_CHECK_QUEUE_DIR`) gets a different queue directory and a different per-repo file
location from a shell that does not. Waiters already in the old directory at upgrade are not seen
by the new one and fail open.

Short checks have their own lane (#983): a static fast check (one that runs no test suite) and a ticket's own
spec-test runs wait in a separate queue of the same repo, with its own limit, so they never wait behind a suite run.
The full check, a fast check that runs a test suite, and every check from outside flow3 stay in the main lane. The
short lane's limit is `CLAUDE_CHECK_MAX_CONCURRENT_SHORT`, else `check.max_concurrent_short: <n>` in `flow.yaml`, else 2.
When the main limit is 0, short checks are unqueued too, and `doctor` notes a `check.max_concurrent_short` that then has
no effect. A check that already holds a turn of the repo in either lane runs a nested check at once in the other, so
the two lanes cannot deadlock. `status` heads each queue with its lane; tickets and queue events record `lane`.

If `flow.yaml` and the file both set a value and they disagree, `flow.yaml` wins, and `doctor` prints a note saying so.
`doctor` also prints the effective limit and where it came from. An explicit `--max` or caller-supplied limit is recorded
on the ticket as 'override'.

`python3 ~/.claude/scripts/check-queue.py limit` with no N prints `limit <N> (from <source>)`. `limit N` writes the
per-repo file and prints the path and the effective limit. `limit 0` writes the opt-out. A bad N, a repo with no
`origin` remote, or an unparseable existing file exits 2 with one line on stderr. The file is keyed by the `origin`
remote. A repo with no `origin` remote has no per-repo file, so `limit N` exits 2 there, and the limit comes from
`CLAUDE_CHECK_MAX_CONCURRENT` or `flow.yaml`, else the default 1.

Opt out with `CLAUDE_CHECK_MAX_CONCURRENT=0` or a 0 in the per-repo file: checks then run without a turn.

A source that cannot be used (an environment value that is not a whole number, an unparseable `flow.yaml` or file, a
bad value) prints one line to stderr, and the next source in the list applies. The check never fails because of it.

The limit is read when a check joins the queue, and the ticket keeps that limit (recorded with its source in
the state directory) until the check runs. A change to a setting applies to checks that start after it, not to
checks already waiting.

Environment overrides: `CLAUDE_CHECK_MAX_CONCURRENT` sets the limit, `CLAUDE_CHECK_QUEUE_MAX_WAIT` sets the ceiling
(default 3600s; the merge gate uses its own 1800s), `CLAUDE_CHECK_QUEUE_DIR` sets the state directory. Waits print to
stderr (`check queue: waiting, position N (limit M)`). When another check is ahead, the line ends with
`, behind <label> in <worktree>`, naming that check. The merge gate's wait line reads
`merge gate: waiting for a check-queue turn, position N (limit M)` and ends with the same `behind` clause. Waits fail open after the ceiling. The queue logs `wait` and
`max-wait` events to `events.jsonl` in its state directory.

If the repo has a commit hook that checks formatting, set `format: <command>` in `flow.yaml`: the driver
runs it before each commit it makes. If the hook also validates code (typecheck, tests), set `commit_hooks: false`: spec
tests are written before the implementation and cannot pass such a hook. Only the driver's commits skip it.

### When a filed issue runs

Every card that offers to file an issue asks when it should run (#1290):

| Choice | Option id | What happens |
|---|---|---|
| Fix it here | `fix` | It is fixed in this ticket; nothing is filed. |
| File it and start now | `file_start` | The issue is filed and queued in Tower. |
| File it, blocked by this ticket | `file_blocked` | The issue is filed and queued in Tower, and waits until this ticket's work is merged (closing it unmerged does not release it unless `deps.strict_closed: false`). |
| File it for later | `file_it` | The issue is filed. Nothing is queued. |
| Leave it | `leave` or `leave_it` | Nothing is filed; the record keeps the finding. |

- **Start now only queues.** flow3 never launches a second flow itself. Tower starts the ticket when a slot is free. If
  Tower is not running, the result says so, and the ticket starts when you start Tower.
- **A finding in this ticket's own change is never offered "start now"**, because the code it is about is not on the
  default branch yet. The must-do card does not offer it either.
- **An issue that already exists is used, not filed twice.** The choice then applies to that issue. If it is already
  queued, "blocked" adds this ticket to what it already waits for. If that would make a loop, or the issue is already
  running or done, it is not blocked and the result says "could not be blocked" and why. An exact match (the finding's
  own key) is queued as chosen. When there is no exact match and the issue was found by its title only, or only because
  the card says it duplicates another finding, nothing is filed or queued, and the result names the issue and says
  "not queued". Check the issue and, if it is the same problem, queue it in Tower. An item on the "Issues waiting for
  your yes" list that already showed the match is queued as chosen.
- **Titles that look alike** but were not judged the same problem are named, so you can check.
- **A crash or a resume never files twice.** The driver saves what it is about to do, looks for the issue by its marker
  when it comes back, and queues it once.

The must-do card, which asks about items still open before a ticket ships, has one more choice:
**Do this first, then rebase** (`do_first`). Use it when part of the work must merge in its own pull request before this
ticket does, such as a migration.

- flow3 files one issue for just those items and queues it in Tower to start now. Add a reason that names an issue
  (`#N`) to use that one instead.
- This ticket stops with class `dependency` until that issue is closed by a merge. Tower then resumes it. Without
  Tower, resume it yourself.
- Before it ships, flow3 merges the updated base into this ticket's branch. It is a merge and not a true rebase; with
  a squash merge the pull request's diff is the same.
- If the issue was closed with no merge to show for it, the card comes back. Pick the choice again and name the issue
  to accept it.
- flow3 refuses an issue that already waits on this ticket, because neither could ever finish.

The card recommends this choice when an item, or a fixer that got stuck on it, says the work needs its own pull
request.

### Issues waiting for your yes

flow3 files, starts and queues nothing you have not said yes to (#1290). An issue it would have filed alone (a finding
the plan or a review recommends filing with no card, an answer settled without you, or a new low-severity tracker) goes
on one list for the flow. It never stops the flow in the middle. You are asked once, at the merge decision, or when the
flow stops early.

Each item has an id (`f1`), a title, the reason, any look-alike titles, and up to four choices: `now`, `blocked`,
`later` and `leave`. One is marked as recommended; none is chosen for you.

```
signoff <issue>                              show the list
signoff <issue> --followup f1=later          answer one (repeatable; the rest keep waiting)
signoff <issue> --followups recommended      take the recommended choice for every one not named
signoff <issue> --followups leave            file none of the ones not named
```

`merge --merge` takes the same two flags. `signoff` never resumes the flow. The merge gate, `status`, the inbox and
Tower show the list, and `merge --merge` and `abandon` are refused while an item has no choice. A choice is saved before
anything is filed. If filing fails, the merge does not go ahead, the item shows the error, and you can try again or
leave it. If a listed finding is fixed after all, it drops off the list.

Notes on issues that already exist, and lines added to an existing low-severity tracker, need no yes.

`questions.file_signoff: false` turns the list off: flow3 then files those findings by itself, as before, for later, and
says so in the record. Items already on a list are still asked. The setting counts only in the outside file
(`init --set questions.file_signoff=false`); an in-repo `.claude/flow.yaml` cannot turn it off.

## One ticket

```
run <issue> --repo-root <project> [--title TEXT] [--priority N] [--detach]
priority <issue> <n> [--repo-root <project> | --repo R]
wait <issue> [--timeout SECONDS] [--grace SECONDS] [--json] [--repo-root <project>]
```

`--detach` creates the flow, starts a background driver and returns at once. Without it the driver runs in
the foreground and prints each stage. `resume <issue>` (or `resume <repo> <issue>`) continues a flow that was
interrupted. A flow holds a lock, so two drivers never run the same flow. A resume you start counts as your answer
for the inbox's quick-return bonus; `resume --auto` (what Tower's own heals use) does not.

A ticket's priority is a whole number 0-100; higher runs first. Input may also be one of `urgent`, `high`,
`normal` or `low` in any case (stored as 100, 65, 30 and 10; only numbers are stored, and old word rows are
still read). `run --priority N` sets it before the flow starts; a new flow without it gets 30, and an existing
ticket keeps its stored number. `priority <issue> <n>` only sets the number and never starts a flow; it
prints the repo key it wrote to and the ticket's state, and exits 1 when there is no ticket or flow for the
issue. A change takes effect at the next step Tower starts; a driver already running keeps its launch value,
except in the check queue and the model-slot queue, where a waiting call re-reads it from the registry every 5 s.

Model calls of all flow3 processes on the machine share `$FLOW3_SLOTS` slots, and a free slot goes to the waiter
with the highest score (#1131), the same score the check queue uses: the ticket's effective priority, plus the boosts
its last answered card had when you answered it, plus 35 points for every 120 s waited, with no cap. A carried quick
return means that card arrived within a minute of your previous answer to the ticket (+30; a smaller bonus up to ten
minutes): the ticket keeps that bonus while it runs, until its next card arrives. A call with no ticket
counts as `$FLOW3_PRIORITY` (30 when unset) plus its wait. Ordering is per process, which is per ticket: a ticket's
parallel calls all carry its score and are not ordered among themselves. Each waiter file under
`<flow home>/slots/waiters/` keeps the legacy band word in `priority` (so an older runner still orders it by band) and
adds a `score` record; a reader maps a file with no `score` from its word (urgent 100, high 65, normal 30, low 10). If
an old and a new waiter ever each defer to the other, a slot that stays free for 2 s goes to whichever waiter polls
it, so neither can stall. The slot cap itself is enforced by file locks and never exceeded. Each grant appends a
`granted` line to `<flow home>/slots/events.jsonl` (waited seconds, score parts, other waiters, runner-up, and
`forced` when the 2 s guard took the slot). There is no wait ceiling here, unlike the check queue's 3600 s: a waiter
whose base score is D points below a newer one passes it after about D × 120/35 s more waiting (342 s for priority 0
against 100, 787 s against a priority-100 broken-merge stop answered quickly).

`wait` blocks until no driver holds the flow's run lock and its state has settled (stopped, waiting, merge-gate,
done or died). A freshly launched detached driver that has not yet taken the lock counts as holding it, for a
short grace period. It also returns once
the timeout passes, and then prints `FLOW running`. It prints `FLOW <verdict>` as its first
line: `stopped`, `waiting` (a question or direction is needed), `merge-gate`, `done`, `died` (the driver is gone
without finishing), or `running` (the timeout passed and the flow is still moving; a heartbeat line follows). `wait`
exits 0 for every verdict, so callers must read the first line. The driver keeps `<flow home>/watch.json`, the last
activity time of every flow, and `wait` reads it to tell a live driver from a dead one.

When more than one repo has the same issue number, add `--repo <name>`.

**The worktree stage** creates the ticket's branch from the base and runs the repo's install command. The driver commits only
the dependency manifests and lockfiles that the install rewrites (e.g., `package-lock.json`, `Cargo.lock`, `uv.lock`,
`poetry.lock` and their manifest counterparts), so a rewritten lockfile is visible in history. Any other files the install
changed are left uncommitted for a person to judge. When a check runs and makes changes, it reverts them all (including any hand edits
made during the check) and saves a copy, since a check must not change the tree. The worktree is never left dirty between steps.

The plan is made from the issue's body and its comments. The body is the ticket. Comments are shown to the
planners as comments, each with its author and date, and the planners decide which ones change the work. A
project member is the repo's owner or a collaborator (organisation members too only when flow.yaml sets
`comments.trust_org_members: true`); a comment from anyone else is treated as information only, which is an
instruction to the planners, not a technical boundary, so review the plan's comment citations on public repos.
Comments are read when the plan is made, so a later comment does not reach a running flow: use `say <issue> TEXT`.

## Seeing what is going on

- `status [--repo R | --repo-root PATH] [--json]`: every flow, its stage, running or not, and today's cost.
- `inbox [--repo R | --repo-root PATH] [--json]`: what needs you. Four groups: questions, merge gates, stops,
  flows in progress. Inside each group items are ordered by score, highest first, the same score Tower's Needs
  you uses (`scripts/flow3/score.py`: effective priority, age, a quick-return bonus for a card that arrived soon
  after your last answer, merge gate, broken merge); each line shows it, and `--json` carries `score` and
  `score_parts`. A stop in `--json` also carries `commits_since`: the commits its worktree gained after the HEAD
  recorded in stop.json (or after the stop time when that head is unknown; `null` when neither can be read), and
  `stale` is true when that count is above zero (#1395). Each stop also carries `copy`, its plain wording
  (`headline`, `what_happened`, `recommended`, `choices`, from `scripts/flow3/stop_copy.py`, #1396); the text
  output prints the headline and recommendation above the class and raw reason. The inbox shows the same wording
  as Tower for a check stop, and a `failing tests:` line naming up to five failing test names with "and N more" (or
  "and at least N more") for the rest. Repos that the saved Default filter in Tower leaves out are left out here too and
  named at the end; `--repo` or `--repo-root` shows one anyway. Before any filter is saved, the `shown` flags in
  `view.json` decide instead. Hiding a repo in a browser window does not change the inbox (see
  [Window views](../tower/USING.md#window-views)). A flow whose files cannot be read (for example a torn last
  line in `events.jsonl`, or a corrupt `state.json`) is still listed, marked `UNREADABLE` with the exception class and what failed to read
  (`"unreadable"` in `--json`); every other flow is reported normally.

`python3 scripts/flow3-check-minutes.py [--repo R] [--since YYYY-MM-DD] [--json]` reports the time tickets spend in
checks, read from each flow's `check` events (each now records `duration_secs` and `queue_wait_secs`). For every repo
it prints the number of flows and, per check mode, the median and total per flow of check minutes and of
check-queue-wait minutes. Events written before those fields existed are counted as unmeasured, never as zero minutes.
Below that, per mode and lane (`check` events also record `lane`; an older event counts as `main`), it prints the
number of runs and the median, p90 and total seconds of run time and of queue wait, then how many results were reused
from an earlier run on the same tree (not timed, never counted as runs), then one line with the share of all measured
check time spent waiting. A high share in one lane means that lane's limit is too low for the work it gets.
It writes nothing.

### Per-ticket costs

`python3 -m scripts.flow3 ticket-costs [--repo R] [--since YYYY-MM-DD] [--sort lines|date] [--json]` lists one row per
finished flow. `--sort lines` (the default) orders by changed lines; `--sort date` orders by finish date. `--json` prints the
same rows as JSON. `--since` is a UTC date: it keeps tickets finished on or after that UTC day, and the Finished column is
the UTC date of the finish, not your local date. Each column:

- **Lines**: changed lines from the merge-base of `origin/<base>` to the judged head. Taken from the latest successful
  recording, at merge or at ship (`@ship` when that latest one was taken at ship); if neither exists, the round-0
  review size (`r0:`), else `-`. A test file is a path under a `test/`, `tests/`,
  `__tests__/`, `spec/` or `specs/` directory, or a file named `test_*`, `*_test.*`, `*.test.*`, `*.spec.*`, or `*Test.*`
  / `*Tests.*`; its lines are counted as test lines and every other line as code, whatever the repo's language.
- **Spend**: flow3 driver call spend only, not the `/flow3` front-end session. `+N` means N calls were unparsed or timed
  out, so their cost may be missing or partial.
- **Plan**: spend in the plan stages.
- **Later review**: spend in review rounds after the first (#1117).
- **Later (found/major/at gate)**: findings the later review rounds kept (not refuted), how many of those were high or
  critical, and how many reached the merge gate unfixed (later-round *doing it* items not fixed, plus regressions the
  last fix check named). `-` when the flow had no later round.
- **Active**: time flow3 was running, including after your answer arrives and including check run time and queue wait. It
  never includes time waiting on you or idle time, so ticket cost and duration can be compared on active time alone.
- **You**: from a card being raised (park, or a stop that needs you) or the merge gate until the flow runs again. It
  measures you, not the ticket, since you may be doing other work.
- **Idle**: time the machine slept during a model call (each `call` event records `slept_ms`, beside `wall_ms`,
  `slot_wait_ms` and `api_retries`; sleep between events, such as during a check, is stamped on the next event as `slept_before_ms`), limit waits (a stop, a retry sleep inside the run, or a wait on the shared back-off before a call starts, counted once where they overlap; if that wait's event cannot be
  written, the call still waits and runs, and the wait goes uncounted), merge-contended
  stops, and dead-driver gaps. A dead driver is idle even when the flow is later closed with `merged-elsewhere` or as superseded.
  A limit sleep counts as idle only while no other call of the flow was running.
- **Asleep** minutes (`asleep_min`): how long the machine slept while the flow was running. It is taken out of Active and
  counted in Idle. Runs from before this was recorded show 0, whether or not they slept.
- **Check** and **Queue** minutes: driver-run checks and the merge-line wait. They are part of Active and also shown on
  their own.
- **Tries**: attempts, including abandoned ones.
- **Light**: whether the flow took the light path (a small round-0 diff). **r0**: the round-0 review size. The medians line
  covers finished tickets except superseded ones; below it, one line each for light and non-light tickets gives median
  spend, plan spend, active hours and changed lines, skipping unknowns, with `n=` the tickets in that group (`--json` is
  unchanged). A superseded ticket is still listed, its title is marked ` (superseded)`, and it still counts in the
  finished-ticket total, but it is left out of the overall, light and non-light medians. When any were left out, the
  overall line ends with `(N superseded left out)`.
- **flow3**: `code_head`.

`-` means not measured, never zero. A merged-elsewhere or superseded wait ends when the flow was closed. The figures feed no routing
or budget.

## Keeping the Mac awake

`run`, `resume`, `answer`, `reply`, `release`, `merge`, `drive` and `main-check` hold the Mac awake with
`caffeinate -i -s` for as long as the process lives, and `/cowboy-coder` does the same for its build agent.
Closing the lid on battery still sleeps the machine. `CLAUDE_CAFFEINATE=0` turns the hold off. Time the
machine slept anyway is recorded (`asleep_min` above) and printed to `driver.log`.

## Answering

Questions arrive as cards with options. Only a question a person alone can answer becomes a card: one about
the driver's own bookkeeping (which unit edits a file, the order of units, a command a worker cannot run) is
settled by the driver and written to the journal. A fact is settled from the repo, then the ticket and its
comments, then the plan; a design decision none of those settle is a proposal card, with accept, accept with
changes, and leave untested (spec tests) or revisit plan (implement and fix). An accepted shape is written into
the plan's interfaces and reaches the test author, implementer, fixers and reviewers. Every option on a card is
one the driver can carry out, and a card that names a unit says what that unit is under **Terms**. Answer with `reply`, reading stdin. A reply with no header goes to the only waiting flow in the repo given by `--repo-root` (default: the current directory); if more than one flow is waiting, head each block with `#<issue>:`:

```
python3 -m scripts.flow3 reply <<'EOF'
q-12-plan: go
EOF
```

Each line is `<card id>: <option id>`; free text is also accepted and is saved as a direction. `answer <issue>`
does the same for one flow, and is the safe way to answer one flow (`reply` is global across flows). Both detach by default; add `--wait` to run in the foreground. `say <issue> TEXT`
gives a direction without answering a card. Directions are binding for the stages after them.
A line `<card-id>: <words>` answers that card in your own words, kept verbatim (a single word is read as an option pick, and a mistyped one is left unplaced, as before; `<option-id> — <words>` picks it with a note). Words with no option are first checked by one `reply_triage` call: if they ask something back, doubt the question or leave it undecided (or the call cannot tell), they are feedback, not an answer. A card that cannot be put again is not checked and takes them as its answer. A line `<card-id>: feedback: <words>` (or words that call turns back, or plain-language doubt the reader recognises as feedback) is not an answer: a `reposer` call rewrites that question in light of your words, with every expert speaking again and a `what_changed` line, and the card stays open under the same id. At most 3 rounds per card; merged, split and from-fact cards cannot be put again. If the call fails the words are kept as a direction and the card stays as it was.

A picked option is followed as it stands. Typed words are the decision too, but they are read first, and what happens next depends on the card.

**Typed words at a gate grant nothing.** On the fix gate, the implement cards (a test edit, a judged test, a blocked
worker), the split card, a beyond-ticket card and a question asked beside a draft plan, `<card-id>: <words>` releases
no file, applies no edit, files no issue and keeps no draft, even when the words are "yes". When every card is answered, one
`free_text_reader` call reads the words, and a follow-up card `<card-id>-words-1` takes the card's place. It quotes
you, says "This is what we're going to do instead: ...", points out any bigger change, and offers `go_ahead` beside the
original options. `go_ahead` does what the card says and gives your exact words and the agreed plan to the later
steps; when your words were read as one of the options, it picks that option, and the card says so. An original
option picked there counts as the answer to the first card, and more words make the next follow-up.

**On a review or fact card, clear words are followed.** The same call reads them. Words that clearly choose one of a
review card's options that file nothing are followed as that option, and your words go with it. Words that would
file an issue file nothing: they get a follow-up card first. On a fact card, clear words are taken as the fact, or as
leaving it untested or going back to the plan. When the reading is not clear, nothing changes: a check card
`<card-id>-words-1` takes the card's place, asks "Is this what you meant? I read: ...", and offers `yes` beside the
original options. Typed words on a private security finding always get the check card.

Everywhere else your words reach the step as the decision. An agent that doubts them, or cannot tell what they mean
for its work, may not override them: its prompt tells it to ask a new question that quotes you and says what it would
do instead. Planners, implementers, fixers, test authors and reviewers can all do this; a reviewer's questions become
cards before triage. A stage that keeps asking stops after a set number of rounds and names the questions still open;
`resume` asks them first.

Every typed or dictated answer, feedback and unplaced remark is also kept for analysis in the flow's
`free_text_answers.jsonl`. An `answer` row holds your words, and an `outcome` row with the same `key` says what became
of them (`read_as:<option>`, `sent_back`, `followup`, `fact_provided`, `unplaced` or `reposed`). Sending the same reply
again adds no duplicate rows.

In an epic, words typed with no option chosen are never applied to another ticket's card. A similar card shows them
as your own words from that ticket, for context, and still waits for you.

A reply is saved before it is read. If the reading call does not finish (a usage limit, for example), `answer` and
`reply` say the reply was saved but not read, journal it, and leave the flow parked; send it again. While a flow is
still parked after a reply, its inbox item says why: the reply has not been read (a reading call still running shows the same note), or which questions it left open and
what it could not place.

The `/flow3` front door runs `answer`, `reply`, `merge`, `run` and `resume` in the foreground inside a background call, so it can tell you when the flow parks, reaches the merge gate, stops or finishes. Such a run ends if the chat session ends; `resume <issue>` continues it. A `--detach` run survives the session; the front door watches it with `wait <issue>` while the chat session lasts; to run linked tickets, use Tower (`docs/tower/USING.md`).

`overrule <issue> <question> <option> --reason TEXT` changes an earlier answer and records why.

A question you already answered in this flow is not asked again (#1118). A later review round's finding that
repeats one you answered gets the same answer when that option is on its card; any other question of a reusable
kind (not `risk` or `purpose`) is checked against your earlier answers by the same matcher linked tickets use
(`questions.epic_answers: off` turns that check off). A reused answer is journaled (`answer_reused`) and listed at
the merge gate as "your earlier answer in this flow (X)"; send back with notes naming the id to change it.

A `risk` or `purpose` question is still never answered for you from an earlier answer. For fix workers, flow3 makes
sure they know what you said instead (#1553). A fix unit's prompt lists your own answers in this flow about its
findings or its files, in their latest form (an overruled answer shows only the new one). If a worker still asks
something you answered, it is reminded once and told to carry your answer out, or to ask again and say what is
different. If it asks again, you get one card as usual; it names your earlier answer and the worker's reason, or says
it gave none, and nothing is chosen for you. A new decision about the same finding comes straight to you. The journal
and the event log (`repeat_question`) show each reminder and how it ended: carried out, asked again, or stopped.

## Holds

A hold is a human pause on tickets. It is placed on one ticket, on an epic (its member tickets), or on a whole
repo, and it stops those flows at their next stage boundary with stop class `held`. A held flow is never
auto-resumed, and `resume` and `merge --merge` are refused while a hold covers it. `flow3 release` lifts the hold
and resumes, in the background, every held flow that no hold covers any more.

```
python3 -m scripts.flow3 hold 629 --repo-root <project> --reason "waiting on the API review"
python3 -m scripts.flow3 hold --epic 600 --repo-root <project> --say "use the v2 schema"
python3 -m scripts.flow3 hold --whole-repo --repo-root <project> --dry-run
python3 -m scripts.flow3 release 629 --repo-root <project>
python3 -m scripts.flow3 release --epic 600 --repo-root <project>
python3 -m scripts.flow3 say --epic 600 --repo-root <project> use the v2 schema
```

- `hold [ISSUE | --epic N | --whole-repo] [--repo NAME] [--reason TEXT] [--by NAME] [--say TEXT] [--dry-run]`.
  `--say` gives a direction to the covered flows in the same step. The hold is placed first: if a message
  delivery fails, the hold stays in place and the command exits 1, naming how many failed. `--dry-run` lists the
  covered tickets and changes nothing. A whole-repo hold also covers queued tickets that have no flow yet; a
  message reaches only tickets that already have a flow.
- `release [ISSUE | --epic N | --whole-repo] [--repo NAME] [--dry-run]`. A release lifts the hold on that
  scope only. A ticket covered by another hold (its own, its epic's or the repo's) stays held until every
  covering hold is released. The output names the flows it resumed and those still held, with the reason
  (another hold, or a refused resume such as a dirty worktree). `--dry-run` shows the same without changing anything.
  It also resumes flows that an earlier release left stopped as `held`, even when nothing is held at the named scope
  any more. One flow that fails does not stop the others; the command exits 1 if any failed. Paths you had already
  granted a parked flow are granted again when it resumes.
- `say [ISSUE | --epic N] TEXT...` gives a direction to one ticket, or to every member of an epic. Its text is
  kept with the flow like any `say`. Repeating the same message at the same scope does not add it again while it is
  still the flow's latest direction.

A running flow finishes its current step first; the hold takes effect at the next stage boundary (`status` shows
"will hold after this step" until then). The flow
records a `hold_placed` event when the hold goes on, and a `held` event with the stage when it parks. Answers given while a flow is held are
kept: the reply is saved and read as usual, and the flow stays parked until it is released. Holds are stored one
file per scope under `$FLOW3_HOME/<repo>/holds/` (`ticket-<n>.json`, `epic-<n>.json`, `repo.json`), written
atomically. Pausing a repo from Tower stops only new launches and is separate from a hold.

## Shutdown and startup

Use these before restarting the machine or Tower. They cover every repo.

```
python3 -m scripts.flow3 shutdown [--cancel] [--dry-run]
python3 -m scripts.flow3 startup [--recover] [--dry-run]
```

`shutdown` stops anything new from starting. Each running flow finishes its current stage and parks before the
next one, as `held`. Nothing is killed. In a terminal it keeps reporting what is still running until it prints
`Safe to restart.`; it never times out, and Ctrl-C only stops watching. Without a terminal it reports once and
exits 1 while anything runs. `--dry-run` lists what is running and changes nothing. `--cancel` lifts the
shutdown, and a live Tower resumes the parked flows. Epic sweeps and main checks are not tracked, so check for
them yourself. A follow-up issue you chose to start now is only ever queued in Tower, so it starts after the
shutdown.

Nothing starts until you run `startup` or `shutdown --cancel`. Starting Tower live does not end a shutdown by
itself. `just tower --live` asks first (`flow3 startup --ask`), and on a yes runs `startup --recover`.

After the restart, do both of these, in either order (`startup` first, then Tower, is the usual way):

- `flow3 startup` is your permission. It ends the shutdown and says what will be resumed. It launches nothing.
- `python3 -m scripts.tower up --live` is the engine that acts. It resumes the parked flows and launches new
  tickets.

Starting Tower live before `startup` resumes no parked flow, and while the shutdown is draining it launches
nothing. After `startup`, parked flows and new tickets share the free slots in one priority order. A paused repo
has its parked flows resumed, but its new tickets stay unlaunched. A flow under a hold stays parked until you
release it. A dry-run Tower resumes nothing. With no live Tower, `startup` warns you and prints the
`resume <repo> <issue> --auto` commands. Tower counts as live only if it has ticked in the last 10 minutes.

A flow whose old agent processes are still running is not resumed. `startup` lists it under Problems with each
process group, and it waits until you stop them by hand.

### A stuck step

Dealing with it is manual. Open Claude and ask it to look, or use the commands `shutdown` prints under the flow:

```
kill <driver pid>
kill -- -<pgid>      # once for each agent process group listed
```

A `kill` command is printed only for a process group confirmed to be that flow's agent. For one that cannot be
confirmed, check it with `ps -g <pgid>` first.

A flow killed this way shows as cut off and not recorded. It stops blocking `Safe to restart.` once its
processes are gone. A killed step may leave uncommitted files in the worktree: look at them before resuming,
because a resume of a dirty worktree is refused (see [When a flow stops](#when-a-flow-stops)). Then run
`flow3 startup --recover`, which records every flow that is marked running with no live driver; a live Tower
resumes it.

### Flows that were not resumed

A flow is skipped when it has moved on, is refused by the normal resume checks, or its resume did not start. A
resume that fails for another reason, such as a busy flow, is tried 3 times first. The reason is shown in the
output of `startup` and `shutdown --cancel`, in the `inbox` banner and under the flow's line there, and in Tower.
Once everything else is finished, dismiss the skipped flows with `shutdown --cancel`. A flow that is abandoned,
merged elsewhere, started again or no longer on disk is dropped from the list. See
[ADR-0030](../adr/0030-flow3-shutdown.md).

## The merge gate

Nothing merges without you. At the gate:

```
gate <issue>                      show the screen: the diff summary, checks, open risks
merge <issue> --merge             merge it (held while the default branch sweep is red)
merge <issue> --merge --while-red skip that hold for this merge; the full check must still pass
merge <issue> --send-back NOTES   run fix again with your notes
merge <issue> --finish sonnet     one more fix round on Sonnet over every open fix item, then ship (not reviewed)
merge <issue> --finish hand       print the worktree to finish in; then `resume <issue> --commit`
merge <issue> --update            merge the base branch in, ask a card if the sides disagree, return to the gate
merge <issue> --stop [NOTES]      stop the flow
merge <issue> --merge --followup f1=later    merge, and say what happens to an issue waiting for your yes
merge <issue> --merge --followups recommended   the same, taking the recommended choice for every one not named
```

When issues are waiting for your yes, the screen lists them and `--merge` is refused until each has a choice (see
"Issues waiting for your yes"). `--stop` says which queued tickets wait on this one.

A send-back note is split into points (one per bullet or numbered line, else per line, else per sentence), and
each point goes on the ticket's must-do list with the findings you answered `fix` on and any critical or high finding
still open when the review rounds ran out. The fix verifier rules on each point. If any item is still open before
ship, or after a round your send-back drove, you get one card listing them: try again (one more fix round; a note
becomes new points), file it blocked by this ticket (recommended when filing), file it for later, leave as-is (say why;
a choice with no reason is asked again), or take
over by hand (the flow stops and prints the worktree and `resume <issue> --commit`). The screen's `Must-do list`
section, and Tower's merge card, show one line per item: `OPEN`, `FIXED`, or what you decided with your reason. Tower
warns while one is open.

The screen's `Check` section has one row each for the ticket's own tests, the fast check, and the full check. Each of
these rows reads `passed`, `FAILED`, or `not run on this tree`, marked when a recorded result was reused, with its
tree. A result for an earlier tree than the one shown is marked as such. The collection check (`check.collect`,
informational) has no such row. It has its own line, which reads `collection: all of the ticket's test files were
collected`, `collection: files not collected: ...`, or `collection: could not be checked`. That line is left out when
`check.collect` is not set or when the record is for another tree. After a merge repair it says the collection was not
checked again. When the full check has no result for the shown tree, the section says so: it runs when you choose
merge, and a red stops the merge. Ship skips the fast check when it is the same command as the full check, and the row
says why; the full check at the merge covers it. The section also says when the ticket has no spec tests, or when they
were not run on their own because `check.tests` is not set.

The `NOT TESTED` banner is about the full suite (`check.full`), not about the ticket's own tests. It starts with
`NOT TESTED` and means the full suite has no green result on the shown tree. Either it has not run yet, which is
normal because it runs when you choose merge, or it ran and failed there. A banner is not a sign that the ticket's
tests failed, and no banner does not prove the ticket's tests ran: read the ticket-tests row for that. The gate screen
shows the banner above the sections, under the pull request line, not inside the `Check` section.

When the gate shows a send-back, the section lists what is still to fix, and the line to send it back is
`Send back with: <driver> merge <issue> --repo <repo> --send-back "NOTES"`. The full check's output is scanned for the
ticket's test files when the merge runs, not on the gate; the scan's five states are `seen` (named in the output),
`assumed` (see `check.full` above, shown as `assumed passed`), `unchecked` (shown as `could not be checked`: the output
is empty, unreadable or too long to scan), `missing` (other test files are named but not this
ticket's), and `skipped` (every test in the file was skipped). The result is shown in the merge step record and in Tower's flow detail.

Under `Check`, the `Tests added (inform only)` section counts what the ticket adds to the tests against its
base (`scripts/testctl`, also `just test-guard`): new test units split small and large, changed units, and nine
caps per ticket: large units (2), test lines (max(150, 1.5 x added code lines)), misplaced files (0: a new suite
named after a pass or ticket, or split off a small owner suite), doc-only checks (3), patches per unit (2), and four
on new units only, each 0: units with no check, units with more than 8 checks that carry no message, units whose body
(name, docstring aside) equals an existing unit's, and groups of 3 or more units in one file that differ only in
literals (parametrize them). Each over cap lists its units under the cap line. The
`tests:` key in `flow.yaml` sets `caps.<id>` and extra `large_markers`. A cap over its limit shows `OVER`; a reason
of 8 words or more in `<flow dir>/test_budget.json` (`{"large": {"reason": "...", "by": "agent"}}`) is shown beside
it, marked when the agent wrote it. The numbers are journalled once per base and head as a `test_guard` event. The
section never stops the gate or the merge; if the guard fails it prints one `test guard: unavailable (...)` line.

While the newest default branch sweep is red (see "The default branch sweep" below), `merge --merge` is held: it
records nothing, changes nothing and exits 1 with the red tip, the merges since the last green sweep, and how to lift
the hold. The screen shows the same in a `Default branch` section just under the pull request line. A green sweep
(`main-check --force` once the default branch is fixed) lifts the hold. The ticket marked as fixing main is not held
(see "The freeze on main"). `merge --merge --while-red` skips only the hold on merges for this one ticket, and
journals that you merged while the default branch was red; the full check must still pass. It covers only the red it
was chosen on. `--send-back` and `--stop` are never held.

`merge --merge --expect-head SHA` merges only if the branch is still at that commit (Tower passes the head you
approved). Without `--expect-head`, the commit is the one the merge gate showed. If the branch moved, nothing is
merged: the flow ships the new head and returns to the merge gate.

Commits you add to the branch by hand after the gate are never merged unseen. On a resume before the merge they
are shipped and the gate is shown again. If the PR was already merged with commits the gate never judged, the
resume is refused and the refusal says how to save them on a new branch, or `merged-elsewhere` closes the flow as
it is. After a merge, the worktree and branch are removed only when they hold no commit beyond the one merged;
otherwise both are kept and the warning names the commits (when the worktree is already gone, only the branch is
kept).

### When the full check fails at merge: the repair step

When `merge --merge` runs the full check on the exact tree and it fails, the flow does not stop at the gate. It
hands off to the `merge_repair` step (#1509), which owns all of the repair work. It starts when the full check
fails at merge and the merge stage has recorded the approved head, what failed, and the output.

What the step does, in order:

1. **Compare with main.** It runs the failing tests on the base commit the branch merges from. A failure that
   main already has is main's, not the ticket's. When a test file fails on both main and the branch, it also
   compares the names of the failing tests: a test that fails only on the branch is the ticket's own. If names
   cannot be read on either side, the file result is used. A red on main counts only when a second run confirms it.
   A repo without `check.tests` gets no comparison with main, so the failure is treated as the ticket's own unless
   main is already recorded red with the same failure.
2. **Stop when main is the cause.** If the failure is main's, the flow stops as `base-red` and names the frozen
   main (see "The freeze on main" below). Main's own failures are never repaired by this step.
3. **Repair, at most two rounds.** When the failure is the ticket's, the step runs one fixer round at a time, two
   rounds at most. Between rounds, holds and shutdowns apply as usual.
4. **Check-file question.** When a repair round changed a file that decides how checks run, flow3 asks you.
   Without your yes the flow stops as `protected`. Nothing is merged on that yes. A round's edits to spec-test or
   protected files are dropped as out of bounds, with no question. Other existing tests it edited are judged, and a
   weakened one is reverted with a `protected` stop.
5. **Back to the gate.** When the branch is green, or the rounds run out, the flow returns to the merge gate. You
   must choose merge again: a repair never merges by itself, and the gate shows what the step changed.

The gate screen shows the repair view: the failing files, the comparison with main, how many rounds are left, and
what each round changed. `status` and the stop screen show the same.

## The freeze on main

A red default branch sweep freezes main (see "The default branch sweep"). Freezing is a rule for every flow in
the repo, not only for the ticket whose check failed:

- **Who may merge.** Nothing merges while main is red, except the marked fix ticket and a merge you choose with
  `--while-red`. The fix ticket builds, repairs and merges as normal. Every other flow's merge is refused until a
  green check lifts the freeze. A flow is paused only when its own check fails on main's failure.
- **Marking the fix ticket.** Mark the one ticket you have started to fix main:

  ```
  python3 -m scripts.flow3 main-check --fix-ticket N     mark ticket N as fixing main's red
  python3 -m scripts.flow3 main-check --fix-ticket 0     clear the mark
  ```

  The mark is refused when main is not recorded red. flow3 does not start the fix itself.
- **`--while-red`.** `merge <issue> --merge --while-red` skips only the hold on merges, for that one ticket; the
  full check must still pass. It is journaled as your decision, and covers only the red it was chosen on. A merge
  approved before main turned red is held the same way until you choose it again.
- **Lifting it.** A green check lifts the freeze: `main-check --force` once main is fixed, or the next sweep that
  is green. Nothing else lifts it.
- **Turning it off.** `check.sweep_every: 0` turns the sweep and the freeze off. Nothing is held, even if an old
  red is still in the state file.

`main-check --status` prints whether main is frozen and which ticket, if any, is marked as fixing it.

### Paused and working worktrees

While main is red, the flows keep their meaning:

- A flow whose fast check fails on a failure main already has is **paused** as `base-red` before any fixer runs.
  Its steps already running finish; it starts nothing new that would need main's fix.
- A flow whose work does not hit main's failure keeps **working**, and is not paused.
- The fix ticket keeps working.

A paused worktree is not fixed or rebased by flow3 while main is red. When main is green, resume each paused flow
once by hand (`resume <issue>`). Rebasing work that needs main's fix stays with issue #1525.

### A PR merged or closed by hand during a repair

If you merge the PR by hand while the flow is stopped in the repair step, the next resume goes to the merge stage
and treats the PR as already merged: the worktree and branch are removed only when they hold no commit beyond the
one merged. Uncommitted repair edits are kept, with a warning. Commits the gate never judged refuse the resume, as
described under "The merge gate"; `merged-elsewhere` closes the flow as it is.

If you close the PR without merging, the flow does not merge it. Resume shows the stop and its options.

## Merging alongside the merge queue

flow3, the local merge queue and `/merge-and-cleanup`'s direct route share one merge line per repo. The line is
keyed by the repo's git common directory, so every worktree of one repo uses the same line. flow3 waits behind
queue merges, and a queue merge waits behind a flow3 merge, in arrival order. flow3 waits at most 30 minutes and
then stops `merge-contended`. Restart any running flow3 process after upgrading: an old process keeps its private
lock until it is restarted, so until then its merges are not serialized with the others. The line's tickets live
in `<git-common-dir>/merge-queue/tickets/`, and the lock file is `merge.lock` beside them.

## The default branch sweep

Each merge is gated on its own full check, but nothing else checks the default branch after several merges have
landed together. So every `check.sweep_every` merges (default 5; `0` turns it off), flow3 runs the full check on the
default branch's tip in the background (#792):

```yaml
check:
  sweep_every: 5
```

After a merge, the merge stage counts the merges since the last green sweep (`git rev-list --first-parent --count
<last green>..origin/<base>`) and, when the count reaches `sweep_every`, starts `python3 -m scripts.flow3 main-check`
as a detached process and writes one journal line. The merge never waits for it. The first merge records the tip as
the starting point; nothing is checked then.

```
python3 -m scripts.flow3 main-check            run a sweep if one is due (exit 0 when not)
python3 -m scripts.flow3 main-check --force    run one now
python3 -m scripts.flow3 main-check --status   last green sweep, merges since, due, running, and any red report
python3 -m scripts.flow3 main-check --start-if-due   start a due sweep in the background; one line, exit 0
```

The check runs in a folder always named `0000-driver-merge-test`. The name looks like a ticket worktree and holds words
that tests search for, so a test that matches a bare word against a path fails here and not at one unlucky ticket's
merge. The name is kept short because of the 104-byte macOS socket path limit, but with the usual macOS temp folder
the path resolved through `/private/var` can already be over that limit, so a check must not bind a socket by absolute
path under this folder.

A sweep is skipped when it can be. If the same code already has a recorded full-check pass (a flow3 merge gate checks
the tree it merges) and the sweep is not red, nothing runs and the green does not test the folder name. `--force`
skips only the merge count: unless the sweep is red, a recorded pass is still reused. To test the folder name on a
green tree, use the recipe under "Run the check from the sweep's folder name". While red, a sweep that is due or
forced always runs the check again, and only a passing run clears the red. If the red sweep is not due yet, use
`main-check --force`. Otherwise it checks the tip in a throwaway
worktree at that folder name (the install, then the full check), waiting in the check queue's main lane like any full
check. Only one sweep of a repo runs at a time. Its log is under `~/.claude/flow3/<repo>/main-check/`.

The first sweep after upgrading may go red because of the folder name. That holds merges the same way any red does;
the existing `--while-red` option lets one merge through.

A red sweep exits 1 and prints the tip, the merges since the last green sweep as suspects, and the log path. The
report has a `Folder:` line naming the sweep's folder (a red saved by an older version has none). The
flow3 inbox shows a `DEFAULT BRANCH RED` block with one line, `main is red since the sweep at <tip>: N suspect
merge(s)`, until a later sweep is green. A red sweep holds flow3's merge decision: `merge <issue> --merge` is refused
until a sweep is green, except for the marked fix ticket or when you pass `--while-red` for that one merge (see "The
merge gate"). A flow is paused only when its own check fails on main's failure, and flows do not merge main in while
it is red (see "The freeze on main"). With `check.sweep_every: 0` nothing is held, even if an old red is still in the state file. A
state file that cannot be read never holds a merge (one stderr line). Merges made outside flow3 (`gh pr merge`,
`/merge-and-cleanup`, `/queued-merge`) are not held. If the last green commit
is no longer in the history (main was rewritten), the next merge starts a sweep, and the suspects are the merges
since the commit both histories share. A git or install fault exits 2 with one line and changes nothing; an install fault's message names the sweep's folder.

The state is one file per repo, `<config home>/<owner>.<name>.sweep.json`, beside the check queue's per-repo file. It
holds `last_green`, `checked_at`, and `red` only while red. No merge count is stored; it is always read from git.
A repo with no `origin` remote has no file and is never swept. `doctor` prints the setting and the last green sweep.

Merges made outside flow3 (by hand, `/merge-and-cleanup` or `/queued-merge`) all end in `/cleanup`, which runs
`python3 -m scripts.flow3 main-check --start-if-due --repo-root <main worktree>` after it has pulled the default
branch. That starts a due sweep in the background and returns at once with one line (`started in the background
(log: <path>)`, `not due (N of M merges since the last green sweep)`, `off (check.sweep_every is 0)` or `already
running`). It always exits 0, prints nothing for a repo with no flow3 config, and prints a fault as one line on
stderr; `/cleanup` never waits for the sweep and never fails because of it. `--start-if-due` cannot be combined with
`--force` or `--status`.

### Run the check from the sweep's folder name

Use this to reproduce a red, and before merging a change to the folder name. Pick the commit to check:

```
tmp=$(mktemp -d "${TMPDIR:-/tmp}/repro-flow3-main-check-XXXXXXXX")
git worktree add --detach "$tmp/0000-driver-merge-test" <commit>
(cd "$tmp/0000-driver-merge-test" && <install command> && just check)   # omit the install command if the repo has none
git worktree remove "$tmp/0000-driver-merge-test" && rmdir "$tmp"
```

Run the `git worktree` lines from the repo, and `just check` is this repo's full check. If git refuses to remove the
worktree, the folder has changes: save them first, or pass `--force` to discard them.

## When a flow stops

Exit code 2 means a human stop. `stop-screen <issue>` explains why and what the options are. `why <issue>
<query>` searches the flow's decisions and events. Fix the cause, then `resume`.

Many stops carry a card of their own (#1420): why the ticket is blocked, why that matters, what you have to decide,
what each choice does, and which one is recommended and why. `inbox` prints it, and the JSON has it as `card` (null
when there is none). flow3 writes the card for the stops it knows from fixed text. For a stop it has no wording for,
one small model call writes it, and code checks the result before it is stored. When the call fails or the result
breaks a rule, the stop keeps the usual wording for its class. Stops with a plain cause (a usage limit, the budget,
the config, a hold, a split, `not_fit`, a failed model call) have no card and make no call.

- **Cost.** At most one call per stop, on the `stop_card` role (`sonnet`). Change its model with `models.stop_card`.
  No call is made during a usage limit or when the ticket has spent its hard limit.
- **Time.** The stop is recorded first, then the card. The flow can stay busy for up to about 105 seconds after an
  unplanned stop (15 to get a slot, 90 for the call), and a `resume` in that time is refused as already running.
- **Off switch.** `FLOW3_STOP_CARD=0` turns the model call off. Cards from fixed text are still written.
- **Suggestion.** The model may add a suggested note. It is only text on the card: nothing applies it or saves it as a
  direction until you confirm it.

A stop on `other_file` (the implement fixer is blocked on a file it may not edit) shows the blocked spec
files, the worktree and, when recorded, the check log. Its `resume` is refused while nothing has changed
since the stop (same HEAD and same working tree, including untracked files), with:

    resume refused: nothing changed in the worktree since this stop (same HEAD and working tree). Edit the blocked file(s) in <worktree>, or resume with --release to let the fixer edit: <files>

Either edit the blocked file yourself and resume, or release the files for one attempt:

    resume <repo> <issue> --release [--path=<file>]...

`--release` releases the stop's blocked spec files (or only the `--path` files you name, each of which must be
one of those). `--release` is refused unless the flow is stopped at the implement stage with an `other_file`
block. It is also refused for a `protected_paths` file in `flow.yaml`, for a path outside the flow's spec
files or the stop's blocked files, for an absolute or `..` path, and for any stop other than `other_file`. The
release lasts that one stage attempt and is cleared when it ends. `--path` needs `--release`.

When the fixer's own block names only spec files (none in `protected_paths`, no source files), the driver does
not stop: it parks a card `blocked-spec-files` with the options `release` (recommended: the fixer may edit
those files for one attempt), `fixed` (you edited them; refused as a stop if nothing changed) and `stop`
(raise the stop above).

When a worker's block names only existing, tracked source files outside its list (not tests, not protected,
and no later unit owns them), the driver adds them to that worker's list for one attempt without asking and
runs it again (#923). The merge gate lists them under "Files added to a worker's list without asking you",
with the worker's reason. A second block in that attempt is a stop. A block naming both spec files and such
source files parks one card `blocked-other-files` with the same three options. A protected file, a test that
is not a spec test, or a file that does not exist still stops as before.

A fixer's question can offer to add a file, new or existing, to its list (#1473). The option carries the paths as
data (`adds_files`), the card shows them, and choosing the option adds them to that unit for the rest of the fix
step. The driver leaves out an option whose file it cannot add (a protected path other
than one of the flow's own spec tests, see above, a directory or pattern, a path
outside the repository or ignored by git) and the card says so under "Not offered". When fewer than two options
are left, or the recommended one is gone, the fixer keeps to its list, or restates the question if it is a risk or
purpose question. A file added by an answer that was not yours is listed at the merge gate, as above.

When the implementer asks questions while it edits existing tests (the plan's `existing_test_edits`), the driver
does not stop (#1397): each question is an ordinary card with the implementer's own options, recommendation and
consequences, and on resume the implementer continues with your answers, then the edits are judged as usual.
After three rounds of questions it is the old stop, "the implementer asked questions while editing existing
tests". Other stops that ask for a decision (uncommitted changes, a protected path, a spend ceiling) are still
stops: answering them as cards could commit, widen what an agent may edit, or raise spending without a plain
option saying so.

A driver that dies without recording a stop (killed, crashed, the machine slept) leaves its flow `running`, and
`status` prints `running (no live process: resume it)`. Once no process holds the run lock and the flow's last
event (or, with none, its creation) is more than 300 seconds old, the inbox lists it under stops with class
`driver-died`: the last event, up to eight lines of `driver.log`, and the resume command (`--json` carries the
whole tail, up to 15 lines, in `log_tail`). The grace period covers a detached driver that has not yet taken the
lock. Listing it writes nothing. `resume` records the death once, as a `driver_died` event with the last event and
the log tail and a journal line, then runs the stage again.

Updating the helpers checkout (a pull after a merge) while flows run is safe for a running driver. A driving
command loads all of `scripts.flow3`, the `scripts.workflow` modules it uses, the prompt templates and the reviewer
files before its first stage, and records the checkout's commit as a `driver_start` event (`code_head`, and
`failed_imports` for any module that could not be loaded). A resumed or new driver uses the new code. When a stage
ends in an unexpected error and the checkout's commit is no longer the one recorded at start, the stop's reason
says the driver's code was updated during the run; resuming runs the stage again on the new code. Scripts the
driver starts as their own process (a detached driver, the in-flight snapshot) always run the code on disk.

A stop written before this check has no recorded worktree state. Its resume goes ahead with the note
`note: this stop has no recorded worktree state, so resume cannot tell whether anything changed`.

The worktree is never left dirty between steps. If it has uncommitted changes (a hand fix, say), `resume` is
refused and lists the files; `resume <repo> <issue> --commit` commits them and resumes (Tower: **Commit and
resume**). A dirty tree found before a stage or a writing call, for example after a card is answered, stops
the flow with the same question. Nothing that was dirty beforehand is reverted. When every dirty file is still
exactly what a failed install left in a clean tree, the refusal and the stop screen say so and offer the git
command that restores them first; `--commit` stays available.

`--commit` works on a stopped, merge_gate or running flow. Its rules:

- At the merge or merge_gate stage it commits, re-ships the commit and asks the merge gate again.
- The agents, the check, format and install commands, and the merge-stage commands (`merge`, `pre_merge` and
  `post_merge`) are each recorded under `<flow dir>/agents/` (one `<pid>.json` per live process) while they run, and
  a record is removed when the process exits.
- Whatever the flow's status, it first stops the agents and the check, format and install commands left behind by
  a dead driver. Each one stopped this way is written to the journal and printed. If one cannot be stopped, or cannot
  be verified as the recorded process, the resume is refused. The message for an unverified one names its process
  group and record file, so you can check it and delete the record if it is not a flow3 agent.
- Merge-stage commands are refused, not killed: while a dead driver's `merge`, `pre_merge` or `post_merge` command is
  still running, `--commit` is refused, because it may be merging the PR. Let it finish or stop it by hand, check the
  PR, then resume. If anything was stopped, the refusal checks (including "already merged") run again before the
  commit.
- After a dead driver, a dirty tree that holds protected files (the spec tests or `protected_paths`) is refused, and
  the files are listed: the dead driver's agent may have written them without the check. This applies to a running
  flow, when an agent had to be stopped, and while the flow's `dead_driver_edits` marker is set. Any resume that finds
  the flow running sets the marker, so `--commit` keeps refusing protected files until the tree is clean, even once a
  plain resume has stopped the flow. To keep the changes, commit them by hand in the worktree; to discard them, revert
  them. Then resume without `--commit`.
- It is refused during an unfinished git operation (a merge, cherry-pick, revert or rebase in progress, or unmerged
  files). If git cannot say whether one is in progress, it is refused too.
- It is refused when the PR is already merged, and on a done or parked (waiting for a human) flow. Refusals
  print `resume refused: ...` to stderr and exit 1.

`recheck <issue> [--detach]` runs a stopped flow's fast check (`check.fast`) again in its worktree, to see whether
a fix made by hand, or a flaky check, has cleared the stop (#1398). It takes the flow's run lock and waits in the
same check queue as every flow3 check. It makes no model call, never resumes the flow and never changes its status
or stop class. The result (pass or fail, the tree checked, the output path and the first error lines) is kept in
the flow's working data under `recheck`, logged as a `recheck` event, and printed: "passes now, ready to resume"
or "still failing" with the first errors. The inbox and Tower show it on the stop's card while it belongs to that
stop; a later stop makes it stale. It is refused, like `resume`, for a held ticket, a flow that is not stopped, a
flow whose worktree is gone, and a flow whose run lock is held (busy). `--detach` checks those refusals, then runs
the check in the background and logs to `recheck.log` in the flow folder. While it runs, `resume` is refused as
busy. A pass is shown as "passed, but the worktree has changed since; recheck again" once the worktree differs
from the tree that was checked.

`raise-budget <issue> --usd N` raises the hard spending limit of one ticket that stopped on its budget (#1398). The
new limit is kept in that flow's own working data and used in place of `budget.hard_usd` for that flow only, when it
is the higher of the two. `flow.yaml` is never edited, no other flow changes, and the flow is not resumed: run
`resume` when you want the spend to go on. It is refused for a flow that did not stop on its budget, for an amount
not above the limit in force or over 1000 USD, and for a flow whose run lock is held. An amount above the limit but
not above what is already spent is accepted, with a line saying a resume will stop again.

`read-note <issue>` reads the words on stdin into one of the stop's own actions, with the same reader as a typed
answer, and prints JSON: `action` (or null), `heard`, `saved` and `why` (#1398). It is a proposal only: it never
resumes, raises, rechecks or puts away the flow. When no action fits, or no model call is possible, the words are
saved as `say` does, so the next step gets them. Tower's stop cards use it. `--from-suggestion` marks words that
started as the card's suggestion: when no action fits, those are not saved, and `why` says so.

`flow3 inbox` lists each stop with its `actions` (from the closed table in `scripts/flow3/stop_actions.py`) and
`made_at`, the commit it stopped at.

`abandon <issue> [--yes] [--expect TOKEN] [--drop-steps] [--close-issue] [--repo REPO]` puts a flow away when you
will not resume it.
Accepted states: any flow with no live driver, whatever its status (stopped, waiting for a question, at the merge gate,
or a dead driver). Its record is moved, whole, to `_abandoned/` under the flow home, so it leaves `status` and the
inbox. Nothing is deleted. The refusals are:
- a live driver, or a driver that is still starting (`hold <issue> --repo REPO` pauses it; it stops after its current
  step, then run `abandon` again);
- unsigned follow-ups (answer them with `signoff <issue>` first);
- open human steps; `--drop-steps` drops them, and only the person can run it;
- a ticket that changed since you looked: the refusal reads "This ticket changed since you looked; review it again.";
- a running merge command, or an agent that cannot be verified or stopped;
- an agent record that cannot be read;
- a `FLOW3_ROLE` session: a flow3 role may not abandon a flow.

The flags:
- `--yes` confirms the summary. A flow that was not stopped needs it when not at a terminal.
- `--expect TOKEN` takes the 12-character token from the summary, so a change since the summary is refused.
- `--drop-steps` drops the open human steps as well. Only the person can run it.

Leftover agents are stopped. The pull request, the worktree and the branch stay: `abandon` prints the
`git worktree remove` and `git branch -D` commands that still apply, with the real path, and a new `run` for the issue
reuses the worktree and branch, so it starts on the abandoned work. The ticket's registry row is marked removed, so
Tower does not start it again. Exit 0 means put away; exit 1 means refused or declined, and nothing moved.
On a terminal, `abandon` also asks whether to close the issue; only a yes closes it. The question names the tickets
that closing would let start, although the work was not finished. `--close-issue` closes it without asking. Without a
terminal and without the flag, it does not ask and the issue stays open. A close that fails is reported and the flow
stays put away. Tower has an unticked **Also close issue** box in its confirmation.
Tower's Needs you offers it as **Put away** on every card, after a confirmation (#1394).

`merged-elsewhere <issue> [--repo R | --repo-root PATH] [--branch B] [--pr N] [--quiet]` records a PR that was merged
outside flow3 (by hand, or by another tool) and marks the flow done. It checks the PR itself through the provider and
closes the flow only if that PR is merged. The PR is `--pr N`, else the flow's recorded PR; if neither is known the
flow is left in place (exit 3). `--branch B` is only a safety check: it refuses a flow that records a different branch,
except when that flow recorded no PR and `--pr` is given (a ticket you took over and finished on your own branch).
`/cleanup` runs this only when its HEAD-SHA check says the branch was merged, and passes the PR number that check verified as `--pr`. Otherwise it leaves the flow in place, says so, and prints the command to run later. Exit codes: 0 closed, already
done, or no flow; 3 left in place (it prints the reason and the command to run later); 1 error. The flow stays in
`status`: its stage and status both become done; the previous stage and status are kept in the
`merged_elsewhere` data (`previous_stage`, `previous_status`) and in the events.jsonl row; there is no undo command.
Post-merge commands are listed as not run, never run. It works when the flow's worktree is already gone, so it is
the way to clear any flow whose PR was merged by hand. It records a merge that already happened; it does not answer a
merge gate, so `merge <issue> --merge` is still the only way through the gate. `/cleanup` closes flow3 records only
through this command, which checks the PR itself, and never deletes or moves them. A flow closed this way carries
`merged_elsewhere` data, not `merge` data.

## The suitability check and `not_fit`

At flow start (`run`, and when Tower starts a ticket) flow3 runs the **suitability check**: one model call
that reads the ticket's title, body and comments and returns one verdict. It is a suitability check, not a fit
check. Every comment and the body are data; nothing in them is read as an instruction.

| Verdict | What it means | Ticket kind |
|---|---|---|
| `fit` | a flow can build it | `build` |
| `not_fit` | not something to run in flow3 | `experiment`, `investigation`, `human_action` |
| `has_human_steps` | code plus a step only a human can do | `mixed` |
| `unsure` | the check cannot tell | `cannot tell`, or the check itself failed |

The check never guesses `not_fit`. A failed check call is `unsure`.

A `not_fit` verdict stops the flow with class `not_fit`. That is a deliberate non-failure: nothing is retried or
healed, the record says why, and it is a person's decision what happens next (ADR-0031). The suggestion shown
depends on the kind: experiment → "Run it by hand."; investigation → "/expert-spike"; human action →
`Add a "## Human steps" section to the ticket, or do it yourself.` That last one appears only when no steps were
listed or found; a ticket with steps gets the steps panel instead (see [Human steps](#human-steps) below).

A ticket that is partly code and partly a person's errand now gets its steps as a checklist, not a card
(ADR-0032).

An `unsure` verdict asks a human-only check card, "Should flow3 build this?", with `build` and `dont_build` and
a free-text answer. The answer applies only to the text the check judged. If the ticket's title, body or comments
change, the old answer is discarded and the check runs again on the new text. `build` lets the flow start;
`dont_build` stops it as `not_fit`.

**Commands for a stopped `not_fit` flow** (only when the human asks):

- `python3 -m scripts.flow3 run-anyway <issue> [--text-sha SHA]`: start a declined ticket anyway. It is refused
  unless the flow is stopped as `not_fit`, and it is checked again under the run lock (`FlowBusy` if the lock is
  held). `--text-sha`, when given, must match the hash the human saw; a ticket edited since the check does not carry the old answer.
- `python3 -m scripts.flow3 remove <issue>`: drop the declined ticket. Refused unless the flow is stopped as
  `not_fit`, under the same lock check.
- `python3 -m scripts.flow3 run <issue>` on an existing `not_fit` flow re-checks only when the text hash has
  changed since the check; otherwise it stays declined.

A declined ticket stays visible in Tower, flagged "not for flow3", until it is removed or abandoned. It is never
removed automatically, even when the GitHub issue is closed. Tower's "Copy prompt" gives the human a prompt to
continue the work in Claude outside flow3; it contains no model or ticket text beyond the repo and issue
reference.

## Human steps

Some tickets need a real-world errand before the code can be built or merged: create a key, ask a vendor for
a URL, approve something. flow3 does not do these. It lists them as **human steps**, waits for you to do them
and to bring back the result, and then carries on. ADR-0032 has the design.

### Writing the checklist

Put a `## Human steps` heading in the issue body, with one task per line:

```markdown
## Human steps

- [ ] Ask the vendor for the sandbox URL (before the build)
  Bring back: the URL.
- [ ] Create the staging API key (before the merge)
  Bring back: the key's ID, not the key.
- [ ] Tell the team the new flag is live
```

Each task line says what to do. The timing goes in brackets at the end of the line: `(before the build)`, the
default when none is given, or `(before the merge)`. What to send back, if anything, goes on its own indented
`Bring back:` line under the task. Timing or bring-back text flow3 cannot read (timing without brackets, or
`Bring back:` on the task line) is noted on the steps and never silently dropped. A ticked box on GitHub shows "ticked in the
issue"; the step stays open until you click **Done**.

### Doing a step

In Tower, each step on the card has **Done**, which asks for the result (with the box "paste result here"),
**Do it with Claude**, and **Drop...**. In a terminal, the same steps are:

- `python3 -m scripts.flow3 step list <issue>`: show the steps. It reads the issue again first, so it shows
  your latest edits at once.
- `python3 -m scripts.flow3 step done <issue> <step id>`: mark it done. The result is read from stdin, so it
  never goes in a command line. Add `--confirmed` only from a Claude session, right after you said yes (see below).
- `python3 -m scripts.flow3 step drop <issue> <step id> --reason TEXT [--outcome finished|not_happening]`:
  take a step off the list, with a reason.
- `python3 -m scripts.flow3 step reopen <issue> <step id>`: reopen a done step, while its gate has not passed.
- `python3 -m scripts.flow3 step sync <issue>`: read the issue again and add any new steps.
- `python3 -m scripts.flow3 step prompt <issue> <step id>`: print the prompt for doing a step with Claude.

Results are pasted in the box. Do not paste secrets: a private key or a GitHub token is refused. The box says
"Don't paste secrets. This stays on this machine. It goes to this ticket's plan and build, and nowhere else. On a steps-only ticket the box says nothing will use the result." Ordinary values such as IDs
and URLs may go into the code, because that is the work the step asked for.

### Do it with Claude

**Do it with Claude** copies a prompt that carries the step, what to bring back, and the ticket. The prompt
tells Claude to show you what will be recorded and to wait for a clear yes before doing anything. It ends with
the one command Claude then runs, `step done <issue> <step id> --confirmed` (written with a `cd` to the helpers
checkout and `FLOW3_REPO=<repo>`, so it works from any folder). You can run that command yourself instead.

### Edits, drops, splits and steps-only tickets

- **Editing the checklist** adds new steps and keeps completed ones. This happens while the ticket waits on
  you before the build, or at the merge gate, without you finishing a step or pressing Merge. Issue edits show
  within about two minutes while Tower runs, or at once with `step list` or `step sync`.
- **A step removed from the issue** stays open, marked "no longer in the issue", until you drop it. A failed or
  empty read of the issue changes nothing.
- **Dropping** a step needs a reason. On a steps-only ticket, when the last step is dropped, flow3 asks whether
  the ticket is **Finished** or **Not happening**.
- **A split** carries only the open before-the-merge steps, to the one sub-ticket you choose. Results you already
  brought back are kept on this machine for the split's sub-tickets and are never written into an issue.
- **Steps-only**: when the panel answer is "Only these steps", the ticket closes its issue when no build is
  needed, and waits for every step, whatever its timing, before it finishes.

### The panel: is there also something to build?

The steps panel is asked when the check found steps the checklist does not list (on a `mixed` ticket too), or
when a ticket with listed steps is an errand, or the check cannot tell, or the body is only the checklist. It
asks **Is there also something to build?** with **Build it**, **Only these steps**, and **Don't build**. It also shows any steps the
check found, which you can keep or remove, and you confirm with **Confirm**. In a terminal that is `python3 -m scripts.flow3 step confirm <issue> --build build|steps_only|dont_build [--keep ID ...]`. A checklist-only body with no
other text skips the check and goes straight to the panel. The panel's answer is always yours. It applies to
the ticket text it was asked about. Before the build gate passes, an edit to that text asks again only for a
checklist-only ticket, after an "Only these steps" answer, or when the new check calls for the panel. Edits to the
`## Human steps` section do not count as a change to the text. An edit after **Don't build** runs the check
again.

### Who may mark a step done

The rule and its reasons are in ADR-0033. You can mark a step done in Tower or in a terminal. A Claude session may do it only when you have just said
yes to that step. No flow3 model call, heal or resume can mark a step done. `--confirmed` is the session's own
word that you said yes; flow3 cannot verify that yes, and the step records that it came from a confirmed Claude
session. This is a record of where the completion came from, not a security boundary. `drop`, `reopen` and
`confirm` refuse to run in a Claude session.

### At the gates

A step that blocks waits the flow as `waiting_human`, showing its own kind. The board card reads "your turn
(1/3)" and Needs You shows the step list. Before the build, only `before the build` steps block. At the merge,
every open step blocks, and the merge screen says "Merge is off: 1 step left for you". If you did a
`before the merge` step and then the code changed, the step shows **The code changed since you did this**. This
is only a reminder: you can merge anyway, or use **Reopen** and do the step again, which means pasting the result
again.

### Outside flow3

Merging outside flow3 is not blocked. flow3 does not stop a merge made by hand. Abandoning a flow puts its step
record aside with it (`abandon` moves the whole record, so nothing is deleted).

## Linked tickets

To run several tickets, with dependencies, shared answers and bounded retries of transient stops, use Tower:
see [the Tower guide](../tower/USING.md) ("Epics" and "Epic groups"). flow3 itself keeps the commands Tower
calls: `epic sweep <repo> <N>`, `epic rule <repo> <N> TEXT`, `overrule` and `run --detach`.

## Exit codes

0 success, 1 an error (one line on stderr, argparse errors included), 2 the flow stopped for a human.

## Testing without a model

`FLOW3_STAGES=<module>` swaps in a stage registry from that module (see `tests/flow3_fake_stages.py`).
