#!/usr/bin/env python3
"""A bad control.json holds new tickets and heals, is never written over, and does not block other commands."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-unreadable-orch-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower-home")
os.environ["FLOW3_HOME"] = str(TMP / "flow3-home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3-home").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import commands, store, tickets  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

H = Harness("Tower: orchestrator with an unreadable control.json")

BAD = b'{"paused": tr'


def check(name: str, fn: Any) -> None:
    try:
        fn()
        H.test_result(name, True)
    except Exception as exc:  # noqa: BLE001
        H.test_result(name, False, "%s: %s" % (type(exc).__name__, exc))


class Gateway:
    """Records the launches and resumes a tick sends; runs nothing."""

    def __init__(self) -> None:
        self.calls: List[tuple] = []

    def _ok(self, *call: Any) -> dict:
        self.calls.append(call)
        return {"exit": 0, "stdout": "", "stderr": "", "dry_run": False}

    def run_detached(self, repo_root: Any, issue: int, title: str, priority: Any, repo: Any = None) -> dict:
        return self._ok("run_detached", issue)

    def resume(self, repo: str, issue: int, priority: Any = None, *, auto: bool = False) -> dict:
        return self._ok("resume", issue)


def orchestrator_with_bad_control(repo: str, gateway: Gateway) -> tuple:
    path = TMP / "tower-home" / repo / "control.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(BAD)
    orch = Orchestrator(repo, TMP / "root", gateway, {"max_running": 3},
                        issue_states=lambda nums: {n: "open" for n in nums})
    return orch, path


def stopped_flow(repo: str, issue: int) -> None:
    """A flow in a `limit` stop old enough that the stop heal resumes it."""
    flow = FlowDir.create(repo, issue, "Stopped", TMP / "root")
    flow.set_flow_state(FlowState(stage="plan", status="stopped"))
    stop = flow.path / "stop.json"
    stop.write_text(json.dumps({"cls": "limit", "reason": "fake", "evidence": "", "resume_command": "resume"}))
    then = datetime.now(timezone.utc) - timedelta(seconds=3600)
    flow.event("stop", cls="limit", reason="fake", stage="plan", ts=then.isoformat())
    os.utime(str(stop), (then.timestamp(), then.timestamp()))


def t_bad_control_holds_until_repaired() -> None:
    repo, gw = "held", Gateway()
    orch, path = orchestrator_with_bad_control(repo, gw)
    stopped_flow(repo, 1)
    tickets.add(repo, 2, "Launchable")

    summary = orch.tick(datetime.now(timezone.utc))
    assert summary["launched"] == [], summary
    assert gw.calls == [], "sent while control.json is bad: %r" % gw.calls
    assert path.read_bytes() == BAD, path.read_bytes()

    path.write_text(json.dumps({"paused": False}), encoding="utf-8")
    summary = orch.tick(datetime.now(timezone.utc))
    assert summary["launched"] == [2], summary
    assert ("run_detached", 2) in gw.calls, gw.calls
    assert ("resume", 1) in gw.calls, "the stop was not healable, so the no-heal check proves nothing: %r" % gw.calls


def t_pause_fails_and_other_commands_run() -> None:
    repo, gw = "commands", Gateway()
    orch, path = orchestrator_with_bad_control(repo, gw)
    tickets.add(repo, 3, "Three")
    pauses = [commands.submit(repo, "pause", {"paused": value}) for value in (True, False)]
    priority = commands.submit(repo, "set_priority", {"issue": 3, "priority": "urgent"})

    summary = orch.tick(datetime.now(timezone.utc))
    assert summary["consumed"] == pauses + [priority], summary
    assert summary["errors"] == pauses, summary
    for cid in pauses:
        done = list((TMP / "tower-home" / repo / "commands-done").glob("*-%s.json" % cid))
        result = store.read_json(done[0], {})["result"]
        assert result["ok"] is False and "control.json" in result["error"], result
    assert [t["priority"] for t in tickets.load(repo)] == [100], tickets.load(repo)
    assert gw.calls == [], gw.calls
    assert path.read_bytes() == BAD, path.read_bytes()


check("A bad control.json launches and heals nothing, stays unchanged, and launches once repaired",
      t_bad_control_holds_until_repaired)
check("Pause commands fail naming control.json while set_priority succeeds",
      t_pause_fails_and_other_commands_run)

H.summarize_and_exit()
