#!/usr/bin/env python3
"""Regression tests for Tower's human-steps review fixes: repeated-step ids, and the limits on the checklist
refresh and the steps resume. Temporary homes and a fake gateway; no network."""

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
TMP = Path(temp_dir(prefix="tower-steps-review-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ.pop("FLOW3_CONFIG_HOME", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import engine, human_steps as hs  # noqa: E402
from scripts.flow3.provider import Issue  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, StageResult  # noqa: E402
from scripts.tower import commands, heals, needs, reader  # noqa: E402

h = Harness("Tower human steps: review fixes")


def check(name, ok, detail=""):
    h.test_result(name, bool(ok), str(detail))


def repeated_step_ids():
    step = hs.step_id("Create the key", None, "before_build") + "-2"
    for kind, payload in (("step_done", {"step": step}), ("step_drop", {"step": step, "reason": "no"}),
                          ("step_reopen", {"step": step}), ("step_confirm", {"keep": [step], "build": "build"})):
        repo = "ids-%s" % kind
        try:
            commands.submit(repo, kind, dict(payload, repo=repo, issue=1))
            error = ""
        except ValueError as exc:
            error = str(exc)
        check("%s accepts a repeated step's id" % kind, not error and len(commands.pending(repo)) == 1, error)


class Gateway:
    """Every call runs and fails."""

    def __init__(self, **extra):
        self.calls = []
        self.extra = extra

    def _res(self, name, issue):
        self.calls.append((name, issue))
        return dict({"argv": [name], "exit": 1, "stdout": "", "stderr": "", "dry_run": False}, **self.extra)

    def step_sync(self, repo, issue):
        return self._res("step_sync", issue)

    def drive_answered(self, repo, issue, priority=None):
        return self._res("drive_answered", issue)

    def resume(self, repo, issue, priority=None, *, auto=False):
        return self._res("resume", issue)


def failed_refresh_stops_the_rest():
    for label, extra in (("a failure", {}), ("a timeout", {"timed_out": True})):
        gw = Gateway(**extra)
        heals._refresh_steps("r", {}, [{"issue": 1}, {"issue": 2}], lambda item: True, gw,
                             datetime.now(timezone.utc), False)
        check("%s stops the remaining refreshes" % label, len(gw.calls) == 1, gw.calls)


def resume_is_limited():
    repo, gw = "cap", Gateway()
    flow = FlowDir.create(repo, 1, "Errand ticket", TMP / repo)
    body = "Wire up payments.\n\n## Human steps\n- [ ] Create the project\n- [ ] Turn on billing (before merge)\n"
    hs.sync(flow, Issue(number=1, title="Errand ticket", body=body, state="open", depends_on=()))

    def worktree(f):
        return StageResult("needs_human" if hs.enter_gate(f, "before_build") else "done")

    engine.run_flow(flow, Event("start"), {"worktree": worktree}, lambda f: f)
    hs.complete(flow, hs.load(flow).steps[0].id, None, now=datetime.now(timezone.utc).isoformat())
    start = datetime.now(timezone.utc) + timedelta(hours=1)

    def tick(seconds):
        heals.run(repo, reader.snapshot(repo), [{"issue": 1, "state": "launched"}], gw,
                  start + timedelta(seconds=seconds), False, 10)

    def sends():
        return sum(1 for c in gw.calls if c[0] == "drive_answered")

    tick(0)
    check("an open before-merge step does not hold the resume", sends() == 1, gw.calls)
    tick(1)
    check("a failed resume is not retried at once", sends() == 1, gw.calls)
    for k in range(1, 6):
        tick(k * (heals.ANSWERED_GRACE_SECS + 1))
    doc = json.loads((Path(os.environ["TOWER_HOME"]) / repo / "heals.json").read_text())
    check("after MAX_ANSWERED failed tries it is listed stalled",
          sends() == heals.MAX_ANSWERED and 1 in doc.get("stalled", []), (gw.calls, doc))


def put_away_says_why():
    got = needs.put_away("human_steps", {"issue": 1}, "r")
    check("a flow waiting on steps says why it can't be put away",
          got["can"] is False and "waiting on steps" in got["why"], got)


for scenario in (repeated_step_ids, failed_refresh_stops_the_rest, resume_is_limited, put_away_says_why):
    try:
        scenario()
    except Exception as exc:  # report a crash as a failure and still run the other scenarios
        h.test_result(scenario.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
