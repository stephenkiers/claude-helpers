#!/usr/bin/env python3
"""Tests for the per-repo check queue (scripts/workflow/check_queue.py and scripts/check-queue.py)."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="check-queue-test-")).resolve()
QUEUE = TMP / "queue"
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(QUEUE)
os.environ.pop("CLAUDE_CHECK_QUEUE_HELD", None)
# run_all pins CLAUDE_CHECK_MAX_CONCURRENT to 0 for the suite; this file sets or deletes it itself.
os.environ.pop("CLAUDE_CHECK_MAX_CONCURRENT", None)
# Keep the per-repo limit files out of the developer's real config home.
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")

from _test_harness import Harness  # noqa: E402

from scripts.workflow import check_queue as cq  # noqa: E402

CLI = ROOT / "scripts" / "check-queue.py"

h = Harness("Check queue")

repo = TMP / "repo"
repo.mkdir()
subprocess.run(["git", "init", "-q", str(repo)], check=True)
nogit = TMP / "nogit"
nogit.mkdir()
key = cq.queue_key(repo)


def tickets():
    d = QUEUE / key
    return sorted(d.glob("*.json")) if d.is_dir() else []


def wait_until(predicate, timeout=10.0):
    """Poll until predicate() is true or the timeout passes; return the last value."""
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(0.01)


def ticket_labels():
    labels = []
    for path in tickets():
        try:
            labels.append(json.loads(path.read_text()).get("label"))
        except (OSError, ValueError):
            pass
    return labels


def run_workers(count, limit, hold=0.3):
    """Start `count` threads that each take a slot; return (max_inside, entry_order).

    Each thread is started only once the previous one holds a ticket or is inside, so the
    arrival order is fixed by an observable condition rather than by a sleep."""
    state = {"inside": 0, "max": 0, "order": []}
    guard = threading.Lock()

    def work(i):
        with cq.slot(repo, "w%d" % i, limit=limit):
            with guard:
                state["inside"] += 1
                state["max"] = max(state["max"], state["inside"])
                state["order"].append(i)
            time.sleep(hold)
            with guard:
                state["inside"] -= 1

    threads = []
    for i in range(count):
        t = threading.Thread(target=work, args=(i,))
        threads.append(t)
        t.start()
        wait_until(lambda: i in state["order"] or ("w%d" % i) in ticket_labels())
    for t in threads:
        t.join()
    return state["max"], state["order"]


h.test_result("queue key found for a git repo, none outside", bool(key) and cq.queue_key(nogit) is None)

os.environ[cq.LIMIT_ENV] = "0"
with cq.slot(repo, "x", limit=None) as extra:
    none_ok = extra == {} and tickets() == []
os.environ.pop(cq.LIMIT_ENV)
h.test_result("no limit: yields {} and writes no ticket", none_ok)

with cq.slot(repo, "x", limit=1) as extra:
    held = extra == {cq.HELD_ENV: key} and len(tickets()) == 1
h.test_result("limit set: yields HELD env and one ticket while inside", held)
h.test_result("ticket removed on exit", tickets() == [])

mx, order = run_workers(2, 1)
h.test_result("limit 1: never two inside at once", mx == 1, "max inside %d" % mx)

mx, order = run_workers(3, 1, hold=0.4)
h.test_result("limit 1: FIFO order with three waiters", order == [0, 1, 2], str(order))

mx, order = run_workers(3, 2, hold=0.8)
h.test_result("limit 2: two inside at once, never three", mx == 2, "max inside %d" % mx)

# A ticket whose pid is dead is pruned and does not block.
d = QUEUE / key
d.mkdir(parents=True, exist_ok=True)
dead = subprocess.Popen([sys.executable, "-c", "pass"])
dead.wait()
(d / "0000000001.json").write_text(json.dumps({"pid": dead.pid, "cwd": "x", "label": "dead", "enqueued": 0}))
t0 = time.monotonic()
with cq.slot(repo, "live", limit=1) as extra:
    pruned_ok = bool(extra) and time.monotonic() - t0 < 0.8
h.test_result("dead-pid ticket is pruned and does not block", pruned_ok and tickets() == [])

# on_wait reports positions.
seen = []
release = threading.Event()


def holder():
    with cq.slot(repo, "holder", limit=1):
        release.wait(5)


ht = threading.Thread(target=holder)
ht.start()
wait_until(lambda: ticket_labels() == ["holder"])


def release_once_seen():
    wait_until(lambda: seen)
    release.set()


threading.Thread(target=release_once_seen).start()
with cq.slot(repo, "waiter", limit=1, on_wait=lambda p, lim: seen.append((p, lim))):
    pass
ht.join()
h.test_result("on_wait called with position 1 and the limit", seen[:1] == [(1, 1)], str(seen))

# Reentrancy.
os.environ[cq.HELD_ENV] = key
with cq.slot(repo, "inner", limit=1) as extra:
    re_ok = extra == {cq.HELD_ENV: key} and tickets() == []
os.environ.pop(cq.HELD_ENV)
h.test_result("reentrancy via HELD_ENV yields HELD env without queueing", re_ok)

# Body exception: ticket removed, exception propagates.
raised = False
try:
    with cq.slot(repo, "boom", limit=1):
        raise ValueError("boom")
except ValueError:
    raised = True
h.test_result("body exception propagates and ticket is removed", raised and tickets() == [])

# Not a git repo: no queueing.
with cq.slot(nogit, "x", limit=1) as extra:
    h.test_result("not a git repo: no queueing", extra == {})

# Broken state dir fails open.
good_root = os.environ["CLAUDE_CHECK_QUEUE_DIR"]
bad = TMP / "rootfile"
bad.write_text("not a directory")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(bad)
ran = False
with cq.slot(repo, "x", limit=1) as extra:
    ran = extra == {}
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = good_root
h.test_result("broken state dir fails open", ran)

# limit_for env override.
cases = [("3", 3), ("0", None), ("", 1), ("abc", 1), ("-2", 1)]  # unparseable env falls back to the default 1
results = []
for raw, want in cases:
    os.environ[cq.LIMIT_ENV] = raw
    results.append(cq.limit_for(repo) == want)
os.environ.pop(cq.LIMIT_ENV)
h.test_result("limit_for parses the env override", all(results), str(results))
h.test_result("limit_for without env or config is the default 1 and never raises", cq.limit_for(nogit) == 1)

# CLI.
env = dict(os.environ)
r = subprocess.run([sys.executable, str(CLI), "run", "--max", "1", "--", "sh", "-c", "exit 7"], cwd=str(repo), env=env)
h.test_result("CLI run returns the child's exit code", r.returncode == 7, str(r.returncode))
r = subprocess.run([sys.executable, str(CLI), "run", "--max", "1", "--", 'test "$CLAUDE_CHECK_QUEUE_HELD" = "%s"' % key],
                   cwd=str(repo), env=env)
h.test_result("CLI run sets HELD env for the child (single arg goes through the shell)", r.returncode == 0)

blocker = subprocess.Popen([sys.executable, str(CLI), "run", "--max", "1", "--label", "first", "--", "sleep", "4"],
                           cwd=str(repo), env=env)
wait_until(lambda: ticket_labels() == ["first"])
waiter_err = TMP / "waiter.err"
with open(str(waiter_err), "w") as err_sink:
    waiter = subprocess.Popen([sys.executable, str(CLI), "run", "--max", "1", "--label", "second", "--", "true"],
                              cwd=str(repo), env=env, stderr=err_sink)
wait_until(lambda: "position 1" in waiter_err.read_text())
env_status = dict(env)
env_status[cq.LIMIT_ENV] = "1"
st = subprocess.run([sys.executable, str(CLI), "status"], cwd=str(repo), env=env_status, stdout=subprocess.PIPE,
                    universal_newlines=True).stdout
h.test_result("CLI status lists the runner and the waiter", "first" in st and "second" in st and "waiting #1" in st, st)
waiter.terminate()
waiter.wait()
err = waiter_err.read_text()
h.test_result("CLI waiter prints its position", "check queue: waiting, position 1 (limit 1)" in err, err)
h.test_result("terminated waiter removed its ticket", len(tickets()) == 1)
blocker.terminate()
blocker.wait()
h.test_result("terminated runner removed its ticket", tickets() == [])

# Two repos get distinct queue keys.
repo2 = TMP / "repo2"
repo2.mkdir()
subprocess.run(["git", "init", "-q", str(repo2)], check=True)
key2 = cq.queue_key(repo2)
h.test_result("two repos have different queue keys", key != key2 and key and key2, "key1=%s key2=%s" % (key, key2))

# attach_child: record a child pid on the ticket held by slot().
os.environ.pop(cq.HELD_ENV, None)
with cq.slot(repo, "child_test", limit=1) as held:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
    try:
        cq.attach_child(held, child.pid)
        recorded = [json.loads(p.read_text()).get("child_pid") for p in tickets()]
    finally:
        child.terminate()
        child.wait()
h.test_result("attach_child records a child pid on the ticket", recorded == [child.pid], str(recorded))
cq.attach_child({cq.HELD_ENV: key}, 1)  # plain dict: documented no-op, must not raise

# Enqueue after moves: newly enqueued ticket must not sort ahead of or tie with an earlier
# same-band waiter whose order was raised by moves.
os.environ.pop(cq.HELD_ENV, None)
repo3 = TMP / "repo3"
repo3.mkdir()
subprocess.run(["git", "init", "-q", str(repo3)], check=True)
key3 = cq.queue_key(repo3)
q_dir = QUEUE / key3
q_dir.mkdir(parents=True, exist_ok=True)

# Simulate a scenario: create a ticket with order set by a move.
# This ticket was enqueued first, then moved to raise its order.
moved_ticket = q_dir / "0000000001.json"
moved_ticket.write_text(json.dumps({
    "pid": 99999,
    "cwd": str(repo3),
    "label": "moved",
    "enqueued": time.time(),
    "band": "default",
    "order": 10.0,  # Raised order from a move
}))

# Now enqueue a new ticket. It should not sort ahead of or tie with the moved ticket.
# Using cq.slot() to enqueue a new ticket.
os.environ[cq.LIMIT_ENV] = "1"
hold_runner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2)"])
try:
    with cq.slot(repo3, "new_enqueue", limit=1) as extra:
        new_tickets = [p for p in q_dir.glob("*.json") if "new_enqueue" in p.read_text()]
        if new_tickets:
            new_data = json.loads(new_tickets[0].read_text())
            new_order = new_data.get("order", 0)
            # The new ticket should have order > moved ticket's order
            new_order_ok = new_order > 10.0
        else:
            new_order_ok = False
finally:
    hold_runner.terminate()
    hold_runner.wait()
    os.environ.pop(cq.LIMIT_ENV)

h.test_result("newly enqueued ticket does not sort ahead of moved ticket", new_order_ok,
              f"new_order={new_order if new_tickets else 'missing'}, moved_order=10.0")

h.summarize_and_exit()
