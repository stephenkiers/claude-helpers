#!/usr/bin/env python3
"""priority_origins: which tickets a ticket's effective priority is inherited from."""

from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402

h = Harness("flow3 priority origins")


def row(issue: int, priority: int, *requires: int, state: str = "queued", **extra: object) -> dict:
    return {"issue": issue, "priority": priority, "state": state, "requires": list(requires), **extra}


# (name, rows, {issue: (effective, inherited_from)})
CASES = [
    ("a chain inherits from its origin, not the middle ticket",
     [row(1, 90, 2), row(2, 50, 3), row(3, 10)],
     {1: (90, []), 2: (90, [1]), 3: (90, [1])}),
    ("requirers tied at the top are both listed, sorted; a lower one is not",
     [row(5, 90, 2), row(4, 90, 2), row(6, 60, 2), row(2, 10)],
     {2: (90, [4, 5]), 4: (90, []), 5: (90, []), 6: (60, [])}),
    ("a done requirer raises nothing",
     [row(1, 90, 2, state="done"), row(2, 50)],
     {1: (90, []), 2: (50, [])}),
    ("a removed requirer raises nothing",
     [row(1, 90, 2, state="removed"), row(2, 50)],
     {1: (90, []), 2: (50, [])}),
    ("a cycle ends",
     [row(1, 90, 2), row(2, 50, 1)],
     {1: (90, []), 2: (90, [1])}),
    ("a cycle raised from outside never lists a ticket as its own origin",
     [row(9, 90, 1), row(1, 10, 2), row(2, 20, 1)],
     {9: (90, []), 1: (90, [9]), 2: (90, [9])}),
    ("an epic raises its member",
     [row(1, 90, 2, kind="epic"), row(2, 30)],
     {1: (90, []), 2: (90, [1])}),
    ("a ticket already at the top priority has an empty list",
     [row(1, 90, 2), row(2, 90)],
     {1: (90, []), 2: (90, [])}),
    ("tied requirers merged past a ticket that itself requires another reach that ticket's origins too",
     [row(5, 90, 2), row(4, 90, 2), row(2, 10, 3), row(3, 10)],
     {2: (90, [4, 5]), 3: (90, [4, 5]), 4: (90, []), 5: (90, [])}),
]

for name, rows, expected in CASES:
    got = tickets.priority_origins(rows)
    h.test_result(name, got == expected, f"got {got}, expected {expected}")
    effective = tickets.effective_priorities(rows)
    priorities = {issue: value[0] for issue, value in got.items()}
    h.test_result(f"{name}: priorities equal effective_priorities", priorities == effective,
                  f"got {priorities}, effective {effective}")

h.summarize_and_exit()
