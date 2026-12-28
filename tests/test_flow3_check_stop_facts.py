#!/usr/bin/env python3
"""The check stop heal.check raises carries the failing test names, and its `tried` says what was attempted."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import check_attempts, context, heal  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import CheckRun, FlowStop  # noqa: E402

h = Harness("flow3 check stop facts")


def log_run(name, text):
    """A red CheckRun whose whole log is `text`, on disk at output_path."""
    path = TMP / (name + ".log")
    path.write_text(text)
    return CheckRun(ok=False, command="cmd", exit_code=1, timed_out=False, output_path=str(path), trimmed="")


LATE = "noise line\n" * 900 + "FAILED tests/test_z.py::test_late\n"
h.test_result("failing tests: a FAILED line past the first 8000 characters of the log is still named",
              heal.failing_tests(log_run("late", LATE)) == ["tests/test_z.py::test_late"],
              repr(heal.failing_tests(log_run("late", LATE))))

MIXED = "\n".join(["FAILED (failures=1)", "FAIL: test_x (m.T)", "ERROR: Could not open /path/to/file",
                   "ERROR tests/test_a.py::test_one - boom", "ERROR tests/test_a.py", "ERROR: test_y (m.T)",
                   "ERROR: test_z (m.T) (i=1)", "ERROR: test_w (m.T) [msg] (i=1)", "ERROR: setUpModule (test_foo)",
                   "ERROR: test_v (m.T) (case=(1, 2))",
                   "ERROR [12ms]", "ERROR: (0.5s)"]) + "\n"
h.test_result("failing tests: unittest's summary and a non-test ERROR line are dropped; test lines are kept",
              heal.failing_tests(log_run("mixed", MIXED)) == ["test_x (m.T)", "tests/test_a.py::test_one - boom",
                                                              "tests/test_a.py", "test_y (m.T)",
                                                              "test_z (m.T) (i=1)", "test_w (m.T) [msg] (i=1)",
                                                              "setUpModule (test_foo)", "test_v (m.T) (case=(1, 2))"],
              repr(heal.failing_tests(log_run("mixed", MIXED))))

NAMES = ["tests/test_a.py::test_one", "tests/test_b.py::test_two"]


def red_box(name):
    """A sandbox whose check always fails and names two tests."""
    script = TMP / (name + "-check.sh")
    script.write_text("".join("echo 'FAILED %s'\n" % n for n in NAMES) + "exit 1\n")
    command = "sh %s" % script
    yml = ["provider: local", "check:", "  fast: '%s'" % command, "  full: '%s'" % command,
           "  confirm_red: true", "budget:", "  soft_usd: 15.0", "  hard_usd: 40.0"]
    clone = TMP / name
    fresh_repo(TMP, TMP / (name + "-origin.git"), clone,
               {".claude/flow.yaml": "\n".join(yml) + "\n"}, set_head=True)
    flow = FlowDir.create(name, 1, "Check stop " + name, clone)
    flow.set("worktree", str(clone))
    flow.set("base", "main")
    return context.build(flow)


def check_stop(name, fixer):
    try:
        heal.check(red_box(name), "fast", fixer=fixer)
    except FlowStop as stop:
        return stop
    return None


def facts(stop):
    if stop is None:
        return "no stop raised"
    return "cls=%s failing_tests=%r tried=%r" % (stop.cls, getattr(stop, "failing_tests", None), stop.tried)


stop = check_stop("nofixer", None)
h.test_result("no fixer: the check stop lists the failing tests",
              stop is not None and stop.cls == "check" and stop.failing_tests == NAMES, facts(stop))
h.test_result("no fixer: tried classifies as none",
              stop is not None and check_attempts.classify(stop.tried) == check_attempts.Attempts("none", 0),
              facts(stop))

rounds = []
stop = check_stop("neverclears", lambda run, rnd: rounds.append(rnd))
h.test_result("a fixer that never clears it: tried classifies as 2 rounds",
              stop is not None and stop.cls == "check" and rounds == [1, 2]
              and check_attempts.classify(stop.tried) == check_attempts.Attempts("rounds", 2), facts(stop))

h.summarize_and_exit()
