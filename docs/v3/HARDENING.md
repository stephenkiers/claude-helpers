# Flow v3: why it keeps breaking, and the plan to harden it

Status: adopted 2026-11-29; decisions 46 to 49 in PROGRESS.md.

## 1. What v3 is supposed to be

PLAN.md sections 1 and 2 say it in a few lines. One ticket goes from issue to merge gate, and the
human decides only what a human should decide. Three rules keep it simple:

1. Python runs the flow. Models only do work.
2. Steps return data, and the driver keeps all of it.
3. Facts come from the driver, not from a model's say-so.

The design also accepts that cheap workers will sometimes be wrong. That is fine as long as every
mistake is noticed by a measurement and handed to someone who is allowed to fix it.

## 2. What the trials showed

Three real runs, three stops. Sorted by cause, not by date:

| Family | Trial findings | State |
|---|---|---|
| The repo's own process was not declared (hooks, formatting, a moving base) | FEEDBACK 2, 5, 6, 12, 13 | Settled by config. Not recurring. |
| A question went to the wrong place (shown when it should not be, or settled when it should be shown) | FEEDBACK 7, 8, 10, 11, 14 (last item), and the second run of the small ticket | Patched three times. Still recurring. |
| The check is red and the driver cannot tell whose fault it is | FEEDBACK 14 and the second run of the small ticket | Patched twice. Still recurring. |

Twelve of the 45 decisions in PROGRESS.md (17, 18, 19, 22, 23, 24, 25, 30, 40, 43, 44, 45) are about
the last family. Each one added a special case. The stop table's `blocked` row has grown into a
paragraph. That is the whack-a-mole.

## 3. The underlying reasons

There are three, and the first is the big one.

### Reason 1: when the check is red, the driver guesses

Rule 3 is kept everywhere except at the centre of the flow. After a check the driver holds one fact,
the exit code. Everything else it needs to know is guessed by matching patterns in the test runner's
printed output:

- which tests failed;
- whether the failing tests are the spec tests this flow just wrote;
- whether a red is "expected" because later units are not built yet.

A guess from printed text breaks whenever a runner prints differently. The first fix failed on colour
codes and a 24,000-line log. The second failed because the runner prints paths relative to a
subfolder. A third fix of the same kind is already on main and will fail the same way. No amount of
pattern work ends this, because the driver is reading a format it does not own.

### Reason 2: a fixer is sent in before anyone has decided which side is wrong

The spec tests and the code are written by two workers from the same plan. When they disagree, one
of them is wrong. Today the first responder is a check fixer whose only lever is the code and whose
only goal is a green check. The judge, who can say "the test is wrong", comes last, after two fixer
rounds, and only if the guess in reason 1 routes to it.

So a wrong test does two kinds of harm. In the second run a fixer weakened correct code to satisfy
it, and that change was committed. Then the next fixer correctly said "the test is wrong, and I may
not edit it", and the flow had nowhere to send that. Protected means nobody may edit; it never meant
nobody is responsible.

### Reason 3: rules that matter are enforced by wording, and there is no trust setting

Two examples of the same habit:

- "Test data must pass the project's own validation" was added as prompt text (decision 45). The next
  run's test author made the same mistake. A prompt is a hint, not a control.
- PLAN.md section 6 describes the end state, where principles and "assumed" answers settle most
  questions quietly. The human's rule is the opposite for now: every judgment question is shown until
  the driver has earned trust. The resolver has no setting for that, so each stage was patched
  separately, and the second run still let a principle settle a scope question without a card.

## 4. The plan

Four changes. Each replaces special cases with one rule, and the first two remove more code than
they add.

### Change 1: the driver measures the spec tests on their own

Add one line to a repo's `flow.yaml`: the command that runs named test files, for example
`check.tests: "<runner> {files}"`. The driver fills in absolute paths. `doctor` checks the command
once by running it on an existing test file.

With that, "are this flow's spec tests red?" is an exit code. The driver stops reading runner output
to make decisions. Runner output is still trimmed and shown to workers and to the human, but nothing
is routed on it.

Removed: the spec-file matching in `implement.py` (`_spec_files_in`, `_blocked_spec_files`), the
spec-test guess in `heal.py`, and the failed-test path parsing used for routing.

Cost in checks: one run of a handful of test files, which takes seconds. It is not the fast check
and not the full check.

Since #1164 this is required, not optional: a ticket with test files stops as `config` until `check.tests` is set, and
the fast check never stands in for it. The set is wider than the spec tests (every test case file the flow added or
changed counts), it runs after implement and once per fix attempt, and each result is recorded for its git tree. Test
files pytest would never collect are reported. See PLAN.md sections 7.3 to 7.6.

### Change 2: diagnose before fixing

After the last unit lands, the driver does this, in order:

1. Run the spec tests alone.
2. **If they are red, the judge goes first.** It reads the tests, the code and the failure, and
   rules: code wrong, test wrong, or spec wrong. No fixer has touched anything yet.
   - Code wrong: a fixer gets the judge's reason and fixes the code.
   - Test wrong, and the correction does not weaken the test: the judge's edit is applied, as today.
   - Test wrong with a weakening edit, or spec wrong: a card for the human, as today.
   Then the spec tests run again. Two rounds at most, then a stop that says what the judge found.
3. Only when the spec tests are green does the fast check run. A red there is the code's fault
   (the base is assumed green), so the fixer handles it exactly as it does now.

Every red now has an owner, decided before any edit. A fixer is never asked to satisfy a test that
nobody has vouched for, so there is nothing to undo afterwards. A blocked fixer after step 3 is a
plain stop again, and the `blocked` row in the stop table goes back to one line.

Removed: the blocked-fixer-to-judge route, the "deferred red" bookkeeping for units still to come,
and decisions 22, 25 and 44's special cases.

### Change 3: one trust setting for questions

Add `questions.trust: low | normal` to `flow.yaml`, default `low`.

- At `low`, a principle or a step's recommendation never answers a judgment question. It is shown
  on the card as the recommendation, with the principle named, and the human approves or overrules.
- Facts are still checked by a scout, and the driver's own bookkeeping is still never shown. Those
  are not judgment.
- `normal` is today's section 6 behaviour. The human turns it on per repo when ready.

This is one branch in the resolver, which every stage already goes through. The per-stage patches
stay but stop being the only guard.

### Change 4: test the promises, not the last bug

Today the implement stage has eleven tests, most written to pin one trial failure each, all using
check output shaped like one runner. Replace that habit with a short fixed set of scenarios, run
through the whole implement stage with the fake binary:

1. The spec test is wrong and the code is right.
2. The code is wrong and the spec test is right.
3. Both are wrong.
4. The spec tests pass and an existing test is broken by the change.
5. The spec tests pass and lint is red.

Each scenario asserts the same three promises:

- the stage ends green, at a card with options, or at a stop that names its cause, and nothing else;
- no fixer runs while the spec tests are red and unjudged;
- no routing decision depends on the text of check output (the scenarios run with output from two
  differently shaped runners and must behave the same).

A new trial failure then means either a broken promise, which is a real bug, or a missing promise,
which is a design conversation. It no longer means another special case.

## 5. What this plan leaves out on purpose

- **Stopping the test author from guessing data.** With change 2, a wrong test costs one judge call
  and one edit instead of a dead flow. Preventing every wrong test is not needed, and the prompt
  text stays as a hint.
- **Running the spec tests the moment they are written.** A test with bad setup fails at birth in a
  way that looks the same as "the behaviour is not built yet", so the run would not have caught
  either trial failure. Worth revisiting only if tests that never fail turn up.
- **Any new stage, role or model call.** The judge already exists. It moves earlier.
- **The repo-process family.** It is settled.

## 6. Order of work and how we will know it worked

1. Change 1, with `doctor` support and the config line for the trial repo.
2. Change 2, with change 4's scenarios written first so they fail for the right reasons.
3. Change 3.
4. Update PLAN.md sections 5, 6, 7.3 and 7.4 and record the decisions in PROGRESS.md.
5. Run the same small ticket a third time. Success is reaching the merge gate, with any wrong spec
   test corrected by the judge and recorded, and every judgment question shown as a card.

Size: roughly two days of driver work. Net lines of driver code should go down.
