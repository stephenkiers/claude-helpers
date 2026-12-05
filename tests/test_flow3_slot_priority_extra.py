#!/usr/bin/env python3
"""Extra tests for T12: a waiter record that stopped heartbeating never blocks, even if its pid is alive.

Run with: python3 tests/test_flow3_slot_priority_extra.py
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, List

sys.path.insert(0, str(Path(__file__).parent))

from _test_harness import Harness, REPO_ROOT  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="flow3-slot-priority-extra-"))
HOME = TMP / "flow3home"
os.environ["FLOW3_HOME"] = str(HOME)
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ.pop("FLOW3_PRIORITY", None)
os.environ.pop("FLOW3_SLOTS", None)

sys.path.insert(0, str(REPO_ROOT))
from scripts.flow3 import runner  # noqa: E402

WAITERS = HOME / "slots" / "waiters"


def write_waiter(pid: int, priority: str, arrival: float, age: float) -> Path:
    WAITERS.mkdir(parents=True, exist_ok=True)
    path = WAITERS / ("%d.json" % pid)
    path.write_text(json.dumps({"priority": priority, "arrival": arrival}))
    old = time.time() - age
    os.utime(str(path), (old, old))
    return path


def main() -> None:
    h = Harness("Flow v3 slot priority extras (T12)")
    me = os.getpid()
    live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        stale_age = runner._WAITER_STALE_SECS + 5.0

        path = write_waiter(live.pid, "normal", 1.0, stale_age)
        allowed = runner.may_take_slot("normal", time.time(), me)
        h.test_result("a live pid with a stale record (pid reuse) does not block", allowed is True)
        h.test_result("the stale record is removed", not path.exists())

        path = write_waiter(live.pid, "normal", 1.0, 1.0)
        h.test_result("a live pid with a fresh record still blocks",
                      runner.may_take_slot("normal", time.time(), me) is False)
        path.unlink()

        # Through the real wait: a stale earlier normal record with a live pid does not stall _take_slot.
        path = write_waiter(live.pid, "normal", 1.0, stale_age)
        os.environ["FLOW3_SLOTS"] = "1"
        got: List[Any] = []
        th = threading.Thread(target=lambda: got.append(runner._take_slot()), daemon=True)
        th.start()
        th.join(timeout=3.0)
        if got:
            runner._release_slot(got[0])
        os.environ.pop("FLOW3_SLOTS", None)
        h.test_result("_take_slot is not stalled by a stale record whose pid is alive", bool(got))

        # A waiting process keeps its own record fresh while it waits.
        blocker = write_waiter(live.pid, "urgent", 1.0, 0.0)
        os.environ["FLOW3_SLOTS"] = "1"
        got2: List[Any] = []
        th2 = threading.Thread(target=lambda: got2.append(runner._take_slot()), daemon=True)
        th2.start()
        mine = WAITERS / ("%d.json" % me)
        deadline = time.time() + 2.0
        while not mine.exists() and time.time() < deadline:
            time.sleep(0.02)
        old = time.time() - 100.0
        if mine.exists():
            os.utime(str(mine), (old, old))
        time.sleep(0.3)
        refreshed = mine.exists() and time.time() - mine.stat().st_mtime < 5.0
        blocker.unlink()
        th2.join(timeout=3.0)
        if got2:
            runner._release_slot(got2[0])
        os.environ.pop("FLOW3_SLOTS", None)
        h.test_result("a waiting process refreshes its record's mtime on every poll", refreshed)
        h.test_result("the heartbeating waiter still takes the slot once unblocked", bool(got2))
        h.test_result("no waiter files remain", list(WAITERS.glob("*.json")) == [],
                      str(list(WAITERS.glob("*.json"))))
    finally:
        live.kill()
        live.wait(timeout=5)
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
