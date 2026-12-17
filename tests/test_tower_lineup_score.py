#!/usr/bin/env python3
"""#1131 tests 34 and 36: score order in the Tower lineup (scripts/tower/lineup.py build) and in
`scripts/check-queue.py status`.

Run with: python3 tests/test_tower_lineup_score.py
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-lineup-score-")).resolve()
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
for _name in ("CLAUDE_CHECK_QUEUE_HELD", "CLAUDE_CHECK_MAX_CONCURRENT", "CLAUDE_CHECK_QUEUE_MAX_WAIT"):
    os.environ.pop(_name, None)

from scripts.flow3 import score  # noqa: E402
from scripts.tower import lineup  # noqa: E402
from scripts.workflow import check_queue as cq  # noqa: E402

CLI = ROOT / "scripts" / "check-queue.py"
NOW = 50_000.0
h = Harness("Tower lineup and status CLI show score (#1131 tests 34, 36)")


def rec(priority: int, issue: int, quick_return: int = 0) -> Dict[str, object]:
    return score.QueueScore("o/r", issue, priority, 0, quick_return, 0, 0).as_record()


def ticket(n: int, label: str, enq: float, **extra: Any) -> Dict[str, Any]:
    t: Dict[str, Any] = {"_file": "%010d.json" % n, "label": label, "enqueued": enq,
                         "priority": cq.PRIORITY_NORMAL, "limit": 1, "cwd": "/nowhere/%s" % label}
    t.update(extra)
    return t


# -- test 34: lineup.build -----------------------------------------------------------------------
r1 = ticket(1, "r1", NOW - 900, granted=NOW - 100)
a1 = ticket(2, "a1", NOW - 300, order=2.0, score=rec(65, 99, quick_return=30))
a2 = ticket(3, "a2", NOW - 10, band=0, order=1.0)
b1 = ticket(4, "b1", NOW - 50, score=rec(30, 7))
b2 = ticket(5, "b2", NOW - 20)
QUEUES = {"keyA": {"running": [r1], "waiting": [a2, a1]},
          "keyB": {"running": [], "waiting": [b1, b2]}}


def fake_status(_cwd: Any) -> Dict[str, Any]:
    return json.loads(json.dumps(QUEUES))


rows = lineup.build([], now=NOW, status=fake_status, repo_for_key=lambda k: None)
by_label = {r["label"]: r for r in rows}
src = {t["label"]: t for t in (r1, a1, a2, b1, b2)}

h.test_result("34: build returns one row per ticket", sorted(by_label) == sorted(src), str(sorted(by_label)))
h.test_result("34a: every row's score equals check_queue.ticket_total(t, now)",
              all(by_label[k].get("score") == cq.ticket_total(src[k], NOW) for k in src),
              str({k: (by_label[k].get("score"), cq.ticket_total(src[k], NOW)) for k in src}))
h.test_result("34a: the scored row's score is its record total, not the 30 fallback",
              by_label["a1"].get("score") == 65 + 30 + score.queue_wait_bonus(300), repr(by_label["a1"].get("score")))
h.test_result("34a: no row carries an issue key taken from the score record",
              all("issue" not in r for r in rows), str([sorted(r) for r in rows if "issue" in r]))
h.test_result("34b: a ticket with only an enqueue-written order is not moved", by_label["a1"].get("moved") is False,
              repr(by_label["a1"].get("moved")))
h.test_result("34b: a ticket with an int band is moved", by_label["a2"].get("moved") is True,
              repr(by_label["a2"].get("moved")))
h.test_result("34c: waiting positions count only rows of their own key",
              [by_label[x]["position"] for x in ("a2", "a1", "b1", "b2")] == [1, 2, 1, 2],
              str([(x, by_label[x]["position"]) for x in ("a2", "a1", "b1", "b2")]))
own = {"keyA": {"r1", "a1", "a2"}, "keyB": {"b1", "b2"}}
bad_behind = [(r["label"], r["behind"]) for r in rows
              if r.get("behind") is not None and r["behind"].get("label") not in own[r["key"]]]
h.test_result("34c: behind names only a ticket of its own key", bad_behind == [], str(bad_behind))
h.test_result("34c: the first waiter of a key with nothing running is behind nobody",
              by_label["b1"].get("behind") is None, repr(by_label["b1"].get("behind")))


# -- test 36: check-queue.py status prints score N -----------------------------------------------
repo = TMP / "repo"
repo.mkdir()
subprocess.run(["git", "init", "-q", str(repo)], check=True)
key = cq.queue_key(repo)
assert key
state_dir = cq.queue_root() / key
state_dir.mkdir(parents=True, exist_ok=True)
ME = os.getpid()
STARTED = cq._start_time(ME)


def write(n: int, label: str, enq: float, **extra: Any) -> Dict[str, Any]:
    body: Dict[str, Any] = {"pid": ME, "started": STARTED, "cwd": str(repo), "label": label, "enqueued": enq,
                            "limit": 1, "limit_source": "override", "priority": cq.PRIORITY_NORMAL}
    body.update(extra)
    (state_dir / ("%010d.json" % n)).write_text(json.dumps(body))
    return body


real_now = time.time()
write(1, "runner1", real_now - 2000, granted=True)
waiter = write(2, "waiter1", real_now - 600, score=rec(65, 11))
before = cq.ticket_total(waiter, time.time())
p = subprocess.run([sys.executable, str(CLI), "status"], cwd=str(repo), env=dict(os.environ),
                   capture_output=True, text=True)
after = cq.ticket_total(waiter, time.time())
lines = [x for x in p.stdout.splitlines() if "waiting #" in x and "waiter1" in x]
m = re.search(r" score (\d+)\b", lines[0]) if lines else None
h.test_result("36: status exits 0 and lists the waiting ticket", p.returncode == 0 and len(lines) == 1,
              p.stdout + p.stderr)
h.test_result("36: the waiting line carries ' score N'", m is not None, lines[0] if lines else p.stdout)
if m is not None:
    n = int(m.group(1))
    h.test_result("36: N equals ticket_total at the run's now (bounded by totals just before and after)",
                  before <= n <= after and n > 30, "N=%d before=%d after=%d" % (n, before, after))
running_lines = [x for x in p.stdout.splitlines() if x.strip().startswith("running") and "runner1" in x]
h.test_result("36: the running line carries no score", len(running_lines) == 1 and " score " not in running_lines[0],
              str(running_lines))

h.summarize_and_exit()
