#!/usr/bin/env python3
"""T6: the Tower tick under a shutdown record (nothing while draining, resumes by free slots while starting)."""
import fcntl
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-shutdown-drain-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from scripts.flow3 import shutdown, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, make_stop  # noqa: E402
from scripts.tower.flow3cli import Gateway  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

h = Harness("Tower orchestrator shutdown drain")
NOW = datetime.now(timezone.utc)


def flow(repo, issue, priority=30, held=True):
    """A flow parked by a shutdown (held) or, with held=False, marked running with no driver."""
    f = FlowDir.create(repo, issue, "Flow %d" % issue, TMP)
    stop = make_stop("held", "shutting down", "worktree", "flow3 resume %d" % issue) if held else None
    f.set_flow_state(FlowState(stage="worktree", status="stopped" if held else "running", stop=stop))
    tickets.add(repo, issue, "Flow %d" % issue, priority)
    return f


def record(repo, flows, phase="starting", paused=False):
    shutdown.clear()
    shutdown.begin([repo] if paused else [])
    for issue, f in flows.items():
        shutdown.add_pending(repo, issue, f.name)
    shutdown.set_phase(phase)


def tower(repo, max_running, dry_run=False):
    """An orchestrator whose flow3 commands are only recorded: nothing a resume sends ever starts."""
    sent = []

    def runner(argv, stdin_bytes, env, timeout, cwd):
        sent.append(list(argv)[3:])
        return 0, "", ""

    orch = Orchestrator(repo, TMP, Gateway(dry_run=dry_run, runner=runner), cfg={"max_running": max_running},
                        issue_states=lambda numbers: {})
    return orch, sent


def statuses():
    rec = shutdown.load()
    return {e.issue: e.status for e in rec.entries} if rec else {}


def draining():
    record("drain", {11: flow("drain", 11), 12: flow("drain", 12, held=False)}, phase="draining")
    tickets.add("drain", 13, "New", 90)
    orch, sent = tower("drain", 5)
    orch.tick(NOW)
    h.test_result("draining: Tower sends nothing, launches included", sent == [], sent)
    h.test_result("draining: the entries stay pending", statuses() == {11: "pending", 12: "pending"}, statuses())


def free_slots_in_a_paused_repo():
    busy = flow("slots", 20, held=False)  # running with a live driver: it takes one of the two slots
    with open(busy.path / ".run.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        record("slots", {21: flow("slots", 21, 20), 22: flow("slots", 22, 80)}, paused=True)
        tickets.add("slots", 23, "New", 90)
        control = TMP / "tower" / "slots" / "control.json"
        control.parent.mkdir(parents=True, exist_ok=True)
        control.write_text(json.dumps({"paused": True, "repo_root": str(TMP)}))
        orch, sent = tower("slots", 2)
        orch.tick(NOW)
        orch.tick(NOW + timedelta(seconds=5))
    h.test_result("starting, paused repo: one free slot sends one --auto resume, highest priority first",
                  len(sent) == 1 and sent[0][:3] == ["resume", "slots", "22"] and "--auto" in sent[0], sent)
    h.test_result("starting: the one not sent stays pending", statuses() == {21: "pending", 22: "sent"}, statuses())


def driverless():
    record("lost", {31: flow("lost", 31, held=False)})
    orch, sent = tower("lost", 1)
    orch.tick(NOW)
    h.test_result("a driverless running flow is sent a resume",
                  [a[:3] for a in sent] == [["resume", "lost", "31"]], sent)
    orch.tick(NOW + timedelta(seconds=5))
    h.test_result("it is marked sent, not resumed, while no driver has started", statuses() == {31: "sent"},
                  statuses())


def never_starts():
    record("stuck", {41: flow("stuck", 41), 42: flow("stuck", 42, held=False)})
    orch, sent = tower("stuck", 2)
    for hour in range(12):  # well past any grace period or retry bound
        orch.tick(NOW + timedelta(hours=hour))
    h.test_result("a resume that never starts becomes skipped, held or driverless",
                  statuses() == {41: "skipped", 42: "skipped"}, "%s %s" % (statuses(), sent))
    h.test_result("each skipped flow has a reason and is no longer waiting",
                  all(shutdown.skip_reason("stuck", n) and shutdown.waiting_entry("stuck", n) is None
                      for n in (41, 42)))


def dry_run():
    record("dry", {51: flow("dry", 51), 52: flow("dry", 52, held=False)})
    orch, sent = tower("dry", 2, dry_run=True)
    for hour in range(12):
        orch.tick(NOW + timedelta(hours=hour))
    h.test_result("a dry run marks nothing", statuses() == {51: "pending", 52: "pending"} and not sent,
                  "%s %s" % (statuses(), sent))


for scenario in (draining, free_slots_in_a_paused_repo, driverless, never_starts, dry_run):
    try:
        scenario()
    except Exception as exc:  # one broken scenario must not hide the others
        h.test_result("%s ran without an unexpected exception" % scenario.__name__, False, repr(exc))

h.summarize_and_exit()
