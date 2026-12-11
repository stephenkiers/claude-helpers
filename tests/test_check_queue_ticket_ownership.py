#!/usr/bin/env python3
"""Tests for ticket ownership in the per-repo check queue (scripts/workflow/check_queue.py).

Ticket file names are reused once a queue drains, so a slot must only change or remove the ticket it
wrote itself, never another process's ticket that now has the same name.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="check-queue-ownership-")).resolve()
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
for _name in ("CLAUDE_CHECK_QUEUE_HELD", "CLAUDE_CHECK_MAX_CONCURRENT", "CLAUDE_CHECK_QUEUE_MAX_WAIT"):
    os.environ.pop(_name, None)

from _test_harness import Harness  # noqa: E402

from scripts.workflow import check_queue as cq  # noqa: E402

cq.POLL_SECONDS = 0.05

h = Harness("Check queue ticket ownership")

repo = TMP / "repo"
repo.mkdir()
subprocess.run(["git", "init", "-q", str(repo)], check=True)
state_dir = cq.queue_root() / cq.queue_key(repo)


def done_events(name):
    """The `done` events logged for the ticket file `name`."""
    try:
        lines = (state_dir / "events.jsonl").read_text().splitlines()
    except OSError:
        return []
    events = [json.loads(line) for line in lines]
    return [e for e in events if e.get("event") == "done" and e.get("ticket") == name]


# A normal slot: the ticket is its own, so it is updated, logged as done and removed.
with cq.slot(repo, label="normal", limit=1) as held:
    normal_name = held.name
    cq.attach_child(held, os.getpid())
    attached = json.loads((state_dir / normal_name).read_text())

h.test_result("normal slot: attach_child records the child", attached.get("child_pid") == os.getpid(),
              repr(attached))
h.test_result("normal slot: ticket is removed on exit", not (state_dir / normal_name).exists())
h.test_result("normal slot: done is logged", len(done_events(normal_name)) == 1,
              repr(done_events(normal_name)))

# Start the next case with an empty event log, since the file name is reused.
(state_dir / "events.jsonl").unlink()

# The slot's ticket is replaced by a foreign ticket with the same file name.
with cq.slot(repo, label="mine", limit=1) as held:
    name = held.name
    path = state_dir / name
    own = json.loads(path.read_text())
    path.unlink()
    foreign = {"pid": os.getppid(), "started": cq._start_time(os.getppid()), "cwd": str(repo),
               "label": "foreign", "enqueued": own["enqueued"] + 100.0, "limit": 1,
               "limit_source": "override", "priority": cq.PRIORITY_NORMAL, "granted": time.time()}
    path.write_text(json.dumps(foreign))
    cq.attach_child(held, os.getpid())

survived = path.exists()
h.test_result("foreign ticket: still exists after the slot exits", survived)
after = json.loads(path.read_text()) if survived else {}
h.test_result("foreign ticket: has no child_pid and is unchanged", survived and after == foreign, repr(after))
h.test_result("foreign ticket: no done event is logged", done_events(name) == [], repr(done_events(name)))

# Each half of the ownership check must reject a foreign ticket on its own, so these two cases differ
# from the one above in only one of pid and enqueue time.
def foreign_case(label, pid, same_enqueued):
    """Replace the slot's ticket with a foreign one and report whether it was left unchanged.

    Returns (unchanged, done events logged for the ticket file name).
    """
    (state_dir / "events.jsonl").unlink(missing_ok=True)
    # An earlier case leaves its foreign ticket behind; its owner is alive, so it would hold the only slot.
    for leftover in state_dir.glob("*.json"):
        leftover.unlink()
    with cq.slot(repo, label=label, limit=1) as held:
        case_name = held.name
        case_path = state_dir / case_name
        case_own = json.loads(case_path.read_text())
        case_path.unlink()
        enqueued = case_own["enqueued"] if same_enqueued else case_own["enqueued"] + 100.0
        case_foreign = {"pid": pid, "started": cq._start_time(pid), "cwd": str(repo),
                        "label": "foreign", "enqueued": enqueued, "limit": 1,
                        "limit_source": "override", "priority": cq.PRIORITY_NORMAL, "granted": time.time()}
        case_path.write_text(json.dumps(case_foreign))
        cq.attach_child(held, os.getpid())
    unchanged = case_path.exists() and json.loads(case_path.read_text()) == case_foreign
    return unchanged, done_events(case_name)


# Same pid as the slot, different enqueue time: only the enqueue-time half can reject it.
unchanged, logged = foreign_case("same-pid", os.getpid(), same_enqueued=False)
h.test_result("foreign ticket, same pid: ticket is unchanged", unchanged)
h.test_result("foreign ticket, same pid: no done event is logged", logged == [], repr(logged))

# Different pid, same enqueue time: only the pid half can reject it.
unchanged, logged = foreign_case("same-enqueued", os.getppid(), same_enqueued=True)
h.test_result("foreign ticket, same enqueued: ticket is unchanged", unchanged)
h.test_result("foreign ticket, same enqueued: no done event is logged", logged == [], repr(logged))

# _enqueue keeps returning just the file name.
plain_dir = TMP / "plain"
returned = cq._enqueue(plain_dir, "plain", repo, 1, "override")
h.test_result("_enqueue returns the ticket file name",
              isinstance(returned, str) and (plain_dir / returned).is_file(), repr(returned))

h.summarize_and_exit()
