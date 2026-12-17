#!/usr/bin/env python3
"""next_to_launch with restarts (#1241): launch_new, dead drivers and the slot count, result shape.
Pure function; no files, no network."""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402

h = Harness("Tower restart order (#1241)")


def q(issue: int) -> Dict[str, Any]:
    return {"issue": issue, "title": "", "priority": "normal", "requires": [], "related": [], "epic": None,
            "added": "2026-12-01T00:00:%02d+00:00" % issue, "state": "queued", "source": "tower"}


def running(issue: int, **extra: Any) -> Dict[str, Any]:
    return {"issue": issue, "status": "running", "stage": "plan", **extra}


# (label, flows, max_running, extra arguments, issues expected in launch)
CASES = [
    ("no restarts given: tickets launch up to the free slots", [running(10)], 2, {}, [1]),
    ("an empty restarts list changes nothing", [running(10)], 2, {"restarts": (), "launch_new": True}, [1]),
    ("launch_new=False launches no new ticket", [], 5, {"launch_new": False}, []),
    ("a running flow with a dead driver takes no slot", [running(10, alive=False)], 1, {}, [1]),
    ("a running flow with a live driver takes a slot", [running(10, alive=True)], 1, {}, []),
    ("a running flow with no alive field takes a slot", [running(10)], 1, {}, []),
    ("only the live drivers are counted", [running(10, alive=False), running(11, alive=True)], 2, {}, [1]),
]

for label, flows, max_running, kwargs, want in CASES:
    try:
        res = tickets.next_to_launch([q(1), q(2)], flows, max_running, **kwargs)
        got = [tk["issue"] for tk in res["launch"]]
        h.test_result(label, got == want and set(res) == {"launch", "blocked"} and res["blocked"] == [], repr(res))
    except Exception as exc:  # keep going: a missing argument must not hide the other cases
        h.test_result(label, False, repr(exc))


def restart(issue: int, priority: str = "normal") -> Dict[str, Any]:
    """The ticket row of an already launched issue whose flow is to be restarted."""
    return dict(q(issue), priority=priority, state="launched")


# (label, ticket rows, restart issues, max_running, launch_new, issues expected in launch, in resume)
# q(n) is added at second n, so the lower issue number is the older ticket. Restarted flows have dead drivers.
RESTART_CASES = [
    ("a higher priority restart beats an older new ticket", [q(1), restart(2, "high")], [2], 1, True, [], [2]),
    ("a higher priority new ticket beats an older restart",
     [restart(1), dict(q(2), priority="high")], [1], 1, True, [2], []),
    ("equal priority: an older restart goes first", [restart(1), q(2)], [1], 1, True, [], [1]),
    ("equal priority: an older new ticket goes first", [q(1), restart(2)], [2], 1, True, [1], []),
    ("restarts and new tickets share the free slots", [restart(1), q(2), restart(3)], [1, 3], 2, True, [2], [1]),
    ("resume is listed in priority order", [restart(1), restart(2, "high")], [1, 2], 5, True, [], [2, 1]),
    ("launch_new=False still resumes restarts", [q(1), restart(2)], [2], 1, False, [], [2]),
    ("no free slot resumes nothing", [restart(1), q(2)], [1], 0, True, [], []),
]

for label, rows, restarts, max_running, launch_new, want_launch, want_resume in RESTART_CASES:
    try:
        flows = [running(n, alive=False) for n in restarts]
        res = tickets.next_to_launch(rows, flows, max_running, restarts=restarts, launch_new=launch_new)
        got = ([tk["issue"] for tk in res["launch"]], res["resume"])
        h.test_result(label, got == (want_launch, want_resume) and res["blocked"] == [], repr(res))
    except Exception as exc:
        h.test_result(label, False, repr(exc))

h.summarize_and_exit()
