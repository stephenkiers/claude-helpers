#!/usr/bin/env python3
"""Tests for moving a waiting check and for the limit state (scripts/workflow/check_queue.py, scripts/check-queue.py).

Ordering uses the optional ticket fields 'band' and 'order' only; 'priority' is never changed. A ticket with
neither field sorts exactly as before. `move` refuses a vanished, reused, granted or legacy ticket, runs under
the queue lock, and never races a waiter granting itself.
"""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="check-queue-move-")).resolve()
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
for _name in ("CLAUDE_CHECK_QUEUE_HELD", "CLAUDE_CHECK_MAX_CONCURRENT", "CLAUDE_CHECK_QUEUE_MAX_WAIT"):
    os.environ.pop(_name, None)

from scripts.workflow import check_queue as cq  # noqa: E402

CLI = ROOT / "scripts" / "check-queue.py"
cq.POLL_SECONDS = 0.02
h = Harness("Check queue move and limit state")

repo = TMP / "repo"
repo.mkdir()
subprocess.run(["git", "init", "-q", str(repo)], check=True)
key = cq.queue_key(repo)
assert key
state_dir = cq.queue_root() / key
state_dir.mkdir(parents=True, exist_ok=True)
ME = os.getpid()
STARTED = cq._start_time(ME)
BASE = 1000.0


def reset():
    for path in state_dir.glob("*"):
        if path.is_file() and path.name != "events.jsonl":
            path.unlink()


def write(n, label, priority=cq.PRIORITY_NORMAL, granted=False, **extra):
    body = {"pid": ME, "started": STARTED, "cwd": str(repo), "label": label, "enqueued": BASE + n,
            "limit": 1, "limit_source": "override"}
    if priority is not None:
        body["priority"] = priority
    if granted:
        body["granted"] = True
    body.update(extra)
    name = "%010d.json" % n
    (state_dir / name).write_text(json.dumps(body))
    return name


def fname(n):
    return "%010d.json" % n


def line():
    return [t["label"] for t in cq.grant_order(cq._read_tickets(state_dir), 1)]


def mv(n, to):
    return cq.move(key, fname(n), BASE + n, to)


def read(n):
    return json.loads((state_dir / fname(n)).read_text())


def raises_value_error(*args):
    try:
        cq.move(*args)
    except ValueError:
        return True
    return False


# -- ordering: no new fields means the old order -----------------------------------------------
reset()
write(1, "run", granted=True)
write(2, "a")
write(3, "b")
write(4, "g", priority=cq.PRIORITY_GATE)
h.test_result("O1: without band or order the order is gate first, then file order", line() == ["g", "a", "b"],
              repr(line()))
reset()
write(1, "a")
write(2, "b", order=0.5)
write(3, "c")
# #1131: an `order` without an int `band` is not a move (enqueue writes one), so it does not reorder.
h.test_result("O2: an order field without a band does not reorder unmoved tickets", line() == ["a", "b", "c"],
              repr(line()))
write(2, "b", band=cq.PRIORITY_NORMAL, order=0.5)
h.test_result("O2: an order field with a band (a move) replaces the file sequence number",
              line() == ["b", "a", "c"], repr(line()))
reset()
write(1, "a")
write(2, "b", band=cq.PRIORITY_GATE)
write(3, "g", priority=cq.PRIORITY_GATE)
h.test_result("O3: a band field overrides priority, ties fall back to file order", line() == ["b", "g", "a"],
              repr(line()))
h.test_result("O3: band_of reports the band", cq.band_of({"priority": 0, "band": 1}) == 1
              and cq.band_of({"priority": 1}) == 1 and cq.band_of({}) == 0)
reset()
write(1, "a", band="bad", order="x")
write(2, "b")
h.test_result("O4: junk band and order values are ignored", line() == ["a", "b"], repr(line()))

# -- move ----------------------------------------------------------------------------------------
reset()
for n, label in ((1, "w1"), (2, "w2"), (3, "w3"), (4, "w4")):
    write(n, label)
r = mv(4, "front")
h.test_result("M1: front puts the ticket first", r.ok and r.position == 1 and r.from_position == 4
              and line() == ["w4", "w1", "w2", "w3"], "%r %r" % (r, line()))
h.test_result("M1: only band and order were added; priority is unchanged",
              set(read(4)) - {"band", "order"} ==
              {"pid", "started", "cwd", "label", "enqueued", "limit", "limit_source", "priority"}
              and read(4)["priority"] == cq.PRIORITY_NORMAL)
r = mv(3, "up")
h.test_result("M2: up moves one place within a band", r.ok and not r.crossed_band and r.position == 3 and line() == ["w4", "w1", "w3", "w2"],
              "%r %r" % (r, line()))
r = mv(4, "down")
h.test_result("M3: down moves one place", r.ok and r.position == 2 and line() == ["w1", "w4", "w3", "w2"],
              "%r %r" % (r, line()))
before = (state_dir / fname(1)).read_text()
r = mv(1, "up")
h.test_result("M4: up when already first is a no-op that succeeds", r.ok and r.position == 1
              and (state_dir / fname(1)).read_text() == before)
last = line()[-1]
last_n = int(last[1:])
r = mv(last_n, "down")
h.test_result("M4: down when already last is a no-op that succeeds", r.ok and line()[-1] == last)
for _ in range(6):
    mv(2, "front")
    mv(3, "down")
h.test_result("M5: repeated moves keep four distinct places", len(set(line())) == 4, repr(line()))

# crossing the gate band
reset()
write(1, "run", granted=True)
write(2, "g1", priority=cq.PRIORITY_GATE)
write(3, "n1")
write(4, "n2")
r = mv(3, "up")
h.test_result("B1: up past the gate ticket crosses into the gate band", r.ok and r.crossed_band
              and line() == ["n1", "g1", "n2"] and read(3)["band"] == cq.PRIORITY_GATE
              and read(3)["priority"] == cq.PRIORITY_NORMAL, "%r %r" % (r, line()))
r = mv(3, "down")
h.test_result("B2: down past the gate ticket lands at the end of the gate band", r.ok and not r.crossed_band
              and line() == ["g1", "n1", "n2"] and read(3)["band"] == cq.PRIORITY_GATE, "%r %r" % (r, line()))
r = mv(3, "down")
h.test_result("B2: down past the normal ticket leaves the gate band", r.ok and r.crossed_band
              and line() == ["g1", "n2", "n1"] and read(3)["band"] == cq.PRIORITY_NORMAL, "%r %r" % (r, line()))
reset()
write(1, "g1", priority=cq.PRIORITY_GATE)
write(2, "n1")
r = mv(2, "front")
h.test_result("B3: front goes ahead of a gate ticket", r.ok and line() == ["n1", "g1"], repr(line()))
r = mv(1, "front")
h.test_result("B3: and the gate ticket can go back to the front", r.ok and line() == ["g1", "n1"], repr(line()))

# refusals
reset()
write(1, "run", granted=True)
write(2, "w")
write(3, "old", priority=None)
r = mv(9, "front")
h.test_result("R1: a missing ticket is refused as gone", not r.ok and r.reason == "gone")
r = cq.move(key, fname(2), BASE + 77, "front")
h.test_result("R2: a different enqueued time (reused name) is refused as gone", not r.ok and r.reason == "gone")
r = mv(1, "front")
h.test_result("R3: a granted ticket is refused as running", not r.ok and r.reason == "running"
              and "band" not in read(1))
r = mv(3, "front")
h.test_result("R4: a legacy ticket is refused", not r.ok and r.reason == "legacy" and "band" not in read(3))
h.test_result("R5: a bad target raises ValueError", raises_value_error(key, fname(2), BASE + 2, "sideways"))
for bad_ticket in ("../x.json", "a.json", "0000000002.json.tmp"):
    h.test_result("R5: bad ticket name %r raises ValueError" % bad_ticket,
                  raises_value_error(key, bad_ticket, BASE + 2, "front"))
h.test_result("R5: a bad queue key raises ValueError", raises_value_error("../etc", fname(2), BASE + 2, "front"))
h.test_result("R6: no ticket was removed", sorted(p.name for p in state_dir.glob("*.json"))
              == [fname(1), fname(2), fname(3)])

events = [json.loads(x) for x in (state_dir / "events.jsonl").read_text().splitlines() if x.strip()]
moved = [e for e in events if e.get("event") == "moved"]
h.test_result("E1: successful moves log a moved event with positions", moved and all(
    {"ticket", "to", "from_position", "position", "crossed_band", "at"} <= set(e) for e in moved), repr(moved[:1]))

# -- a newcomer never gets ahead of a waiter because of earlier moves -----------------------------
reset()
write(1, "run", granted=True)
write(3, "w3")
write(4, "w4")
mv(3, "down")
mv(4, "down")
cq._enqueue(state_dir, "new", repo, 1, "override")
h.test_result("N1: after moves to last, a newcomer still joins behind both waiters",
              line() == ["w3", "w4", "new"], repr(line()))

# -- concurrency: moves run while waiters are granted one after another ---------------------------
reset()
write(1, "run", granted=True)
for n in (2, 3, 4, 5):
    write(n, "w%d" % n)
stop = threading.Event()


def mover():
    i = 0
    while not stop.is_set():
        cq.move(key, fname(2 + i % 4), BASE + 2 + i % 4, ("front", "up", "down")[i % 3])
        i += 1


t = threading.Thread(target=mover)
t.start()
(state_dir / fname(1)).unlink()
granted_order = []
waits = 0
while len(granted_order) < 4 and waits < 1000:
    head = cq.next_to_grant(cq._read_tickets(state_dir), 1)
    if head is None:
        break
    res = cq._grant_turn(state_dir, head, 1, False)
    # #1131 grant-for-head: the pass grants whichever ticket heads the line under the lock, which can differ
    # from `head` when a move reordered the line in between. Record every ticket that is now granted.
    newly = [t["_file"] for t in cq._read_tickets(state_dir) if "granted" in t]
    if not newly:
        waits += 1
        continue
    for name in newly:
        granted_order.append((name, "granted"))
        (state_dir / name).unlink()
stop.set()
t.join()
h.test_result("C1: every waiter was granted once, none twice, none lost",
              len(granted_order) == 4 and len({n for n, _ in granted_order}) == 4
              and all(r == "granted" for _, r in granted_order), repr(granted_order))

# -- the CLI --------------------------------------------------------------------------------------
reset()
write(1, "run", granted=True)
write(2, "w2")
write(3, "w3")


def cli(*args):
    return subprocess.run([sys.executable, str(CLI), *args], cwd=str(repo), env=dict(os.environ),
                          capture_output=True, text=True)


p = cli("move", fname(3), "--to", "front")
h.test_result("CLI1: move succeeds and reports the positions",
              p.returncode == 0 and "waiting #2 to waiting #1" in p.stdout, p.stdout + p.stderr)
p = cli("status")
# #1131: a move pins the tickets it passes, so w2 (now behind w3) is marked moved too.
h.test_result("CLI2: status marks the moved ticket and the ticket it pinned, and names the file",
              p.returncode == 0 and "w3 moved [%s]" % fname(3) in p.stdout
              and "w2 moved [%s]" % fname(2) in p.stdout, p.stdout)
p = cli("move", fname(1), "--to", "front")
h.test_result("CLI3: a refusal exits 2 with the reason", p.returncode == 2 and "already running" in p.stderr, p.stderr)
p = cli("move", fname(3), "--to", "front", "--enqueued", "5")
h.test_result("CLI4: a wrong --enqueued is refused", p.returncode == 2 and "no longer waiting" in p.stderr, p.stderr)
p = cli("move", fname(3), "--to", "sideways")
h.test_result("CLI5: a bad --to is a usage error", p.returncode != 0)

# -- limit state ----------------------------------------------------------------------------------
st = cq.limit_state(repo)
h.test_result("L1: a repo without origin is read-only with a reason", not st.editable and "origin" in st.reason, repr(st))
subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "https://example.com/alpha/beta.git"], check=True)
st = cq.limit_state(repo)
h.test_result("L2: with an origin the default limit is editable", st.editable and st.value == 1 and st.reason == "",
              repr(st))
cq.write_repo_limit(repo, 3)
st = cq.limit_state(repo)
h.test_result("L3: the written file sets the limit", st.value == 3 and st.editable, repr(st))
cq.write_repo_limit(repo, 0)
h.test_result("L3: zero is writable", cq.limit_state(repo).value == 0)
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "4"
st = cq.limit_state(repo)
h.test_result("L4: the environment variable makes it read-only",
              not st.editable and st.value == 4 and st.source == "env" and "CLAUDE_CHECK_MAX_CONCURRENT" in st.reason,
              repr(st))
del os.environ["CLAUDE_CHECK_MAX_CONCURRENT"]
(repo / ".claude").mkdir()
(repo / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n  max_concurrent: 2\n')
st = cq.limit_state(repo)
h.test_result("L5: flow.yaml makes it read-only", not st.editable and st.value == 2 and st.source == "flow.yaml",
              repr(st))

# -- typical run time and ceiling ---------------------------------------------------------------
reset()
(state_dir / "events.jsonl").write_text(
    "".join(json.dumps({"event": "done", "ran_secs": s}) + "\n" for s in (10, 30, 20)))
h.test_result("T1: typical run time is the median of done events", cq.typical_run_secs(key) == 20.0)
h.test_result("T1: none when there are no done events", cq.typical_run_secs("nope-key") is None)
os.environ["CLAUDE_CHECK_QUEUE_MAX_WAIT"] = "0"
h.test_result("T2: a disabled ceiling is None", cq.max_wait_ceiling() is None)
os.environ["CLAUDE_CHECK_QUEUE_MAX_WAIT"] = "120"
h.test_result("T2: a set ceiling is its seconds", cq.max_wait_ceiling() == 120.0)

# -- a failed write --------------------------------------------------------------------------
def fail_on(method_owner, name, bad):
    real = getattr(method_owner, name)

    def fake(*args, **kwargs):
        if bad(*args):
            raise OSError("disk full")
        return real(*args, **kwargs)

    setattr(method_owner, name, fake)
    return lambda: setattr(method_owner, name, real)


def events():
    path = state_dir / "events.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


for label_, owner, attr, bad in (
        ("writing aside", Path, "write_text", lambda p, *a: p.name == fname(3) + ".tmp"),
        ("the target swap", cq.os, "replace", lambda src_, dst: dst.endswith(fname(3)))):
    reset()
    for n, lbl in ((1, "a"), (2, "b"), (3, "c")):
        write(n, lbl)
    seen_events = len(events())
    restore = fail_on(owner, attr, bad)
    try:
        res = mv(3, "front")
    finally:
        restore()
    new_events = events()[seen_events:]
    h.test_result("a move that fails at %s returns reason 'error'" % label_,
                  (res.ok, res.reason) == (False, "error"), str(res))
    h.test_result("a move that fails at %s leaves the target unmoved and no .tmp files" % label_,
                  not cq.is_moved(read(3)) and not list(state_dir.glob("*.json.tmp")), str(read(3)))
    if attr == "write_text":
        h.test_result("nothing is changed or logged when no file was swapped in",
                      not cq.is_moved(read(1)) and not cq.is_moved(read(2)) and new_events == [], str(new_events))
    else:
        h.test_result("a partial move logs `moved` with partial true and the pinned files",
                      [(e.get("event"), e.get("partial"), e.get("pinned")) for e in new_events]
                      == [("moved", True, [fname(1)])], str(new_events))

h.summarize_and_exit()
