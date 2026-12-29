#!/usr/bin/env python3
"""Tower splitstart: the parts of a finished split and the plan that starts them (#1145). No gh, no network."""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-splitstart-parts-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for _d in ("flow3", "tower", "userhome", "root"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import split_record, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, StopInfo  # noqa: E402
from scripts.tower import splitstart  # noqa: E402

h = Harness("Tower splitstart: parts and start plan (#1145)")

# #21 has saved (empty) dependencies; #22 is a legacy entry whose dependencies are unknown.
FILED = [{"number": 21, "title": "Part 21", "depends_on": []}, {"number": 22, "title": "Part 22"}]


def split_parent(repo: str, filed: List[Dict[str, Any]] = FILED) -> FlowDir:
    """Issue 7 with one flow, finished by splitting into `filed`."""
    flow = FlowDir.create(repo, 7, "Issue 7", TMP / "root")
    flow.set_data("plan", {"split": {"choice": "split", "done": True, "filed": filed}})
    stop = StopInfo(cls="split", reason="split", stage="plan", evidence=None, tried=(), resume_command="resume")
    flow.set_flow_state(FlowState(stage="plan", status="stopped", stop=stop))
    return flow


def running_parent(repo: str) -> None:
    flow = split_parent(repo)
    flow.set_flow_state(FlowState(stage="implement", status="running"))


class Fake:
    """The two provider calls plan uses. Unlisted issues are open with an empty body."""

    def __init__(self, bodies=None, states=None, links=None, unreadable=(), no_links=()) -> None:
        self.bodies, self.states, self.links = bodies or {}, states or {}, links or {}
        self.unreadable, self.no_links = unreadable, no_links

    def get_issue(self, number: int) -> Any:
        if number in self.unreadable:
            raise RuntimeError("cannot read #%d" % number)
        title = "Issue 7" if number == 7 else "Part %d" % number
        return SimpleNamespace(number=number, title=title, body=self.bodies.get(number, ""),
                               state=self.states.get(number, "open"))

    def blocked_by(self, number: int) -> List[int]:
        if number in self.no_links:
            raise RuntimeError("blocked_by failed for #%d" % number)
        return list(self.links.get(number, []))


def check(name: str, fn) -> None:
    try:
        fn()
    except BaseException:
        h.test_result(name, False, traceback.format_exc())
    else:
        h.test_result(name, True)


def parts_come_from_the_record_or_the_filed_list() -> None:
    filed = [{"number": 21, "title": "A", "depends_on": []}, {"number": 22, "title": "B"},
             {"number": 23, "title": "C", "depends_on": [21, "22"]}]
    split_parent("filed.repo", filed)
    got = splitstart.parts_of("filed.repo", 7)
    assert got == [{"number": 21, "title": "A", "depends_on": []}, {"number": 22, "title": "B", "depends_on": None},
                   {"number": 23, "title": "C", "depends_on": None}], got

    flow = split_parent("record.repo")
    children = [{"number": 31, "title": "R1", "depends_on": []}, {"number": 32, "title": "R2", "depends_on": [31]}]
    split_record.write("record.repo", {"parent": 7, "parent_flow": flow.path.name, "group_id": "epic-7",
                                       "children": children, "decided_text": {}, "rulings": [], "directions": []})
    got = splitstart.parts_of("record.repo", 7)
    assert got == children, got


def no_parts_without_a_finished_split() -> None:
    running_parent("unfinished.repo")
    for repo in ("unfinished.repo", "noflow.repo"):
        got = splitstart.parts_of(repo, 7)
        assert got is None, (repo, got)


def plan_skips_closed_parts_and_merges_dependencies() -> None:
    split_parent("plan.repo", [{"number": 21, "title": "Part 21", "depends_on": []},
                               {"number": 22, "title": "Part 22", "depends_on": [40]},
                               {"number": 23, "title": "Part 23"}])
    provider = Fake(bodies={22: "Depends on: #23", 23: "Depends on: #42"}, states={21: "closed"},
                    links={23: [41, 42]})
    got = splitstart.plan("plan.repo", 7, provider)
    assert got["error"] is None, got
    assert (got["parent"], got["title"]) == (7, "Issue 7"), got
    assert sorted(got["children"]) == [21, 22, 23] and got["skipped"] == [21], got
    parts = [(p["issue"], p["title"], sorted(p["requires"])) for p in got["parts"]]
    assert parts == [(22, "Part 22", [23, 40]), (23, "Part 23", [41, 42])], got


def plan_with_every_part_closed() -> None:
    split_parent("closed.repo")
    got = splitstart.plan("closed.repo", 7, Fake(states={21: "closed", 22: "closed"}))
    assert got["error"] is None and got["parts"] == [], got
    assert sorted(got["children"]) == [21, 22] and sorted(got["skipped"]) == [21, 22], got


def plan_errors() -> None:
    def done_row(repo: str) -> None:
        split_parent(repo)
        tickets.set_state(repo, 7, "done")

    cases = [
        ("parent-closed", split_parent, Fake(states={7: "closed"})),
        ("parent-row-done", done_row, Fake()),
        ("parent-unreadable", split_parent, Fake(unreadable=(7,))),
        ("parent-state-unknown", split_parent, Fake(states={7: ""})),
        ("part-unreadable", split_parent, Fake(unreadable=(21,))),
        ("part-state-unknown", split_parent, Fake(states={21: "mystery"})),
        ("links-fail", split_parent, Fake(no_links=(22,))),
        ("no-provider", split_parent, None),
        ("running", running_parent, Fake()),
        ("no-flow", lambda repo: None, Fake()),
    ]
    failures = []
    for name, setup, provider in cases:
        repo = name + ".repo"
        setup(repo)
        try:
            got = splitstart.plan(repo, 7, provider)
        except Exception as exc:
            failures.append((name, repr(exc)))
            continue
        if not got["error"] or got["parts"] != []:
            failures.append((name, got))
    assert not failures, failures


check("parts_of prefers the split record, else the filed list with unknown dependencies as None",
      parts_come_from_the_record_or_the_filed_list)
check("parts_of is None when the flow is not a finished split", no_parts_without_a_finished_split)
check("plan skips a closed part and merges saved, linked and body dependencies",
      plan_skips_closed_parts_and_merges_dependencies)
check("plan with every part closed has no parts and no error", plan_with_every_part_closed)
check("plan returns an error and no parts when it cannot safely start", plan_errors)

h.summarize_and_exit()
