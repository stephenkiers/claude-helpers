#!/usr/bin/env python3
"""#1369: one definition of "needs you" in a real TowerApp snapshot: ticket rows and needs.entries agree.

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

TMP = Path(temp_dir(prefix="tower-one-definition-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for _d in ("flow3", "tower", "userhome"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import heals, reader  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

h = Harness("Tower snapshot: one definition of needs-you (#1369)")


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


def launch_failed(repo: str, issue: int, priority: int | None = None) -> None:
    tickets.add(repo, issue, f"Ticket {issue}", priority=priority)
    tickets.set_state(repo, issue, "launch_failed", last_error="boom",
                      next_attempt_at=datetime.now(timezone.utc).isoformat())


def ready_epic(repo: str, issue: int, priority: int | None = None) -> None:
    tickets.add(repo, issue, "Epic", kind="epic", priority=priority)
    tickets.set_state(repo, issue, "ready_to_close")


def snapshot() -> dict:
    return tower_server.TowerApp(8765, dist_dir=TMP / "no-dist").snapshot()


def entries_of(snap: dict, repo: str) -> dict:
    return {e["issue"]: e for e in snap["needs"]["entries"] if e["repo"] == repo}


def flags(snap: dict, repo: str) -> dict:
    return {r["issue"]: (r["needs_you"], r["needs_you_kind"]) for r in snap["tickets"][repo]}


def test_rows_are_flagged_exactly_when_they_have_an_entry():
    repo = "match.repo"
    question(repo, 1)
    merge_gate(repo, 2)
    stop(repo, 3, "check")
    launch_failed(repo, 4)
    ready_epic(repo, 5)
    tickets.add(repo, 6, "queued")

    snap = snapshot()

    entries = entries_of(snap, repo)
    eq(sorted(entries), [1, 2, 3, 4, 5], "tickets with an entry")
    want = {i: (i in entries, entries[i]["kind"] if i in entries else None) for i in range(1, 7)}
    eq(flags(snap, repo), want, "row needs_you and needs_you_kind against the entries")


def test_a_stop_tower_will_retry_is_neither_listed_nor_flagged():
    repo = "heal.repo"
    stop(repo, 1, "limit")  # just stopped, so Tower will retry it after the cool-off
    stop(repo, 2, "check")
    heals.run(repo, reader.snapshot(repo), tickets.load(repo), None, datetime.now(timezone.utc), False, 3)

    snap = snapshot()

    eq({i: (e["kind"], e.get("status")) for i, e in entries_of(snap, repo).items()},
       {2: ("problem", "stopped")}, "entries")
    eq(flags(snap, repo), {1: (False, None), 2: (True, "problem")}, "row flags")


def test_only_flow_entries_take_the_enrichment_slots():
    repo = "enrich.repo"
    for issue in (1, 2, 3):
        question(repo, issue)
    for issue in (4, 5):
        launch_failed(repo, issue, priority=100)
    for issue in (6, 7):
        ready_epic(repo, issue, priority=100)
    # The three slots are shared by every repo, so hide the ones the other tests made.
    hidden = {other: {"shown": False} for other in reader.repos() if other != repo}
    (TMP / "tower" / "view.json").write_text(json.dumps({"repos": hidden}))

    entries = snapshot()["needs"]["entries"]

    eq(sorted(e["issue"] for e in entries[:4]), [4, 5, 6, 7], "urgent tickets rank above the questions")
    eq({e["issue"]: e["enriched"] for e in entries},
       {1: True, 2: True, 3: True, 4: False, 5: False, 6: False, 7: False}, "enriched")


for fn in (test_rows_are_flagged_exactly_when_they_have_an_entry,
           test_a_stop_tower_will_retry_is_neither_listed_nor_flagged,
           test_only_flow_entries_take_the_enrichment_slots):
    try:
        fn()
    except Exception:
        h.test_result(fn.__name__, False, traceback.format_exc())
    else:
        h.test_result(fn.__name__, True)

h.summarize_and_exit()
