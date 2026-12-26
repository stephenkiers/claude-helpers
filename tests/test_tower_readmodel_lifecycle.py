#!/usr/bin/env python3
"""Lifecycle state and stage of the ticket read model (#1297). Pure: no files, no network."""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

h = Harness("Tower ticket read model lifecycle (#1297)")


def row(issue: int, state: str = "queued", requires: tuple = (), met: tuple = (), kind: str | None = None) -> dict:
    """A linked server ticket row. ``met`` names the requirements already finished."""
    return {"issue": issue, "title": f"Issue {issue}", "priority": 30,
            "requires": [{"issue": n, "met": n in met} for n in requires], "related": [], "required_by": [],
            "added": "2026-01-01T00:00:00+00:00", "state": state, "source": "tower", "kind": kind,
            "epic": None, "held_by": []}


def flow(issue: int, status: str, stage: str = "implement", day: int = 1) -> dict:
    return {"name": f"{issue}-flow-{day}", "repo": "r", "issue": issue, "status": status, "stage": stage,
            "created": f"2026-01-{day:02d}T00:00:00+00:00"}


def unreadable(issue: int) -> dict:
    return {"name": f"{issue}-broken", "repo": "r", "issue": issue, "status": "unreadable",
            "error": "ValueError: fake", "unreadable": "ValueError reading state.json"}


def model(rows: list, flows: list) -> dict:
    from scripts.tower import readmodel

    return readmodel.ticket_read_model(rows, flows, {})


def check(cases: list, key: str) -> None:
    """Each case is (label, rows, flows, {issue: wanted value of ``key``})."""
    wrong = []
    for label, rows, flows, want in cases:
        out = model(rows, flows)
        got = {issue: out[issue][key] for issue in want}
        if got != want:
            wrong.append(f"{label}: got {got}, want {want}")
    if wrong:
        raise AssertionError("; ".join(wrong))


def test_ticket_state_table():
    check([
        ("queued, no flow", [row(1)], [], {1: "not_started"}),
        ("launch_failed", [row(1, "launch_failed")], [], {1: "not_started"}),
        ("launched", [row(1, "launched")], [], {1: "running"}),
        ("queued, running flow", [row(1)], [flow(1, "running")], {1: "running"}),
        ("queued, stopped flow", [row(1)], [flow(1, "stopped")], {1: "running"}),
        ("done", [row(1, "done")], [], {1: "done"}),
        ("launched, done flow", [row(1, "launched")], [flow(1, "done", "done")], {1: "done"}),
        ("queued, only a done flow", [row(1)], [flow(1, "done", "done")], {1: "not_started"}),
        ("removed", [row(1, "removed")], [], {1: None}),
        ("ready_to_close", [row(1, "ready_to_close", kind="epic")], [], {1: "ready_to_close"}),
    ], "ticket_state")


def test_open_epic_follows_its_members():
    def epic(issue, *requires, met=()):
        return row(issue, requires=requires, met=met, kind="epic")

    check([
        ("no member started", [epic(10, 1, 2), row(1), row(2, "launch_failed")], [], {10: "not_started"}),
        ("member running", [epic(10, 1, 2), row(1, "launched"), row(2)], [], {10: "running"}),
        ("member has a live flow", [epic(10, 1), row(1)], [flow(1, "running")], {10: "running"}),
        ("member done", [epic(10, 1, 2, met=(1,)), row(1, "done"), row(2)], [], {10: "running"}),
        ("member finished outside Tower", [epic(10, 1, 2, met=(1,)), row(1), row(2)], [], {10: "running"}),
        ("unqueued member finished outside Tower", [epic(10, 7, met=(7,))], [], {10: "running"}),
        ("nested, not started", [epic(20, 10), epic(10, 1), row(1)], [], {20: "not_started", 10: "not_started"}),
        ("nested, running", [epic(20, 10), epic(10, 1), row(1, "launched")], [], {20: "running", 10: "running"}),
        ("cycle, not started", [epic(20, 10), epic(10, 20, 1), row(1)], [], {20: "not_started", 10: "not_started"}),
        ("cycle, running", [epic(20, 10), epic(10, 20, 1), row(1, "launched")], [], {20: "running", 10: "running"}),
    ], "ticket_state")


def test_stage_comes_from_the_right_flow():
    check([
        ("newest not-done flow", [row(1, "launched")],
         [flow(1, "running", "review", day=3), flow(1, "stopped", "plan", day=2)], {1: "review"}),
        ("done ticket", [row(1, "done")],
         [flow(1, "done", "done", day=1), flow(1, "stopped", "plan", day=2)], {1: "done"}),
        ("no flow", [row(1, "launched")], [], {1: None}),
        ("only an unreadable flow", [row(1, "launched")], [unreadable(1)], {1: None}),
        ("unreadable beside a readable one", [row(1, "launched")],
         [flow(1, "running", "ship"), unreadable(1)], {1: "ship"}),
        ("another ticket's flow", [row(1), row(2, "launched")], [flow(2, "running", "plan")], {1: None, 2: "plan"}),
    ], "stage")


for fn in (test_ticket_state_table, test_open_epic_follows_its_members, test_stage_comes_from_the_right_flow):
    try:
        fn()
    except Exception:
        h.test_result(fn.__name__, False, traceback.format_exc())
    else:
        h.test_result(fn.__name__, True)

h.summarize_and_exit()
