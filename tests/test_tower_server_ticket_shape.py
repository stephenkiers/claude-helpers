#!/usr/bin/env python3
"""Pins the shape of a snapshot ticket row and of its needs entry (#1297).

A row keeps ``requires`` as link dicts, ``required_by`` as sorted issue numbers and the stored ``priority``;
the score and the effective (inherited) priority are only on ``needs.entries``.
Temporary TOWER_HOME, FLOW3_HOME and HOME; no network.
"""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-ticket-shape-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for _d in ("flow3", "tower", "userhome", "root"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

h = Harness("Tower snapshot ticket row shape (#1297)")


def eq(got: object, want: object, label: str) -> None:
    if got != want:
        raise AssertionError(f"{label}: got {got!r}, want {want!r}")


def test_ticket_row_keeps_stored_priority_and_the_score_is_on_the_needs_entry():
    repo = "shape.repo"
    flow = FlowDir.create(repo, 2, "Issue 2", TMP / "root")
    flow.set_flow_state(FlowState(stage="plan", status="stopped"))
    (flow.path / "stop.json").write_text(json.dumps(
        {"cls": "human", "reason": "fake stop", "evidence": "", "resume_command": "resume"}))
    flow.event("stop", cls="human", reason="fake stop", stage="plan")
    tickets.add(repo, 2, "needed", priority=30)
    tickets.add(repo, 9, "urgent requirer", priority=90, requires=[2])
    tickets.add(repo, 4, "other requirer", priority=10, requires=[2])

    snap = tower_server.TowerApp(8765, dist_dir=TMP / "no-dist").snapshot()
    eq(snap.get("repo_errors", {}).get(repo), None, "repo error")
    rows = {r["issue"]: r for r in snap["tickets"][repo]}

    links = rows[9]["requires"]
    eq([(d["issue"], d["met"]) for d in links], [(2, False)], "requires is a list of link dicts")
    eq(rows[2]["requires"], [], "no requirements")
    eq(rows[2]["required_by"], [4, 9], "required_by is sorted issue numbers")
    eq(rows[2]["priority"], 30, "row keeps the stored priority")
    eq([i for i, r in rows.items() if "score" in r or "score_parts" in r], [], "rows carry no score")

    entry = next(e for e in snap["needs"]["entries"] if e["repo"] == repo and e["issue"] == 2)
    eq(entry["priority"], 30, "entry priority is the stored one")
    eq(entry["score_parts"]["priority"], 90, "score_parts has the effective priority")
    eq(entry["score"], sum(entry["score_parts"].values()), "score is the sum of its parts")


for fn in (test_ticket_row_keeps_stored_priority_and_the_score_is_on_the_needs_entry,):
    try:
        fn()
    except Exception:
        h.test_result(fn.__name__, False, traceback.format_exc())
    else:
        h.test_result(fn.__name__, True)

h.summarize_and_exit()
