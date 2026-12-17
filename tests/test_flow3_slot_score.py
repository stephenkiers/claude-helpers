#!/usr/bin/env python3
"""#1131 tests 26-32: the model-slot queue orders by score (scripts/flow3/runner.py).

26 free-slot guard, 27-28 ordering of legacy and scored waiter files, 29 liveness, 30 slot cap across
processes, 31 the `granted` log line, 32 the waiter file written by `_write_own_waiter`.

Run with: python3 tests/test_flow3_slot_score.py
"""
import fcntl
import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path
from typing import IO, Any, Dict, List

sys.path.insert(0, str(Path(__file__).parent))

from _test_harness import Harness, REPO_ROOT  # noqa: E402

from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-slot-score-"))
HOME = TMP / "flow3home"
os.environ["FLOW3_HOME"] = str(HOME)
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ.pop("FLOW3_PRIORITY", None)
os.environ.pop("FLOW3_SLOTS", None)

sys.path.insert(0, str(REPO_ROOT))
from scripts.flow3 import runner, score  # noqa: E402

WAITERS = HOME / "slots" / "waiters"
EVENTS = HOME / "slots" / "events.jsonl"
SCORE_KEYS = {"priority", "age", "quick_return", "kind", "broken_merge", "queue_wait", "total"}
GRANTED_KEYS = {"event", "at", "pid", "arrival", "waited_secs", "slot", "repo", "issue", "scored", "priority",
                "score", "waiters", "runner_up", "forced"}

CHILD = r"""
import json, sys, time
sys.path.insert(0, sys.argv[1])
from scripts.flow3 import runner
log, hold = sys.argv[2], float(sys.argv[3])
fh = runner._take_slot()
start = time.time()
time.sleep(hold)
end = time.time()
runner._release_slot(fh)
with open(log, "a") as f:
    f.write(json.dumps({"start": start, "end": end}) + "\n")
"""


def live_process() -> "subprocess.Popen[bytes]":
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def clear_waiters() -> None:
    if WAITERS.is_dir():
        for p in WAITERS.iterdir():
            p.unlink()


def write_waiter(pid: int, data: Dict[str, Any]) -> None:
    WAITERS.mkdir(parents=True, exist_ok=True)
    (WAITERS / ("%d.json" % pid)).write_text(json.dumps(data))


def rec(priority: int, quick_return: int = 0, issue: int = 1) -> Dict[str, object]:
    return score.QueueScore("o/r", issue, priority, 0, quick_return, 0, 0).as_record()


def total(data: Dict[str, Any], pid: int, now: float) -> int:
    return -runner._waiter_key(data, pid, now)[0]


def last_event() -> Dict[str, Any]:
    lines = [x for x in EVENTS.read_text().splitlines() if x.strip()]
    return json.loads(lines[-1])


def try_lock(i: int) -> "IO[str] | None":
    (HOME / "slots").mkdir(parents=True, exist_ok=True)
    fh = open(HOME / "slots" / ("slot-%d.lock" % i), "a+")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


class Stop(Exception):
    pass


def guarded_slot(h: Harness, label: str, step_hook, reach=lambda: 1, wall_step: float = 0.0) -> "IO[str] | None":
    """Run _take_slot under a fake clock (advanced only by _sleep, 0.5 s per poll) with slot 0 reserved for
    an outranking waiter while `reach()` is 1. `step_hook(clock_after_sleep)` may raise Stop or lock/unlock
    slot 0. `wall_step` moves only the wall clock forward on every poll."""
    clock = [1000.0]
    wall = [0.0]
    fake_time = types.SimpleNamespace(time=lambda: clock[0] + wall[0], monotonic=lambda: clock[0])
    saved = (runner.time, runner._sleep, runner._outranking_reach)

    def fake_sleep(_secs: float) -> None:
        step_hook(clock[0] + 0.5)
        clock[0] += 0.5
        wall[0] += wall_step

    runner.time = fake_time  # type: ignore[assignment]
    runner._sleep = fake_sleep
    runner._outranking_reach = lambda mine, pid, now=None, seen=None: reach()  # type: ignore[assignment]
    os.environ["FLOW3_SLOTS"] = "1"
    try:
        return runner._take_slot()
    except Stop:
        return None
    finally:
        runner.time, runner._sleep, runner._outranking_reach = saved  # type: ignore[assignment]
        os.environ.pop("FLOW3_SLOTS", None)


def test_26(h: Harness) -> None:
    clear_waiters()

    def stop_before_2(t: float) -> None:
        if t >= 2.0 + 1000.0:
            raise Stop()

    fh = guarded_slot(h, "short", stop_before_2)
    h.test_result("26a: slot 0 free for only 1.5 s of polls is not taken", fh is None, repr(fh))
    if fh is not None:
        runner._release_slot(fh)
    probe = try_lock(0)
    h.test_result("26a: slot 0 is left unlocked after the short wait", probe is not None)
    if probe is not None:
        runner._release_slot(probe)

    n_before = len(EVENTS.read_text().splitlines()) if EVENTS.exists() else 0
    fh = guarded_slot(h, "long", lambda t: None)
    h.test_result("26b: slot 0 free for 2.0 s of polls is taken", fh is not None)
    if fh is not None:
        ev = last_event()
        n_after = len(EVENTS.read_text().splitlines())
        h.test_result("26b: one granted event is logged", n_after == n_before + 1, "%d -> %d" % (n_before, n_after))
        h.test_result("26b: the event says slot 0 and forced true",
                      ev.get("event") == "granted" and ev.get("slot") == 0 and ev.get("forced") is True, repr(ev))
        h.test_result("26b: taken at the first poll 2.0 s after slot 0 was first seen free",
                      abs(float(ev.get("at", 0)) - 1002.0) < 1e-6, repr(ev.get("at")))
        runner._release_slot(fh)

    held: List[Any] = [None]

    def busy_at_1(t: float) -> None:
        if abs(t - 1001.0) < 1e-6:
            held[0] = try_lock(0)
        elif abs(t - 1001.5) < 1e-6 and held[0] is not None:
            runner._release_slot(held[0])
            held[0] = None

    fh = guarded_slot(h, "reset", busy_at_1)
    if held[0] is not None:
        runner._release_slot(held[0])
    h.test_result("26c: a poll that finds slot 0 locked restarts the 2.0 s window", fh is not None)
    if fh is not None:
        ev = last_event()
        h.test_result("26c: taken 2.0 s after slot 0 was free again (1001.5 + 2.0), forced",
                      abs(float(ev.get("at", 0)) - 1003.5) < 1e-6 and ev.get("forced") is True, repr(ev))
        runner._release_slot(fh)
    # 26d: slot 0 stops being reserved (and is busy) for a while, then is reserved again.
    reach: List[int] = [1]

    def reserved_again(t: float) -> None:
        if abs(t - 1001.0) < 1e-6:
            reach[0] = 0
            held[0] = try_lock(0)
        elif abs(t - 1003.0) < 1e-6:
            reach[0] = 1
            runner._release_slot(held[0])
            held[0] = None

    fh = guarded_slot(h, "stale", reserved_again, reach=lambda: reach[0])
    if held[0] is not None:
        runner._release_slot(held[0])
        held[0] = None
    ev = last_event() if fh is not None else {}
    h.test_result("26d: a slot reserved again starts a new 2.0 s window (1003.0 + 2.0)",
                  abs(float(ev.get("at", 0)) - 1005.0) < 1e-6, repr(ev.get("at")))
    if fh is not None:
        runner._release_slot(fh)

    # 26e: the wall clock jumps forward; the grace follows the monotonic clock.
    fh = guarded_slot(h, "jump", lambda t: None, wall_step=3600.0)
    ev = last_event() if fh is not None else {}
    h.test_result("26e: a wall-clock jump does not shorten the 2.0 s window",
                  abs(float(ev.get("at", 0)) - (1002.0 + 4 * 3600.0)) < 1e-6, repr(ev.get("at")))
    if fh is not None:
        runner._release_slot(fh)

    h.test_result("26: no waiter files left behind", not list(WAITERS.glob("*.json")) if WAITERS.is_dir() else True)


def test_27_28(h: Harness, lives: List["subprocess.Popen[bytes]"]) -> None:
    T = time.time()
    legacy_low = {"priority": "low", "arrival": T - 330}
    new_100 = {"priority": "urgent", "arrival": T, "score": rec(100)}
    h.test_result("27a: legacy low waited 330 s totals 106", total(legacy_low, 1, T) == 106,
                  str(total(legacy_low, 1, T)))
    h.test_result("27a: new record priority 100 arriving now totals 100", total(new_100, 2, T) == 100,
                  str(total(new_100, 2, T)))
    h.test_result("27a: the legacy waiter is ahead by _waiter_key",
                  runner._waiter_key(legacy_low, 1, T) < runner._waiter_key(new_100, 2, T))
    clear_waiters()
    write_waiter(lives[0].pid, legacy_low)
    h.test_result("27a: _outranking_reach of the new waiter is held back by the live legacy file",
                  runner._outranking_reach(new_100, lives[1].pid, T) > 0)
    clear_waiters()
    write_waiter(lives[0].pid, new_100)
    h.test_result("27a: _outranking_reach of the legacy waiter is 0 against the new file",
                  runner._outranking_reach(legacy_low, lives[1].pid, T) == 0)

    low_60 = {"priority": "low", "arrival": T - 60}
    normal_0 = {"priority": "normal", "arrival": T}
    h.test_result("27b: legacy low waited 60 s totals 28", total(low_60, 1, T) == 28, str(total(low_60, 1, T)))
    h.test_result("27b: fresh legacy normal totals 30", total(normal_0, 2, T) == 30, str(total(normal_0, 2, T)))
    h.test_result("27b: the normal waiter is ahead",
                  runner._waiter_key(normal_0, 2, T) < runner._waiter_key(low_60, 1, T))

    first = {"priority": "high", "arrival": T, "score": rec(65, quick_return=30)}
    earlier = {"priority": "normal", "arrival": T - 60, "score": rec(30, issue=2)}
    h.test_result("28: priority 65 + quick_return 30 arriving now totals 95", total(first, 1, T) == 95,
                  str(total(first, 1, T)))
    h.test_result("28: priority 30 arriving 60 s earlier totals 48", total(earlier, 2, T) == 48,
                  str(total(earlier, 2, T)))
    h.test_result("28: the first (95) is ahead of the earlier one (48)",
                  runner._waiter_key(first, 1, T) < runner._waiter_key(earlier, 2, T))
    clear_waiters()


def test_29(h: Harness, lives: List["subprocess.Popen[bytes]"]) -> None:
    T = time.time()
    fixture = [
        {"priority": "urgent", "arrival": T - 5},
        {"priority": "low", "arrival": T - 400},
        {"priority": "normal", "arrival": T - 100},
        {"priority": "high", "arrival": T - 20, "score": rec(65, quick_return=30, issue=3)},
        {"priority": "normal", "arrival": T - 200, "score": rec(30, issue=4)},
        {"priority": "urgent", "arrival": T - 1, "score": rec(100, issue=5)},
    ]
    clear_waiters()
    for p, data in zip(lives, fixture):
        write_waiter(p.pid, data)
    reaches = [runner._outranking_reach(data, p.pid, T) for p, data in zip(lives, fixture)]
    h.test_result("29: with mixed legacy and scored live waiters, at least one may proceed (reach 0)",
                  any(r == 0 for r in reaches), str(reaches))
    h.test_result("29: all fixture files still present (live pids are not pruned)",
                  len(list(WAITERS.glob("*.json"))) == len(fixture))
    clear_waiters()


def test_30(h: Harness) -> None:
    clear_waiters()
    log = TMP / "cap.log"
    env = dict(os.environ)
    env["FLOW3_SLOTS"] = "2"
    children = [subprocess.Popen([sys.executable, "-c", CHILD, str(REPO_ROOT), str(log), "0.3"], env=env)
                for _ in range(5)]
    for c in children:
        try:
            c.wait(timeout=20)
        except subprocess.TimeoutExpired:
            c.kill()
            c.wait()
    rows = [json.loads(x) for x in log.read_text().splitlines() if x.strip()] if log.exists() else []
    h.test_result("30: all five processes finish and record a hold", len(rows) == 5 and
                  all(c.returncode == 0 for c in children), "rows=%d rc=%s" % (len(rows), [c.returncode for c in children]))
    points = sorted([(r["start"], 1) for r in rows] + [(r["end"], -1) for r in rows], key=lambda x: (x[0], x[1]))
    cur = peak = 0
    for _, d in points:
        cur += d
        peak = max(peak, cur)
    h.test_result("30: never more than two holders at once with FLOW3_SLOTS=2", 0 < peak <= 2, "peak=%d" % peak)
    h.test_result("30: no waiter files left behind", not list(WAITERS.glob("*.json")) if WAITERS.is_dir() else True)


def test_31(h: Harness) -> None:
    clear_waiters()
    fh = runner._take_slot()
    runner._release_slot(fh)
    ev = last_event()
    h.test_result("31: granted line has exactly the listed keys", set(ev) == GRANTED_KEYS,
                  "extra=%s missing=%s" % (sorted(set(ev) - GRANTED_KEYS), sorted(GRANTED_KEYS - set(ev))))
    sc = ev.get("score")
    h.test_result("31: score has the seven keys of test 22", isinstance(sc, dict) and set(sc) == SCORE_KEYS,
                  repr(sc))
    h.test_result("31: event is granted with this pid", ev.get("event") == "granted" and ev.get("pid") == os.getpid(),
                  repr(ev))


def test_32(h: Harness) -> None:
    clear_waiters()
    record = score.QueueScore("o/r", 7, 65, 0, 30, 0, 0)
    token = runner._register_waiter(record, time.time(), 2)
    path = WAITERS / ("%d.json" % os.getpid())
    try:
        data = json.loads(path.read_text()) if path.exists() else {}
        h.test_result("32: waiter file priority is the band word of 65, 'high'", data.get("priority") == "high",
                      repr(data))
        h.test_result("32: waiter file carries the score record", data.get("score") == record.as_record(),
                      repr(data.get("score")))
    finally:
        if token is not None:
            runner._unregister_waiter(token)
    h.test_result("32: unregistering removes the waiter file", not path.exists())


def guarded(h: Harness, name: str, fn, *args) -> None:
    try:
        fn(h, *args)
    except Exception as exc:
        h.test_result(name, False, "%s: %s" % (type(exc).__name__, exc))


def main() -> None:
    h = Harness("Flow v3 model slots by score (#1131 tests 26-32)")
    lives = [live_process() for _ in range(6)]
    try:
        guarded(h, "26 crashed", test_26)
        guarded(h, "27/28 crashed", test_27_28, lives)
        guarded(h, "29 crashed", test_29, lives)
        guarded(h, "30 crashed", test_30)
        guarded(h, "31 crashed", test_31)
        guarded(h, "32 crashed", test_32)
    finally:
        for p in lives:
            p.kill()
            p.wait(timeout=5)
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
