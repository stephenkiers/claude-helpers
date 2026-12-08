#!/usr/bin/env python3
"""Tests for ticket T12: a higher-priority flow gets the next free model slot (scripts/flow3/runner.py).

No model is called: the tests drive the slot functions directly, and the multi-process tests run tiny
child Python processes that only take and release a slot.

Run with: python3 tests/test_flow3_slot_priority.py

Assumed interface (scripts/flow3/runner.py)
-------------------------------------------
- `runner.current_priority() -> str`
    Reads FLOW3_PRIORITY from the environment at call time. Accepted values: "urgent", "high", "normal",
    "low". Unset or empty means "normal". An unrecognised value also means "normal" (never raises).
    Order, most to least urgent: urgent > high > normal > low.

- Waiter file layout: `<flow_home()>/slots/waiters/<pid>.json`, one per waiting process, a JSON object with
  at least {"priority": <one of the four names>, "arrival": <float, time.time() when it started waiting>}.
  Extra keys are allowed.

- `runner.may_take_slot(priority: str, arrival: float, pid: int) -> bool`
    The decision a waiter makes before trying a free slot. Reads every `*.json` in the waiters directory
    (a missing directory means no waiters) and returns False only when some OTHER live waiter outranks
    (priority, arrival): a more urgent priority, or the same priority with an earlier arrival. The record
    named for `pid` itself is ignored (threads of one process share a pid and must never block each other).
    A record whose pid is not alive is ignored AND its file is removed. A record that cannot be parsed is
    ignored (never blocks). Liveness: a process counts as alive when signal 0 succeeds or is refused with a
    permission error.

- `runner._take_slot() -> IO[str]` (existing name, kept)
    Blocks until it holds a slot, as today, but first registers this process in the waiters directory with
    `current_priority()` and the arrival time, and only tries the slot locks while `may_take_slot` allows it.
    Once it holds a slot (or leaves by an exception) its own waiter file is removed. It never interrupts a
    running call: a held slot lock is never broken or signalled. `runner._release_slot(fh)` is unchanged.

With every waiter at "normal" (FLOW3_PRIORITY unset everywhere) the order is arrival order, as today, and
tests/test_flow3_runner.py (slot cap with 4 threads in one process, slot-*.lock count) must still pass,
as must every other tests/test_flow3_*.py that calls `runner.run` through tests/flow3_fake_claude.py.
"""
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import IO, Any, Callable, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).parent))

from _test_harness import Harness, REPO_ROOT  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="flow3-slot-priority-"))
HOME = TMP / "flow3home"
os.environ["FLOW3_HOME"] = str(HOME)
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ.pop("FLOW3_PRIORITY", None)
os.environ.pop("FLOW3_SLOTS", None)

sys.path.insert(0, str(REPO_ROOT))
from scripts.flow3 import runner  # noqa: E402

WAITERS = HOME / "slots" / "waiters"

# Per-thread poll counts: every waiter decision goes through runner.may_take_slot, so counting calls per
# thread tells a test how many polls a waiting thread has made, with no reliance on wall-clock timing.
POLLS: Dict[int, int] = {}
_real_may_take_slot = runner.may_take_slot


def _counting_may_take_slot(priority: str, arrival: float, pid: int) -> bool:
    ident = threading.get_ident()
    POLLS[ident] = POLLS.get(ident, 0) + 1
    return _real_may_take_slot(priority, arrival, pid)


runner.may_take_slot = _counting_may_take_slot


def polls_of(ident: Optional[int]) -> int:
    return POLLS.get(ident, 0) if ident is not None else 0

CHILD = r"""
import json, sys, time
sys.path.insert(0, sys.argv[1])
from scripts.flow3 import runner
name, log, hold = sys.argv[2], sys.argv[3], float(sys.argv[4])
fh = runner._take_slot()
with open(log, "a") as f:
    f.write(json.dumps({"name": name, "t": time.time()}) + "\n")
time.sleep(hold)
runner._release_slot(fh)
"""


def live_process() -> "subprocess.Popen[bytes]":
    """A process we own that stays alive until killed."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])


def dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait(timeout=20)
    return p.pid


def write_waiter(pid: int, priority: str, arrival: float) -> Path:
    WAITERS.mkdir(parents=True, exist_ok=True)
    path = WAITERS / ("%d.json" % pid)
    path.write_text(json.dumps({"priority": priority, "arrival": arrival}))
    return path


def clear_waiters() -> None:
    if WAITERS.is_dir():
        for p in WAITERS.iterdir():
            p.unlink()


def wait_until(cond: Callable[[], bool], timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def hold_slot0() -> IO[str]:
    slots = HOME / "slots"
    slots.mkdir(parents=True, exist_ok=True)
    fh = open(slots / "slot-0.lock", "a+")
    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fh


def child_env(priority: Optional[str]) -> Dict[str, str]:
    env = dict(os.environ)
    env["FLOW3_SLOTS"] = "1"
    env.pop("FLOW3_PRIORITY", None)
    if priority is not None:
        env["FLOW3_PRIORITY"] = priority
    return env


def start_child(name: str, priority: Optional[str], log: Path) -> "subprocess.Popen[bytes]":
    return subprocess.Popen([sys.executable, "-c", CHILD, str(REPO_ROOT), name, str(log), "0.15"],
                            env=child_env(priority))


def read_log(log: Path) -> List[Dict[str, Any]]:
    if not log.exists():
        return []
    return [json.loads(x) for x in log.read_text().splitlines() if x.strip()]


def waiter_files() -> List[Path]:
    return sorted(WAITERS.glob("*.json")) if WAITERS.is_dir() else []


def race(h: Harness, label: str, first: Optional[str], second: Optional[str]) -> List[str]:
    """
    Hold the only slot, start child "first" then child "second" (each registered before the next starts),
    release, and return the order in which they got the slot. Records checks along the way.
    """
    clear_waiters()
    log = TMP / ("%s.log" % label)
    holder = hold_slot0()
    children: List["subprocess.Popen[bytes]"] = []
    try:
        a = start_child("first", first, log)
        children.append(a)
        ok_a = wait_until(lambda: (WAITERS / ("%d.json" % a.pid)).exists(), 20.0)
        time.sleep(0.03)  # strictly later arrival for the second child
        b = start_child("second", second, log)
        children.append(b)
        ok_b = wait_until(lambda: (WAITERS / ("%d.json" % b.pid)).exists(), 20.0)
        h.test_result("%s: both waiters registered as <pid>.json" % label, ok_a and ok_b,
                      str([p.name for p in waiter_files()]))
        if ok_a and ok_b:
            ra = json.loads((WAITERS / ("%d.json" % a.pid)).read_text())
            rb = json.loads((WAITERS / ("%d.json" % b.pid)).read_text())
            h.test_result("%s: waiter files carry priority and arrival" % label,
                          ra.get("priority") == (first or "normal") and rb.get("priority") == (second or "normal")
                          and isinstance(ra.get("arrival"), (int, float))
                          and isinstance(rb.get("arrival"), (int, float))
                          and float(ra["arrival"]) < float(rb["arrival"]), "%r %r" % (ra, rb))
        time.sleep(0.15)
        h.test_result("%s: the running holder is not interrupted" % label,
                      read_log(log) == [] and holder.closed is False, repr(read_log(log)))
    finally:
        runner._release_slot(holder)
    for c in children:
        try:
            c.wait(timeout=20)
        except subprocess.TimeoutExpired:
            c.kill()
            c.wait()
    rows = sorted(read_log(log), key=lambda r: r["t"])
    h.test_result("%s: no waiter files left behind" % label, waiter_files() == [],
                  str([p.name for p in waiter_files()]))
    return [r["name"] for r in rows]


def guarded(h: Harness, name: str, fn: Callable[[], None]) -> None:
    try:
        fn()
    except Exception as exc:  # missing implementation must fail the test, not crash the suite
        h.test_result(name, False, "%s: %s" % (type(exc).__name__, exc))


def main() -> None:
    h = Harness("Flow v3 slot priority (T12)")
    me = os.getpid()
    live = live_process()
    try:
        # --- FLOW3_PRIORITY parsing ---------------------------------------------------------------
        def t_priority() -> None:
            os.environ.pop("FLOW3_PRIORITY", None)
            unset = runner.current_priority()
            os.environ["FLOW3_PRIORITY"] = ""
            empty = runner.current_priority()
            seen = {}
            for name in ("urgent", "high", "normal", "low"):
                os.environ["FLOW3_PRIORITY"] = name
                seen[name] = runner.current_priority()
            os.environ["FLOW3_PRIORITY"] = "bogus"
            bogus = runner.current_priority()
            os.environ.pop("FLOW3_PRIORITY", None)
            h.test_result("unset FLOW3_PRIORITY means normal", unset == "normal", repr(unset))
            h.test_result("empty FLOW3_PRIORITY means normal", empty == "normal", repr(empty))
            h.test_result("the four priority names are read as given",
                          seen == {n: n for n in ("urgent", "high", "normal", "low")}, repr(seen))
            h.test_result("an unknown FLOW3_PRIORITY falls back to normal", bogus == "normal", repr(bogus))
        guarded(h, "priority parsing", t_priority)

        # --- decision function ----------------------------------------------------------------------
        def t_decide() -> None:
            # Arrivals are relative to now: ranks age with time waited (runner._AGING_SECS), so an arrival far
            # in the past would rank as urgent.
            base = time.time()
            clear_waiters()
            h.test_result("no waiters directory: any waiter may take a free slot",
                          runner.may_take_slot("low", time.time(), me) is True)

            write_waiter(live.pid, "urgent", base - 1.0)
            h.test_result("a live urgent waiter outranks a normal one that arrived earlier",
                          runner.may_take_slot("normal", base - 2.0, me) is False)
            h.test_result("an urgent waiter is not blocked by another urgent that arrived later",
                          runner.may_take_slot("urgent", base - 2.0, me) is True)
            clear_waiters()

            order = ["urgent", "high", "normal", "low"]
            ok = True
            detail = []
            for i, other in enumerate(order):
                for j, mine in enumerate(order):
                    clear_waiters()
                    write_waiter(live.pid, other, base - 1.0)  # other arrived LATER than me
                    got = runner.may_take_slot(mine, base - 2.0, me)
                    want = not (i < j)  # blocked only by a strictly more urgent waiter
                    if got is not want:
                        ok = False
                        detail.append("%s vs %s -> %r" % (mine, other, got))
            clear_waiters()
            h.test_result("priority order is urgent > high > normal > low", ok, "; ".join(detail))

            write_waiter(live.pid, "normal", base - 3.0)
            earlier = runner.may_take_slot("normal", base - 2.0, me)
            clear_waiters()
            write_waiter(live.pid, "normal", base - 1.0)
            later = runner.may_take_slot("normal", base - 2.0, me)
            clear_waiters()
            h.test_result("equal priority: the earlier arrival goes first", earlier is False and later is True,
                          "earlier=%r later=%r" % (earlier, later))

            write_waiter(me, "urgent", 1.0)
            only_own = runner.may_take_slot("low", 999.0, me)
            write_waiter(live.pid, "high", 50.0)
            other_still_counts = runner.may_take_slot("low", 999.0, me)
            clear_waiters()
            h.test_result("a waiter's own record never blocks it, other records still do",
                          only_own is True and other_still_counts is False,
                          "only_own=%r other=%r" % (only_own, other_still_counts))

            WAITERS.mkdir(parents=True, exist_ok=True)
            (WAITERS / "12345.json").write_text("{not json")
            h.test_result("an unreadable waiter file blocks no one",
                          runner.may_take_slot("low", time.time(), me) is True)
            clear_waiters()
        guarded(h, "decision function", t_decide)

        # --- dead waiters ---------------------------------------------------------------------------
        def t_dead() -> None:
            clear_waiters()
            gone = dead_pid()
            path = write_waiter(gone, "urgent", 1.0)
            allowed = runner.may_take_slot("low", time.time(), me)
            h.test_result("a waiter whose process died does not block anyone", allowed is True)
            h.test_result("a dead waiter's file is removed", not path.exists())

            # The same through the real wait: a dead urgent waiter and a free slot, _take_slot returns promptly.
            path = write_waiter(dead_pid(), "urgent", 1.0)
            os.environ["FLOW3_SLOTS"] = "1"
            got: List[Any] = []
            ids: List[int] = []

            def take() -> None:
                ids.append(threading.get_ident())
                got.append(runner._take_slot())
            th = threading.Thread(target=take, daemon=True)
            th.start()
            th.join(timeout=20.0)
            used = polls_of(ids[0]) if ids else 0
            # Promptly: the dead waiter is cleared on the first poll, so the thread gets the slot within 3 polls.
            took = bool(got) and 0 < used <= 3
            if got:
                runner._release_slot(got[0])
            os.environ.pop("FLOW3_SLOTS", None)
            h.test_result("_take_slot is not held up by a dead waiter", took, f"polls={used}")
            h.test_result("_take_slot leaves no waiter files once it holds the slot",
                          not path.exists() and waiter_files() == [], str([p.name for p in waiter_files()]))
        guarded(h, "dead waiters", t_dead)

        # --- a live outranking waiter holds back a lower one, until it dies --------------------------
        def t_blocked_then_freed() -> None:
            clear_waiters()
            blocker = live_process()
            write_waiter(blocker.pid, "urgent", 1.0)
            os.environ["FLOW3_SLOTS"] = "1"
            got: List[Any] = []
            ids: List[int] = []

            def take() -> None:
                ids.append(threading.get_ident())
                got.append(runner._take_slot())
            th = threading.Thread(target=take, daemon=True)
            th.start()
            # Held back: wait until this thread has polled several times while the blocker lives, then check.
            wait_until(lambda: bool(ids) and polls_of(ids[0]) >= 3, 20.0)
            held_back = not got and bool(ids) and polls_of(ids[0]) >= 3
            mine = WAITERS / ("%d.json" % me)
            registered = mine.exists() and json.loads(mine.read_text()).get("priority") == "normal"
            blocker.kill()
            blocker.wait(timeout=20)
            th.join(timeout=20.0)
            freed = bool(got)
            if got:
                runner._release_slot(got[0])
            os.environ.pop("FLOW3_SLOTS", None)
            h.test_result("a free slot is left for a live waiter that outranks this one", held_back)
            h.test_result("an unset-priority waiter registers itself as normal", registered)
            h.test_result("once the outranking waiter's process dies, the slot is taken", freed)
            clear_waiters()
        guarded(h, "blocked then freed", t_blocked_then_freed)

        # --- acceptance: urgent beats normal when the busy slot frees ---------------------------------
        def t_urgent_race() -> None:
            order = race(h, "normal then urgent", None, "urgent")
            h.test_result("with one slot busy and a normal and an urgent waiter, the urgent one gets the slot "
                          "when it frees", order == ["second", "first"], repr(order))
        guarded(h, "urgent race", t_urgent_race)

        # --- acceptance: unset priority keeps arrival order ------------------------------------------
        def t_unset_race() -> None:
            order = race(h, "unset priority", None, None)
            h.test_result("unset FLOW3_PRIORITY behaves as before: waiters get the slot in arrival order",
                          order == ["first", "second"], repr(order))
        guarded(h, "unset race", t_unset_race)

        # --- unset priority, many threads in one process: the cap still holds, nothing deadlocks -----
        def t_threads() -> None:
            clear_waiters()
            os.environ["FLOW3_SLOTS"] = "2"
            lock = threading.Lock()
            cur = [0]
            peak = [0]
            done: List[int] = []

            def worker(i: int) -> None:
                fh = runner._take_slot()
                with lock:
                    cur[0] += 1
                    peak[0] = max(peak[0], cur[0])
                time.sleep(0.05)
                with lock:
                    cur[0] -= 1
                runner._release_slot(fh)
                done.append(i)
            ths = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(5)]
            for t in ths:
                t.start()
            for t in ths:
                t.join(timeout=20.0)
            os.environ.pop("FLOW3_SLOTS", None)
            h.test_result("unset priority: threads of one process all get slots within the cap",
                          len(done) == 5 and peak[0] <= 2, "done=%d peak=%d" % (len(done), peak[0]))
            h.test_result("unset priority: no waiter files remain after the threads finish", waiter_files() == [],
                          str([p.name for p in waiter_files()]))
        guarded(h, "threads", t_threads)
    finally:
        live.kill()
        live.wait(timeout=20)

    h.summarize_and_exit()


if __name__ == "__main__":
    main()
