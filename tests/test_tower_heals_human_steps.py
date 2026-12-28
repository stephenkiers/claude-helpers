#!/usr/bin/env python3
"""
Tests for Tower's heals on flows with human steps (T31, T32): a parked flow with nothing left to wait for is
sent on, and the checklist of a waiting flow is read again now and then.

Temporary TOWER_HOME, FLOW3_HOME and HOME; real flow folders; a fake gateway; no network and no model call.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402

_TMP = Path(temp_dir(prefix="tower-heals-steps-")).resolve()
os.environ["TOWER_HOME"] = str(_TMP / "tower")
os.environ["FLOW3_HOME"] = str(_TMP / "flow3")
os.environ["HOME"] = str(_TMP / "userhome")
(_TMP / "userhome").mkdir()
os.environ.pop("FLOW3_CONFIG_HOME", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import engine, hold, human_steps as hs  # noqa: E402
from scripts.flow3.provider import Issue  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, StageResult  # noqa: E402
from scripts.tower import heals, reader  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402

h = Harness("Tower heals: human steps")


def check(name, ok, detail=""):
    h.test_result(name, bool(ok), str(detail))


class Gateway:
    def __init__(self, sync_raises=False):
        self.calls = []
        self.sync_raises = sync_raises

    def _res(self, *call):
        self.calls.append(call)
        return {"argv": [call[0]], "exit": 0, "stdout": "", "stderr": "", "dry_run": False}

    def resume(self, repo, issue, priority=None, *, auto=False):
        return self._res("resume", repo, issue)

    def drive_answered(self, repo, issue, priority=None):
        return self._res("drive_answered", repo, issue)

    def step_sync(self, repo, issue):
        res = self._res("step_sync", repo, issue)
        if self.sync_raises:
            raise RuntimeError("issue host down")
        return res

    def step_done(self, repo, issue, step, result=None):
        return self._res("step_done", repo, issue)

    def step_drop(self, repo, issue, step, reason, outcome=None):
        return self._res("step_drop", repo, issue)

    def step_reopen(self, repo, issue, step):
        return self._res("step_reopen", repo, issue)

    def step_confirm(self, repo, issue, keep, build):
        return self._res("step_confirm", repo, issue)

    def issues(self, name):
        return sorted(c[2] for c in self.calls if c[0] == name)


def now():
    return datetime.now(timezone.utc)


def new_flow(repo, number, *texts):
    flow = FlowDir.create(repo, number, "Errand ticket", _TMP / repo)
    if texts:
        body = "Wire up payments.\n\n## Human steps\n" + "".join("- [ ] %s\n" % t for t in texts)
        hs.sync(flow, Issue(number=number, title="Errand ticket", body=body, state="open", depends_on=()))
    return flow


def parked_flow(repo, number, *texts, done=0):
    """A flow the engine parked on its steps, then with the first ``done`` of them finished."""
    flow = new_flow(repo, number, *texts)

    def worktree(f):
        return StageResult("needs_human" if hs.enter_gate(f, "before_build") else "done")

    engine.run_flow(flow, Event("start"), {"worktree": worktree}, lambda f: f)
    for step in hs.load(flow).steps[:done]:
        hs.complete(flow, step.id, None, now=now().isoformat())
    return flow


def in_state(flow, stage, status):
    flow.set_flow_state(FlowState(stage=stage, status=status))
    flow.event(status)
    return flow


def heal(repo, gw, issues, at):
    rows = [{"issue": i, "state": "launched"} for i in issues]
    return heals.run(repo, reader.snapshot(repo), rows, gw, at, False, 10)


def ready_flows_are_sent_on():
    repo, gw = "ready", Gateway()
    parked_flow(repo, 1, "Create the cloud project", done=1)
    parked_flow(repo, 2, "Create the cloud project", done=1)
    hold.place(repo, "ticket", 2, reason="freeze")
    parked_flow(repo, 3, "Create the cloud project", "Register the domain", done=1)
    panel = parked_flow(repo, 4, "Create the cloud project", done=1)
    hs.propose(panel, [{"do": "Sign the form", "bring_back": "", "when": "before_build"}],
               preselect_build=True, text_sha="sha-1")
    driven = parked_flow(repo, 5, "Create the cloud project", done=1)
    later = now() + timedelta(hours=1)  # past any grace period
    with nonblocking_flock(driven.path / ".run.lock"):
        heal(repo, gw, range(1, 6), later)
        heal(repo, gw, range(1, 6), later + timedelta(seconds=1))
    check("T31 only the unheld, undriven flow with nothing left is sent on, once",
          gw.issues("drive_answered") == [1], gw.calls)
    writes = [c for c in gw.calls if c[0] in ("step_done", "step_drop", "step_reopen", "step_confirm")]
    check("T31 heals never finish, drop, reopen or confirm a step", writes == [], gw.calls)


def checklists_are_read_again():
    repo, gw = "sync", Gateway()
    parked_flow(repo, 1, "Create the cloud project")
    in_state(new_flow(repo, 2), "merge_gate", "merge_gate")
    in_state(new_flow(repo, 3, "Register the domain"), "plan", "running")
    in_state(new_flow(repo, 4, "Sign the form"), "merge", "done")
    t = now()
    heal(repo, gw, range(1, 5), t)
    check("T32 read for a flow waiting on steps and a merge gate without steps, not running or done ones",
          gw.issues("step_sync") == [1, 2], gw.calls)
    heal(repo, gw, range(1, 5), t + timedelta(seconds=heals.STEP_SYNC_SECS - 1))
    check("T32 not read again before STEP_SYNC_SECS", gw.issues("step_sync") == [1, 2], gw.calls)
    heal(repo, gw, range(1, 5), t + timedelta(seconds=heals.STEP_SYNC_SECS + 1))
    check("T32 read again after STEP_SYNC_SECS", gw.issues("step_sync") == [1, 1, 2, 2], gw.calls)


def failed_read_stops_nothing():
    repo, gw = "fail", Gateway(sync_raises=True)
    parked_flow(repo, 1, "Create the cloud project")
    in_state(new_flow(repo, 2), "merge_gate", "merge_gate")
    parked_flow(repo, 3, "Register the domain", done=1)
    stopped = in_state(new_flow(repo, 4), "plan", "stopped")
    (stopped.path / "stop.json").write_text('{"cls": "limit", "reason": "fake", "evidence": "", '
                                            '"resume_command": "resume"}')
    later = now() + timedelta(hours=1)
    heal(repo, gw, range(1, 5), later)
    check("T32 a failed read does not stop the next flow's read", {1, 2} <= set(gw.issues("step_sync")), gw.calls)
    check("T32 a failed read does not stop the other heals",
          gw.issues("resume") == [4] and gw.issues("drive_answered") == [3], gw.calls)


def steps_refresh_is_limited_and_backs_off():
    # F32: at most STEP_SYNC_MAX reads per run, longest waiting first.
    repo, gw = "limit", Gateway()
    n = heals.STEP_SYNC_MAX + 2
    for i in range(1, n + 1):
        parked_flow(repo, i, "Create the cloud project")
    t = now()
    heal(repo, gw, range(1, n + 1), t)
    check("F32 no more than STEP_SYNC_MAX checklists are read in one run",
          len(gw.issues("step_sync")) == heals.STEP_SYNC_MAX, gw.calls)
    heal(repo, gw, range(1, n + 1), t + timedelta(seconds=1))
    check("F32 the flows not yet read go next, so every flow is read once",
          sorted(gw.issues("step_sync")) == list(range(1, n + 1)), gw.calls)

    # F14/F19/F31: an unchanged checklist is read at the base interval, then the interval doubles.
    repo, gw = "backoff", Gateway()
    flow = parked_flow(repo, 1, "Create the cloud project", "Register the domain")
    base = heals.STEP_SYNC_SECS
    t = now()
    heal(repo, gw, [1], t)                                   # first read
    heal(repo, gw, [1], t + timedelta(seconds=base + 1))      # same signature: waits base, read (n becomes 1)
    reads = len(gw.issues("step_sync"))
    heal(repo, gw, [1], t + timedelta(seconds=base + 1 + base + 1))
    check("F14 after a read that changed nothing, the next one waits twice as long",
          len(gw.issues("step_sync")) == reads == 2, gw.calls)
    heal(repo, gw, [1], t + timedelta(seconds=base + 1 + 2 * base + 1))
    check("F14 and then is read once the doubled interval has passed", len(gw.issues("step_sync")) == 3, gw.calls)
    # the checklist changes (a step is done): back to the base interval
    hs.complete(flow, hs.load(flow).steps[0].id, None, now=now().isoformat())
    t2 = t + timedelta(seconds=10 * base)
    heal(repo, gw, [1], t2)
    heal(repo, gw, [1], t2 + timedelta(seconds=base + 1))
    check("F14 a changed checklist resets the interval to the base", len(gw.issues("step_sync")) == 5, gw.calls)
    kept = heals._load(repo)
    check("F45 heals.json keeps the backoff and never a written-and-unread step_failed",
          "step_backoff" in kept and "step_failed" not in kept, sorted(kept))


def send_on_waits_its_grace_and_stalls_once():
    repo, gw = "grace", Gateway()
    parked_flow(repo, 1, "Create the cloud project", done=1)
    t = now()
    heal(repo, gw, [1], t)
    check("F19 a flow ready just now is not sent on before the first-attempt grace", gw.issues("drive_answered") == [],
          gw.calls)
    later = t + timedelta(seconds=heals.ANSWERED_GRACE_SECS + 5)
    heal(repo, gw, [1], later)
    check("F19 it is sent on once the grace has passed", gw.issues("drive_answered") == [1], gw.calls)
    step = later
    for _ in range(heals.MAX_ANSWERED + 2):
        step += timedelta(seconds=heals.ANSWERED_GRACE_SECS + 5)
        heal(repo, gw, [1], step)
    check("F31 it is sent on at most MAX_ANSWERED times", len(gw.issues("drive_answered")) == heals.MAX_ANSWERED,
          gw.calls)
    check("F31 and is then listed stalled exactly once", heals._load(repo).get("stalled") == [1], heals._load(repo))


for scenario in (ready_flows_are_sent_on, checklists_are_read_again, failed_read_stops_nothing,
                 steps_refresh_is_limited_and_backs_off, send_on_waits_its_grace_and_stalls_once):
    try:
        scenario()
    except Exception as exc:  # report a crash as a failure and still run the other scenarios
        h.test_result(scenario.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
