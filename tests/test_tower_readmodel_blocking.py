#!/usr/bin/env python3
"""`blocked`, `blocking` and how they sit beside `needs_you` and `held` (#1297).

Temporary TOWER_HOME, FLOW3_HOME and HOME; no network.
"""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-blocking-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for _d in ("flow3", "tower", "userhome"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import hold, shutdown, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

h = Harness("Tower ticket read model blocking (#1297)")


def row(issue: int, state: str = "queued", requires: tuple = (), met: tuple = (), kind: str | None = None) -> dict:
    """A linked server ticket row. ``met`` names the requirements already finished."""
    return {"issue": issue, "title": f"Issue {issue}", "priority": 30,
            "requires": [{"issue": n, "met": n in met} for n in requires], "related": [], "required_by": [],
            "added": "2026-01-01T00:00:00+00:00", "state": state, "source": "tower", "kind": kind,
            "epic": None, "held_by": []}


def flow(issue: int, status: str, stage: str = "implement") -> dict:
    return {"name": f"{issue}-flow", "repo": "r", "issue": issue, "status": status, "stage": stage,
            "created": "2026-01-01T00:00:00+00:00"}


def check(cases: list, key: str) -> None:
    """Each case is (label, rows, flows, {issue: wanted value of ``key``})."""
    from scripts.tower import readmodel

    wrong = []
    for label, rows, flows, want in cases:
        out = readmodel.ticket_read_model(rows, flows, {})
        got = {issue: out[issue][key] for issue in want}
        if got != want:
            wrong.append(f"{label}: got {got}, want {want}")
    if wrong:
        raise AssertionError("; ".join(wrong))


def test_blocked_table():
    check([
        ("no requirements", [row(1)], [], {1: False}),
        ("one unmet", [row(1, requires=(2,)), row(2)], [], {1: True}),
        ("one of two unmet", [row(1, requires=(2, 3), met=(2,)), row(2, "done"), row(3)], [], {1: True}),
        ("unmet with no Tower row", [row(1, requires=(99,))], [], {1: True}),
        ("all met", [row(1, requires=(2, 99), met=(2, 99)), row(2, "done")], [], {1: False}),
        ("epic with unmet members", [row(10, requires=(1, 99), kind="epic"), row(1)], [], {10: False}),
        ("done ticket with an unmet requirement", [row(1, "done", requires=(2,)), row(2)], [], {1: False}),
        ("removed ticket with an unmet requirement", [row(1, "removed", requires=(2,)), row(2)], [], {1: False}),
    ], "blocked")


def waiting_for(rows: list, flows: list) -> dict:
    """The waiting map the read model is given: needs.waiting_issues over the same rows and flows."""
    from scripts.tower import needs

    snap = {"repo": "r", "flows": flows, "questions": [], "merge_gates": [], "stops": []}
    return needs.waiting_issues(snap, rows)


def test_launch_failed_needs_you():
    from scripts.tower import readmodel

    rows = [row(1, "launch_failed")]
    out = readmodel.ticket_read_model(rows, [], waiting_for(rows, []))[1]
    if (out["needs_you"], out["needs_you_kind"]) != (True, "problem"):
        raise AssertionError(f"launch_failed with no flow: got {out['needs_you']}, {out['needs_you_kind']}")
    flows = [flow(1, "running")]
    live = readmodel.ticket_read_model(rows, flows, waiting_for(rows, flows))[1]
    if (live["needs_you"], live["needs_you_kind"]) != (False, None):
        raise AssertionError("launch_failed with a live flow should not need you")
    flows = [flow(1, "done", "done")]
    done = readmodel.ticket_read_model(rows, flows, waiting_for(rows, flows))[1]
    if (done["ticket_state"], done["needs_you"], done["needs_you_kind"]) != ("done", False, None):
        raise AssertionError(f"launch_failed with a finished flow: got {done['ticket_state']}, "
                             f"{done['needs_you']}, {done['needs_you_kind']}")


def test_blocking_table():
    chain = [row(1, requires=(2,)), row(2, requires=(3,)), row(3)]
    check([
        ("required by a queued ticket", [row(1, requires=(2,)), row(2)], [], {2: True, 1: False}),
        ("required by a running ticket", [row(1, "launched", requires=(2,)), row(2)],
         [flow(1, "running")], {2: True}),
        ("blocker is running", [row(1, requires=(2,)), row(2, "launched")], [flow(2, "running")], {2: True}),
        ("chain", chain, [], {1: False, 2: False, 3: True}),
        ("blocker done", [row(1, requires=(2,)), row(2, "done")], [], {2: False}),
        ("requirer done", [row(1, "done", requires=(2,)), row(2)], [], {2: False}),
        ("requirer removed", [row(1, "removed", requires=(2,)), row(2)], [], {2: False}),
        ("link met", [row(1, requires=(2,), met=(2,)), row(2)], [], {2: False}),
        ("only an epic requires it", [row(10, requires=(2,), kind="epic"), row(2)], [], {2: False}),
    ], "blocking")
    check([("chain", chain, [], {1: True, 2: True, 3: False})], "blocked")


def waiting_on_a_question(repo: str, issue: int, requires: list) -> None:
    tickets.add(repo, issue, f"Ticket {issue}", requires=requires)
    flow_dir = FlowDir.create(repo, issue, f"Ticket {issue}", TMP / "root")
    flow_dir.set_flow_state(FlowState(stage="plan", status="waiting_human"))
    flow_dir.event("start", note="fake")
    card = {"id": "q1", "status": "open", "kind": "choice", "themes": ["auth"], "question": "Which way?",
            "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]}
    batch = {"stage": "plan", "created": datetime.now(timezone.utc).isoformat(), "status": "open", "cards": [card]}
    (flow_dir.path / "questions.json").write_text(json.dumps(batch))


def rows_by_issue(repo: str) -> dict:
    snap = tower_server.TowerApp(8765, dist_dir=TMP / "no-dist").snapshot()
    return {r["issue"]: r for r in snap["tickets"][repo]}


def test_blocked_needs_you_and_held_together_and_shutdown_is_not_held():
    repo = "together.repo"
    waiting_on_a_question(repo, 1, requires=[99])
    tickets.add(repo, 2, "only a shutdown holds this")
    hold.place(repo, "ticket", 1, reason="freeze")
    shutdown.begin([])
    try:
        got = rows_by_issue(repo)
    finally:
        shutdown.clear()

    scopes = [x["scope"] for x in got[2]["held_by"]]
    if scopes != ["shutdown"]:
        raise AssertionError(f"setup: ticket 2 should be held by the shutdown only, got {scopes}")
    flags = {i: {k: got[i][k] for k in ("blocked", "needs_you", "held")} for i in (1, 2)}
    want = {1: {"blocked": True, "needs_you": True, "held": True},
            2: {"blocked": False, "needs_you": False, "held": False}}
    if flags != want:
        raise AssertionError(f"flags: got {flags}, want {want}")


for fn in (test_blocked_table, test_blocking_table, test_launch_failed_needs_you,
           test_blocked_needs_you_and_held_together_and_shutdown_is_not_held):
    try:
        fn()
    except Exception:
        h.test_result(fn.__name__, False, traceback.format_exc())
    else:
        h.test_result(fn.__name__, True)

h.summarize_and_exit()
