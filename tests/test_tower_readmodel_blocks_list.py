#!/usr/bin/env python3
"""`blocks`: which unfinished tickets wait on this one, and that `blocking` always agrees with it (#1447)."""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _test_harness import Harness  # noqa: E402

from scripts.tower import readmodel  # noqa: E402

h = Harness("Tower ticket read model blocks list (#1447)")


def row(issue: int, *requires: int, met: tuple[int, ...] = (), state: str = "queued", kind: str | None = None) -> dict:
    return {"issue": issue, "title": f"Issue {issue}", "priority": 30, "state": state, "kind": kind,
            "requires": [{"issue": n, "met": n in met} for n in requires], "held_by": []}


# (label, rows, wanted `blocks` per issue)
CASES: list[tuple[str, list[dict], dict[int, list[int]]]] = [
    ("requirers are sorted", [row(9, 1), row(1), row(3, 1), row(5, 1)], {1: [3, 5, 9], 3: [], 9: []}),
    ("a met link does not count", [row(1), row(2, 1, met=(1,)), row(3, 1)], {1: [3]}),
    ("a finished or removed requirer does not count",
     [row(1), row(2, 1, state="done"), row(3, 1, state="removed"), row(4, 1, state="launched")], {1: [4]}),
    ("epic membership does not count", [row(1), row(2, 1, kind="epic")], {1: []}),
    ("a blocked ticket lists nothing", [row(1), row(2, 1), row(3, 2)], {1: [2], 2: [], 3: []}),
    ("a done ticket lists nothing", [row(1, state="done"), row(2, 1)], {1: []}),
    ("a removed ticket lists nothing", [row(1, state="removed"), row(2, 1)], {1: []}),
    ("a failed launch still blocks", [row(1, state="launch_failed"), row(2, 1)], {1: [2]}),
    ("a link to itself does not count", [row(1, 1)], {1: []}),
]

for label, rows, want in CASES:
    out = readmodel.ticket_read_model(rows, [], {})
    got = {issue: out[issue]["blocks"] for issue in want}
    h.test_result(label, got == want, f"got {got}, want {want}")
    disagree = [issue for issue, model in out.items() if model["blocking"] is not bool(model["blocks"])]
    h.test_result(f"{label}: blocking agrees", not disagree, f"blocking differs from blocks on {disagree}")

h.summarize_and_exit()
