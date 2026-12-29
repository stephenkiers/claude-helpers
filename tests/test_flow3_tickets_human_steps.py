#!/usr/bin/env python3
"""requirement_status for a finished steps-only flow: it has no pull request, so it is not 'merged'."""

from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402

h = Harness("flow3 requirement status with human steps")


def flow(status: str, **extra: object) -> dict:
    return {"issue": 1, "status": status, **extra}


# (name, flow rows, issue states, (met, why))
CASES = [
    ("a done steps-only flow is closed, not merged",
     [flow("done", steps_only=True)], {}, (True, "closed")),
    ("a done flow without steps_only is still merged",
     [flow("done")], {}, (True, "merged")),
    ("a done flow with steps_only false is still merged",
     [flow("done", steps_only=False)], {}, (True, "merged")),
    ("a later non-done row does not replace the done steps-only flow",
     [flow("done", steps_only=True), flow("stopped")], {}, (True, "closed")),
    ("a steps-only flow that is not done does not meet the requirement",
     [flow("running", steps_only=True)], {1: "open"}, (False, "open")),
]

MESSAGES = {
    "closed": "#1 is closed (its steps are done)",
    "merged": "#1 is merged",
    "open": "#1 is still open; this ticket starts once its work is merged",
}

for name, flows, states, (met, why) in CASES:
    got = tickets.requirement_status([1], flows, states)
    h.test_result(name, got == [{"issue": 1, "met": met, "why": why, "message": MESSAGES[why]}], repr(got))

h.summarize_and_exit()
