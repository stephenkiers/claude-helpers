#!/usr/bin/env python3
"""`needs_you`, its kind and `held` on snapshot ticket rows (#1297).

Temporary TOWER_HOME, FLOW3_HOME and HOME; a fake gateway; no network.
"""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-needs-you-rows-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for _d in ("flow3", "tower", "userhome"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import hold, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import heals, reader  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

h = Harness("Tower snapshot ticket needs_you (#1297)")


def eq(got: object, want: object, label: str) -> None:
    if got != want:
        raise AssertionError(f"{label}: got {got!r}, want {want!r}")


def ticket_flow(repo: str, issue: int, status: str, stage: str = "plan") -> FlowDir:
    """A registered ticket with a flow in ``status``."""
    tickets.add(repo, issue, f"Ticket {issue}")
    flow = FlowDir.create(repo, issue, f"Ticket {issue}", TMP / "root")
    flow.set_flow_state(FlowState(stage=stage, status=status))
    flow.event("start", note="fake")
    return flow


def question(repo: str, issue: int) -> None:
    flow = ticket_flow(repo, issue, "waiting_human")
    card = {"id": "q1", "status": "open", "kind": "choice", "themes": ["auth"], "question": "Which way?",
            "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]}
    batch = {"stage": "plan", "created": datetime.now(timezone.utc).isoformat(), "status": "open", "cards": [card]}
    (flow.path / "questions.json").write_text(json.dumps(batch))


def merge_gate(repo: str, issue: int) -> None:
    ticket_flow(repo, issue, "merge_gate", "merge_gate").event("merge_gate")


def stop(repo: str, issue: int, cls: str) -> None:
    flow = ticket_flow(repo, issue, "stopped")
    (flow.path / "stop.json").write_text(json.dumps(
        {"cls": cls, "reason": f"fake {cls} stop", "evidence": "", "resume_command": "resume"}))
    flow.event("stop", cls=cls, reason="fake", stage="plan")


def ready_epic(repo: str, issue: int) -> None:
    tickets.add(repo, issue, "Epic", kind="epic")
    tickets.set_state(repo, issue, "ready_to_close")


def snapshot() -> dict:
    return tower_server.TowerApp(8765, dist_dir=TMP / "no-dist").snapshot()


def rows(snap: dict, repo: str) -> dict:
    return {r["issue"]: r for r in snap["tickets"][repo]}


def test_needs_you_and_its_kind():
    repo = "kinds.repo"
    question(repo, 1)
    merge_gate(repo, 2)
    stop(repo, 3, "check")
    old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    ticket_flow(repo, 4, "running").event("note", ts=old)  # no run lock held: the driver is dead
    ready_epic(repo, 5)
    stop(repo, 6, "limit")  # just stopped, so Tower will retry it after the cool-off
    ticket_flow(repo, 7, "running")
    tickets.add(repo, 8, "queued")
    heals.run(repo, reader.snapshot(repo), [{"issue": 6, "state": "launched"}], None,
              datetime.now(timezone.utc), False, 3)

    got = rows(snapshot(), repo)

    want = {1: (True, "decision"), 2: (True, "merge"), 3: (True, "problem"), 4: (True, "problem"),
            5: (True, "information"), 6: (False, None), 7: (False, None), 8: (False, None)}
    eq({i: (got[i]["needs_you"], got[i]["needs_you_kind"]) for i in want}, want, "needs_you and kind")


def test_holds_keep_questions_and_gates_but_park_a_held_stop():
    repo = "holds.repo"
    question(repo, 1)
    merge_gate(repo, 2)
    stop(repo, 3, "held")
    for issue in (1, 2, 3):
        hold.place(repo, "ticket", issue, reason="freeze")

    def flags():
        got = rows(snapshot(), repo)
        return {i: (got[i]["needs_you"], got[i]["held"]) for i in (1, 2, 3)}

    eq(flags(), {1: (True, True), 2: (True, True), 3: (False, True)}, "while held")
    hold.lift(repo, "ticket", 3)
    eq(flags()[3], (True, False), "held stop once no hold covers it")


def test_needs_you_rows_match_the_needs_entries_and_survive_hiding():
    shown, hidden = "shown.repo", "hidden.repo"
    for repo in (shown, hidden):
        question(repo, 1)
        merge_gate(repo, 2)
        stop(repo, 3, "check")
        stop(repo, 4, "held")
        hold.place(repo, "ticket", 4, reason="freeze")
        ticket_flow(repo, 5, "running")
        tickets.add(repo, 6, "queued")
        ready_epic(repo, 7)
    (TMP / "tower" / "view.json").write_text(json.dumps({"repos": {hidden: {"shown": False}}}))

    snap = snapshot()

    registered = {(repo, r["issue"]) for repo, rs in snap["tickets"].items() for r in rs}
    entries = {(e["repo"], e["issue"]) for e in snap["needs"]["entries"]} & registered
    flagged = {(repo, r["issue"]) for repo, rs in snap["tickets"].items() for r in rs
               if r["needs_you"]}
    eq(flagged, entries, "needs_you rows against needs.entries")
    eq(sorted(i for repo, i in entries if repo == shown), [1, 2, 3, 7], "shown repo entries")
    eq(sorted(i for repo, i in entries if repo == hidden), [1, 2, 3, 7], "hidden repo entries")
    eq(snap["view"], {"repos": {hidden: {"shown": False}}}, "the stored view is sent as it is")
    eq(sorted(i for i, r in rows(snap, hidden).items() if r["needs_you"]), [1, 2, 3, 7], "hidden repo rows")


for fn in (test_needs_you_and_its_kind,
           test_holds_keep_questions_and_gates_but_park_a_held_stop,
           test_needs_you_rows_match_the_needs_entries_and_survive_hiding):
    try:
        fn()
    except Exception:
        h.test_result(fn.__name__, False, traceback.format_exc())
    else:
        h.test_result(fn.__name__, True)

h.summarize_and_exit()
