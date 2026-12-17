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

h.summarize_and_exit()
