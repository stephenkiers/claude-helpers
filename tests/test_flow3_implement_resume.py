#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/implement.py: blocked workers, one-attempt releases and what survives a stop and re-entry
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
)
from scripts.flow3 import gitops, heal, mergegate, questions, runner  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402
from scripts.flow3.steps import implement  # noqa: E402


# -- hardening follow-ups -----------------------------------------------------------------------
def judge_files(verdict: str, files: List[str], reason: str = "because") -> Dict[str, Any]:
    return {"role": "judge", "output": {"verdict": verdict, "reason": reason, "edit_weakens": False,
                                         "test_edit": "", "test_files": files}}


TWO_SPECS = {"tests/test_b.py": "def test_two():\n    assert True\n"}


def two_spec_box(name: str) -> Box:
    bx = mkbox(name, mkplan(two=False), files=TWO_SPECS)
    bx.flow.set_data("spec_tests", {"files": ["tests/test_a.py", "tests/test_b.py"], "commit": None, "skipped": ""})
    bx.spec_results("fail", "fail", "pass")
    return bx


b = two_spec_box("fu-narrow")
b.script([w("unit-u1", "src/a.py"), judge_files("code_wrong", ["tests/test_b.py", "tests/elsewhere.py"]),
          w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
outcome(b)
h.test_result("F13: the judge's named spec files narrow the row, and a file outside the spec files is ignored",
              b.flow.data("implement")["judgements"][0]["files"] == ["tests/test_b.py"],
              str(b.flow.data("implement")["judgements"]))
b = two_spec_box("fu-narrow-none")
b.script([w("unit-u1", "src/a.py"), judge_files("code_wrong", []),
          w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
outcome(b)
h.test_result("F13: a judge that names no files keeps every spec file",
              b.flow.data("implement")["judgements"][0]["files"] == ["tests/test_a.py", "tests/test_b.py"])
b = two_spec_box("fu-narrow-outside")
b.script([w("unit-u1", "src/a.py"), judge_files("code_wrong", ["tests/elsewhere.py"]),
          w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
outcome(b)
h.test_result("F13: a judge that names only files outside the spec files keeps every spec file",
              b.flow.data("implement")["judgements"][0]["files"] == ["tests/test_a.py", "tests/test_b.py"])

# the MAX-judge-rounds stop, resumed, starts a fresh budget instead of re-raising at once
b = mkbox("fu-cap-resume", mkplan(two=False))
b.spec_results("fail", "fail", "fail", "fail", "fail", "fail", "fail")
b.script([w("unit-u1", "src/a.py"), judge("code_wrong", "f returns 1"), w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer"),
          judge("code_wrong", "f returns 1"), w("fix-judged-u1-r2", "src/a.py", "x = 3\n", role="fixer")])
k1 = outcome(b)
st1 = b.flow.data("implement")
b.spec_results("pass")
b.script([])
k2 = outcome(b)
h.test_result("a stop at the judge-round cap is marked, and a resume clears the counter and gets past it",
              k1 == "stop:check" and st1.get("cap_reached") is True and k2 == "done"
              and not b.flow.data("implement").get("cap_reached") and b.flow.data("implement")["rounds"] == 0,
              "%s %s %s" % (k1, k2, b.flow.data("implement")))

# an apply answer whose edit lands nothing: the stop clears pending and records the unapplied outcome
b = mkbox("fu-apply-stop", mkplan(two=False))
b.spec_results("fail", "fail")
b.script([w("unit-u1", "src/a.py"), judge("test_wrong", "too strict", weakens=True, edit="drop it"),
          {"role": "fixer", "label": "fix-test-u1", "output": DONE}])
r0 = implement.run(b.ctx)
questions.apply_reply(b.ctx, "judge-u1: apply")
try:
    implement.run(b.ctx)
    stopped = False
except FlowStop:
    stopped = True
st4 = b.flow.data("implement")
h.test_result("an apply answer whose edit changes nothing stops, clears pending and records the unapplied edit",
              r0.kind == "needs_human" and stopped and st4["pending"] == {}
              and [e["applied"] for e in st4["test_edits"]] == [False] and st4["rounds"] == 1, str(st4))
b.spec_results("pass")
b.script([w("fix-judged-u1-r2", "src/a.py", "x = 9\n", role="fixer")])
h.test_result("and a resume after that stop does not replay the answered card", outcome(b) in ("done", "stop:check")
              and "judge-u1" not in labels(b), str(labels(b)))

# F19: with no check.tests the fast check never stands in for the ticket's tests, so a lint red is not judged
b = mkbox("fu-lint-route", mkplan(two=False), spec_cmd=False)
b.results("lint", "lint", "pass", "pass", "pass")
b.script([w("unit-u1", "src/a.py"), w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
kl = outcome(b)
h.test_result("F19: without check.tests the stage stops as config before a unit or a check",
              kl == "stop:config" and labels(b) == [] and b.runs() == 0, "%s %s" % (kl, labels(b)))
b.ctx.cfg = dataclasses.replace(b.ctx.cfg, check_tests="true {files}")
b.script([w("unit-u1", "src/a.py"), w("fix-r1", "src/a.py", "x = 2\n", role="fixer")])
kl = outcome(b)
h.test_result("F19: after check.tests is set, a lint-only red goes to a check fixer with no judge call",
              kl == "done" and labels(b) == ["unit-u1", "fix-r1"] and b.flow.data("implement")["judgements"] == [],
              "%s %s" % (kl, labels(b)))


# -- tests_cannot_run: no fixer, no round spent, and a resume measures again -----------------------
from scripts.flow3.steps import work  # noqa: E402

b = mkbox("i-cannot-run", mkplan(two=False))
b.spec_results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py"), judge("tests_cannot_run", "RUNNERMARK cannot load this file")])
stop = expect_stop(lambda: implement.run(b.ctx), "config")
h.test_result("tests_cannot_run stops as config with the judge's reason and the command, and no fixer ran",
              stop is not None and "RUNNERMARK" in stop.reason and "check.py" in stop.reason
              and labels(b) == ["unit-u1", "judge-u1"], "%s %s" % (labels(b), stop and stop.reason))
b.script([])
res = implement.run(b.ctx)
h.test_result("after the command is fixed a resume re-enters the last unit, measures again and finishes: no judge, no fixer",
              res.kind == "done" and labels(b) == ["unit-u1"] and b.flow.data("implement")["rounds"] == 0,
              "%s %s" % (res.kind, labels(b)))

# -- human directions reach the judge prompt -----------------------------------------------------
b = mkbox("i-directions", mkplan(two=False))
b.flow.set("directions", [{"text": "Keep the fix minimal"}, {"text": "Prefer the simpler implementation"}])
b.spec_results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py"), judge("code_wrong", "f returns 1"), w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
res = implement.run(b.ctx)
judge_launch = next((x for x in b.launches() if x["role"] == "judge"), None)
h.test_result("human directions appear in the judge prompt",
              judge_launch is not None and "Keep the fix minimal" in judge_launch["prompt"]
              and "Prefer the simpler implementation" in judge_launch["prompt"],
              str(judge_launch["prompt"] if judge_launch else "no judge launch"))

# -- a per-pattern check.tests: files are grouped by command, each command runs once ---------------
b = mkbox("i-grouped", mkplan(two=False))
spec_cmd = str(b.ctx.cfg.check_tests)
b.ctx.cfg = dataclasses.replace(b.ctx.cfg, check_tests=None, check_tests_by_pattern=(
    ("*.rs", spec_cmd.replace("{files}", "{names}")), ("*", spec_cmd)))
run = work.run_spec_tests(b.ctx, ["tests/test_a.py", "crate/a_test.rs", "tests/test_b.py"])
grouped = b.spec_runs()
py_runs = [r for r in grouped if r != "a_test"]
h.test_result("a mapping runs one command per group of files and is green when every group is",
              run.ok and len(grouped) == 2 and "a_test" in grouped and len(py_runs) == 1
              and "test_a.py" in py_runs[0] and "test_b.py" in py_runs[0] and "a_test" not in py_runs[0],
              "%s %s" % (run.ok, grouped))
# a red is confirmed by one immediate re-run, so it is scripted twice
b.spec_results("pass", "fail", "fail")
run = work.run_spec_tests(b.ctx, ["tests/test_c.py", "crate/b_test.rs"])
h.test_result("a red group makes the result red", not run.ok and len(b.spec_runs()) == 5, "%s %s" % (run.ok, b.spec_runs()))
b.ctx.cfg = dataclasses.replace(b.ctx.cfg, check_tests_by_pattern=(("*.py", spec_cmd),))
stop = expect_stop(lambda: work.run_spec_tests(b.ctx, ["tests/test_a.py", "crate/a_test.rs"]), "config")
h.test_result("measuring a file with no command is a config stop, never a silent skip",
              stop is not None and "crate/a_test.rs" in stop.reason, str(stop))

# -- a red group measured first is not masked by a later green group -----------
b6 = mkbox("i-grouped-red-first", mkplan(two=False))
spec_cmd6 = str(b6.ctx.cfg.check_tests)
b6.ctx.cfg = dataclasses.replace(b6.ctx.cfg, check_tests=None, check_tests_by_pattern=(
    ("*.rs", spec_cmd6.replace("{files}", "{names}")), ("*", spec_cmd6)))
# Red Rust group first, then green Python group
b6.spec_results("fail", "fail", "pass")
run6 = work.run_spec_tests(b6.ctx, ["crate/a_test.rs", "tests/test_a.py"])
h.test_result("a red group run first makes the result red even when a later group is green",
              not run6.ok and len(b6.spec_runs()) == 2, "%s %s" % (run6.ok, b6.spec_runs()))
h.test_result("the result carries the red group's command",
              "a_test" in run6.command, run6.command)

# -- a parked implementer resumed with answers: the turn cap after every file is written (done_when) ----
pl_resume = mkplan(two=False)
pl_resume["units"][0]["files"] = ["src/a.py", "src/b.py"]
b = mkbox("i-resume-done", pl_resume)
b.script([{"role": "implementer", "label": "unit-u1",
           "output": {"status": "needs_answers", "summary": "asking", "questions": [question("q-park", "risk")]}},
          {"role": "implementer", "label": "unit-u1-answers", "mode": "max_turns",
           "write_files": {"src/a.py": "x = 2\n", "src/b.py": "x = 2\n"}}])
r_park = implement.run(b.ctx)
parked = card_of(b) if r_park.kind == "needs_human" else {}
h.test_result("the implementer's question parks the unit on a risk card",
              r_park.kind == "needs_human" and parked.get("id") == "q-park", "%s %s" % (r_park.kind, str(parked)[:200]))
questions.apply_reply(b.ctx, "q-park: a")
res = implement.run(b.ctx)
h.test_result("resumed with answers, a turn cap after all files are written returns for the stage to verify: one resume, no continuation, no escalation, the check runs, and the stage is done",
              res.kind == "done" and labels(b) == ["unit-u1", "unit-u1-answers"] and b.runs() == 1
              and any("every file present" in str(e.get("action")) for e in b.flow.events() if e.get("kind") == "heal"),
              "%s %s runs=%d" % (res.kind, labels(b), b.runs()))

# -- #716 item 4: a fixer blocked on unprotected spec files becomes a card -------------------------------
def blocked_fixer_box(name: str, what: str, protected: Optional[List[str]] = None) -> Box:
    bx = mkbox(name, mkplan(two=False), protected=protected)
    bx.results("fail", "fail", "pass")
    bx.script([w("unit-u1", "src/a.py"),
               {"role": "fixer", "label": "fix-r1", "output": blocked("other_file", what, "The lint error is in a spec test.")}])
    return bx


b = blocked_fixer_box("i-card", "cannot edit tests/test_a.py (E741 on line 3)")
res = implement.run(b.ctx)
card = card_of(b) if res.kind == "needs_human" else {}
h.test_result("a fixer blocked on an unprotected spec file parks on a card, not a stop, offering release / fixed / stop",
              res.kind == "needs_human" and card.get("id") == "blocked-spec-files" and card.get("recommended") == "release"
              and [o["id"] for o in card.get("options", [])] == ["release", "fixed", "stop"]
              and "tests/test_a.py" in str(card), str(card)[:300])
h.test_result("nothing is released while the card is open", work.released_paths(b.flow) == [])
b.results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py", "x = 3\n"),
          {"role": "fixer", "label": "fix-r1", "write_files": {"tests/test_a.py": "def test_one():\n    assert 2 == 2\n"},
           "output": DONE}])
questions.apply_reply(b.ctx, "blocked-spec-files: release")
res = implement.run(b.ctx)
h.test_result("answering release lets the blocked worker edit the spec file for that attempt, then the stage finishes",
              res.kind == "done" and b.read("tests/test_a.py") == "def test_one():\n    assert 2 == 2\n", "%s %s" % (res.kind, labels(b)))
h.test_result("the release ends with the attempt", work.released_paths(b.flow) == [] and not work.resume_release_active(b.flow),
              str(b.flow.data("fix_progress")))

def read_words(plan: str, option: str = "", **extra: Any) -> Dict[str, Any]:
    """The reader's scripted call for a typed answer."""
    return {"role": "free_text_reader", "output": dict(
        {"option_id": option, "instruction": plan, "clear": True, "heard": plan, "plan_instead": plan, "pivot": "",
         "directions": []}, **extra)}


# #1232: typed words release nothing and edit no test; the follow-up card asks first
b = blocked_fixer_box("i-card-words", "cannot edit tests/test_a.py")
implement.run(b.ctx)
b.script([read_words("Fix the import in src/a.py and leave the spec test.")])
questions.apply_reply(b.ctx, "blocked-spec-files: yes, release it")
res = implement.run(b.ctx)
card = card_of(b)
h.test_result("typed 'yes, release it' on a blocked card releases nothing and raises the follow-up",
              res.kind == "needs_human" and work.released_paths(b.flow) == [] and not b.flow.data("card_release")
              and card["id"] == "blocked-spec-files-words-1"
              and [o["id"] for o in card["options"]] == ["go_ahead", "release", "fixed", "stop"]
              and [x["role"] for x in b.launches()] == ["reply_triage", "free_text_reader"], "%s %s" % (res, card))
b.results("pass")
b.script([w("unit-u1", "src/a.py", "x = 3\n")])
questions.apply_reply(b.ctx, "blocked-spec-files-words-1: go_ahead")
res = implement.run(b.ctx)
prompts_seen = " ".join(x["prompt"] for x in b.launches())
h.test_result("go_ahead on the blocked follow-up works to the agreed plan, still with nothing released",
              res.kind == "done" and work.released_paths(b.flow) == [] and not b.flow.data("card_release")
              and "yes, release it" in prompts_seen and "Fix the import in src/a.py" in prompts_seen,
              "%s %s" % (res, labels(b)))

b = mkbox("fu-judge-words", mkplan(two=False))
b.spec_results("fail", "fail")
b.script([w("unit-u1", "src/a.py"), judge("test_wrong", "too strict", weakens=True, edit="drop it")])
implement.run(b.ctx)
spec_before = b.read("tests/test_a.py")
b.script([read_words("Return 2 from f and keep the test.")])
questions.apply_reply(b.ctx, "judge-u1: yes, but make f return 2")
res = implement.run(b.ctx)
card = card_of(b)
h.test_result("typed words on a judge card edit no test, run no fixer and raise the follow-up",
              res.kind == "needs_human" and b.read("tests/test_a.py") == spec_before
              and card["id"] == "judge-u1-words-1" and card["options"][0]["id"] == "go_ahead"
              and {"apply", "keep"} <= {o["id"] for o in card["options"]}
              and [x["role"] for x in b.launches()] == ["reply_triage", "free_text_reader"], "%s %s" % (res, card))
b.spec_results("pass")
b.script([w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
questions.apply_reply(b.ctx, "judge-u1-words-1: go_ahead")
kind = outcome(b)
fixer = next((x["prompt"] for x in b.launches() if x["role"] == "fixer"), "")
h.test_result("go_ahead on the judge follow-up sends the code fixer the words and the plan, and the test stands",
              kind == "done" and b.read("tests/test_a.py") == spec_before
              and "yes, but make f return 2" in fixer and "Return 2 from f and keep the test." in fixer,
              "%s %s" % (kind, labels(b)))

b = blocked_fixer_box("i-card-stop", "cannot edit tests/test_a.py")
implement.run(b.ctx)
questions.apply_reply(b.ctx, "blocked-spec-files: stop")
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
rec = work.blocked_record(b.ctx, stop) if stop is not None else {}
h.test_result("answering stop raises the stop the card replaced, with its structured block intact",
              stop is not None and rec.get("needs") == "other_file" and rec.get("files") == ["tests/test_a.py"]
              and rec.get("role") == "fixer" and work.released_paths(b.flow) == [], str(stop))

b = blocked_fixer_box("i-card-fixed-same", "cannot edit tests/test_a.py")
implement.run(b.ctx)
questions.apply_reply(b.ctx, "blocked-spec-files: fixed")
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("answering fixed with nothing changed in the worktree is a stop, never a loop",
              stop is not None and "nothing changed" in stop.reason, str(stop))

b = blocked_fixer_box("i-card-fixed", "cannot edit tests/test_a.py")
implement.run(b.ctx)
(b.clone / "tests" / "test_a.py").write_text("def test_one():\n    assert 5 == 5\n")
# the hand fix is committed first (`resume --commit`): a worker is never launched over uncommitted files
sh(["git", "commit", "-q", "-am", "hand fix"], b.clone)
b.script([w("unit-u1", "src/a.py", "x = 3\n")])
questions.apply_reply(b.ctx, "blocked-spec-files: fixed")
res = implement.run(b.ctx)
h.test_result("answering fixed after editing the file continues the stage, with nothing released",
              res.kind == "done" and work.released_paths(b.flow) == [], "%s %s" % (res.kind, labels(b)))

b = blocked_fixer_box("i-card-release-blocks-again", "cannot edit tests/test_a.py")
implement.run(b.ctx)
b.results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py", "x = 3\n"),
          {"role": "fixer", "label": "fix-r1", "output": blocked("other_file", "cannot edit tests/test_a.py", "Still stuck.")}])
questions.apply_reply(b.ctx, "blocked-spec-files: release")
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("a card release that blocks again is a stop that remembers the release (so --release on the unchanged tree is refused)",
              stop is not None and (b.flow.data("card_release") or {}).get("files") == ["tests/test_a.py"], "%s %s" % (stop, b.flow.data("card_release")))

# never a card for a protected path, a source file, or a mix
for tag, what, prot in (("cfg-protected", "cannot edit tests/test_a.py", ["docs/", "tests/test_a.py"]),
                        ("glob-protected", "cannot edit tests/test_a.py", ["docs/", "tests/*"]),
                        ("mixed-with-source", "cannot edit tests/test_a.py and src/zzz.py", None),
                        ("mixed-with-protected", "cannot edit tests/test_a.py and docs/x.md", None),
                        ("named-only-by-check", "cannot finish", None)):
    b = blocked_fixer_box("i-card-no-" + tag, what, protected=prot)
    stop = expect_stop(lambda: implement.run(b.ctx), "implement")
    h.test_result("a %s block stays a plain stop: no card is opened" % tag,
                  stop is not None and questions.open_batch(b.flow) is None, str(stop))

# -- #923: a worker blocked on an existing source file outside its list gets it for one attempt, listed at the gate
def blocked_unit_box(name: str, what: str, extra: Optional[Dict[str, str]] = None,
                     then: Optional[Dict[str, Any]] = None) -> Box:
    bx = mkbox(name, mkplan(two=False), files=dict({"src/zzz.py": "z = 0\n"}, **(extra or {})))
    bx.script([w("unit-u1", "src/a.py", output=blocked("other_file", what, "f() is defined there."))]
              + ([then] if then else []))
    return bx


b = blocked_unit_box("i-923-auto", "src/zzz.py",
                     then={"role": "implementer", "label": "unit-u1",
                           "write_files": {"src/a.py": "x = 1\n", "src/zzz.py": "z = 1\n"}, "output": DONE})
res = implement.run(b.ctx)
h.test_result("#923: a unit blocked on an existing source file outside its list gets it without a card, and its edit lands",
              res.kind == "done" and questions.open_batch(b.flow) is None and b.read("src/zzz.py") == "z = 1\n"
              and labels(b) == ["unit-u1", "unit-u1"], "%s %s %r" % (res.kind, labels(b), b.read("src/zzz.py")))
h.test_result("#923: the release ends with the attempt", work.released_paths(b.flow) == []
              and not work.resume_release_active(b.flow))
gate = mergegate.screen(b.ctx)
h.test_result("#923: the merge gate lists the file added without asking, with the worker's reason",
              "Files added to a worker's list without asking you" in gate and "src/zzz.py" in gate
              and "f() is defined there." in gate, gate[-600:])

b = blocked_unit_box("i-923-twice", "src/zzz.py",
                     then=w("unit-u1", "src/a.py", output=blocked("other_file", "src/zzz.py", "still need it.")))
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("#923: a second block in the widened attempt is a stop, and the release ends",
              stop is not None and questions.open_batch(b.flow) is None and work.released_paths(b.flow) == []
              and not work.resume_release_active(b.flow), str(stop))

# a protected path, a test that is not a spec test, or a new file is never added: a plain stop, no card
for tag, what, extra in (("protected", "docs/x.md", {"docs/x.md": "d\n"}),
                         ("test-file", "tests/test_b.py", {"tests/test_b.py": "def test_b():\n    pass\n"}),
                         ("with-new-file", "src/zzz.py and src/new.py", None)):
    b = blocked_unit_box("i-923-no-" + tag, what, extra)
    stop = expect_stop(lambda: implement.run(b.ctx), "implement")
    h.test_result("#923: a block naming %s stays a plain stop: nothing added, no card" % tag,
                  stop is not None and questions.open_batch(b.flow) is None
                  and not b.flow.data("implement").get("widened"), str(stop))


# -- a human's commit made while the flow is stopped is never judged or reverted (edit_base scope) ----
def hand_commit(bx: Box, rel: str, text: str, msg: str) -> None:
    p = bx.clone / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    sh(["git", "add", "--", rel], bx.clone)
    sh(["git", "commit", "-q", "-m", msg], bx.clone)


b = mkbox("r1-2-hand-commit", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
b.script([{"role": "implementer", "label": "test-edits", "write_files": {"tests/test_old.py": NEWWEAK},
           "mode": "api_error"}])  # a 404 is not retried, so the call stops with its partial edit committed
try:
    implement.run(b.ctx)
except FlowStop:
    pass
hand_commit(b, "src/b.py", "y = 3\n", "human fix to b")
b.script([{"role": "implementer", "label": "test-edits", "write_files": {}, "output": DONE},
          {"role": "edit_judge", "output": {"edits": [{"file": "tests/test_old.py", "verdict": "keeps_or_tightens",
                                                        "reason": "ok"}]}},
          w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
judged = [x for x in b.launches() if x.get("label") == "edit-judge"]
h.test_result("a human commit made while the edit call was stopped survives the re-entry and is not judged",
              res.kind == "done" and b.read("src/b.py") == "y = 3\n" and len(judged) == 1
              and "src/b.py" not in judged[0]["prompt"] and questions.open_batch(b.flow) is None,
              "%s %s" % (res.kind, labels(b)))

# -- test_fix_base: scoped to the row, so a human commit or another row's base is never recorded -------
FIX_ROW = {"unit": "u1", "files": ["tests/test_a.py"], "verdict": "test_wrong", "edit_weakens": False,
           "test_edit": "use a valid id", "reason": "the id is invalid", "round": 0}

b = mkbox("r1-18-stop-reenter", mkplan(two=False))
b.script([{"role": "fixer", "label": "fix-test-u1", "output": blocked("shell", "npm test", "Cannot run.")}])
try:
    implement._Stage(b.ctx)._edit_tests(FIX_ROW)
except Exception:
    pass
base18 = b.flow.data("implement").get("test_fix_base")
hand_commit(b, "src/b.py", "y = 3\n", "human fix to b")
b.script([w("fix-test-u1", "tests/test_a.py", FIXED_TEST, role="fixer")])
implement._Stage(b.ctx)._edit_tests(FIX_ROW)
te18 = b.flow.data("implement")["test_edits"]
h.test_result("a blocked test fix keeps its base for the same row, and a re-entry records only the test file",
              isinstance(base18, dict) and [e["file"] for e in te18] == ["tests/test_a.py"]
              and b.read("src/b.py") == "y = 3\n" and "test_fix_base" not in b.flow.data("implement"),
              "%s %s" % (base18, te18))

b = mkbox("r1-18-other-row", mkplan(two=False))
stale = {"unit": "u9", "files": ["tests/test_a.py"], "sha": gitops.head_sha(b.clone)}
b.flow.set_data("implement", {"test_fix_base": stale})
hand_commit(b, "src/b.py", "y = 4\n", "unrelated commit")
b.script([w("fix-test-u1", "tests/test_a.py", FIXED_TEST, role="fixer")])
implement._Stage(b.ctx)._edit_tests(FIX_ROW)
te_other = b.flow.data("implement")["test_edits"]
h.test_result("a stale base saved for another unit is not reused: unrelated commits are not recorded as test edits",
              [e["file"] for e in te_other] == ["tests/test_a.py"], str(te_other))

# -- a file edited under a one-attempt release is still judged after a stop and a re-entry (edit_scope) ----
RELEASED = "tests/test_spec_x.py"
b = mkbox("r2-34-release-reenter", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD, RELEASED: OLD})
work.set_released(b.flow, [RELEASED], owner="resume", role="implementer")
b.script([{"role": "implementer", "label": "test-edits", "write_files": {RELEASED: NEWWEAK}, "output": DONE},
          {"role": "edit_judge", "mode": "api_error"}])  # the judge stops with no result
try:
    implement.run(b.ctx)
except FlowStop:
    pass
work.set_released(b.flow, [], owner="resume")  # the release ended with the stopped attempt
# b.script() starts a new launch log, so the first attempt's judge launch is read before it is replaced.
judged_before = [x for x in b.launches() if x.get("label") == "edit-judge"]
b.script([{"role": "edit_judge", "output": {"edits": [{"file": RELEASED, "verdict": "keeps_or_tightens",
                                                      "reason": "ok"}]}},
          w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
judged = judged_before + [x for x in b.launches() if x.get("label") == "edit-judge"]
te_rel = b.flow.data("implement").get("test_edits") or []
h.test_result("a file edited under a release is still judged on re-entry and recorded in test_edits",
              res.kind == "done" and len(judged) == 2 and RELEASED in judged[-1]["prompt"]
              and [e["file"] for e in te_rel] == [RELEASED] and te_rel[0]["applied"] is True,
              "%s %s %s" % (res.kind, labels(b), te_rel))

# -- the release comes in on a later attempt than the first: its edit is still judged after a judge stop (r2-69) ----
b = mkbox("r2-34-release-later", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD, RELEASED: OLD})
b.script([{"role": "implementer", "label": "test-edits", "write_files": {}, "mode": "api_error"}])  # no release yet
try:
    implement.run(b.ctx)
except FlowStop:
    pass
work.set_released(b.flow, [RELEASED], owner="resume", role="implementer")
b.script([{"role": "implementer", "label": "test-edits", "write_files": {RELEASED: NEWWEAK}, "output": DONE},
          {"role": "edit_judge", "mode": "api_error"}])  # the released attempt edits, then the judge stops
try:
    implement.run(b.ctx)
except FlowStop:
    pass
work.set_released(b.flow, [], owner="resume")
# b.script() starts a new launch log, so the judge launch of the stopped attempt is read before it is replaced.
judged_before = [x for x in b.launches() if x.get("label") == "edit-judge"]
b.script([{"role": "edit_judge", "output": {"edits": [{"file": RELEASED, "verdict": "keeps_or_tightens",
                                                      "reason": "ok"}]}},
          w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
judged = judged_before + [x for x in b.launches() if x.get("label") == "edit-judge"]
te_later = b.flow.data("implement").get("test_edits") or []
h.test_result("a file edited under a release on a later attempt is judged on re-entry and recorded in test_edits",
              res.kind == "done" and len(judged) == 2 and RELEASED in judged[-1]["prompt"]
              and [e["file"] for e in te_later] == [RELEASED] and te_later[0]["applied"] is True,
              "%s %s %s" % (res.kind, labels(b), te_later))

# -- a legacy test_fix_base (a bare sha) is keyed to the row in flight, so its partial commit is recorded ----
b = mkbox("r2-52-legacy-base", mkplan(two=False))
b.flow.set_data("implement", {"test_fix_base": gitops.head_sha(b.clone)})
hand_commit(b, "tests/test_a.py", FIXED_TEST, "partial test fix before the stop")
b.script([{"role": "fixer", "label": "fix-test-u1", "output": DONE}])
legacy_ok = True
try:
    implement._Stage(b.ctx)._edit_tests(FIX_ROW)
except FlowStop:
    legacy_ok = False
te52 = b.flow.data("implement").get("test_edits") or []
h.test_result("a legacy string test_fix_base keeps the partial commit it was saved before, and the fix is not reported as no change",
              legacy_ok and [e["file"] for e in te52] == ["tests/test_a.py"], "%s %s" % (legacy_ok, te52))

if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS
    h.summarize_and_exit()
