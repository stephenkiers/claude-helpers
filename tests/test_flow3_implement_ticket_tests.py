#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/implement.py: the ticket's own tests (spec files plus the test files the flow
added) are measured through `check.tests` before the stage can finish. Fake claude binary only.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import dataclasses
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from flow3_implement_common import (  # noqa: E402
    DONE,
    _REAL_SLEEPS,
    Box,
    card_of,
    expect_stop,
    h,
    judge,
    labels,
    mkbox,
    mkplan,
    outcome,
    sh,
    w,
)
from scripts.flow3 import gitops, heal, questions, runner  # noqa: E402
from scripts.flow3.steps import implement  # noqa: E402

NEW_PY = "tests/test_new.py"
NEW_TS = "tests/new.test.ts"
PY_TEST = "def test_new():\n    assert True\n"
TS_TEST = 'test("new", () => {});\n'
RED = ["fail"] * 20  # every run of that queue is red


def no_spec_files(b: Box) -> None:
    b.flow.set("protected", [])
    b.flow.set_data("spec_tests", {"files": [], "commit": None, "skipped": "none"})


def not_done(b: Box) -> bool:
    return b.flow.data("implement").get("phase") != "done"


# -- a unit adds test files, no spec files, two check.tests commands, both card answers ----------
plan = mkplan(two=False)
plan["units"][0]["files"] = ["src/a.py", NEW_PY, NEW_TS]
b = mkbox("tt-added", plan)
no_spec_files(b)
runner_cmd = "python3 %s/check.py %s " % (b.ctl, b.ctl)
b.ctx = dataclasses.replace(b.ctx, cfg=dataclasses.replace(
    b.ctx.cfg, check_tests=None,
    check_tests_by_pattern=(("*.py", runner_cmd + "spec {files}"), ("*.ts", runner_cmd + "ts {files}"))))
b.spec_results(*RED)  # the *.py group is red; the *.ts group stays green
unit = {"role": "implementer", "label": "unit-u1", "output": DONE,
        "write_files": {"src/a.py": "x = 1\n", NEW_PY: PY_TEST, NEW_TS: TS_TEST}}
b.script([unit, judge("test_wrong", "too strict", weakens=True, edit="drop it")])
kind = outcome(b)
h.test_result("no spec files: a red added test file goes to the judge and the stage does not finish",
              kind == "needs_human" and labels(b) == ["unit-u1", "judge-u1"] and not_done(b),
              "%s %s" % (kind, labels(b)))
h.test_result("the added test file ran through its check.tests command",
              any(NEW_PY in line for line in b.spec_runs()), str(b.spec_runs()))
judged = [j["files"] for j in b.flow.data("implement").get("judgements") or []]
h.test_result("with several commands only the red group's files reach the judge", judged == [[NEW_PY]], str(judged))

if kind == "needs_human":
    b.script([w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer"),
              judge("test_wrong", "still too strict", weakens=True, edit="drop it")])
    questions.apply_reply(b.ctx, "%s: keep" % card_of(b)["id"])
    kind = outcome(b)
h.test_result("answered keep: the stage cannot finish while the tests are red",
              kind == "needs_human" and not_done(b), "%s %s" % (kind, labels(b)))

if kind == "needs_human":
    b.script([w("fix-test-u1", NEW_PY, "def test_new():\n    pass\n", role="fixer"),
              judge("tests_cannot_run", "the runner cannot load it")])
    questions.apply_reply(b.ctx, "%s: apply" % card_of(b)["id"])
    kind = outcome(b)
h.test_result("answered apply: the stage cannot finish while the tests are red",
              kind == "stop:config" and not_done(b), "%s %s" % (kind, labels(b)))
h.test_result("the fast check never stands in for the red tests", b.runs() == 0, str(b.runs()))

# -- every unit already done, only a flow-added test ----------------------------------------------
b = mkbox("tt-resume", mkplan(two=False))
no_spec_files(b)
start = gitops.head_sha(b.clone)
(b.clone / NEW_PY).write_text(PY_TEST)
sh(["git", "add", "-A"], b.clone)
sh(["git", "commit", "-q", "-m", "flow work"], b.clone)
b.flow.set_data("implement", {"phase": "units", "done_units": ["u1"], "start_head": start})
b.script([])

untested = dataclasses.replace(b.ctx, cfg=dataclasses.replace(b.ctx.cfg, check_tests=None,
                                                              check_tests_by_pattern=()))
stop = expect_stop(lambda: implement.run(untested), "config")
said = stop.reason if stop else ""
h.test_result("no check.tests: a config stop that names the file and the setting",
              all(part in said for part in ("the ticket's own tests", "check.tests", NEW_PY, "tests-command")), said)
h.test_result("no check.tests: the fast check is not used as the measurement and no judge runs",
              b.runs() == 0 and labels(b) == [] and not_done(b), "%d %s" % (b.runs(), labels(b)))

# The tests pass on the resume; the fast check is then red, its fixer commits, and the tests go red.
b.results("fail", "fail", "pass")
b.spec_results("pass", *RED)
b.script([w("fix-r1", "src/a.py", "x = 2\n", role="fixer")])
kind = outcome(b)
runs = b.spec_runs()
h.test_result("a resume with every unit done measures the flow-added test",
              bool(runs) and NEW_PY in runs[0], str(runs))
h.test_result("a fixer commit inside finish() runs the ticket tests again, and a red stops with 'check'",
              kind == "stop:check" and len(runs) >= 2 and "fix-r1" in labels(b) and not_done(b),
              "%s %s %s" % (kind, labels(b), runs))

if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS
    h.summarize_and_exit()
