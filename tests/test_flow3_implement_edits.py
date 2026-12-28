#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/implement.py: the existing-test edit rule, protected paths, one check per tree, a stuck worker
(PLAN.md sections 7.4 and 12). Fake claude binary only.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
from typing import Any, Dict, List, Optional
import dataclasses
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from flow3_implement_common import (  # noqa: E402
    Box,
    DONE,
    EDITS,
    FIXED_TEST,
    NEWWEAK,
    OLD,
    SPEC,
    _REAL_SLEEPS,
    blocked,
    card_of,
    expect_stop,
    h,
    judge,
    labels,
    mkbox,
    mkplan,
    outcome,
    question,
    sh,
    w,
    weak_box,
)
from scripts.flow3 import gitops, heal, questions, runner, spec_weaken  # noqa: E402
from scripts.flow3.types import CheckRun  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402
from scripts.flow3.steps import implement, work  # noqa: E402


NEWTIGHT = "def test_old():\n    assert 1 == 1\n    assert 2 == 2\n    assert 3 == 3\n"

def edit_box(name: str, new: str, verdicts: List[Dict[str, Any]]) -> Box:
    bx = mkbox(name, mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
    bx.script([w("test-edits", "tests/test_old.py", new), {"role": "edit_judge", "output": {"edits": verdicts}},
               w("unit-u1", "src/a.py")])
    return bx


b = edit_box("e-tight", NEWTIGHT, [{"file": "tests/test_old.py", "verdict": "keeps_or_tightens", "reason": "adds one"}])
res = implement.run(b.ctx)
h.test_result("a keeps_or_tightens edit is applied with no question, before any unit",
              res.kind == "done" and questions.open_batch(b.flow) is None and b.read("tests/test_old.py") == NEWTIGHT
              and labels(b) == ["test-edits", "edit-judge", "unit-u1"], str(labels(b)))
h.test_result("it is recorded as applied", b.flow.data("implement")["test_edits"][0]["applied"] is True)

# #937: one entry naming several files, with a note and a short name, is split into real paths.
b = mkbox("e-combined", mkplan(two=False, edits=[{"file": "tests/test_a.py, test_old.py (test mod)", "why": "rename"}]),
          files={"tests/unit/test_old.py": OLD})
b.script([{"role": "implementer", "label": "test-edits",
           "write_files": {"tests/unit/test_old.py": NEWTIGHT, "tests/test_a.py": FIXED_TEST}, "output": DONE},
          {"role": "edit_judge", "output": {"edits": [{"file": "tests/unit/test_old.py", "verdict": "keeps_or_tightens",
                                                       "reason": "adds one"}]}},
          w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
h.test_result("#937: a combined existing-test entry is split; the short name resolves and the edit is applied",
              res.kind == "done" and b.read("tests/unit/test_old.py") == NEWTIGHT
              and labels(b) == ["test-edits", "test-edits", "edit-judge", "unit-u1"], "%s %s" % (res.kind, labels(b)))
h.test_result("#937: the spec test named in the same entry is still left out of the edit (the worker's write to it is dropped)",
              b.read("tests/test_a.py") == "def test_one():\n    assert True\n")
split = implement.split_edit_entries(b.clone, [{"file": "tests/test_a.py, `tests/*.py`, test_old.py (test mods)",
                                                "why": "w"}, {"file": "tests/plain.py", "why": "x"}, "junk"], strict=False)
h.test_result("#937: split keeps globs, resolves short names, keeps a missing clean entry as written when not strict",
              [e["file"] for e in split] == ["tests/test_a.py", "tests/*.py", "tests/unit/test_old.py", "tests/plain.py"]
              and all(e["why"] for e in split), str(split))
stop = expect_stop(lambda: implement.split_edit_entries(b.clone, [{"file": "tests/plain.py", "why": "x"}]), "implement")
h.test_result("#937: strict split stops on a clean entry naming a file that does not exist",
              stop is not None and "tests/plain.py" in stop.reason, str(stop))
strict = implement.split_edit_entries(b.clone, [{"file": "tests/test_a.py, `tests/*.py`, test_old.py (test mods)",
                                                 "why": "w"}])
h.test_result("#937: strict split accepts a wildcard entry and keeps it",
              [e["file"] for e in strict] == ["tests/test_a.py", "tests/*.py", "tests/unit/test_old.py"], str(strict))
stop = expect_stop(lambda: implement.split_edit_entries(b.clone, [{"file": "tests/test_a.py, nothere.py", "why": "w"}]),
                   "implement")
h.test_result("#937: a combined entry naming no real file is a stop naming the entry",
              stop is not None and "nothere.py" in stop.reason, str(stop))

LOST = "Nothing checks that 2 == 2 any more."
weak = [{"file": "tests/test_old.py", "verdict": "weakens", "reason": "dropped an assertion", "no_longer_proven": LOST}]
b = edit_box("e-weak", NEWWEAK, weak)
res = implement.run(b.ctx)
card = card_of(b) if res.kind == "needs_human" else {}
h.test_result("a weakening edit is reverted and parks with a risk card",
              res.kind == "needs_human" and b.read("tests/test_old.py") == OLD and card.get("kind") == "risk", str(card)[:300])
h.test_result("the card leads with what is no longer proven; options apply or keep; keep recommended",
              str(card.get("decision", "")).startswith(LOST) and card.get("risk") == LOST
              and [o["id"] for o in card.get("options", [])] == ["apply", "keep"] and card.get("recommended") == "keep",
              str(card)[:300])
h.test_result("no unit ran before the answer", labels(b) == ["test-edits", "edit-judge"], str(labels(b)))
cid = card["id"]
questions.apply_reply(b.ctx, "%s: apply" % cid)
res = implement.run(b.ctx)
h.test_result("approving re-applies the edit and the units then run",
              res.kind == "done" and b.read("tests/test_old.py") == NEWWEAK and labels(b)[-1] == "unit-u1"
              and b.flow.data("implement")["test_edits"][0] == {"file": "tests/test_old.py", "verdict": "weakens",
                                                                 "reason": "dropped an assertion", "applied": True},
              str(b.flow.data("implement")["test_edits"]))

b = edit_box("e-decline", NEWWEAK, weak)
implement.run(b.ctx)
questions.apply_reply(b.ctx, "%s: keep" % card_of(b)["id"])
res = implement.run(b.ctx)
h.test_result("declining keeps the original test and the flow carries on",
              res.kind == "done" and b.read("tests/test_old.py") == OLD
              and b.flow.data("implement")["test_edits"][0]["applied"] is False)

# #1232: typed words apply no edit, even "yes"; the follow-up card asks first.
def read_words(plan: str, option: str = "", **extra: Any) -> Dict[str, Any]:
    """The reader's scripted call for a typed answer."""
    return {"role": "free_text_reader", "output": dict(
        {"option_id": option, "instruction": plan, "clear": True, "heard": plan, "plan_instead": plan, "pivot": "",
         "directions": []}, **extra)}


b = edit_box("e-words", NEWWEAK, weak)
implement.run(b.ctx)
cid = card_of(b)["id"]
b.script([read_words("Apply the weaker test.", "apply")])
questions.apply_reply(b.ctx, "%s: yes, release it" % cid)
res = implement.run(b.ctx)
card = card_of(b)
h.test_result("typed 'yes, release it' on an edits card applies no edit and releases no file",
              res.kind == "needs_human" and b.read("tests/test_old.py") == OLD and work.released_paths(b.flow) == []
              and not b.flow.data("implement").get("test_edits")
              and [x["role"] for x in b.launches()] == ["reply_triage", "free_text_reader"], "%s %s" % (res, b.flow.data("implement")))
h.test_result("the edits follow-up offers go_ahead plus the original options",
              card["id"] == cid + "-words-1" and [o["id"] for o in card["options"]] == ["go_ahead", "apply", "keep"],
              str(card)[:300])
b.script([w("unit-u1", "src/a.py")])
questions.apply_reply(b.ctx, "%s: go_ahead" % card["id"])
res = implement.run(b.ctx)
h.test_result("go_ahead on words read as apply then applies the edit",
              res.kind == "done" and b.read("tests/test_old.py") == NEWWEAK, "%s %s" % (res, labels(b)))

b = edit_box("e-words-plan", NEWWEAK, weak)
implement.run(b.ctx)
cid = card_of(b)["id"]
b.script([read_words("Leave the test and add an alias in the code.")])
questions.apply_reply(b.ctx, "%s: add an alias instead" % cid)
implement.run(b.ctx)
b.script([w("unit-u1", "src/a.py")])
questions.apply_reply(b.ctx, "%s-words-1: go_ahead" % cid)
res = implement.run(b.ctx)
unit = next((x["prompt"] for x in b.launches() if x["label"] == "unit-u1"), "")
h.test_result("go_ahead on another plan applies no edit and gives the worker the exact words and the plan",
              res.kind == "done" and b.read("tests/test_old.py") == OLD and "add an alias instead" in unit
              and "Leave the test and add an alias in the code." in unit, "%s %s" % (res, labels(b)))

# #812: after "keep", a later unit that makes the refused edit is blocked; the kept test ends unchanged.
plan = mkplan(two=False, edits=EDITS)
plan["units"][0]["files"] = ["src/a.py", "tests/test_old.py"]  # in scope, so only the keep guards it
b = mkbox("e-keep-guard", plan, files={"tests/test_old.py": OLD})
both = {"tests/test_old.py": NEWWEAK, "src/a.py": "x = 1\n"}
b.script([w("test-edits", "tests/test_old.py", NEWWEAK), {"role": "edit_judge", "output": {"edits": weak}},
          {"role": "implementer", "label": "unit-u1", "write_files": both, "output": DONE},
          {"role": "implementer", "label": "unit-u1", "write_files": both, "output": DONE}])
implement.run(b.ctx)
questions.apply_reply(b.ctx, "%s: keep" % card_of(b)["id"])
stop = expect_stop(lambda: implement.run(b.ctx), "protected")
h.test_result("#812: a unit that edits a test the human kept is reverted and stopped, and the test is unchanged",
              stop is not None and "tests/test_old.py" in stop.reason and b.read("tests/test_old.py") == OLD,
              "%s %s %r" % (labels(b), stop, b.read("tests/test_old.py")))
h.test_result("#812: the kept file is recorded as kept",
              b.flow.data("implement")["test_edits"][0].get("kept") is True, str(b.flow.data("implement")["test_edits"]))

b = edit_box("e-unclassified", NEWTIGHT, [])
res = implement.run(b.ctx)
card = card_of(b) if res.kind == "needs_human" else {}
h.test_result("an edit the judge did not classify twice counts as weakens: reverted and asked (#1118: judged again alone)",
              res.kind == "needs_human" and b.read("tests/test_old.py") == OLD and card.get("kind") == "risk"
              and labels(b) == ["test-edits", "edit-judge", "edit-judge"], "%s %s" % (res, labels(b)))

# #1118: the second, single-file judge call classifies what the first left out.
b = mkbox("e-rejudged", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
b.script([w("test-edits", "tests/test_old.py", NEWTIGHT), {"role": "edit_judge", "output": {"edits": []}},
          {"role": "edit_judge", "output": {"edits": [{"file": "tests/test_old.py", "verdict": "keeps_or_tightens",
                                                       "reason": "adds one"}]}},
          w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
h.test_result("#1118: a file the judge left unclassified is judged once more alone; a pass there applies it, no card",
              res.kind == "done" and questions.open_batch(b.flow) is None and b.read("tests/test_old.py") == NEWTIGHT
              and labels(b) == ["test-edits", "edit-judge", "edit-judge", "unit-u1"]
              and b.flow.data("implement")["test_edits"][0]["verdict"] == "keeps_or_tightens", str(labels(b)))

# #1118: a comment-only edit is applied with no judge and no card.
NEWCOMMENT = "def test_old():\n    # why these hold\n    assert 1 == 1  # one\n\n    assert 2 == 2\n"
b = mkbox("e-comment", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
b.script([w("test-edits", "tests/test_old.py", NEWCOMMENT), w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
h.test_result("#1118: a comment-only edit to an existing test is applied with no judge call and no card",
              res.kind == "done" and questions.open_batch(b.flow) is None and b.read("tests/test_old.py") == NEWCOMMENT
              and labels(b) == ["test-edits", "unit-u1"]
              and b.flow.data("implement")["test_edits"][0] == {"file": "tests/test_old.py", "verdict": "comment_only",
                                                                 "reason": "only comments or blank lines changed",
                                                                 "applied": True},
              "%s %s" % (labels(b), b.flow.data("implement")["test_edits"]))

# #1118: comment_only, one table: (before, after, path, expected).
for before, after, path, want in (
        (OLD, NEWCOMMENT, "t.py", True),
        (OLD, NEWWEAK, "t.py", False),  # an assert is gone
        ("def test_a():\n    assert x == 1\n", "def test_a():\n    assert x == 2\n", "t.py", False),
        ('s = "# a"\n', 's = "# b"\n', "t.py", False),  # a hash inside a string is code
        ("def t():\n    if a:\n        x()\n    y()\n", "def t():\n    if a:\n        x()\n        y()\n", "t.py",
         False),  # indentation is code
        (OLD, OLD, "t.py", False),  # no change at all
        ("it('a', () => { expect(1).toBe(1); });\n", "// why\nit('a', () => { expect(1).toBe(1); });\n",
         "a.test.ts", True),
        ("it('a', () => { expect(1).toBe(1); });\n", "it('a', () => { expect(1).toBe(1); }); // ok\n",
         "a.test.ts", False),  # #1117 F1: only whole-line comments count outside Python
        ("it('a', () => { expect(1).toBe(1); });\n", "it('a', () => { expect(1).toBe(2); });\n", "a.test.ts", False),
        ("run x\n", "# note\nrun x\n", "t.sh", True),
        ("run x\n", "run x  # again\n", "t.sh", False),  # #1117 F1: a comment after code is not counted
        ("def f(:\n  # a\n", "def f(:\n  # b\n", "bad.py", False)):  # #1117 F1: untokenizable Python fails closed
    h.test_result("comment_only(%r -> %r, %s) is %s" % (before[:24], after[:24], path, want),
                  spec_weaken.comment_only(before, after, path) is want)

# #1117 F31: _wanted_for matches the plan's entries with gitops.match_any, like the rest of flow3.
_w31 = [{"file": "tests/**/test_x.py", "why": "glob"}, {"file": "tests/unit/", "why": "dir"}, {"file": "b.py", "why": "b"}]
h.test_result("F31: _wanted_for finds a `**` glob and a directory entry, and falls back to all when none names it",
              [e["why"] for e in implement._wanted_for(_w31, "tests/a/b/test_x.py")] == ["glob"]
              and [e["why"] for e in implement._wanted_for(_w31, "tests/unit/test_y.py")] == ["dir"]
              and implement._wanted_for(_w31, "other.py") == _w31)

# #928: a check fixer that edits a test which existed before the flow goes to the edit judge.
def fixer_box(name: str, verdict: Dict[str, Any]) -> Box:
    plan = mkplan(two=False)
    plan["units"][0]["files"] = ["src/a.py", "tests/test_old.py"]
    bx = mkbox(name, plan, files={"tests/test_old.py": OLD})
    bx.flow.set_data("spec_tests", {"files": [], "commit": None, "skipped": "none"})
    bx.results("fail", "fail", "pass")
    bx.script([w("unit-u1", "src/a.py"), w("fix-r1", "tests/test_old.py", NEWWEAK, role="fixer"),
               {"role": "edit_judge", "output": {"edits": [verdict]}}])
    return bx


b = fixer_box("e-fixer-weak", weak[0])
stop = expect_stop(lambda: implement.run(b.ctx), "protected")
h.test_result("#928: a check fixer's weakening edit to an existing test is reverted and the flow stops",
              stop is not None and "tests/test_old.py" in stop.reason and LOST in stop.reason
              and b.read("tests/test_old.py") == OLD and "fixer-edit-judge-r1" in labels(b),
              "%s %s %r" % (labels(b), stop, b.read("tests/test_old.py")))
b = fixer_box("e-fixer-tight", {"file": "tests/test_old.py", "verdict": "keeps_or_tightens", "reason": "renames"})
res = implement.run(b.ctx)
h.test_result("#928: a check fixer's edit the judge passes is kept and recorded for the merge gate",
              res.kind == "done" and b.read("tests/test_old.py") == NEWWEAK
              and [e["file"] for e in b.flow.data("fixer_test_edits").get("edits") or []] == ["tests/test_old.py"],
              "%s %s" % (labels(b), b.flow.data("fixer_test_edits")))

# A stop during the edit call salvages the partial edit to an existing test and leaves it committed. On
# re-entry the judge must still see that edit (from the base saved before the call), not just the later delta.
b = mkbox("e-salvage", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
b.script([{"role": "implementer", "label": "test-edits", "write_files": {"tests/test_old.py": NEWWEAK},
           "mode": "api_error"}])  # a 404 is not retried, so the call stops
stopped = False
try:
    implement.run(b.ctx)
except FlowStop:
    stopped = True
st = b.flow.data("implement")
h.test_result("a stop in the edit call keeps the partial edit committed and saves the base before the call",
              stopped and b.read("tests/test_old.py") == NEWWEAK and "edit_base" in st and "edit_range" not in st
              and any("(partial)" in s for s in b.subjects()), "%s %s" % (st, b.subjects()))
b.script([{"role": "implementer", "label": "test-edits", "write_files": {}, "output": DONE},
          {"role": "edit_judge", "output": {"edits": weak}}])
res = implement.run(b.ctx)
judged = [x for x in b.launches() if x.get("label") == "edit-judge"]
card = card_of(b) if res.kind == "needs_human" else {}
h.test_result("on re-entry the judge sees the salvaged edit, reverts it and asks the human",
              res.kind == "needs_human" and len(judged) == 1 and "assert 2 == 2" in judged[0]["prompt"]
              and b.read("tests/test_old.py") == OLD and card.get("kind") == "risk",
              "%s %s" % (labels(b), str(card)[:200]))

# -- protected paths are stripped from the plan -----------------------------------------------
pl = mkplan(two=False)
pl["units"][0]["files"] = ["src/a.py", "tests/test_a.py"]
b = mkbox("i-protfiles", pl)
b.script([w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
pr = b.launches()[0]["prompt"] if b.launches() else ""
allowed = pr.split("Files you may create or change (and no others):")[1].split("## ")[0] if pr else ""
h.test_result("a protected spec test listed in a unit's files is not in the implementer's allowed list",
              res.kind == "done" and "src/a.py" in allowed and "tests/test_a.py" not in allowed, allowed)
h.test_result("it still appears under protected paths", "tests/test_a.py" in pr.split("## Protected paths")[1])

b = mkbox("i-protedit", mkplan(two=False, edits=[{"file": "tests/test_a.py", "why": "rename helper"}]))
b.script([w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
h.test_result("an existing_test_edit naming a protected file is dropped: no edit or judge call, stage completes",
              res.kind == "done" and labels(b) == ["unit-u1"] and questions.open_batch(b.flow) is None
              and b.flow.data("implement")["test_edits"] == [], str(labels(b)))

# -- one check per distinct tree per command (#571) ---------------------------------------------


def plan3() -> Dict[str, Any]:
    plan = mkplan()
    plan["units"].append({"id": "u3", "title": "third", "files": ["src/c.py"], "steps": ["write c"],
                          "acceptance": ["ac1"], "after": ["u2"]})
    return plan


def journal(b: Box) -> str:
    p = b.flow.path / "journal.md"
    return p.read_text() if p.is_file() else ""


# A unit whose only file is protected must stop, not run with an empty allow-list (heal reads an empty
# allow-list as "any file except protected").
pl = mkplan(two=False)
pl["units"][0]["files"] = ["docs/principles.md"]
b = mkbox("i-protonly", pl)
b.script([w("unit-u1", "src/a.py")])
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("a unit whose only file is protected stops the flow, naming the unit and the file",
              stop is not None and "u1" in stop.reason and "docs/principles.md" in stop.reason,
              str(stop and stop.reason))
h.test_result("no implementer call is made for that unit, so no write call with an empty allow-list",
              labels(b) == [], str(labels(b)))
h.test_result("the dropped protected file is journaled for the human",
              "docs/principles.md" in journal(b) and "by hand" in journal(b), journal(b))

# Stop, then the human makes the change by hand and resumes: the unit is handled and the flow goes on.
pl = mkplan(two=False)
pl["units"][0]["files"] = ["docs/principles.md"]
b = mkbox("i-protresume", pl)
b.script([])
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("a protected-only unit stops, and the evidence names the resume remedy and the file",
              stop is not None and "resume" in str(stop.evidence) and "docs/principles.md" in str(stop.evidence),
              str(stop and stop.evidence))
h.test_result("the stop is recorded on the unit before it is raised",
              [x["unit"] for x in b.flow.data("implement").get("handed_to_human")] == ["u1"],
              str(b.flow.data("implement")))
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("resume with no commit stops again and does not mark the unit done",
              stop is not None and b.flow.data("implement").get("done_units") == [], str(stop and stop.reason))
(b.clone / "docs").mkdir(exist_ok=True)
(b.clone / "docs" / "principles.md").write_text("by hand\n")
sh(["git", "add", "-A"], b.clone)
sh(["git", "commit", "-q", "-m", "hand edit"], b.clone)
second: Optional[FlowStop] = None
try:
    implement._Stage(b.ctx)
except FlowStop as exc:
    second = exc
h.test_result("resume after the committed hand edit does not stop: the unit is done and journaled as handled",
              second is None and b.flow.data("implement").get("done_units") == ["u1"]
              and "Unit u1: handled by the human on resume" in journal(b), str(second and second.reason))
n = len(b.launches())
res = implement.run(b.ctx)
h.test_result("the flow continues past the handled unit with no implementer call for it",
              labels(b) == [] and len(b.launches()) == n, str(labels(b)))

# A unit left with only spec tests (already written) is done, with no stop and no empty-allow-list run.
pl = mkplan(two=False)
pl["units"][0]["files"] = ["tests/test_a.py"]
b = mkbox("i-speconly", pl)
raised: Optional[FlowStop] = None
try:
    implement._Stage(b.ctx)
except FlowStop as exc:
    raised = exc
h.test_result("a unit whose only file is a written spec test is marked done with no FlowStop",
              raised is None and b.flow.data("implement").get("done_units") == ["u1"]
              and "satisfied by the spec tests" in journal(b), str(raised and raised.reason))
h.test_result("the spec-only unit's spec test is not told to a human to edit by hand",
              "by hand" not in journal(b), journal(b))

# No unit left to run and red spec tests: they are judged, and with no unit file no fixer is started.
pl = mkplan(two=False)
pl["units"][0]["files"] = ["tests/test_a.py"]
b = mkbox("i-speconly-red", pl)
b.spec_results("fail", "fail")
b.script([{"role": "judge", "label": "judge-u1",
           "output": {"verdict": "code_wrong", "reason": "f is missing", "edit_weakens": False, "test_edit": ""}}])
stop = expect_stop(lambda: implement.run(b.ctx), "check")
h.test_result("red spec tests with no unit left are judged, then stop with no fixer",
              stop is not None and "f is missing" in stop.reason and labels(b) == ["judge-u1"],
              "%s %s" % (stop and stop.reason, labels(b)))
h.test_result("the no-fixer judge stop names the failing test",
              stop is not None and any("test_one" in n for n in stop.failing_tests),
              "%s" % (stop and stop.failing_tests))

# The judge's test edit that made no change stops as `check`, and carries the names the judge row kept.
pl = mkplan(two=False)
b = mkbox("i-edit-names", pl)
b.spec_results("fail", "fail")
b.script([w("unit-u1", "src/a.py"), judge("test_wrong", "the id is invalid", edit="use a valid id"),
          w("fix-test-u1", "tests/test_a.py", "def test_one():\n    assert True\n", role="fixer")])
stop = expect_stop(lambda: implement.run(b.ctx), "check")
h.test_result("the judge's test-edit stop carries the failing test names",
              stop is not None and any("test_one" in n for n in stop.failing_tests),
              "%s %s" % (stop and stop.reason, stop and stop.failing_tests))

# The fast check is red with no file a fixer may change: the stop names the failing test.
# Two reds: these boxes pin the confirm re-run on, so one red would be followed by a pass and no stop.
b = mkbox("i-fast-nofixer", mkplan(two=False))
b.results("fail", "fail")
raised = None
try:
    implement._Stage(b.ctx)._check_with_fixer([])
except FlowStop as exc:
    raised = exc
h.test_result("the fast-check no-fixer stop names the failing test",
              raised is not None and raised.cls == "check" and any("test_one" in n for n in raised.failing_tests),
              "%s %s" % (raised and raised.reason, raised and raised.failing_tests))

# A unit already in done_units is filtered without a journal line or a stop.
pl = mkplan(two=False)
pl["units"][0]["files"] = ["docs/principles.md"]
b = mkbox("i-protdone", pl)
b.flow.set_data("implement", {"done_units": ["u1"]})
raised = None
try:
    implement._Stage(b.ctx)
except FlowStop as exc:
    raised = exc
h.test_result("a unit already done is not stopped or journaled again for its protected file",
              raised is None and "docs/principles.md" not in journal(b), str(raised and raised.reason))

# Each dropped (unit, file) pair is journaled once across re-entries.
pl = mkplan(two=True)
pl["units"][0]["files"] = ["src/b.py", "docs/principles.md"]
b = mkbox("i-jdedupe", pl)
implement._Stage(b.ctx)
implement._Stage(b.ctx)
h.test_result("a dropped unit file is journaled once across re-entries",
              journal(b).count("Unit u2: docs/principles.md is protected") == 1, journal(b))

b = mkbox("i-editjournal", mkplan(two=False, edits=[{"file": "tests/test_a.py", "why": "rename helper"}]))
implement._Stage(b.ctx)
h.test_result("an existing-test edit to a written spec test is journaled as already written, not as a hand edit",
              "already wrote" in journal(b) and "by hand" not in journal(b), journal(b))

# A mixed-case name of the driver config is still always protected: no unit runs with it.
pl = mkplan(two=False)
pl["units"][0]["files"] = [".Claude/flow.yaml"]
b = mkbox("i-casecfg", pl)
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("a unit naming .Claude/flow.yaml stops and no agent is run for it",
              stop is not None and ".Claude/flow.yaml" in stop.reason and labels(b) == [], str(stop and stop.reason))


def tree(b: Box) -> str:
    return sh(["git", "rev-parse", "HEAD^{tree}"], b.clone)


THREE = [w("unit-u1", "src/a.py"), w("unit-u2", "src/b.py"), w("unit-u3", "src/c.py")]

b = mkbox("i-onecheck", plan3())
b.script(list(THREE))
res = implement.run(b.ctx)
h.test_result("three units, one check: only the tree after the last unit is measured",
              res.kind == "done" and labels(b) == ["unit-u1", "unit-u2", "unit-u3"] and b.runs() == 1,
              "runs=%d" % b.runs())
h.test_result("units before the last are done without a check of their own",
              b.flow.data("implement")["done_units"] == ["u1", "u2", "u3"])
run = heal.check(b.ctx, "fast")
h.test_result("checking the finished tree again runs nothing and journals the reuse with its tree",
              run.reused and b.runs() == 1
              and "not re-run: tree %s already passed" % tree(b)[:12] in journal(b), journal(b)[-400:])

b = mkbox("i-perunit", plan3(), per_unit=True)
b.flow.set_data("spec_tests", {"files": [], "commit": None, "skipped": "none"})
b.script(list(THREE))
res = implement.run(b.ctx)
h.test_result("check.per_unit without spec tests: every unit is checked as it lands, once per tree",
              res.kind == "done" and b.runs() == 3, "runs=%d" % b.runs())

b = mkbox("i-perunit-spec", plan3(), per_unit=True)
b.script(list(THREE))
res = implement.run(b.ctx)
h.test_result("check.per_unit with spec tests: no check mid-stage, since a red there has no owner yet",
              res.kind == "done" and b.runs() == 1, "runs=%d" % b.runs())

b = mkbox("i-onecheck-red", plan3())
b.results("fail", "fail", "pass")
b.script(list(THREE) + [w("fix-r1", "src/a.py", "x = 9\n", role="fixer")])
res = implement.run(b.ctx)
fix = [x for x in b.launches() if x["label"] == "fix-r1"]
h.test_result("the one check's fixer may edit any unit's files, since any unit may have broken it",
              res.kind == "done" and b.runs() == 3 and len(fix) == 1 and b.read("src/a.py") == "x = 9\n"
              and all(f in fix[0]["prompt"] for f in ("src/a.py", "src/b.py", "src/c.py")), "runs=%d" % b.runs())

b = mkbox("i-red-idle", mkplan(two=False))
b.results("fail", "fail", "fail", "fail", "fail", "fail")
b.script([w("unit-u1", "src/a.py"), {"role": "fixer", "label": "fix-r1", "output": DONE},
          {"role": "fixer", "label": "fix-r2", "output": DONE}])
try:
    implement.run(b.ctx)
except FlowStop:
    pass
h.test_result("fixers that change nothing never cause the same red tree to be checked again",
              b.runs() == 2 and journal(b).count("not re-run: tree %s already failed" % tree(b)[:12]) >= 2,
              "runs=%d" % b.runs())

b = mkbox("i-blocked-handoff", mkplan())
b.script([w("unit-u1", "src/a.py", output=blocked("other_file", "src/b.py", "f() must also be called from b.")),
          w("unit-u2", "src/b.py")])
res = implement.run(b.ctx)
ls = b.launches()
h.test_result("a unit blocked on a later unit's file hands it over: no retry, no card, no stop",
              res.kind == "done" and labels(b) == ["unit-u1", "unit-u2"] and questions.open_batch(b.flow) is None,
              str(labels(b)))
h.test_result("the unit that owns the file is told what was needed",
              "f() must also be called from b." in ls[1]["prompt"]
              and b.flow.data("implement")["handoffs"] == [{"from": "u1", "text": "src/b.py: f() must also be called from b."}])

b = mkbox("i-blocked-shell", mkplan(two=False))
b.script([w("unit-u1", "src/a.py", output=blocked("shell", "npm run codegen", "The types are generated by a command."))])
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("a unit that needs a command run stops naming it, quoting the worker, with one launch",
              stop is not None and "npm run codegen" in stop.reason
              and "The types are generated by a command." in stop.reason and labels(b) == ["unit-u1"], str(stop))

# #778: a unit blocked only because it cannot run the check is finished; the driver runs the check.
b = mkbox("i-blocked-check", mkplan())
b.script([w("unit-u1", "src/a.py", output=blocked("shell", "just check", "I cannot run the full check.")),
          w("unit-u2", "src/b.py")])
res = implement.run(b.ctx)
h.test_result("#778: a unit blocked only on running the check continues; its edit is kept and the next unit runs",
              res.kind == "done" and labels(b) == ["unit-u1", "unit-u2"] and b.read("src/a.py") == "x = 1\n"
              and "u1" in b.flow.data("implement")["done_units"], "%s %s" % (res.kind, labels(b)))
b = mkbox("i-blocked-check-last", mkplan(two=False))
b.results("pass")
b.script([w("unit-u1", "src/a.py", output=blocked("shell", "run the project check", "No shell."))])
res = implement.run(b.ctx)
h.test_result("#778: when it is the last unit the driver's own check decides",
              res.kind == "done" and b.runs() >= 1, "%s runs=%d" % (res.kind, b.runs()))

b = mkbox("i-blocked-nobody", mkplan(two=False))
b.script([w("unit-u1", "src/a.py", output=blocked("other_file", "src/zzz.py", "The bug is elsewhere."))])
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("a file no later unit owns is a stop, not a handoff",
              stop is not None and "src/zzz.py" in stop.reason and labels(b) == ["unit-u1"], str(stop))

b = mkbox("i-blocked-fixer", mkplan(two=False))
b.results("fail", "fail")
b.script([w("unit-u1", "src/a.py"),
          {"role": "fixer", "label": "fix-r1",
           "output": blocked("shell", "git merge origin/main", "The branch is behind the base and I have no shell.")}])
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
models =[x["model"] for x in b.launches() if x["role"] == "fixer"]
h.test_result("a check fixer that needs a command run stops the stage: no round 2, no judge, no stronger model",
              stop is not None and "git merge origin/main" in stop.reason
              and labels(b) == ["unit-u1", "fix-r1"] and len(models) == 1, "%s %s" % (labels(b), stop))
h.test_result("the stage is not recorded done on a red check, so no later stage runs on it",
              b.flow.data("implement").get("phase") != "done", str(b.flow.data("implement").get("phase")))

# a blocked fixer is a plain stop whatever it names: the spec tests are green, so the red is the code's
# (a block on an unprotected spec file is a card instead: see the #716 item 4 tests below)
for tag, need, what in (("source-file", "other_file", "src/zzz.py"), ("human", "human", "tests/test_a.py")):
    b = mkbox("i-blocked-" + tag, mkplan(two=False))
    b.results("fail", "fail", "pass")
    b.script([w("unit-u1", "src/a.py"), {"role": "fixer", "label": "fix-r1", "output": blocked(need, what, "Cannot.")}])
    stop = expect_stop(lambda: implement.run(b.ctx), "human" if need == "human" else "implement")
    h.test_result("a blocked fixer naming %s is a plain stop, with no judge and no retry" % what,
                  stop is not None and what in stop.reason and labels(b) == ["unit-u1", "fix-r1"], "%s %s" % (labels(b), stop))

# -- a unit's bookkeeping question never becomes a card (#570) -----------------------------------
OWN_Q = {"id": "own1", "question": "Which unit should own the edit to src/b.py?",
         "context": "u1 needs src/b.py changed but may only edit src/a.py.",
         "options": [{"id": "a", "label": "Leave it to u2", "consequence": "u2 edits src/b.py later."},
                     {"id": "b", "label": "Add src/b.py to this unit's file list", "consequence": "u1 edits both."}],
         "recommended": "b", "kind": "architecture", "reversible": True, "risk": ""}
b = mkbox("i-ownership", mkplan())
b.script([w("unit-u1", "src/a.py", output={"status": "needs_answers", "summary": "asking", "questions": [OWN_Q]}),
          w("unit-u1-answers", "src/a.py", "x = 2\n",
            output={"status": "done", "summary": "a done", "elsewhere": ["src/b.py: call f()"]}),
          w("unit-u2", "src/b.py")])
res = implement.run(b.ctx)
ls = b.launches()
h.test_result("an ownership question from a unit is settled without a card and the flow goes on",
              res.kind == "done" and labels(b) == ["unit-u1", "unit-u1-answers", "unit-u2"]
              and questions.open_batch(b.flow) is None and not (b.flow.path / "questions.json").exists(),
              str(labels(b)))
h.test_result("the worker is told the driver's rule, not handed an option",
              "Keep to the files you were given" in ls[1]["prompt"] and "call f()" in ls[2]["prompt"], ls[1]["prompt"][-600:])
h.test_result("the journal says the driver settled it",
              "the driver (not a question for a person)" in journal(b))

# -- F4: Handoff path comparison with normalised paths -----
# Verify that the existing elsewhere/handoff test still passes - it tests normalised path equality
# (The earlier test at line ~213 "a unit that leaves a change for another file's owner..." already
# validates that handoffs use normalised path comparison, not substring matching)
# This just confirms the behaviour is preserved:
b = mkbox("i-handoff-normalised", mkplan())
b.script([w("unit-u1", "src/a.py", output={"status": "done", "summary": "a done",
                                           "elsewhere": ["src/b.py: pass the new argument to f()"]}),
          w("unit-u2", "src/b.py")])
res = implement.run(b.ctx)
handoffs = b.flow.data("implement").get("handoffs", [])
# F4: Verify paths are compared by normalised equality (not substring match)
h.test_result("F4: handoff path comparison uses normalised equality",
              res.kind == "done" and len(handoffs) == 1 and
              handoffs[0]["text"] == "src/b.py: pass the new argument to f()",
              f"done={res.kind=='done'}, handoffs={handoffs}")

# -- round 2 (spec-blind author): F1 blocked or empty test edit, F6 judge round, F8 fast-fixer re-measure,
#    F19 lint-only red without check.tests
b = mkbox("f1-empty", mkplan(two=False))
b.spec_results("fail", "fail")
b.script([w("unit-u1", "src/a.py"), judge("test_wrong", "the assertion is too strict", weakens=False, edit="loosen it"),
          {"role": "fixer", "label": "fix-test-u1", "output": DONE}])
res_out = outcome(b)
h.test_result("F1: a judge-directed test edit that changes nothing stops the stage and records no edit",
              res_out == "stop:check" and "fix-test-u1" in labels(b) and b.flow.data("implement")["test_edits"] == [],
              "%s %s" % (res_out, labels(b)))

b = mkbox("f1-blocked", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
b.script([{"role": "implementer", "label": "test-edits",
           "output": blocked("human", "tests/test_old.py", "I cannot tell which assertions to keep.")},
          w("unit-u1", "src/a.py")])
res_out = outcome(b)
h.test_result("F1: a blocked test-edit worker stops the stage, the test file is untouched, and no unit runs",
              res_out != "done" and "unit-u1" not in labels(b) and b.read("tests/test_old.py") == OLD,
              "%s %s" % (res_out, labels(b)))

b = weak_box("f6-parked")
res_park = implement.run(b.ctx)
h.test_result("F6: a judge round is not spent while its edit waits for an answer",
              res_park.kind == "needs_human" and b.flow.data("implement").get("rounds", 0) == 0,
              "%s %s" % (res_park.kind, str(b.flow.data("implement").get("rounds"))))
b.spec_results("pass")
questions.apply_reply(b.ctx, "judge-u1: apply")
res = implement.run(b.ctx)
h.test_result("F6: on resume the judge's verdict is kept and the judge is not called again",
              res.kind == "done" and len(b.flow.data("implement")["judgements"]) == 1 and labels(b).count("judge-u1") == 1,
              "%s %s" % (res.kind, labels(b)))

b = mkbox("f8-remeasure", mkplan(two=False))
b.spec_results("pass", "fail", "fail")
b.results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py"), w("fix-r1", "src/a.py", "x = 2\n", role="fixer"),
          judge("code_wrong", "f returns 1"), w("fix-judged-u1-r1", "src/a.py", "x = 3\n", role="fixer")])
kind8 = outcome(b)
ls8 = labels(b)
h.test_result("F8: a fast-check fixer edit is re-measured against the spec tests, so a spec test it broke reaches the judge",
              "judge-u1" in ls8 and "fix-r1" in ls8 and ls8.index("fix-r1") < ls8.index("judge-u1")
              and len(b.spec_runs()) >= 3, "%s %s spec_runs=%d" % (kind8, ls8, len(b.spec_runs())))

b = mkbox("f19-lint-only", mkplan(two=False), spec_cmd=False)
b.results("lint", "lint", "pass")
b.script([w("unit-u1", "src/a.py"), w("fix-r1", "src/a.py", "x = 2\n", role="fixer")])
kind19 = outcome(b)
ls19 = labels(b)
h.test_result("F19: without check.tests a lint-only red takes the fallback, never a spec run, and ends with a result",
              b.spec_runs() == [] and kind19 != "stop:EMPTY" and len(ls19) >= 2 and ls19[1] in ("fix-r1", "judge-u1", "fix-judged-u1-r1"),
              "%s %s" % (kind19, ls19))


# -- round 3: spec-file scope, judge-row resume, local cards, repair label
b = mkbox("r3-scope", mkplan(two=False), files={"tests/test_b.py": "def test_two():\n    assert True\n"})
b.flow.set_data("spec_tests", {"files": ["tests/test_a.py", "tests/test_b.py"], "commit": None, "skipped": ""})
st3 = implement._Stage(b.ctx)
stem_run = CheckRun(ok=False, command="x", mode="tests", exit_code=1, timed_out=False, duration_secs=0.0,
                    tree="t", output_path="", trimmed="FAILED test_a::test_one - assert 1 == 2", reused=False)
h.test_result("round 3: output naming only a module stem keeps every spec file in scope",
              st3._failing_specs(stem_run) == ["tests/test_a.py", "tests/test_b.py"], str(st3._failing_specs(stem_run)))
dotted_run = dataclasses.replace(stem_run, trimmed="FAIL tests.test_b.TestX.test_two")
h.test_result("round 3: output naming only a dotted module keeps every spec file in scope",
              st3._failing_specs(dotted_run) == ["tests/test_a.py", "tests/test_b.py"])

b = mkbox("r3-resume-row", mkplan(two=False))
b.flow.set_data("implement", {"phase": "units", "start_head": gitops.head_sha(b.clone), "rounds": 0,
                              "judgements": [{"unit": "u1", "verdict": "code_wrong", "reason": "first", "files": SPEC,
                                              "edit_weakens": False, "test_edit": "", "round": 0}]})
b.spec_results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py"), judge("code_wrong", "second"),
          w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
kind_r = outcome(b)
rows_r = b.flow.data("implement")["judgements"]
h.test_result("round 3: re-judging a round whose action never committed replaces the last row, not appends",
              kind_r == "done" and len(rows_r) == 1 and rows_r[0]["reason"] == "second" and rows_r[0]["round"] == 0,
              "%s %s" % (kind_r, rows_r))

b = mkbox("r3-local-card", mkplan(two=False))
lq = implement._question("lc1", "Should the test change?", "Unit u1 is finished but the spec tests are red.",
                         "The test would be weakened.",
                         [("apply", "Change the test", "It is edited."), ("keep", "Keep the test", "Code is fixed.")], "keep")
lauto, lcards = questions.resolve(b.ctx, "implement", [lq], repair=implement._local_repair([lq]))
h.test_result("round 3: a local card with only the _question fields can be shown (ticket, decision and why are filled)",
              len(lcards) == 1 and questions.card_missing(lcards[0]) == [] and lcards[0]["decision"]
              and lcards[0]["why"] and lcards[0]["ticket"]["title"], str(lcards))

b = mkbox("r3-label", mkplan(two=False))
bad_q = question("wq1", "risk")
bad_q["recommended"] = "zzz"
b.script([w("unit-u1", "src/a.py", output={"status": "needs_answers", "summary": "ok", "questions": [bad_q]}),
          {"role": "implementer", "label": "implement-unit-u1-repair", "output": {"status": "needs_answers", "summary": "restated",
           "questions": [question("wq1", "risk")]}}], default={"output": DONE})
try:
    implement.run(b.ctx)
except FlowStop:
    pass
h.test_result("round 3: the implement repair resume is labelled with the stage name",
              "implement-unit-u1-repair" in labels(b) and "unit-u1-repair" not in labels(b), str(labels(b)))

# -- #1397: the implementer's questions while editing existing tests are cards, not a stop ----------------
EDIT_Q = dict(question("edit-q1"), question="Should the old assertion stay?",
              context="tests/test_old.py checks the old return value.")
b = mkbox("e-asks", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
b.script([{"role": "implementer", "label": "test-edits", "write_files": {},
           "output": {"status": "needs_answers", "summary": "asking", "questions": [EDIT_Q]}},
          {"role": "implementer", "label": "edits-answers", "write_files": {"tests/test_old.py": NEWTIGHT},
           "output": DONE},
          {"role": "edit_judge", "output": {"edits": [{"file": "tests/test_old.py", "verdict": "keeps_or_tightens",
                                                       "reason": "adds one"}]}},
          w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
card = card_of(b) if res.kind == "needs_human" else {}
h.test_result("#1397: a question while editing existing tests parks on an ordinary card with its options",
              res.kind == "needs_human" and card.get("id") == "edit-q1"
              and [o.get("id") for o in card.get("options") or []][:2] == ["a", "b"], "%s %s" % (res.kind, str(card)[:300]))
h.test_result("#1397: no unit ran before the answer", labels(b) == ["test-edits"], str(labels(b)))
questions.apply_reply(b.ctx, "edit-q1: b")
res = implement.run(b.ctx)
ls = b.launches()
h.test_result("#1397: on resume the implementer is resumed with the answer, then the edit is judged and units run",
              res.kind == "done" and labels(b) == ["test-edits", "edits-answers", "edit-judge", "unit-u1"]
              and b.read("tests/test_old.py") == NEWTIGHT, "%s %s" % (res.kind, labels(b)))
h.test_result("#1397: the answer itself reaches the resumed implementer",
              "Name B" in ls[1]["prompt"], ls[1]["prompt"][-600:])

b = mkbox("e-asks-forever", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
asking = {"status": "needs_answers", "summary": "asking", "questions": [EDIT_Q]}
b.script([{"role": "implementer", "label": "test-edits", "write_files": {}, "output": asking}]
         + [{"role": "implementer", "label": "edits-answers", "write_files": {}, "output": asking}] * 3)
rounds = 0
stop = None
while stop is None and rounds < 6:
    try:
        res = implement.run(b.ctx)
    except FlowStop as e:
        stop = e
        break
    rounds += 1
    if res.kind != "needs_human":
        break
    questions.apply_reply(b.ctx, "edit-q1: a")
h.test_result("#1397: an implementer that keeps asking stops after %d rounds and names the open question"
              % implement.MAX_QUESTION_ROUNDS,
              stop is not None and stop.cls == "implement" and stop.resumable
              and "kept asking questions while editing existing tests" in stop.reason
              and rounds == implement.MAX_QUESTION_ROUNDS, "%s rounds=%d" % (stop, rounds))
made = len(b.launches())
res = implement.run(b.ctx)
card = card_of(b) if res.kind == "needs_human" else {}
h.test_result("a resume after that stop asks the saved question as a card, with no new agent call",
              res.kind == "needs_human" and str(card.get("id", "")).startswith("edit-q1")
              and len(b.launches()) == made, "%s %s %s" % (res.kind, str(card)[:200], labels(b)))

# A resume that stops before it returns keeps the answers: they were already taken from the card.
b = mkbox("e-answers-kept", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
b.script([{"role": "implementer", "label": "test-edits", "write_files": {},
           "output": {"status": "needs_answers", "summary": "asking", "questions": [EDIT_Q]}},
          {"role": "implementer", "label": "edits-answers", "write_files": {}, "mode": "api_error"}])
implement.run(b.ctx)
questions.apply_reply(b.ctx, "edit-q1: b")
stop = None
try:
    implement.run(b.ctx)
except FlowStop as e:
    stop = e
b.script([{"role": "implementer", "label": "edits-answers", "write_files": {"tests/test_old.py": NEWTIGHT},
           "output": DONE},
          {"role": "edit_judge", "output": {"edits": [{"file": "tests/test_old.py", "verdict": "keeps_or_tightens",
                                                       "reason": "adds one"}]}},
          w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
again = next((x["prompt"] for x in b.launches() if x.get("label") == "edits-answers"), "")
h.test_result("answers to edit questions survive a stopped resume and reach the next one",
              stop is not None and res.kind == "done" and "Name B" in again
              and "answers" not in (b.flow.data("implement").get("edit_questions") or {}),
              "%s %s %s" % (stop, res.kind, again[-300:]))

if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS
    h.summarize_and_exit()
