#!/usr/bin/env python3
"""
Tests for #1206 T10: Tower heals leave held work alone. A 'limit' stop whose issue is covered by a hold is
not resumed (even past cool-off); an answered waiting flow under a hold is not driven on; a flow stopped
with cls 'held' and no hold file is never resumed; 'held' has no cool-off.

Temporary TOWER_HOME, FLOW3_HOME and HOME; a fake gateway; no network and no model call.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-heals-hold-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ.pop("FLOW3_CONFIG_HOME", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import hold  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import heals, reader  # noqa: E402

h = Harness("Tower heals are blind to holds (#1206 T10)")


def check(name, ok, detail=""):
    h.test_result(name, bool(ok), str(detail))


class Gateway:
    def __init__(self):
        self.calls = []

    def _res(self, *call):
        self.calls.append(call)
        return {"argv": [call[0]], "exit": 0, "stdout": "", "stderr": "", "dry_run": False}

    def resume(self, repo, issue, priority=None, auto=False):
        return self._res("resume", repo, issue)

    def drive_answered(self, repo, issue, priority=None):
        return self._res("drive_answered", repo, issue)

    def epic_sweep(self, repo, epic):
        return self._res("epic_sweep", repo, epic)

    def epic_rule(self, repo, epic, text):
        return self._res("epic_rule", repo, epic, text)

    def named(self, name):
        return [c for c in self.calls if c[0] == name]


def now():
    return datetime.now(timezone.utc)


def stopped_flow(repo, issue, cls, age=3600):
    """The ticket's flow stopped with ``cls``, ``age`` seconds ago."""
    flow = FlowDir.find(repo, issue) or FlowDir.create(repo, issue, "Ticket %d" % issue, TMP / "root")
    flow.set_flow_state(FlowState(stage="plan", status="stopped"))
    path = flow.path / "stop.json"
    path.write_text(json.dumps({"cls": cls, "reason": "fake %s stop" % cls, "evidence": "", "resume_command": "resume"}))
    flow.event("stop", cls=cls, reason="fake", stage="plan", ts=(now() - timedelta(seconds=age)).isoformat())
    then = now().timestamp() - age
    os.utime(str(path), (then, then))
    return flow


def answered_flow(repo, issue):
    """A waiting flow whose every question was answered long ago; returns the snapshot that lists it."""
    flow = FlowDir.find(repo, issue) or FlowDir.create(repo, issue, "Ticket %d" % issue, TMP / "root")
    flow.set_flow_state(FlowState(stage="plan", status="waiting"))
    long_ago = (now() - timedelta(days=1)).isoformat()
    (flow.path / "questions.json").write_text(json.dumps(
        {"created": "b1", "answered_at": long_ago, "cards": [{"id": "q1", "status": "answered"}]}))
    snap = reader.snapshot(repo)
    snap["questions"] = [{"issue": issue, "since": long_ago, "cards": [], "flow": flow.name}]
    return snap


def heal(repo, gw, snap=None):
    snap = snap or reader.snapshot(repo)
    rows = [{"issue": i, "state": "launched"} for i in (1, 2)]
    return heals.run(repo, snap, rows, gw, now(), False, 3)


def held_flows_are_not_healed():
    check("'held' has no cool-off", "held" not in heals.COOLOFF_SECS, heals.COOLOFF_SECS)

    # control: an unheld limit stop past its cool-off is resumed
    repo, gw = "ctl", Gateway()
    stopped_flow(repo, 1, "limit")
    heal(repo, gw)
    check("control: an unheld limit stop past cool-off is resumed", len(gw.named("resume")) == 1, gw.calls)

    repo, gw = "limit-held", Gateway()
    stopped_flow(repo, 1, "limit")
    stopped_flow(repo, 2, "limit")
    hold.place(repo, "ticket", 1, reason="freeze")
    heal(repo, gw)
    check("a limit stop covered by a ticket hold is not resumed past cool-off",
          [c[2] for c in gw.named("resume")] == [2], gw.calls)

    repo, gw = "limit-repo-held", Gateway()
    stopped_flow(repo, 1, "limit")
    hold.place(repo, "repo", None, reason="freeze")
    heal(repo, gw)
    check("a limit stop under a whole-repo hold is not resumed", gw.named("resume") == [], gw.calls)

    repo, gw = "ans-ctl", Gateway()
    heal(repo, gw, answered_flow(repo, 1))
    check("control: an answered waiting flow is driven on", len(gw.named("drive_answered")) == 1, gw.calls)

    repo, gw = "ans-held", Gateway()
    snap = answered_flow(repo, 1)
    hold.place(repo, "ticket", 1, reason="freeze")
    heal(repo, gw, snap)
    check("an answered waiting flow under a hold is not driven on", gw.named("drive_answered") == [], gw.calls)

    repo, gw = "cls-held", Gateway()
    stopped_flow(repo, 1, "held")
    for _ in range(2):
        heal(repo, gw)
    check("a 'held' stop with no hold file is never resumed by heals", gw.named("resume") == [], gw.calls)


try:
    held_flows_are_not_healed()
except Exception as exc:
    import traceback
    traceback.print_exc()
    check("held_flows_are_not_healed: ran to the end", False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
