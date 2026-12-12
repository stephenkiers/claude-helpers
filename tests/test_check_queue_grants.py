#!/usr/bin/env python3
"""Tests for granted tickets and gate priority in the per-repo check queue (scripts/workflow/check_queue.py).

A waiter with the gate priority is granted before ordinary waiters, a granted ticket is never demoted,
tickets written before grants existed (no 'priority', no 'granted') still count as running by file order,
and on_wait learns who is ahead.
"""
import contextlib
import io
import json
import multiprocessing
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

TMP = Path(temp_dir(prefix="check-queue-grants-")).resolve()
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
for _name in ("CLAUDE_CHECK_QUEUE_HELD", "CLAUDE_CHECK_MAX_CONCURRENT", "CLAUDE_CHECK_QUEUE_MAX_WAIT"):
    os.environ.pop(_name, None)

from scripts.workflow import check_queue as cq  # noqa: E402

CLI = ROOT / "scripts" / "check-queue.py"

# Poll fast so waiters (in this process and in forked children) notice a free turn quickly.
cq.POLL_SECONDS = 0.05

h = Harness("Check queue grants and gate priority")
mp = multiprocessing.get_context("fork")

repo = TMP / "repo"
repo.mkdir()
subprocess.run(["git", "init", "-q", str(repo)], check=True)
holder_wt = TMP / "wt-holder"
holder_wt.mkdir()
key = cq.queue_key(repo)
state_dir = cq.queue_root() / key
state_dir.mkdir(parents=True, exist_ok=True)

ME = os.getpid()
STARTED = cq._start_time(ME)


def reset():
    """Empty this repo's queue directory."""
    for path in state_dir.glob("*.json*"):
        try:
            path.unlink()
        except OSError:
            pass


def write(n, label, priority=None, granted=False, limit=1, cwd=None):
    """Write ticket number n directly. The test process owns it, so it counts as live. Returns the file name."""
    body = {"pid": ME, "started": STARTED, "cwd": str(cwd or repo), "label": label,
            "enqueued": time.time() + n, "limit": limit, "limit_source": "override"}
    if priority is not None:
        body["priority"] = priority
    if granted:
        body["granted"] = True
    name = "%010d.json" % n
    (state_dir / name).write_text(json.dumps(body))
    return name


def live():
    return cq._prune(state_dir)


def labels(group):
    return [t.get("label") for t in group]


def ticket_labels():
    out = []
    for path in sorted(state_dir.glob("*.json")):
        try:
            out.append(json.loads(path.read_text()).get("label"))
        except (OSError, ValueError):
            pass
    return out


def wait_until(predicate, timeout=15.0):
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(0.01)


# -- T1: a gate waiter is granted before older ordinary waiters --------------------------------
reset()
write(1, "granted", priority=cq.PRIORITY_NORMAL, granted=True)
for n in (2, 3, 4):
    write(n, "w%d" % n, priority=cq.PRIORITY_NORMAL)
gate_name = write(5, "gate", priority=cq.PRIORITY_GATE)
h.test_result("T1: nothing is granted while the granted ticket exists", cq.next_to_grant(live(), 1) is None)
(state_dir / "0000000001.json").unlink()
got = cq.next_to_grant(live(), 1)
h.test_result("T1: once it is gone the gate is granted, not the first ordinary waiter", got == gate_name, repr(got))

# -- T1b: a low waiter (the mutation run) is granted after every newer normal waiter ------------
reset()
low_name = write(1, "low", priority=cq.PRIORITY_LOW)
normal_name = write(2, "normal", priority=cq.PRIORITY_NORMAL)
got = cq.next_to_grant(live(), 1)
h.test_result("T1b: an older low waiter yields to a newer normal waiter", got == normal_name, repr(got))
(state_dir / normal_name).unlink()
got = cq.next_to_grant(live(), 1)
h.test_result("T1b: with no other waiter the low waiter is granted", got == low_name, repr(got))
h.test_result("T1b: 'low' is a named priority", cq.priority_from_name("low") == cq.PRIORITY_LOW)

# -- T2: a granted ticket is never demoted behind a gate waiter --------------------------------
reset()
write(1, "gate", priority=cq.PRIORITY_GATE)
write(2, "running", priority=cq.PRIORITY_NORMAL, granted=True)
ts = live()
h.test_result("T2: the granted ticket is running even with a higher file name than the gate",
              cq.is_running(ts, 1) and not cq.is_running(ts, 0))
entry = cq.status(repo).get(key, {})
h.test_result("T2: status lists it as running and the gate as waiting",
              labels(entry.get("running", [])) == ["running"] and labels(entry.get("waiting", [])) == ["gate"],
              repr(entry))
h.test_result("T2: with limit 1 the gate is not granted while it runs", cq.next_to_grant(ts, 1) is None)

# -- T3: legacy tickets (no 'priority', no 'granted') count as running by file order -----------
# The legacy first-N fallback is temporary; its removal is tracked in
# https://github.com/stephenkiers/claude-helpers/issues/626
reset()
write(1, "legacy", limit=1)
write(2, "new1", priority=cq.PRIORITY_NORMAL)
write(3, "new2", priority=cq.PRIORITY_GATE)
ts = live()
h.test_result("T3: a legacy ticket at index 0 is running", cq.is_running(ts, 0))
entry = cq.status(repo).get(key, {})
h.test_result("T3: status lists the legacy ticket as running", labels(entry.get("running", [])) == ["legacy"],
              repr(entry))
h.test_result("T3: no new ticket is granted while the legacy one exists", cq.next_to_grant(ts, 1) is None)
(state_dir / "0000000001.json").unlink()
h.test_result("T3: once it is gone a waiter is granted", cq.next_to_grant(live(), 1) == "0000000003.json")

# -- T4: equal priority keeps FIFO, and the waiter's own recorded limit decides ----------------
reset()
first = write(1, "a", priority=cq.PRIORITY_NORMAL)
second = write(2, "b", priority=cq.PRIORITY_NORMAL, limit=2)
h.test_result("T4: of two normal waiters the first by file name is granted", cq.next_to_grant(live(), 1) == first)
write(1, "a", priority=cq.PRIORITY_NORMAL, granted=True)
h.test_result("T4: then the second, once there is room for it", cq.next_to_grant(live(), 2) == second)
write(2, "b", priority=cq.PRIORITY_NORMAL, limit=1)
h.test_result("T4: and not before", cq.next_to_grant(live(), 1) is None)

reset()
write(1, "running", priority=cq.PRIORITY_NORMAL, granted=True, limit=1)
head2 = write(2, "wide", priority=cq.PRIORITY_NORMAL, limit=2)
h.test_result("T4: a limit-2 head waiter is granted while one ticket runs", cq.next_to_grant(live(), 1) == head2)
reset()
write(1, "running", priority=cq.PRIORITY_NORMAL, granted=True, limit=1)
write(2, "narrow", priority=cq.PRIORITY_NORMAL, limit=1)
h.test_result("T4: a limit-1 head waiter is not, whatever limit the caller passes", cq.next_to_grant(live(), 2) is None)

# -- T5: attach_child keeps the grant and the priority -----------------------------------------
reset()


def read_body():
    files = sorted(state_dir.glob("*.json"))
    return json.loads(files[0].read_text()) if len(files) == 1 else {}


with cq.slot(repo, "five", limit=1, priority=cq.PRIORITY_GATE) as held:
    before = read_body()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        cq.attach_child(held, child.pid)
        after = read_body()
        ts = live()
        still_running = len(ts) == 1 and cq.is_running(ts, 0)
    finally:
        child.terminate()
        child.wait()
h.test_result("T5: the ticket was granted with its priority before the child was attached",
              bool(before.get("granted")) and before.get("priority") == cq.PRIORITY_GATE, repr(before))
h.test_result("T5: attach_child records the child and keeps 'granted' and 'priority'",
              after.get("child_pid") == child.pid and after.get("granted") == before.get("granted")
              and after.get("priority") == cq.PRIORITY_GATE, repr(after))
h.test_result("T5: the ticket still counts as running", still_running)


# -- T6: never more than L running, with real processes and mixed priorities -------------------
def _contender(limit, i, priority, barrier):
    barrier.wait()
    with cq.slot(repo, "w%d" % i, limit=limit, priority=priority, max_wait=120):
        time.sleep(0.1)


def _sample_until_done(procs):
    """Count running tickets, under the state-dir lock, until every process has ended."""
    peak, samples_with_waiters = 0, 0
    while any(p.is_alive() for p in procs):
        with cq._locked(state_dir):
            ts = cq._read_tickets(state_dir)
        running = sum(1 for i in range(len(ts)) if cq.is_running(ts, i))
        peak = max(peak, running)
        if len(ts) > running:
            samples_with_waiters += 1
        time.sleep(0.005)
    return peak, samples_with_waiters


CONTENDERS = 6
for limit in (1, 2):
    for iteration in range(3):
        reset()
        barrier = mp.Barrier(CONTENDERS)
        procs = [mp.Process(target=_contender,
                            args=(limit, i, cq.PRIORITY_GATE if i % 3 == 0 else cq.PRIORITY_NORMAL, barrier))
                 for i in range(CONTENDERS)]
        for p in procs:
            p.start()
        peak, with_waiters = _sample_until_done(procs)
        for p in procs:
            p.join(120)
        where = "limit %d, iteration %d" % (limit, iteration + 1)
        h.test_result("T6: never more than the limit running (%s)" % where, 1 <= peak <= limit,
                      "peak running %d" % peak)
        h.test_result("T6: enough samples were taken while waiters existed (%s)" % where, with_waiters >= 10,
                      "samples with waiters: %d" % with_waiters)
        h.test_result("T6: every contender ran to completion (%s)" % where,
                      all(p.exitcode == 0 for p in procs), repr([p.exitcode for p in procs]))

# -- T7: a gate that arrives last enters right after the holder ---------------------------------
reset()
ORDER = TMP / "order.txt"
ORDER.write_text("")


def _record(label):
    with open(str(ORDER), "a") as f:
        f.write(label + "\n")


def _holder(release):
    with cq.slot(repo, "holder", limit=1):
        _record("holder")
        release.wait(60)


def _entrant(label, priority):
    with cq.slot(repo, label, limit=1, priority=priority):
        _record(label)
        time.sleep(0.1)


release_holder = mp.Event()
runners = [mp.Process(target=_holder, args=(release_holder,))]
runners[0].start()
wait_until(lambda: "holder" in ORDER.read_text())
for label, priority in (("w1", cq.PRIORITY_NORMAL), ("w2", cq.PRIORITY_NORMAL), ("w3", cq.PRIORITY_NORMAL),
                        ("gate", cq.PRIORITY_GATE)):
    p = mp.Process(target=_entrant, args=(label, priority))
    runners.append(p)
    p.start()
    wait_until(lambda: label in ticket_labels())
release_holder.set()
for p in runners:
    p.join(60)
order = ORDER.read_text().split()
h.test_result("T7: the gate enters right after the holder, ahead of three older waiters",
              order[:2] == ["holder", "gate"] and sorted(order[2:]) == ["w1", "w2", "w3"], repr(order))


# -- T8 / T9 / T10: waiting behind a granted holder --------------------------------------------
def wait_behind_holder(seen, **slot_kwargs):
    """Take a slot behind a granted holder ticket; free the holder once seen() is true. Returns the slot body's yield."""
    reset()
    holder_name = write(1, "holder-label", priority=cq.PRIORITY_NORMAL, granted=True, cwd=holder_wt)

    def release():
        wait_until(seen, 10)
        try:
            (state_dir / holder_name).unlink()
        except OSError:
            pass

    releaser = threading.Thread(target=release)
    releaser.start()
    try:
        with cq.slot(repo, "waiter", limit=1, max_wait=30, **slot_kwargs) as got:
            return got
    finally:
        releaser.join()


calls = []
wait_behind_holder(lambda: calls, on_wait=lambda position, limit: calls.append((position, limit)))
h.test_result("T8: a two-argument on_wait is called with (position, limit)", calls[:1] == [(1, 1)], repr(calls))

three = []
wait_behind_holder(lambda: three, on_wait=lambda position, limit, ahead: three.append((position, limit, ahead)))
ahead3 = three[0][2] if three else []
h.test_result("T8: a three-argument on_wait gets who is ahead, naming the holder's label and cwd",
              bool(three) and three[0][:2] == (1, 1) and len(ahead3) >= 1
              and ahead3[0].label == "holder-label" and ahead3[0].cwd == str(holder_wt), repr(three))

star = []
wait_behind_holder(lambda: star, on_wait=lambda *args: star.append(args))
ahead_star = star[0][2] if star and len(star[0]) >= 3 else []
h.test_result("T8: a *args on_wait gets who is ahead too",
              len(ahead_star) >= 1 and ahead_star[0].label == "holder-label"
              and ahead_star[0].cwd == str(holder_wt), repr(star))

buf = io.StringIO()
with contextlib.redirect_stderr(buf):
    wait_behind_holder(lambda: "position" in buf.getvalue())
h.test_result("T9: the default wait line names the holder and its worktree",
              "check queue: waiting, position 1 (limit 1), behind holder-label in wt-holder"
              in buf.getvalue().splitlines(), repr(buf.getvalue()))

# T10: a waiter that times out removes its own ticket and runs unqueued; the holder's ticket is untouched.
reset()
holder_name = write(1, "holder-label", priority=cq.PRIORITY_NORMAL, granted=True, cwd=holder_wt)
with contextlib.redirect_stderr(io.StringIO()):
    with cq.slot(repo, "impatient", limit=1, max_wait=0.5, on_wait=lambda *args: None) as got:
        unqueued = got == {}
        inside = [t["_file"] for t in live()]
h.test_result("T10: a timed-out waiter runs unqueued and its own ticket is gone", unqueued and inside == [holder_name],
              "held=%r tickets=%r" % (got, inside))
holder_body = json.loads((state_dir / holder_name).read_text()) if (state_dir / holder_name).exists() else {}
h.test_result("T10: the holder's granted ticket is untouched",
              bool(holder_body.get("granted")) and holder_body.get("label") == "holder-label", repr(holder_body))
reset()


# -- T11: the CLI --priority option -------------------------------------------------------------
cli_env = dict(os.environ)
bad = subprocess.run([sys.executable, str(CLI), "run", "--priority", "urgent", "--", "true"], cwd=str(repo),
                     env=cli_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
h.test_result("T11: an unknown priority exits non-zero with a message",
              bad.returncode != 0 and bool((bad.stderr + bad.stdout).strip()), repr((bad.returncode, bad.stderr)))


def ticket_seen_by_status(label):
    for group in cq.status(None).values():
        for t in group.get("running", []) + group.get("waiting", []):
            if t.get("label") == label:
                return t
    return None


def cli_ticket(label, extra):
    proc = subprocess.Popen([sys.executable, str(CLI), "run", "--max", "1", "--label", label] + extra
                            + ["--", "sleep", "30"], cwd=str(repo), env=cli_env)
    try:
        return wait_until(lambda: ticket_seen_by_status(label))
    finally:
        proc.terminate()
        proc.wait()


gate_ticket = cli_ticket("cli-gate", ["--priority", "gate"]) or {}
h.test_result("T11: run --priority gate writes a ticket with priority 1",
              gate_ticket.get("priority") == 1, repr(gate_ticket))
default_ticket = cli_ticket("cli-default", []) or {}
h.test_result("T11: the default priority is 0",
              "priority" in default_ticket and default_ticket.get("priority") == 0, repr(default_ticket))

h.summarize_and_exit()
