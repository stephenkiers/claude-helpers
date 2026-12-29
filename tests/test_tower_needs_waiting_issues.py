#!/usr/bin/env python3
"""T16: scripts.tower.needs.waiting_issues(snap) -> {issue: "merge" | "decision" | "problem" | "information"}."""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.tower import needs  # noqa: E402

h = Harness("Tower waiting issues")

HOLD = {"scope": "issue", "target": 1}


def item(issue=1, **extra):
    return {"flow": "%d-x-abc" % issue, "repo": "alpha", "issue": issue, "title": "T%d" % issue,
            "stage": "implement", "since": "2026-01-02T11:00:00+00:00", **extra}


def held_stop(issue=1):
    return item(issue, cls="held", reason="held")


def flow(issue=1, held_by=(), **extra):
    return {"name": "%d-x-abc" % issue, "issue": issue, "held_by": list(held_by), **extra}


def snap(flows=(), questions=(), gates=(), stops=()):
    return {"repo": "alpha", "flows": list(flows), "questions": list(questions), "merge_gates": list(gates),
            "stops": list(stops)}


check_stop = item(cls="check", reason="failed")
question = item(cards=[{"id": "q1", "status": "open", "question": "Q?"}])

CASES = [
    ("merge gate beats question and stop",
     snap([flow()], questions=[question], gates=[item()], stops=[check_stop]), {1: "merge"}),
    ("question beats stop", snap([flow()], questions=[question], stops=[check_stop]), {1: "decision"}),
    ("a lone stop is waiting", snap([flow()], stops=[check_stop]), {1: "problem"}),
    ("a held stop that a hold covers is skipped", snap([flow(held_by=[HOLD])], stops=[held_stop()]), {}),
    ("a held stop with no flow row is skipped", snap(stops=[held_stop()]), {}),
    ("a held stop no hold covers any more is kept", snap([flow()], stops=[held_stop()]), {1: "problem"}),
    ("a covered held stop not restarted after a shutdown is kept",
     snap([flow(held_by=[HOLD], shutdown_skip="not restarted: held")], stops=[held_stop()]), {1: "problem"}),
    ("a skipped held stop leaves other issues listed",
     snap([flow(1, held_by=[HOLD]), flow(2)], stops=[held_stop(1), item(2, cls="check", reason="failed")]),
     {2: "problem"}),
]

for name, given, expected in CASES:
    got = needs.waiting_issues(given)
    h.test_result(name, got == expected, str(got))

h.summarize_and_exit()
