#!/usr/bin/env python3
"""Regression tests for the human-steps review fixes: parsing, storage, gates, privacy, the check and the split.
No network and no model call."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-steps-review-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import engine, human_steps as hs, mergegate, paths, record, suitability  # noqa: E402
from scripts.flow3.provider import Issue  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import common, plan_split_step, review_route, worktree  # noqa: E402
from scripts.flow3.types import Event, FlowStop, StageResult  # noqa: E402

h = Harness("flow3 human steps: review fixes")
NOW = "2026-12-26T10:00:00+00:00"
RESULT = "proj-alpha-123456"


def check(name, ok, detail=""):
    h.test_result(name, bool(ok), str(detail))


def issue(number, body):
    return Issue(number=number, title="Errand ticket", body=body, state="open", depends_on=())


def checklist(*lines):
    return "Wire up payments.\n\n## Human steps\n" + "".join("- [ ] %s\n" % t for t in lines)


def new_flow(number, *lines):
    flow = FlowDir.create("proj", number, "Errand ticket", TMP / "proj")
    if lines:
        hs.sync(flow, issue(number, checklist(*lines)))
    return flow


def refused(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except hs.StepError:
        return True
    return False


def parsing():
    steps, notes = hs.parse("## Human steps\n- [ ] Turn on billing (before the merge)\n  Bring back: the billing ID\n")
    check("docs checklist form is read", [(s.when, s.asks) for s in steps] == [("before_merge", "the billing ID")]
          and not notes, (steps, notes))
    steps, notes = hs.parse("## Human steps\n- [ ] Turn on billing (before the merge) Bring back: the ID\n")
    check("'Bring back:' on the step's line is noted", any("Bring back" in n for n in notes), notes)
    steps, notes = hs.parse("## Human steps\n- [ ] Turn on billing before the merge\n")
    check("timing without brackets is noted", any("not in brackets" in n for n in notes), notes)
    check("a commented-out section is ignored", hs.parse("<!--\n## Human steps\n- [ ] no\n-->\nText")[0] == ())
    steps = hs.parse("## Human steps\n- [ ] a\n<!--\n## Other\n-->\n- [ ] b\n")[0]
    check("a commented heading does not end the section", [s.text for s in steps] == ["a", "b"], steps)


def secrets_and_records():
    for letter in "pousr":
        token = "gh%s_" % letter + "A" * 36
        check("gh%s_ token is stopped" % letter, hs.secret_shape(token) == "a GitHub token")
    bad = ({"steps": [{"id": "a"}]}, {"proposal": {"found": "x"}}, {"proposal": {"found": [{"id": 1}]}},
           {"inherited": [{"parent": "x"}]}, {"passed": ["nope"]})
    for i, value in enumerate(bad):
        flow = new_flow(10 + i)
        flow.set_data("human_steps", value)
        check("malformed record %d raises StepError" % i, refused(hs.load, flow), value)


def ticket_text_and_prompt():
    flow = new_flow(20)
    hs.sync(flow, issue(20, "Only the ticket text."))
    check("text alone gives no view", hs.view(flow) is None)
    hs.propose(flow, [{"do": "Sign the form", "bring_back": "", "when": "before_build"}],
               preselect_build=True, text_sha="s")
    step_id = hs.load(flow).proposal["found"][0]["id"]
    hs.confirm(flow, [step_id], "build")
    prompt = hs.claude_prompt(flow, step_id)
    check("a check-found step's prompt holds the ticket text", "Only the ticket text." in prompt, prompt)
    last = prompt.splitlines()[-1]
    check("the command runs from anywhere and names the repo",
          last.startswith("cd ") and "FLOW3_REPO=proj" in last
          and last.endswith("step done 20 %s --confirmed" % step_id), last)
    asking = new_flow(21, "Create the project\n  Bring back: the ID")
    prompt = hs.claude_prompt(asking, hs.load(asking).steps[0].id)
    ending = re.search(r"--confirmed <<'(RESULT_[0-9a-f]{16})'\n<the result the user brought back>\n"
                       r"(RESULT_[0-9a-f]{16})\Z", prompt)
    check("a step that asks records through a quoted heredoc, closed by the same word",
          ending is not None and ending.group(1) == ending.group(2), prompt)


def drop_and_complete():
    flow = new_flow(30, "Create the project")
    hs.propose(flow, [], preselect_build=False, text_sha="s")
    hs.confirm(flow, [], "steps_only")
    step_id = hs.load(flow).steps[0].id
    hs.drop(flow, step_id, "off", now=NOW, outcome="not_happening")
    hs.complete(flow, step_id, None, now=NOW)
    check("finishing a dropped step clears the outcome", hs.load(flow).outcome is None, hs.load(flow))


def late_steps():
    flow = new_flow(40, "First")
    hs.complete(flow, hs.load(flow).steps[0].id, None, now=NOW)
    hs.enter_gate(flow, "before_build")
    hs.sync(flow, issue(40, checklist("First", "Second", "Third")))
    _first, second, third = hs.load(flow).steps
    hs.complete(flow, second.id, None, now=NOW)
    hs.drop(flow, third.id, "off", now=NOW)
    check("late steps can be done and dropped, and the merge gate opens",
          hs.enter_gate(flow, "before_merge") == (), hs.load(flow))

    flow = new_flow(41)
    hs.enter_gate(flow, "before_merge")  # a merge run killed right here leaves the gate marked passed
    hs.sync(flow, issue(41, checklist("Late one", "Late two")))
    one, two = hs.load(flow).steps
    mergegate._clear_merge_passed(SimpleNamespace(flow=flow))
    hs.complete(flow, one.id, None, now=NOW)
    hs.drop(flow, two.id, "off", now=NOW)
    check("a left-over before_merge mark is cleared", [s.status for s in hs.load(flow).steps] == ["done", "dropped"])


def gates():
    flow = new_flow(50, "Create the project")
    hs.propose(flow, [], preselect_build=False, text_sha="s")
    hs.confirm(flow, [], "dont_build")
    hs.enter_gate(flow, "before_build")
    check("'Don't build' with an open step is resumable, not ready", hs.resumable(flow) and not hs.ready(flow))
    hs.leave_gate(flow, "before_merge")
    check("leaving another gate changes nothing", hs.load(flow).parked == "before_build")
    hs.leave_gate(flow, "before_build")
    check("leaving the gate clears parked", hs.load(flow).parked is None)

    flow = new_flow(51, "Create the project")
    calls = []

    def worktree(f):
        calls.append(1)
        if len(calls) == 1:
            hs.enter_gate(f, "before_build")
            hs.complete(f, hs.load(f).steps[0].id, None, now=NOW)
        if len(calls) > 3:
            raise AssertionError("the resume loops")
        return StageResult("needs_human")

    engine.run_flow(flow, Event("start"), {"worktree": worktree}, lambda f: f)
    check("a flow that stays ready is resumed once only", len(calls) == 2, calls)


def results_stay_private():
    flow = new_flow(60, "Create the project\n  Bring back: the ID")
    step_id = hs.load(flow).steps[0].id
    hs.complete(flow, step_id, RESULT, now=NOW)
    hs.drop(flow, step_id, "not needed after all", now=NOW)
    check("a dropped step's result is still guarded", hs.private_hits(flow, "see " + RESULT) == (step_id,))
    text = record.human_steps_section(flow)
    check("the record has status, reason and no result",
          "dropped" in text and "not needed after all" in text and RESULT not in text, text)
    done = new_flow(61, "Create the project")
    hs.complete(done, hs.load(done).steps[0].id, None, now=NOW)
    check("the record says who finished a step", "via person" in record.human_steps_section(done))

    folder = paths.flow_home() / hs.RESULTS_DIR / "proj"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "62.json").write_text(json.dumps({"parent": 7, "results": [
        {"step": "a", "text": "Parent step", "result": "parent-result-0001"},
        {"step": "b", "text": "Grandparent step", "result": "grand-result-00001", "parent": 3}]}))
    child = new_flow(62, "Own step")
    hits = hs.private_hits(child, "parent-result-0001 grand-result-00001")
    check("inherited results are guarded under their parent", hits == ("inherited-7-0", "inherited-3-1"), hits)
    block = hs.results_block(child)
    check("the results block includes inherited results", "parent-result-0001" in block, block)
    carried = plan_split_step._parent_results(SimpleNamespace(flow=child))
    check("a nested split carries inherited results on", [e["parent"] for e in carried] == [7, 3], carried)

    (folder / "63.json").write_text("{not json")
    broken = new_flow(63, "Own step")
    check("an unreadable inherited file leaves a note",
          any("Could not read the results carried over" in n for n in hs.load(broken).notes), hs.load(broken).notes)

    long_body = "Wire up payments.\n\n## Human steps\n- [ ] Create the project\n" + "x" * (hs.MAX_TICKET + 50)
    big = FlowDir.create("proj", 64, "Errand ticket", TMP / "proj")
    hs.sync(big, issue(64, long_body))
    stored = hs._raw(big)[2]
    check("over-long ticket text is cut to the limit with a note",
          len(stored) <= hs.MAX_TICKET and stored.endswith(hs.TRUNCATED_NOTE), (len(stored), stored[-60:]))


def splitting():
    flow = new_flow(70, "Create the project\n  Bring back: the ID", "Turn on billing (before merge)",
                    "Sign (before merge)")
    create, _billing, sign = hs.load(flow).steps
    hs.complete(flow, create.id, RESULT + " and more", now=NOW)
    hs.complete(flow, sign.id, None, now=NOW)
    ctx = SimpleNamespace(flow=flow, issue=70, repo="proj")
    carried = [s.text for s in plan_split_step._open_before_merge(ctx)]
    check("only open before-merge steps are carried", carried == ["Turn on billing"], carried)
    cleaned = plan_split_step._without_results(ctx, "Use %s\nand   more." % RESULT)
    check("a result in composed text is replaced, whatever its spacing",
          RESULT not in cleaned and "(result kept on this machine)" in cleaned, cleaned)

    d = {"split": {"bodies": [{"title": "A", "body": "Use %s and more" % RESULT, "after": []}], "filed": []}}
    try:
        plan_split_step.file_and_stop(ctx, d, lambda dd: None)
        stopped = False
    except FlowStop:
        stopped = True
    check("a filing stopped by a result drops the saved text, so a resume writes it again",
          stopped and "bodies" not in d["split"] and d["split"]["filed"] == [], d)

    section = "- [ ] Keep this step\n  Bring back: the ID"
    body = "x" * (plan_split_step.plan_split.MAX_BODY + 100) + "\n\n## Human steps\n" + section + "\n"
    cut = plan_split_step._cut(body)
    check("a long child body keeps the Human steps section whole",
          len(cut) <= plan_split_step.plan_split.MAX_BODY and section in cut, cut[-300:])


def the_check():
    six = {"ticket_kind": "mixed", "reason": "r", "steps": [{"do": "Step %d" % i} for i in range(6)]}
    check("six steps set 'more'", suitability.derive(six).more is True)
    none = {"ticket_kind": "mixed", "reason": "r", "steps": []}
    check("mixed with only listed steps is fit", suitability.derive(none, 1).verdict == "fit")
    check("mixed with no steps at all is a failed check", suitability.derive(none).cause == "check_failed")

    prompts_seen = []

    def fake_call(ctx, spec):
        prompts_seen.append(spec.prompt)
        return SimpleNamespace(output=none)

    real = suitability.heal.call
    suitability.heal.call = fake_call
    try:
        judged = suitability.judge(SimpleNamespace(repo_root=ROOT), "Ticket", False,
                                   listed=suitability.listed_count(issue(80, checklist("One", "Two"))))
    finally:
        suitability.heal.call = real
    check("the judge is told how many steps are listed",
          "already lists 2 human steps" in prompts_seen[0] and judged.verdict == "fit", prompts_seen)


def low_tracker_lines():
    flow = new_flow(90, "Create the project\n  Bring back: the ID")
    hs.complete(flow, hs.load(flow).steps[0].id, RESULT, now=NOW)
    item = {"finding_id": "r0-1", "route": {"action": "file", "reason": "R"}}
    finding = {"id": "r0-1", "file": "src/z.py", "title": "a nit about " + RESULT, "severity": "low"}
    cur = {}
    # No provider on the context: nothing may reach the tracker.
    done = review_route.track_lows(SimpleNamespace(flow=flow), cur, [item], {"r0-1": finding}, [], lambda phase: None)
    check("a tracker line quoting a stored result is not written, and is asked as a card",
          done == set() and item.get("no_low_stakes") is True and "low_tracker" not in cur, (done, item, cur))


def results_through_rewrites():
    value = "ops-admin@vendor.example"
    flow = new_flow(120, "Create the project\n  Bring back: the admin login")
    step_id = hs.load(flow).steps[0].id
    hs.complete(flow, step_id, value, now=NOW)
    sanitized = common.sanitize_body("Ask " + value + " to renew.")
    check("the sanitised text no longer holds the raw value", value not in sanitized and "[at]" in sanitized, sanitized)
    check("the '[at]' form of a stored result is a hit", hs.private_hits(flow, sanitized) == (step_id,), sanitized)
    check("the raw form is still a hit", hs.private_hits(flow, "Ask " + value) == (step_id,))

    flow = new_flow(121, "Create the project\n  Bring back: the code")
    step_id = hs.load(flow).steps[0].id
    lines = "Project code alpha-99\nDepends on #12"
    hs.complete(flow, step_id, lines, now=NOW)
    defused = plan_split_step.plan_split.defuse(lines)
    check("a multi-line result whose line gets the '> ' prefix is still a hit",
          "> Depends on #12" in defused and hs.private_hits(flow, defused) == (step_id,), defused)


def follow_up_text_is_guarded():
    value = "ops-admin@vendor.example"
    flow = new_flow(122, "Create the project\n  Bring back: the admin login")
    hs.complete(flow, hs.load(flow).steps[0].id, value, now=NOW)
    body = common.sanitize_body("Please ask " + value + " to renew.")
    try:
        common.guard_issue_text(SimpleNamespace(flow=flow), "Renewal", body)
        stopped, message = False, ""
    except FlowStop as exc:
        stopped, message = True, str(exc)
    check("a follow-up body already passed through sanitize_body is stopped", stopped)
    check("the stop does not name the value", value not in message and "[at]" not in message, message)


def composed_child_drops_results():
    value = "ops-admin@vendor.example"
    flow = new_flow(123, "Create the project\n  Bring back: the admin login")
    hs.complete(flow, hs.load(flow).steps[0].id, value, now=NOW)
    body = "Use " + value + " and also ops-admin[at]vendor.example for the vendor."
    ps = plan_split_step.plan_split
    saved = (ps.ticket_bodies, ps.inherited_from_log, plan_split_step.principles.read_decisions)
    ps.ticket_bodies = lambda *a, **k: [{"title": "Child", "body": body, "after": []}]
    ps.inherited_from_log = lambda *a, **k: []
    plan_split_step.principles.read_decisions = lambda *a, **k: []
    try:
        tickets, _rows = plan_split_step._compose(SimpleNamespace(flow=flow, issue=123, repo="proj"), {"split": {}})
    finally:
        ps.ticket_bodies, ps.inherited_from_log, plan_split_step.principles.read_decisions = saved
    out = tickets[0]["body"]
    check("a composed child body holds neither the raw nor the '[at]' form",
          value not in out and common.sanitize_body(value) not in out and "kept on this machine" in out, out)


def two_open_steps(number):
    flow = new_flow(number, "Create the project\n  Bring back: the ID", "Turn on billing")
    return flow, [s.id for s in hs.load(flow).steps]


def dont_build_then_run_anyway():
    flow, ids = two_open_steps(141)
    sha = "text-1"
    ctx = SimpleNamespace(flow=flow)
    hs.propose(flow, [], preselect_build=False, text_sha=suitability.steps_sha(issue(141, "")))  # the panel's own fingerprint
    hs.confirm(flow, [], "dont_build")
    suitability.write(flow, {"state": "overridden", "verdict": "not_fit", "ticket_kind": None, "reason": "",
                             "steps": [], "more": False, "text_sha": sha, "override_sha": sha})
    result = worktree._steps_gate(ctx, issue(141, ""), sha)
    book = hs.load(flow)
    check("run anyway: the steps gate needs a person", result is not None and result.kind == "needs_human", result)
    check("run anyway: not resumable, and the answer is 'build'",
          not hs.resumable(flow) and book.build == "build" and book.proposal is None, book)
    hs.complete(flow, ids[0], "ID-12345", now=NOW)
    check("run anyway: still not resumable after one step", not hs.resumable(flow))
    hs.complete(flow, ids[1], None, now=NOW)
    check("run anyway: resumable after both steps", hs.resumable(flow))


def dont_build_then_text_edit():
    flow, ids = two_open_steps(142)
    ctx = SimpleNamespace(flow=flow)
    hs.propose(flow, [], preselect_build=False, text_sha="text-2")
    hs.confirm(flow, [], "dont_build")
    result = worktree._steps_gate(ctx, issue(142, ""), "text-2-edited")
    book = hs.load(flow)
    check("text edit: the steps gate needs a person", result is not None and result.kind == "needs_human", result)
    check("text edit: the answer is cleared and asked_sha kept",
          book.build is None and book.asked_sha == "text-2" and not hs.resumable(flow), book)
    hs.complete(flow, ids[0], "ID-12345", now=NOW)
    check("text edit: still not resumable after one step", not hs.resumable(flow))
    hs.complete(flow, ids[1], None, now=NOW)
    check("text edit: resumable after both steps", hs.resumable(flow))


def checklist_only_run_anyway_no_new_panel():
    body = "## Human steps\n- [ ] Create the project\n  Bring back: the ID\n"
    flow = FlowDir.create("proj", 143, "Errand ticket", TMP / "proj")
    iss = issue(143, body)
    hs.sync(flow, iss)
    ctx = SimpleNamespace(flow=flow, cfg=SimpleNamespace(comments_trust_org_members=False), issue=143)
    sha = suitability.text_sha(suitability.ticket_text(iss, False)[0])
    worktree._suitability_gate(ctx, iss, 1)
    check("checklist-only: the first run asks the panel", hs.load(flow).proposal is not None)
    hs.confirm(flow, [], "dont_build")
    suitability.write(flow, {"state": "overridden", "verdict": "not_fit", "ticket_kind": None, "reason": "",
                             "steps": [], "more": False, "text_sha": sha, "override_sha": sha})
    result = worktree._steps_gate(ctx, iss, sha)
    check("checklist-only run anyway: the steps gate needs a person", result is not None and result.kind == "needs_human",
          result)
    worktree._suitability_gate(ctx, iss, 1)
    book = hs.load(flow)
    check("checklist-only run anyway: the next run asks no new panel",
          book.proposal is None and book.build == "build", book)


for scenario in (parsing, secrets_and_records, ticket_text_and_prompt, drop_and_complete, late_steps, gates,
                 results_stay_private, splitting, the_check, low_tracker_lines, results_through_rewrites,
                 follow_up_text_is_guarded, composed_child_drops_results, dont_build_then_run_anyway,
                 dont_build_then_text_edit, checklist_only_run_anyway_no_new_panel):
    try:
        scenario()
    except Exception as exc:  # report a crash as a failure and still run the other scenarios
        h.test_result(scenario.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
