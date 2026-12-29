#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/implement.py: unit order, escalation, and who is wrong when the spec tests are red
(PLAN.md sections 7.4 and 12). Fake claude binary only.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
from typing import Any, Dict, List
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from flow3_implement_common import (  # noqa: E402
    FIXED_TEST,
    WEAK_TEST,
    _REAL_SLEEPS,
    card_of,
    expect_stop,
    h,
    judge,
    labels,
    mkbox,
    mkplan,
    outcome,
    w,
    weak_box,
)
from scripts.flow3 import gitops, heal, questions, runner  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402
from scripts.flow3.steps import implement  # noqa: E402


# -- unit order and re-entry --------------------------------------------------------------------
b = mkbox("i-order", mkplan())
b.script([w("unit-u1", "src/a.py"), w("unit-u2", "src/b.py")])
res = implement.run(b.ctx)
h.test_result("units run in dependency order, not plan order",
              res.kind == "done" and labels(b) == ["unit-u1", "unit-u2"], str(labels(b)))
st = b.flow.data("implement")
h.test_result("both units are recorded done with commits", st["done_units"] == ["u1", "u2"]
              and st["units"]["u1"]["commit"] and st["phase"] == "done", str(st))
n = len(b.launches())
res = implement.run(b.ctx)
h.test_result("a finished stage re-enters as a no-op", res.kind == "done" and len(b.launches()) == n)
h.test_result("a step record is written", any("implement" in p.name for p in b.flow.path.rglob("*")))

b = mkbox("i-skip", mkplan())
b.flow.set_data("implement", {"phase": "units", "done_units": ["u1"], "start_head": gitops.head_sha(b.clone)})
b.script([w("unit-u2", "src/b.py")])
res = implement.run(b.ctx)
h.test_result("re-entry skips a unit that is already done", res.kind == "done" and labels(b) == ["unit-u2"],
              str(labels(b)))

# -- a change that belongs to another unit's file ------------------------------------------------
b = mkbox("i-elsewhere", mkplan())
b.script([w("unit-u1", "src/a.py", output={"status": "done", "summary": "a done",
                                           "elsewhere": ["src/b.py: pass the new argument to f()"]}),
          w("unit-u2", "src/b.py")])
res = implement.run(b.ctx)
ls = b.launches()
h.test_result("a unit that leaves a change for another file's owner is done, with no card and no retry",
              res.kind == "done" and labels(b) == ["unit-u1", "unit-u2"], str(labels(b)))
h.test_result("the later unit's prompt carries what the earlier unit left",
              "Left for you by earlier units" in ls[1]["prompt"] and "pass the new argument to f()" in ls[1]["prompt"]
              and "Left for you by earlier units" not in ls[0]["prompt"])
h.test_result("the handoff is kept in the stage record",
              b.flow.data("implement").get("handoffs") == [{"from": "u1", "text": "src/b.py: pass the new argument to f()"}])
h.test_result("#923: a handoff a later unit owns is not owed by hand", b.flow.data("implement").get("owed_edits") == [])

# #923: a change no later unit owns is owed by hand and listed at the merge gate, never silently dropped
b = mkbox("i-elsewhere-orphan", mkplan())
b.script([w("unit-u1", "src/a.py"),
          w("unit-u2", "src/b.py", output={"status": "done", "summary": "b done",
                                           "elsewhere": ["src/cli/registry.py: register the new command"]})])
res = implement.run(b.ctx)
owed = b.flow.data("implement").get("owed_edits")
step = "".join(p.read_text() for p in b.flow.path.rglob("*implement*.md"))
h.test_result("#923: a handoff no later unit owns is owed by hand, journaled, and in the step record",
              res.kind == "done" and owed == ["unit u2 needs a change no later unit owns: src/cli/registry.py: "
                                              "register the new command"]
              and "No later unit owns the file" in (b.flow.path / "journal.md").read_text() and "src/cli/registry.py" in step,
              "%s %s" % (owed, step[-400:]))

# -- partial unit escalation --------------------------------------------------------------------
b = mkbox("i-partial", mkplan(two=False))
b.script([w("unit-u1", "src/a.py", output={"status": "partial", "summary": "half"}),
          w("unit-u1", "src/a.py", "x = 2\n")])
res = implement.run(b.ctx)
models = [str(x.get("model")) for x in b.launches()]
h.test_result("a partial unit is retried once on the stronger model",
              res.kind == "done" and len(models) == 2 and models[0] != models[1]
              and any("(partial)" in s for s in b.subjects()), str(models))

def fix_before_judge(ls: List[str]) -> bool:
    """True when a check fixer (fix-r1/fix-r2) ran before the first judge call."""
    for lab in ls:
        if lab.startswith("judge"):
            return False
        if lab.startswith("fix-r"):
            return True
    return False

def scenario(name: str, style: str, spec: List[str], fast: List[str], calls: List[Dict[str, Any]]) -> Any:
    b = mkbox(name + "-" + style, mkplan(two=False))
    b.style(style)
    # a red spec measurement is confirmed by one immediate re-run (F4), so each scripted red is served twice
    b.spec_results(*[x for r in spec for x in ([r, r] if r == "fail" else [r])])
    b.results(*fast)
    b.script([w("unit-u1", "src/a.py")] + calls)
    return b, outcome(b)


SCENARIOS = {
    "spec test wrong, code right": (
        ["fail", "pass"], [], [judge("test_wrong", edit="use a valid id"),
                               w("fix-test-u1", "tests/test_a.py", FIXED_TEST, role="fixer")],
        "done", ["unit-u1", "judge-u1", "fix-test-u1"]),
    "code wrong, spec test right": (
        ["fail", "pass"], [], [judge("code_wrong", "f returns 1"),
                               w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")],
        "done", ["unit-u1", "judge-u1", "fix-judged-u1-r1"]),
    "both wrong": (
        ["fail", "fail", "pass"], [], [judge("code_wrong", "f returns 1"),
                                       w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer"),
                                       judge("test_wrong", "the id is invalid", edit="use a valid id"),
                                       w("fix-test-u1", "tests/test_a.py", FIXED_TEST, role="fixer")],
        "done", ["unit-u1", "judge-u1", "fix-judged-u1-r1", "judge-u1", "fix-test-u1"]),
    "still red after two judge rounds": (
        ["fail", "fail", "fail"], [], [judge("code_wrong", "f returns 1"),
                                       w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer"),
                                       judge("code_wrong", "f still returns 1"),
                                       w("fix-judged-u1-r2", "src/a.py", "x = 3\n", role="fixer")],
        "stop:check", ["unit-u1", "judge-u1", "fix-judged-u1-r1", "judge-u1", "fix-judged-u1-r2"]),
    "spec tests pass, an existing test is broken": (
        [], ["fail", "fail", "pass"], [w("fix-r1", "src/a.py", "x = 2\n", role="fixer")],
        "done", ["unit-u1", "fix-r1"]),
    "spec tests pass, lint is red": (
        [], ["lint", "lint", "pass"], [w("fix-r1", "src/a.py", "x = 2\n", role="fixer")],
        "done", ["unit-u1", "fix-r1"]),
    "weakening edit: a card": (
        ["fail"], [], [judge("test_wrong", "too strict", weakens=True, edit="drop it")],
        "needs_human", ["unit-u1", "judge-u1"]),
    "spec wrong: a card": (
        ["fail"], [], [judge("spec_wrong", "contradicts the ticket")],
        "needs_human", ["unit-u1", "judge-u1"]),
    "the spec tests could not be run: a config stop, no fixer": (
        ["fail"], [], [judge("tests_cannot_run", "the runner cannot load this kind of file")],
        "stop:config", ["unit-u1", "judge-u1"]),
}
results: Dict[str, Dict[str, Any]] = {}
for style in ("pytest", "bun"):
    for sname, (spec_r, fast_r, calls, want_kind, want_labels) in SCENARIOS.items():
        b, kind = scenario("s-" + sname.replace(" ", "-").replace(",", "").replace(":", ""), style, spec_r, fast_r, calls)
        ls = labels(b)
        results.setdefault(sname, {})[style] = (kind, ls)
        h.test_result("[%s] %s: ends %s with the expected calls" % (style, sname, want_kind),
                      kind == want_kind and ls == want_labels, "%s %s" % (kind, ls))
        h.test_result("[%s] %s: no fixer ran while the spec tests were red and unjudged" % (style, sname),
                      not (spec_r and fix_before_judge(ls)), str(ls))
        if want_kind == "needs_human":
            card = card_of(b)
            h.test_result("[%s] %s: the card is a risk with apply or keep options" % (style, sname),
                          card.get("kind") == "risk" and [o["id"] for o in card.get("options", [])] == ["apply", "keep"],
                          str(card)[:200])
for sname, per_style in results.items():
    h.test_result("%s: the same behaviour for both runner formats" % sname,
                  per_style["pytest"] == per_style["bun"], str(per_style))

b, kind = scenario("s-reason", "bun", ["fail", "fail", "fail"], [],
                   SCENARIOS["still red after two judge rounds"][2])
try:
    implement.run(b.ctx)
except FlowStop as stop:
    h.test_result("the exhausted-rounds stop names the judge's last verdict and reason and what failed",
                  "code_wrong" in stop.reason and "f still returns 1" in stop.reason and "test_one" in stop.reason
                  and stop.cls == "check", stop.reason)
    h.test_result("the judge-cap stop carries the failing test names",
                  any("test_one" in n for n in stop.failing_tests), str(stop.failing_tests))

b, kind = scenario("s-paths", "pytest", ["fail", "pass"], [], SCENARIOS["code wrong, spec test right"][2])
runs = b.spec_runs()
h.test_result("the spec tests run once per measurement (a red is confirmed by one re-run) with the absolute path of each spec file",
              len(runs) == 3 and all(r.strip() == str(b.clone / "tests/test_a.py") for r in runs), str(runs))
h.test_result("the judge prompt names the spec test files and the failure",
              "tests/test_a.py" in b.launches()[1]["prompt"] and "test_one" in b.launches()[1]["prompt"])
h.test_result("the judgement is recorded", b.flow.data("implement")["judgements"][0]["verdict"] == "code_wrong"
              and b.flow.data("implement")["rounds"] == 1)

# the judge's fix runs on a stronger model than a first-round check fixer
b, _ = scenario("s-models", "pytest", ["fail", "pass"], [], SCENARIOS["code wrong, spec test right"][2])
b2, _ = scenario("s-models2", "pytest", [], ["fail", "fail", "pass"], SCENARIOS["spec tests pass, lint is red"][2])
m1 = [x["model"] for x in b.launches() if x["role"] == "fixer"]
m2 = [x["model"] for x in b2.launches() if x["role"] == "fixer"]
h.test_result("a judged code fix runs on a stronger model than fixer round 1", m1 and m2 and m1[0] != m2[0], "%s %s" % (m1, m2))

# test_wrong that does not weaken is applied with no question and recorded
b, _ = scenario("s-recorded", "pytest", ["fail", "pass"], [], SCENARIOS["spec test wrong, code right"][2])
te = b.flow.data("implement")["test_edits"]
h.test_result("a non-weakening test edit is applied, with no question, and recorded as keeps_or_tightens",
              questions.open_batch(b.flow) is None and b.read("tests/test_a.py") == FIXED_TEST
              and te and te[0]["verdict"] == "keeps_or_tightens" and te[0]["applied"], str(te))

b = weak_box("i-weak")
res = implement.run(b.ctx)
card = card_of(b) if res.kind == "needs_human" else {}
h.test_result("a weakening test_wrong edit parks with a risk card that leads with the risk",
              res.kind == "needs_human" and card.get("id") == "judge-u1" and card.get("recommended") == "keep"
              and str(card.get("decision", "")).startswith("The edit to the spec tests would weaken them"), str(card)[:300])
h.test_result("the test file is untouched while parked", b.read("tests/test_a.py") == "def test_one():\n    assert True\n")
b.spec_results("pass")
questions.apply_reply(b.ctx, "judge-u1: apply")
res = implement.run(b.ctx)
h.test_result("answering apply and re-entering applies the edit and the stage goes on to green",
              res.kind == "done" and b.read("tests/test_a.py") == WEAK_TEST
              and b.flow.data("implement")["test_edits"][-1]["applied"] is True and labels(b) == ["unit-u1", "judge-u1", "fix-test-u1"],
              "%s %s" % (res, labels(b)))

short = {"question": "Should f return 2?", "summary": "The ticket and main disagree.",
         "change_does": "f keeps returning 1.", "keep_does": "f is changed to return 2.", "recommend": "apply"}
b2 = weak_box("i-short", **short)
implement.run(b2.ctx)
c2 = card_of(b2)
says = [o.get("consequence", "") for o in c2.get("options", [])]
h.test_result("the judge's short texts make the card, its recommendation included, and the long reason is not repeated",
              c2.get("recommended") == "apply" and str(c2.get("decision", "")).endswith("Should f return 2?")
              and str(c2.get("why", "")).endswith(short["summary"]) and says[0].startswith(short["change_does"])
              and says[1].startswith(short["keep_does"]) and "too strict" not in json.dumps(c2), str(c2)[:500])

b = weak_box("i-weak-keep")
implement.run(b.ctx)
b.script([w("fix-judged-u1-r1", "src/a.py", "x = 7\n", role="fixer")])
b.spec_results("pass")
questions.apply_reply(b.ctx, "judge-u1: keep")
res = implement.run(b.ctx)
h.test_result("answering keep leaves the test alone and goes straight to a code fixer, with no second judge call",
              res.kind == "done" and b.read("tests/test_a.py") == "def test_one():\n    assert True\n"
              and b.flow.data("implement")["test_edits"][-1]["applied"] is False
              and labels(b) == ["fix-judged-u1-r1"],
              "%s %s" % (res, labels(b)))

# -- no check.tests: the fast check is the measurement, still without a fixer first ----------------
b = mkbox("i-fallback", mkplan(two=False), spec_cmd=False)
b.results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py"), judge("code_wrong", "f returns 1"),
          w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
res = implement.run(b.ctx)
h.test_result("without check.tests the judge goes first on a red fast check, then the code is fixed",
              res.kind == "done" and labels(b) == ["unit-u1", "judge-u1", "fix-judged-u1-r1"] and b.spec_runs() == [],
              "%s %s" % (res.kind, labels(b)))
b = mkbox("i-fallback-green", mkplan(two=False), spec_cmd=False)
b.script([w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
h.test_result("without check.tests a green fast check needs no judge and runs once", res.kind == "done"
              and labels(b) == ["unit-u1"] and b.runs() == 1, "%s %d" % (labels(b), b.runs()))

# -- no spec tests at all: the fast check with fixers, as before ---------------------------------
b = mkbox("i-nospec", mkplan(two=False))
b.flow.set_data("spec_tests", {"files": [], "commit": None, "skipped": "none"})
b.results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py"), w("fix-r1", "src/a.py", "x = 2\n", role="fixer")])
res = implement.run(b.ctx)
h.test_result("with no spec tests a red fast check goes straight to the fixers", res.kind == "done"
              and labels(b) == ["unit-u1", "fix-r1"] and b.spec_runs() == [], str(labels(b)))

# -- the spec run itself failing for a missing tool is an environment stop, not a judge call -------
b = mkbox("i-spec-127", mkplan(two=False))
(b.ctl / "specnotes").write_text("")
b.script([w("unit-u1", "src/a.py")])
b.flow.path  # noqa: B018 - the config below swaps the tests command for a missing binary
b.ctx.cfg = b.ctx.cfg.__class__(**{**b.ctx.cfg.__dict__, "check_tests": "flow3-no-such-tool {files}"})
stop = expect_stop(lambda: implement.run(b.ctx), "environment")
h.test_result("a spec run that cannot start its tool is an environment stop with no judge",
              stop is not None and labels(b) == ["unit-u1"], "%s %s" % (labels(b), stop))

if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS
    h.summarize_and_exit()
