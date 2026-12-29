#!/usr/bin/env python3
"""Tower splitstart: the card of a finished split parent, its part states and Start button (#1145). No gh, no network."""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import shutil
import sys
import traceback
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-splitstart-card-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for _d in ("flow3", "tower", "userhome", "root"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, StopInfo  # noqa: E402
from scripts.tower import splitstart  # noqa: E402

h = Harness("Tower splitstart: the split card (#1145)")


def split_parent(repo: str, numbers: List[int]) -> FlowDir:
    """Issue 7 with one flow, finished by splitting into `numbers`."""
    flow = FlowDir.create(repo, 7, "Issue 7", TMP / "root")
    filed = [{"number": n, "title": "Part %d" % n, "depends_on": []} for n in numbers]
    flow.set_data("plan", {"split": {"choice": "split", "done": True, "filed": filed}})
    stop = StopInfo(cls="split", reason="split", stage="plan", evidence=None, tried=(), resume_command="resume")
    flow.set_flow_state(FlowState(stage="plan", status="stopped", stop=stop))
    return flow


def row(issue: int, state: str, requires: List[int] = [], **extra: Any) -> Dict[str, Any]:
    return dict({"issue": issue, "title": "Issue %d" % issue, "priority": 30, "requires": list(requires),
                 "related": [], "added": "2026-01-01T00:00:00+00:00", "state": state, "source": "tower"}, **extra)


def flow_row(issue: int, status: str, name: str = "", **extra: Any) -> Dict[str, Any]:
    return dict({"issue": issue, "status": status, "name": name or "%d-flow" % issue, "title": "Issue %d" % issue,
                 "stage": "plan", "alive": status == "running", "created": "2026-01-01T00:00:00+00:00",
                 "split_into": []}, **extra)


def parent_flow_row(flow: FlowDir) -> Dict[str, Any]:
    return flow_row(7, "stopped", flow.path.name, split_into=[21, 22], stop_cls="split")


def check(name: str, fn) -> None:
    try:
        fn()
    except BaseException:
        h.test_result(name, False, traceback.format_exc())
    else:
        h.test_result(name, True)


def each_part_has_its_state() -> None:
    split = {"split_into": [99], "stop_cls": "split"}
    # part: (expected state, ticket row, flow row, issue state)
    cases = {
        21: ("not_queued", None, None, "open"),
        22: ("waiting", row(22, "queued", [31, 21]), None, "open"),
        23: ("queued", row(23, "queued", [31]), None, "open"),
        24: ("running", row(24, "launched"), flow_row(24, "running"), "open"),
        25: ("needs_you", row(25, "launched"), flow_row(25, "waiting_human"), "open"),
        26: ("needs_you", row(26, "launched"), flow_row(26, "merge_gate"), "open"),
        27: ("stopped", row(27, "launched"), flow_row(27, "stopped", stop_cls="runner"), "open"),
        28: ("split", row(28, "launched"), flow_row(28, "stopped", **split), "open"),
        29: ("launch_failed", row(29, "launch_failed", attempts=3, last_error="boom"), None, "open"),
        30: ("done", row(30, "launched"), flow_row(30, "done"), "open"),
        31: ("done", None, None, "closed"),
        32: ("done", row(32, "launched"), flow_row(32, "stopped", **split), "closed"),
        33: ("needs_you", row(33, "ready_to_close"), None, "open"),
    }
    flow = split_parent("states.repo", list(cases))
    rows = [c[1] for c in cases.values() if c[1]]
    flows = [parent_flow_row(flow)] + [c[2] for c in cases.values() if c[2]]
    states = {n: c[3] for n, c in cases.items()}
    states[7] = "open"

    card = splitstart.card_for_flow("states.repo", 7, flow, rows, flows, states, evidence={"merged": [31]})

    assert card is not None
    assert (card["parent"], card["flow"]) == (7, flow.path.name), card
    assert [(p["issue"], p["title"]) for p in card["parts"]] == [(n, "Part %d" % n) for n in cases], card
    parts = {p["issue"]: p for p in card["parts"]}
    wrong = {n: parts[n]["state"] for n, c in cases.items() if parts[n]["state"] != c[0]}
    assert not wrong, wrong
    assert {c[0] for c in cases.values()} == set(splitstart.PART_STATES), splitstart.PART_STATES
    assert parts[22]["blocked_by"] == [21], parts[22]
    assert parts[23]["blocked_by"] == [], parts[23]

    unmerged = splitstart.card_for_flow("states.repo", 7, flow, rows, flows, states)  # 31 closed without a merge
    assert unmerged is not None
    parts = {p["issue"]: p for p in unmerged["parts"]}
    assert (parts[23]["state"], parts[23]["blocked_by"]) == ("waiting", [31]), parts[23]
    assert parts[31]["state"] == "done", parts[31]


def can_start_and_closed() -> None:
    flow = split_parent("start.repo", [21, 22])
    both = [row(21, "queued"), row(22, "queued")]
    epic = row(7, "queued", [21, 22], kind="epic")
    open_all = {7: "open", 21: "open", 22: "open"}
    # name: (ticket rows, issue states, can_start, closed)
    cases = {
        "no parent row": ([], open_all, True, False),
        "parts queued, parent not an epic": (both + [row(7, "launched", source="flow3")], open_all, True, False),
        "epic with every part live": (both + [epic], open_all, False, False),
        "epic, closed part has no row": ([both[0], epic], dict(open_all) | {22: "closed"}, False, False),
        "epic, open part has no row": ([both[0], epic], open_all, True, False),
        "epic, a part ready_to_close, the rest live": ([both[0], row(22, "ready_to_close"), epic], open_all,
                                                      False, False),
        "epic, open part's row removed": ([both[0], row(22, "removed"), epic], open_all, True, False),
        "epic, part missing from requires": (both + [row(7, "queued", [21], kind="epic")], open_all, True, False),
        "epic row done": (both + [row(7, "done", [21, 22], kind="epic")], open_all, False, True),
        "plain row done": ([row(7, "done")], open_all, False, True),
        "epic issue closed": (both + [epic], dict(open_all) | {7: "closed"}, False, True),
        "never an epic, issue closed": ([], dict(open_all) | {7: "closed"}, False, True),
    }
    failures = []
    for name, (rows, states, can_start, closed) in cases.items():
        card = splitstart.card("start.repo", 7, rows, [parent_flow_row(flow)], states)
        got = None if card is None else (card["can_start"], card["closed"])
        if got != (can_start, closed):
            failures.append((name, got))
    assert not failures, failures


def no_card_while_another_parent_flow_runs() -> None:
    flow = split_parent("running.repo", [21, 22])
    other_path = flow.path.parent / "7-zzz"  # FlowDir.create refuses a second flow for one issue
    shutil.copytree(flow.path, other_path)
    other = FlowDir(other_path)
    other.set_data("plan", {})
    other.set_flow_state(FlowState(stage="implement", status="running"))
    flows = [parent_flow_row(flow), flow_row(7, "running", other_path.name)]

    card = splitstart.card("running.repo", 7, [], flows, {7: "open", 21: "open", 22: "open"})

    assert card is None, card


def several_parents_scan_the_flow_dirs_once() -> None:
    repo = "scan.many"
    flows = []
    for issue in (7, 8, 9):
        flow = FlowDir.create(repo, issue, "Issue %d" % issue, TMP / "root")
        filed = [{"number": issue * 10 + 1, "title": "Part", "depends_on": []}]
        flow.set_data("plan", {"split": {"choice": "split", "done": True, "filed": filed}})
        stop = StopInfo(cls="split", reason="split", stage="plan", evidence=None, tried=(), resume_command="resume")
        flow.set_flow_state(FlowState(stage="plan", status="stopped", stop=stop))
        flows.append(flow_row(issue, "stopped", flow.path.name, split_into=[issue * 10 + 1], stop_cls="split"))
    real = splitstart.reader._flow_dirs
    scans: List[str] = []

    def counting(r: str):
        scans.append(r)
        return real(r)

    splitstart.reader._flow_dirs = counting
    try:
        found = splitstart.split_flow_map(repo)
        cards = [splitstart.card_for_flow(repo, issue, found[issue], [], flows, {issue: "open"})
                 for issue in (7, 8, 9)]
    finally:
        splitstart.reader._flow_dirs = real
    assert len(scans) == 1, scans
    assert all(c is not None and c["parent"] == i for c, i in zip(cards, (7, 8, 9))), cards


check("card gives each part its state and lists a waiting part's unmet requirements", each_part_has_its_state)
check("several split parents scan the flow dirs once", several_parents_scan_the_flow_dirs_once)
check("card can_start and closed follow the parent's epic row and issue state", can_start_and_closed)
check("card is None while another flow for the parent is running", no_card_while_another_parent_flow_runs)

h.summarize_and_exit()
