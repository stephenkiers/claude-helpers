#!/usr/bin/env python3
"""Extra tests for T12: a waiter record that stopped heartbeating never blocks, even if its pid is alive;
an outranking waiter only reserves the slots it can use; ranks age; and an unwritable waiters directory
falls back to an unordered wait instead of raising.

Run with: python3 tests/test_flow3_slot_priority_extra.py
"""
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, List, Tuple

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
from flow3_slot_polls import LOAD_TOLERANT_SECS, PollCounter  # noqa: E402

WAITERS = HOME / "slots" / "waiters"


def write_waiter(pid: int, priority: str, arrival: float, age: float, slots: Any = None) -> Path:
    WAITERS.mkdir(parents=True, exist_ok=True)
    path = WAITERS / ("%d.json" % pid)
    record = {"priority": priority, "arrival": arrival}
    if slots is not None:
        record["slots"] = slots
    path.write_text(json.dumps(record))
    old = time.time() - age
    os.utime(str(path), (old, old))
    return path


def take_in_thread(slots: str, timeout: float, min_polls: int = 0) -> Tuple[List[Any], threading.Thread]:
    """Run _take_slot in a thread with FLOW3_SLOTS=slots, counting its polls.

    With min_polls, wait until that thread has polled that many times; otherwise join with timeout.
    FLOW3_SLOTS is popped only after that wait or join, so the thread has read it.
    Returns (got, thread); got is [fh] if the thread took a slot.
    """
    got: List[Any] = []
    with PollCounter() as pc:
        os.environ["FLOW3_SLOTS"] = slots
        th = threading.Thread(target=lambda: got.append(runner._take_slot()), daemon=True)
        th.start()
        try:
            if min_polls:
                pc.wait_for(th.ident, min_polls, timeout)
            else:
                th.join(timeout=timeout)
        finally:
            os.environ.pop("FLOW3_SLOTS", None)
    return got, th


def hold_slot(i: int) -> Any:
    slots = HOME / "slots"
    slots.mkdir(parents=True, exist_ok=True)
    fh = open(slots / ("slot-%d.lock" % i), "a+")
    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fh


def clear_waiters() -> None:
    if WAITERS.is_dir():
        for p in WAITERS.iterdir():
            p.unlink()


def main() -> None:
    h = Harness("Flow v3 slot priority extras (T12)")
    me = os.getpid()
    live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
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
        with PollCounter() as pc:
            th = threading.Thread(target=lambda: got.append(runner._take_slot()), daemon=True)
            th.start()
            th.join(timeout=LOAD_TOLERANT_SECS)
            dead_waiter_polls = pc.count(th.ident)
        os.environ.pop("FLOW3_SLOTS", None)
        if got:
            runner._release_slot(got[0])
        h.test_result("_take_slot is not stalled by a stale record whose pid is alive", bool(got))
        h.test_result("the dead-waiter take makes at most 1 poll", dead_waiter_polls <= 1,
                      str(dead_waiter_polls))

        # A waiting process keeps its own record fresh while it waits.
        blocker = write_waiter(live.pid, "urgent", 1.0, 0.0)
        os.environ["FLOW3_SLOTS"] = "1"
        got2: List[Any] = []
        with PollCounter() as pc2:
            th2 = threading.Thread(target=lambda: got2.append(runner._take_slot()), daemon=True)
            th2.start()
            mine = WAITERS / ("%d.json" % me)
            deadline = time.time() + LOAD_TOLERANT_SECS
            while not mine.exists() and time.time() < deadline:
                time.sleep(0.02)
            old = time.time() - 100.0
            if mine.exists():
                os.utime(str(mine), (old, old))
            refresh_deadline = time.time() + LOAD_TOLERANT_SECS
            refreshed = False
            while time.time() < refresh_deadline:
                if mine.exists() and mine.stat().st_mtime > old + 50:
                    refreshed = True
                    break
                time.sleep(0.02)
            # Poll count at the moment the blocker goes away; the slot must be taken within 3 more polls.
            polls_before_unblock = pc2.count(th2.ident)
            blocker.unlink()
            th2.join(timeout=LOAD_TOLERANT_SECS)
            polls_after_unblock = pc2.count(th2.ident) - polls_before_unblock
        os.environ.pop("FLOW3_SLOTS", None)
        if got2:
            runner._release_slot(got2[0])
        h.test_result("a waiting process refreshes its record's mtime on every poll", refreshed)
        h.test_result("the heartbeating waiter still takes the slot once unblocked", bool(got2))
        h.test_result("the slot is taken within 3 polls after the blocker dies", bool(got2)
                      and polls_after_unblock <= 3, str(polls_after_unblock))
        h.test_result("no waiter files remain", list(WAITERS.glob("*.json")) == [],
                      str(list(WAITERS.glob("*.json"))))

        # F9: an outranking waiter limited to slot-0 (FLOW3_SLOTS=1) does not hold back slots it cannot use.
        clear_waiters()
        holder = hold_slot(0)
        write_waiter(live.pid, "urgent", time.time(), 0.0, slots=1)
        got3, _ = take_in_thread("2", LOAD_TOLERANT_SECS)
        name = Path(got3[0].name).name if got3 else None
        if got3:
            runner._release_slot(got3[0])
        h.test_result("differing FLOW3_SLOTS: a waiter takes a slot the outranking head waiter cannot use",
                      name == "slot-1.lock", repr(name))
        clear_waiters()

        # ...but an outranking waiter that can use the free slot still holds it back.
        write_waiter(live.pid, "urgent", time.time(), 0.0, slots=2)
        got4, th4 = take_in_thread("2", LOAD_TOLERANT_SECS, min_polls=2)
        held = not got4
        clear_waiters()
        th4.join(timeout=LOAD_TOLERANT_SECS)
        if got4:
            runner._release_slot(got4[0])
        h.test_result("an outranking waiter whose range covers the free slot still holds it back", held)
        h.test_result("...and the slot is taken once that waiter is gone", bool(got4))
        runner._release_slot(holder)
        clear_waiters()

        # F10: aging. A low waiter that has waited long enough outranks a newly arrived urgent one.
        now = time.time()
        write_waiter(live.pid, "urgent", now, 0.0)
        fresh_low = runner.may_take_slot("low", now - 1.0, me)
        aged_low = runner.may_take_slot("low", now - 3 * runner._AGING_SECS - 1.0, me)
        partly = runner.may_take_slot("low", now - 2 * runner._AGING_SECS - 1.0, me)
        clear_waiters()
        h.test_result("a freshly waiting low call yields to a live urgent one", fresh_low is False)
        h.test_result("a low call aged 3 steps ranks as urgent and, being earlier, goes first", aged_low is True)
        h.test_result("a low call aged 2 steps (high) still yields to urgent", partly is False)

        # F59: an unwritable waiters directory falls back to an unordered wait; _take_slot does not raise.
        if WAITERS.exists():
            shutil.rmtree(str(WAITERS))
        WAITERS.write_text("not a directory")
        errors: List[BaseException] = []

        def take_or_record() -> None:
            try:
                got5.append(runner._take_slot())
            except BaseException as exc:  # noqa: BLE001 - the test reports whatever escaped
                errors.append(exc)
        got5: List[Any] = []
        os.environ["FLOW3_SLOTS"] = "1"
        th5 = threading.Thread(target=take_or_record, daemon=True)
        th5.start()
        th5.join(timeout=LOAD_TOLERANT_SECS)
        os.environ.pop("FLOW3_SLOTS", None)
        if got5:
            runner._release_slot(got5[0])
        WAITERS.unlink()
        h.test_result("waiter registration failure does not raise out of _take_slot", errors == [], repr(errors))
        h.test_result("waiter registration failure still takes a free slot (unordered)", bool(got5))
        h.test_result("no registration is left behind after the fallback", runner._waiting == {},
                      repr(runner._waiting))
    finally:
        live.kill()
        live.wait(timeout=5)
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
