#!/usr/bin/env python3
"""Tests for score ordering and moves in the check queue (scripts/workflow/check_queue.py, #1131).

Within a band, moved and pinned tickets come first by `order`, then the rest by score (record base plus
queue_wait_bonus), earlier `enqueued`, then file name. A move pins the tickets ahead of it in its band
and writes only `band` and `order`.
"""
import builtins
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="check-queue-score-order-")).resolve()
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
for _name in ("CLAUDE_CHECK_QUEUE_HELD", "CLAUDE_CHECK_MAX_CONCURRENT", "CLAUDE_CHECK_QUEUE_MAX_WAIT"):
    os.environ.pop(_name, None)

from scripts.workflow import check_queue as cq  # noqa: E402
from scripts.flow3.score import QueueScore  # noqa: E402

cq.POLL_SECONDS = 0.02
h = Harness("Check queue score ordering and moves")

NOW = 1_000_000.0


def rec(priority, issue=1, age=0, quick_return=0, kind=0, broken_merge=0):
    return QueueScore("o/r", issue, priority, age, quick_return, kind, broken_merge).as_record()


def mem(n, label, waited, priority=cq.PRIORITY_NORMAL, score=None, **extra):
    """An in-memory ticket as _read_tickets returns it, enqueued `waited` seconds before NOW."""
    t = {"pid": 1, "started": "x", "label": label, "enqueued": NOW - waited, "limit": 1,
         "priority": priority, "_file": "%010d.json" % n}
    if score is not None:
        t["score"] = score
    t.update(extra)
    return t


def labels(tickets, now=NOW):
    return [t["label"] for t in cq.grant_order(tickets, 1, now)]


# -- 10: the worked example ------------------------------------------------------------------------
def example(a_waited):
    return [mem(1, "D", 1, priority=cq.PRIORITY_GATE),
            mem(2, "E", 5, score=rec(10), band=0, order=1.0),
            mem(3, "A", a_waited, score=rec(30)),
            mem(4, "B", 10, score=rec(65, quick_return=30)),
            mem(5, "C", 60)]


got = labels(example(240))
h.test_result("10a worked example orders D, E, A, B, C", got == ["D", "E", "A", "B", "C"], str(got))
got = labels(example(230))
h.test_result("10b with A at 230 s, B passes A", got == ["D", "E", "B", "A", "C"], str(got))

# -- 11: ties ----------------------------------------------------------------------------------------
# Both unscored with wait bonus 0 (total 30): the earlier enqueued wins despite the later file name.
got = labels([mem(1, "later", 0.5), mem(2, "earlier", 1.0)])
h.test_result("11a equal totals break by earlier enqueued", got == ["earlier", "later"], str(got))
got = labels([mem(2, "second-file", 1.0), mem(1, "first-file", 1.0)])
h.test_result("11b equal totals and enqueued break by file name", got == ["first-file", "second-file"], str(got))
got = labels([mem(1, "first", 100), mem(2, "second", 50)])
h.test_result("11c two unscored tickets enqueued in order stay FIFO", got == ["first", "second"], str(got))

# -- 12: malformed score -----------------------------------------------------------------------------
junk = mem(1, "junk", 60, score="junk")
h.test_result("12a a 'junk' score totals 30 plus wait (48 at 60 s)", cq.ticket_total(junk, NOW) == 48,
              str(cq.ticket_total(junk, NOW)))
try:
    got = labels([mem(2, "p50", 0, score=rec(50)), junk, mem(3, "p40", 0, score=rec(40))])
    err = ""
except Exception as exc:  # noqa: BLE001
    got, err = None, repr(exc)
h.test_result("12b grant_order with a 'junk' score does not raise and orders it as 48",
              got == ["p50", "junk", "p40"], err or str(got))

# -- 13: starvation bound ----------------------------------------------------------------------------
Y7 = QueueScore("o/r", 2, 100, 635, 30, 0, 100).as_record()
Y8 = QueueScore("o/r", 2, 100, 1275, 30, 0, 100).as_record()
X = QueueScore("o/r", 1, 0, 0, 0, 0, 0).as_record()
got = labels([mem(1, "Y", 0, score=Y7), mem(2, "X", 2965, score=X)])
h.test_result("13a X waited 2965 s is ahead of Y (7-day age, broken merge)", got == ["X", "Y"], str(got))
got = labels([mem(1, "Y", 0, score=Y7), mem(2, "X", 2960, score=X)])
h.test_result("13b X waited 2960 s is behind Y", got == ["Y", "X"], str(got))
got = labels([mem(1, "Y", 0, score=Y8), mem(2, "X", 3599, score=X)])
h.test_result("13c with Y's age 1275, X at 3599 s is behind Y", got == ["Y", "X"], str(got))

# -- moves (move reads its own now; records are far apart, so seconds of wait cannot reorder them) ---
repo = TMP / "repo"
repo.mkdir()
subprocess.run(["git", "init", "-q", str(repo)], check=True)
key = cq.queue_key(repo)
assert key
state_dir = cq.queue_root() / key
state_dir.mkdir(parents=True, exist_ok=True)
ME = os.getpid()
STARTED = cq._start_time(ME)
T0 = time.time()
touched_other_fields = []


def reset():
    for path in state_dir.glob("*"):
        if path.is_file():
            path.unlink()


def fname(n):
    return "%010d.json" % n


def write(n, label, priority=cq.PRIORITY_NORMAL, score=None, **extra):
    body = {"pid": ME, "started": STARTED, "cwd": str(repo), "label": label, "enqueued": T0 + n * 0.001,
            "limit": 1, "limit_source": "override"}
    if priority is not None:
        body["priority"] = priority
    if score is not None:
        body["score"] = score
    body.update(extra)
    (state_dir / fname(n)).write_text(json.dumps(body))


def read(n):
    return json.loads((state_dir / fname(n)).read_text())


def snapshot():
    return {p.name: json.loads(p.read_text()) for p in state_dir.glob("*.json")}


def line():
    return [t["label"] for t in cq.grant_order(cq._read_tickets(state_dir), 1)]


def last_moved():
    events = [json.loads(x) for x in (state_dir / "events.jsonl").read_text().splitlines()]
    return [e for e in events if e.get("event") == "moved"][-1]


def strip(d):
    return {k: v for k, v in d.items() if k not in ("band", "order")}


def do_move(n, to):
    before = snapshot()
    result = cq.move(key, fname(n), read(n)["enqueued"], to)
    after = snapshot()
    for name, body in before.items():
        new = after.get(name)
        if new is None or strip(new) != strip(body):
            touched_other_fields.append(name)
    return result


def bands_orders(ns):
    return [(read(n).get("band"), read(n).get("order")) for n in ns]


# 14: up from position 3 of 3
reset()
write(1, "X", score=rec(90))
write(2, "Y", score=rec(60))
write(3, "T", score=rec(30))
res = do_move(3, "up")
h.test_result("14a up on T gives [X, T, Y]", res.ok and line() == ["X", "T", "Y"], "%r %r" % (res, line()))
got = bands_orders([1, 3, 2])
h.test_result("14b X, T, Y get band 0 and orders 1.0, 2.0, 3.0", got == [(0, 1.0), (0, 2.0), (0, 3.0)], str(got))
h.test_result("14c the moved event's pinned is [X, Y]", last_moved().get("pinned") == [fname(1), fname(2)],
              str(last_moved().get("pinned")))
cq._enqueue_ticket(state_dir, "N", repo, 1, "override", score_record=rec(100))
h.test_result("14d a later ticket scoring above all three sorts after Y", line() == ["X", "T", "Y", "N"], str(line()))

# 15: down from mid-line
reset()
write(1, "U", score=rec(90))
write(2, "T", score=rec(60))
write(3, "N", score=rec(30))
write(4, "X", score=rec(0))
res = do_move(2, "down")
h.test_result("15a down on T gives [U, N, T, X]", res.ok and line() == ["U", "N", "T", "X"], "%r %r" % (res, line()))
got = bands_orders([1, 3, 2]) + ["band" in read(4)]
h.test_result("15b U, N, T pinned 1.0-3.0 and X has no band",
              got == [(0, 1.0), (0, 2.0), (0, 3.0), False], str(got))
h.test_result("15c the moved event's pinned is [U, N]", last_moved().get("pinned") == [fname(1), fname(3)],
              str(last_moved().get("pinned")))

# 16: front on the last of three
reset()
write(1, "P", score=rec(90))
write(2, "Q", score=rec(60))
write(3, "R", score=rec(30))
res = do_move(3, "front")
h.test_result("16a front on R gives [R, P, Q]", res.ok and line() == ["R", "P", "Q"], "%r %r" % (res, line()))
got = bands_orders([3, 1]) + ["band" in read(2)]
h.test_result("16b R and P pinned, Q has no band", got == [(0, 1.0), (0, 2.0), False], str(got))

# 17: an already-moved ticket at the head
reset()
write(1, "M", score=rec(10), band=0, order=5.0)
write(2, "A", score=rec(90))
write(3, "B", score=rec(60))
write(4, "T", score=rec(30))
res = do_move(4, "up")
h.test_result("17a up on T behind a moved M gives [M, A, T, B]", res.ok and line() == ["M", "A", "T", "B"],
              "%r %r" % (res, line()))
got = [read(n).get("order") for n in (1, 2, 4, 3)]
h.test_result("17b M, A, T, B get orders 1.0 to 4.0", got == [1.0, 2.0, 3.0, 4.0], str(got))

# 18: only band and order change; refusals as before
h.test_result("18a moves in 14-17 changed no field other than band and order", touched_other_fields == [],
              str(touched_other_fields))
reset()
write(1, "W", score=rec(50))
write(2, "G", score=rec(50), granted=time.time())
write(3, "L", priority=None)
write(4, "V", score=rec(10))
before = snapshot()
r_gone = cq.move(key, fname(1), read(1)["enqueued"] + 1.0, "front")
r_running = cq.move(key, fname(2), read(2)["enqueued"], "front")
r_legacy = cq.move(key, fname(3), read(3)["enqueued"], "front")
h.test_result("18b a mismatched enqueued is refused as gone", not r_gone.ok and r_gone.reason == "gone", repr(r_gone))
h.test_result("18c a granted ticket is refused as running", not r_running.ok and r_running.reason == "running",
              repr(r_running))
h.test_result("18d a ticket with no priority is refused as legacy", not r_legacy.ok and r_legacy.reason == "legacy",
              repr(r_legacy))
h.test_result("18e refusals write nothing", snapshot() == before, "")

# -- score import failure ----------------------------------------------------------------------
real_load, real_warn = cq._load_score, cq._warn
loads, warnings = [], []


def failing_import(name, *args, **kwargs):
    if name.startswith("scripts"):
        loads.append(name)
        raise ImportError("boom")
    return real_import(name, *args, **kwargs)


real_import = builtins.__import__
cq._score_modules.clear()
cq._warn = warnings.append
builtins.__import__ = failing_import
try:
    got = (cq._import_score(), cq._import_score(), cq.score_available())
finally:
    builtins.__import__ = real_import
    cq._warn = real_warn
    cq._score_modules.clear()
h.test_result("a failed score import is cached, warned about once and reported as unavailable",
              got == (None, None, False) and len(warnings) == 1, f"{got} {loads} {warnings}")
h.test_result("the score module loads again once the cache is cleared", cq.score_available() is True)

h.summarize_and_exit()
