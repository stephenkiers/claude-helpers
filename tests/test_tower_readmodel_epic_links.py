#!/usr/bin/env python3
"""`epic_links` in the ticket read model (#1297). Pure: no files, no network."""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

h = Harness("Tower ticket read model epic links (#1297)")


def row(issue: int, state: str = "queued", requires: tuple = (), kind: str | None = None) -> dict:
    """A linked server ticket row."""
    return {"issue": issue, "title": f"Issue {issue}", "priority": 30,
            "requires": [{"issue": n, "met": False} for n in requires], "related": [], "required_by": [],
            "added": "2026-01-01T00:00:00+00:00", "state": state, "source": "tower", "kind": kind,
            "epic": None, "held_by": []}


def link(epic: int, *siblings: int) -> dict:
    return {"issue": epic, "title": f"Issue {epic}", "siblings": list(siblings)}


def test_epic_links_table():
    from scripts.tower import readmodel

    members = [row(1), row(2), row(3)]
    cases = [
        ("one epic, siblings sorted without the ticket",
         [row(10, requires=(3, 1, 2), kind="epic"), *members],
         {1: [link(10, 2, 3)], 2: [link(10, 1, 3)], 3: [link(10, 1, 2)], 10: []}),
        ("two epics",
         [row(10, requires=(1, 2), kind="epic"), row(11, requires=(3, 1), kind="epic"), *members],
         {1: [link(10, 2), link(11, 3)], 2: [link(10, 1)], 3: [link(11, 1)]}),
        ("only member of its epic", [row(10, requires=(1,), kind="epic"), row(1)], {1: [link(10)]}),
        ("no epic, though an ordinary ticket requires it", [row(4, requires=(1, 2)), *members],
         {1: [], 2: [], 4: []}),
        ("only in a removed epic", [row(10, "removed", requires=(1, 2), kind="epic"), *members],
         {1: [], 2: []}),
        ("one removed epic and one live",
         [row(10, "removed", requires=(1, 2), kind="epic"), row(11, requires=(1, 3), kind="epic"), *members],
         {1: [link(11, 3)], 2: []}),
        ("only in a done epic", [row(10, "done", requires=(1, 2), kind="epic"), *members],
         {1: [], 2: [], 3: []}),
        ("a ready_to_close epic is still linked",
         [row(10, "ready_to_close", requires=(1, 2), kind="epic"), *members],
         {1: [link(10, 2)], 2: [link(10, 1)], 3: []}),
    ]
    wrong = []
    for label, rows, want in cases:
        out = readmodel.ticket_read_model(rows, [], {})
        # The order of the entries themselves is not part of the behaviour.
        got = {issue: sorted(out[issue]["epic_links"], key=lambda e: e["issue"]) for issue in want}
        if got != want:
            wrong.append(f"{label}: got {got}, want {want}")
    if wrong:
        raise AssertionError("; ".join(wrong))


try:
    test_epic_links_table()
except Exception:
    h.test_result(test_epic_links_table.__name__, False, traceback.format_exc())
else:
    h.test_result(test_epic_links_table.__name__, True)

h.summarize_and_exit()
