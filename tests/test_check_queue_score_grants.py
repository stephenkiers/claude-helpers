#!/usr/bin/env python3
"""Tests for grant-for-head, grant logging and score refresh in the check queue (scripts/workflow/check_queue.py, #1131).

Any poller grants head tickets, whoever owns them, until no waiter is left or the limit is reached, and
logs one `granted` event per grant. A waiter refreshes only its own ticket's `score.priority`.
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="check-queue-score-grants-")).resolve()
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
for _name in ("CLAUDE_CHECK_QUEUE_HELD", "CLAUDE_CHECK_MAX_CONCURRENT", "CLAUDE_CHECK_QUEUE_MAX_WAIT"):
    os.environ.pop(_name, None)

from scripts.workflow import check_queue as cq  # noqa: E402
from scripts.flow3.score import QueueScore  # noqa: E402

cq.POLL_SECONDS = 0.02
h = Harness("Check queue grants, grant log and score refresh")

repo = TMP / "repo"
repo.mkdir()
subprocess.run(["git", "init", "-q", str(repo)], check=True)
key = cq.queue_key(repo)
assert key
state_dir = cq.queue_root() / key
state_dir.mkdir(parents=True, exist_ok=True)
ME = os.getpid()
STARTED = cq._start_time(ME)
PARENT = os.getppid()
PARENT_STARTED = cq._start_time(PARENT)
T0 = time.time()


def rec(priority, issue=1):
    return QueueScore("o/r", issue, priority, 0, 0, 0, 0).as_record()


def reset():
    for path in state_dir.glob("*"):
        if path.is_file():
            path.unlink()


def fname(n):
    return "%010d.json" % n


def write(n, label, pid=ME, started=STARTED, limit=1, score=None, **extra):
    body = {"pid": pid, "started": started, "cwd": str(repo), "label": label, "enqueued": T0 + n * 0.001,
            "limit": limit, "limit_source": "override", "priority": cq.PRIORITY_NORMAL}
    if score is not None:
        body["score"] = score
    body.update(extra)
    (state_dir / fname(n)).write_text(json.dumps(body))
    return body["enqueued"]


def read(n):
    return json.loads((state_dir / fname(n)).read_text())


def events(kind):
    path = state_dir / "events.jsonl"
    if not path.exists():
        return []
    rows = [json.loads(x) for x in path.read_text().splitlines()]
    return [e for e in rows if e.get("event") == kind]


# -- 19: grant-for-head ------------------------------------------------------------------------------
reset()
write(1, "head", pid=PARENT, started=PARENT_STARTED)  # older code: priority, no score
mine = write(2, "caller")
outcome = cq._grant_turn(state_dir, fname(2), 1, False, enqueued=mine)
h.test_result("19a the caller's pass writes granted on another pid's head ticket", "granted" in read(1),
              str(read(1)))
h.test_result("19b the caller, second in line, returns wait", outcome == "wait" and "granted" not in read(2),
              outcome)
grants = events("granted")
h.test_result("19c one granted event for the head with granted_by head",
              [(e["ticket"], e["granted_by"]) for e in grants] == [(fname(1), "head")], str(grants))

# -- 20: limit 2, grants the first two in grant order ------------------------------------------------
sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
try:
    sleeper_started = cq._start_time(sleeper.pid)
    reset()
    write(1, "low", pid=PARENT, started=PARENT_STARTED, limit=2, score=rec(10))
    write(2, "high", pid=sleeper.pid, started=sleeper_started, limit=2, score=rec(90))
    write(3, "mid", pid=PARENT, started=PARENT_STARTED, limit=2, score=rec(60))
    mine = write(4, "fourth", limit=2, score=rec(0))
    outcome = cq._grant_turn(state_dir, fname(4), 2, False, enqueued=mine)
    granted = [n for n in (1, 2, 3, 4) if "granted" in read(n)]
    h.test_result("20a one pass grants exactly the first two in grant order (high, mid)",
                  granted == [2, 3] and outcome == "wait", "%s %s" % (granted, outcome))
    h.test_result("20b two granted events are logged", sorted(e["ticket"] for e in events("granted"))
                  == [fname(2), fname(3)], str(events("granted")))
finally:
    sleeper.kill()
    sleeper.wait()

# -- 21: limit invariant under racing waiters --------------------------------------------------------
reset()
CHILD = r"""
import json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from scripts.workflow import check_queue as cq
from scripts.flow3.score import QueueScore
cq.POLL_SECONDS = 0.02
idx, scored, out, repo = int(sys.argv[2]), sys.argv[3] == "1", sys.argv[4], sys.argv[5]
score = QueueScore("o/r", idx, 30 + idx, 0, 0, 0, 0).as_record() if scored else None
with cq.slot(Path(repo), label="c%d" % idx, limit=2, score=score, on_wait=lambda *a: None) as held:
    start = time.time()
    time.sleep(0.3)
    end = time.time()
with open(out, "a") as f:
    f.write(json.dumps({"idx": idx, "start": start, "end": end, "queued": cq.HELD_ENV in held}) + "\n")
"""
out = TMP / "bodies.jsonl"
child_env = dict(os.environ)
procs = [subprocess.Popen([sys.executable, "-c", CHILD, str(ROOT), str(i), "1" if i < 3 else "0", str(out),
                           str(repo)], env=child_env) for i in range(6)]
try:
    for p in procs:
        p.wait(timeout=60)
finally:
    for p in procs:
        if p.poll() is None:
            p.kill()
            p.wait()
bodies = [json.loads(x) for x in out.read_text().splitlines()] if out.exists() else []
marks = sorted([(b["start"], 1) for b in bodies] + [(b["end"], -1) for b in bodies], key=lambda m: (m[0], m[1]))
running = peak = 0
for _, delta in marks:
    running += delta
    peak = max(peak, running)
h.test_result("21a at no instant are more than two bodies running", peak <= 2, "peak %d" % peak)
h.test_result("21b all six bodies finish, each holding a queued turn",
              sorted(b["idx"] for b in bodies) == list(range(6)) and all(b["queued"] for b in bodies)
              and all(p.returncode == 0 for p in procs), str(bodies))

# -- 22: the self-grant event ------------------------------------------------------------------------
reset()
mine = write(1, "self", score=rec(65, issue=7))
outcome = cq._grant_turn(state_dir, fname(1), 1, False, enqueued=mine)
ev = (events("granted") or [{}])[-1]
KEYS = {"event", "ticket", "label", "pid", "at", "enqueued", "waited_secs", "class", "band", "moved", "scored",
        "repo", "issue", "priority", "score", "queue_len", "runner_up", "granted_by", "granter_pid", "lane"}
h.test_result("22a a self-grant's event has exactly the listed keys", outcome == "granted" and set(ev) == KEYS,
              str(sorted(set(ev) ^ KEYS)))
h.test_result("22b its score has exactly the listed parts", set(ev.get("score") or {}) ==
              {"priority", "age", "quick_return", "kind", "broken_merge", "queue_wait", "total"}, str(ev.get("score")))
h.test_result("22c waited_secs == round(at - enqueued, 1)",
              ev.get("waited_secs") == round(ev.get("at", 0) - ev.get("enqueued", 0), 1), str(ev))
h.test_result("22d granted_by is self", ev.get("granted_by") == "self", str(ev.get("granted_by")))

# -- 23: done event ---------------------------------------------------------------------------------
reset()
write(1, "done", granted=time.time() - 2.0)
cq._log_done(state_dir, fname(1))
done = (events("done") or [{}])[-1]
at = done.get("at")
h.test_result("23 a done event carries a numeric at", isinstance(at, (int, float)) and not isinstance(at, bool),
              str(done))

# -- 24: priority refresh ----------------------------------------------------------------------------
reset()
cq.SCORE_REFRESH_SECS = 0.2
write(1, "blocker", pid=PARENT, started=PARENT_STARTED, granted=time.time())
mine = write(2, "waiter", score=rec(30), band=0, order=7.0)
before = read(2)
result = []
waiter = threading.Thread(target=lambda: result.append(cq._wait_turn(
    state_dir, fname(2), 1, lambda *a: None, enqueued=mine, refresh_priority=lambda: 80, score_priority=30)))
started_at = time.monotonic()
waiter.start()
seen = None
while time.monotonic() - started_at < cq.SCORE_REFRESH_SECS + 1.0:
    seen = read(2)
    if seen.get("score", {}).get("priority") == 80:
        break
    time.sleep(0.02)
(state_dir / fname(1)).unlink()
waiter.join(timeout=10)
h.test_result("24a within one refresh interval the ticket's score.priority becomes 80",
              (seen or {}).get("score", {}).get("priority") == 80, str(seen))
h.test_result("24b band, order and priority are unchanged",
              all((seen or {}).get(k) == before.get(k) for k in ("band", "order", "priority")),
              "%s -> %s" % (before, seen))
cq.SCORE_REFRESH_SECS = 5.0

# -- 25: no score module means FIFO ------------------------------------------------------------------
saved = cq._import_score
cq._import_score = lambda: None
try:
    NOW = 1_000_000.0
    tickets = [{"label": lbl, "enqueued": NOW - waited, "priority": cq.PRIORITY_NORMAL, "_file": fname(n)}
               for n, lbl, waited in ((1, "newest", 10), (2, "oldest", 300), (3, "middle", 100))]
    got = [t["label"] for t in cq.grant_order(tickets, 1, NOW)]
finally:
    cq._import_score = saved
h.test_result("25 with no score module, three unscored tickets are FIFO by enqueued",
              got == ["oldest", "middle", "newest"], str(got))

h.summarize_and_exit()
