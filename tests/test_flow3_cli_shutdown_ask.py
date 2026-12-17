#!/usr/bin/env python3
"""`flow3 startup --ask` releases and records only on a typed yes, and is silent when there is nothing to do."""
import contextlib
import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-shutdown-ask-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from scripts.flow3 import cli, shutdown  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

h = Harness("flow3 cli shutdown ask")


class Stdin(io.StringIO):
    def __init__(self, text, tty):
        super().__init__(text)
        self.tty = tty

    def isatty(self):
        return self.tty


def ask(reply="", tty=True):
    out = io.StringIO()
    real = sys.stdin
    sys.stdin = Stdin(reply, tty)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            cli.main(["startup", "--ask"], stages=flow3_fake_stages.REGISTRY)
    finally:
        sys.stdin = real
    return out.getvalue()


def record():
    rec = shutdown.load()
    return (rec.phase, {e.issue: e.status for e in rec.entries}) if rec else None


out = ask("y\n")
h.test_result("nothing to do prints nothing and writes nothing", out == "" and record() is None, out)

flow = FlowDir.create("proj", 6201, "Flow 6201", TMP)
flow.set_flow_state(FlowState(stage="worktree", status="running"))

out = ask("n\n")
h.test_result("a no records nothing", "proj #6201" in out and record() is None, out)
out = ask("y\n", tty=False)
h.test_result("without a terminal nothing is recorded", "startup --recover" in out and record() is None, out)
out = ask("y\n")
h.test_result("a yes records the cut-off flow and releases", record() == ("starting", {6201: "pending"}), out)
h.test_result("no 'Tower is not running' warning, since Tower starts next", "not running live" not in out, out)
out = ask("y\n")
h.test_result("an already released record asks nothing", out == "", out)

shutdown.clear()
flow.set_flow_state(FlowState(stage="worktree", status="done"))
shutdown.begin(())
out = ask("n\n")
h.test_result("a no leaves a draining shutdown draining", record() == ("draining", {}), out)
ask("yes\n")
h.test_result("a yes ends a draining shutdown with nothing parked", record() is None, record())

h.summarize_and_exit()
