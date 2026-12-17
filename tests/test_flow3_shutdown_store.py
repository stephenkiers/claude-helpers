#!/usr/bin/env python3
"""Behaviour tests for the flow3 shutdown record store and driver_live (scripts/flow3/shutdown.py)."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
os.environ["FLOW3_HOME"] = temp_dir(prefix="flow3-shutdown-test-")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import shutdown  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.watch import LAUNCH_FILE  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402

h = Harness("flow3 shutdown store")
REPO = "downrepo"


def check(name: str, got: Any, want: Any) -> None:
    h.test_result(name, got == want, "got %r, want %r" % (got, want))


def statuses() -> dict:
    rec = shutdown.load()
    return {e.issue: e.status for e in rec.entries} if rec else {}


def add(*issues: int) -> None:
    for issue in issues:
        shutdown.add_pending(REPO, issue, "%d-title" % issue)


# add_pending with no record
check("no record loads as None", shutdown.load(), None)
add(1)
check("add_pending without a record creates none", shutdown.load(), None)

# begin is idempotent
first = shutdown.begin(["pausedrepo"])
check("begin starts draining", first.phase, "draining")
check("begin keeps the paused repos", list(first.paused_repos), ["pausedrepo"])
add(1, 2, 3, 4)
again = shutdown.begin(["pausedrepo"])
check("second begin is the same record", again.id, first.id)
check("second begin keeps the entries", statuses(), {1: "pending", 2: "pending", 3: "pending", 4: "pending"})

# waiting_entry and skip_reason
shutdown.mark(REPO, 2, "sent")
shutdown.mark(REPO, 3, "skipped", reason="no worktree")
shutdown.mark(REPO, 4, "resumed")
for label, issue, waits in (("pending", 1, True), ("sent", 2, True), ("skipped", 3, False),
                            ("resumed", 4, False), ("unknown", 99, False)):
    check("waiting_entry for a %s entry" % label, isinstance(shutdown.waiting_entry(REPO, issue), dict), waits)
check("skip_reason of a skipped entry", shutdown.skip_reason(REPO, 3), "no worktree")
check("skip_reason of a pending entry", shutdown.skip_reason(REPO, 1), None)

# add_pending outside draining, then re-begin from starting
shutdown.set_phase("starting")
add(5)
check("add_pending is ignored while starting", 5 in statuses(), False)
rebegun = shutdown.begin(["pausedrepo"])
check("re-begin goes back to draining", rebegun.phase, "draining")
got = statuses()
check("re-begin keeps unresolved entries as pending", (got.get(1), got.get(2)), ("pending", "pending"))

# mark clears the record once every entry is resumed
shutdown.clear()
check("clear removes the record", shutdown.load(), None)
shutdown.begin([])
add(1, 2)
shutdown.set_phase("starting")
shutdown.mark(REPO, 1, "resumed")
check("record stays while one entry is unresolved", shutdown.load() is not None, True)
shutdown.mark(REPO, 2, "resumed")
check("record clears when all are resumed", shutdown.load(), None)

# an unreadable record raises
rec = shutdown.begin([])
holding = [p for p in Path(os.environ["FLOW3_HOME"]).rglob("*")
           if p.is_file() and str(rec.id) in p.read_text(errors="ignore")]
check("the record is stored on disk", bool(holding), True)
for path in holding:
    path.write_text("{not json")
try:
    shutdown.load()
    raised = False
except shutdown.ShutdownError:
    raised = True
check("unreadable record raises ShutdownError", raised, True)

# driver_live
flow = FlowDir.create(REPO, 7, "title", Path(temp_dir(prefix="flow3-shutdown-root-")))
flow.update(lambda doc: doc["flow"].update(status="running"))
check("status running alone is not a live driver", shutdown.driver_live(flow.path), False)
with nonblocking_flock(flow.path / ".run.lock"):
    check("a held run lock is a live driver", shutdown.driver_live(flow.path), True)

DEAD_PID = 999999999  # above any real pid limit
for label, pid, age, want in (("fresh marker, live pid", os.getpid(), 0, True),
                              ("fresh marker, dead pid", DEAD_PID, 0, False),
                              ("stale marker, live pid", os.getpid(), 86400, False)):
    (flow.path / LAUNCH_FILE).write_text(json.dumps({"pid": pid, "ts": time.time() - age}))
    check("driver_live: " + label, shutdown.driver_live(flow.path), want)

h.summarize_and_exit()
