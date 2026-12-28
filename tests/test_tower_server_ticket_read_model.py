#!/usr/bin/env python3
"""The ticket read model on snapshot ticket rows (#1297).

Temporary TOWER_HOME, FLOW3_HOME and HOME; no network.
"""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-read-model-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for _d in ("flow3", "tower", "userhome"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

h = Harness("Tower snapshot ticket read model (#1297)")

NEW_KEYS = {"registry_state", "ticket_state", "stage", "needs_you", "needs_you_kind", "held", "blocked",
            "blocking", "priority_reason", "epic_links"}
TODAYS_KEYS = {"issue", "title", "priority", "requires", "related", "added", "state", "source", "required_by",
               "required_by_links", "related_links", "kind", "epic", "held_by"}


def eq(got: object, want: object, label: str) -> None:
    if got != want:
        raise AssertionError(f"{label}: got {got!r}, want {want!r}")


def snapshot() -> dict:
    return tower_server.TowerApp(8765, dist_dir=TMP / "no-dist").snapshot()


def by_issue(snap: dict, repo: str) -> dict:
    return {r["issue"]: r for r in snap["tickets"][repo]}


def test_every_row_has_the_new_keys_and_state_is_the_registry_value():
    repo = "states.repo"
    want = {1: "queued", 2: "launched", 3: "launch_failed", 4: "done", 5: "ready_to_close", 6: "removed"}
    for issue, state in want.items():
        tickets.add(repo, issue, f"Issue {issue}", kind="epic" if state == "ready_to_close" else None)
        tickets.set_state(repo, issue, state)

    rows = by_issue(snapshot(), repo)

    eq(sorted(rows), sorted(want), "rows served")
    for issue, state in want.items():
        eq(sorted(NEW_KEYS - set(rows[issue])), [], f"missing keys on the {state} row")
        eq(rows[issue]["state"], state, f"state of the {state} row")
        if state != "removed":
            eq(rows[issue]["registry_state"], state, f"registry_state of the {state} row")


def test_a_failing_read_model_only_drops_that_repos_new_keys():
    from scripts.tower import readmodel

    bad, good, marker = "broken.repo", "healthy.repo", 666
    tickets.add(bad, marker, "breaks the read model")
    tickets.add(bad, 667, "neighbour", requires=[marker])
    tickets.add(good, 1, "fine")
    real = readmodel.ticket_read_model

    def failing(rows, flows, waiting):
        if any(r.get("issue") == marker for r in rows):
            raise RuntimeError("fake read model failure")
        return real(rows, flows, waiting)

    # The server may have imported the module or the function itself: replace both names.
    patched = [m for m in (readmodel, tower_server) if hasattr(m, "ticket_read_model")]
    for module in patched:
        setattr(module, "ticket_read_model", failing)
    try:
        snap = snapshot()
    finally:
        for module in patched:
            setattr(module, "ticket_read_model", real)

    broken = by_issue(snap, bad)
    eq(sorted(broken), [marker, 667], "broken repo still lists its tickets")
    for issue, row in broken.items():
        eq(sorted(NEW_KEYS & set(row)), [], f"new keys on broken row {issue}")
        eq(sorted(TODAYS_KEYS - set(row)), [], f"today's keys missing on broken row {issue}")
    eq(sorted(NEW_KEYS - set(by_issue(snap, good)[1])), [], "healthy repo has the new keys")


def test_repos_with_the_same_issue_numbers_do_not_affect_each_other():
    a, b = "twin-a.repo", "twin-b.repo"
    # A: 9 requires 2. B: 3 requires 9. Each has its own epic 50, at priority 0 so nobody inherits from it.
    tickets.add(a, 2, "two", priority=10)
    tickets.add(a, 3, "three", priority=10)
    tickets.add(a, 9, "nine", priority=90, requires=[2])
    tickets.add(a, 50, "epic A", priority=0, requires=[2, 3], kind="epic")
    tickets.add(b, 2, "two", priority=10)
    tickets.add(b, 9, "nine", priority=10)
    tickets.add(b, 3, "three", priority=80, requires=[9])
    tickets.add(b, 50, "epic B", priority=0, requires=[2, 9], kind="epic")

    snap = snapshot()
    ra, rb = by_issue(snap, a), by_issue(snap, b)

    eq({i: ra[i]["blocked"] for i in (2, 3, 9)}, {2: False, 3: False, 9: True}, "A blocked")
    eq({i: rb[i]["blocked"] for i in (2, 3, 9)}, {2: False, 3: True, 9: False}, "B blocked")
    eq((ra[2]["blocking"], ra[9]["blocking"]), (True, False), "A blocking")
    eq(rb[9]["blocking"], True, "B blocking")

    def reason(own, effective, inherited_from):
        return {"own": own, "effective": effective, "inherited_from": inherited_from}

    eq({i: ra[i]["priority_reason"] for i in (2, 3, 9)},
       {2: reason(10, 90, [9]), 3: reason(10, 10, []), 9: reason(90, 90, [])}, "A priority_reason")
    eq({i: rb[i]["priority_reason"] for i in (2, 3, 9)},
       {2: reason(10, 10, []), 3: reason(80, 80, []), 9: reason(10, 80, [3])}, "B priority_reason")

    def epic(title, sibling):
        return [{"issue": 50, "title": title, "siblings": [sibling]}]

    eq({i: ra[i]["epic_links"] for i in (2, 3, 9)},
       {2: epic("epic A", 3), 3: epic("epic A", 2), 9: []}, "A epic_links")
    eq({i: rb[i]["epic_links"] for i in (2, 3, 9)},
       {2: epic("epic B", 9), 3: [], 9: epic("epic B", 2)}, "B epic_links")


for fn in (test_every_row_has_the_new_keys_and_state_is_the_registry_value,
           test_a_failing_read_model_only_drops_that_repos_new_keys,
           test_repos_with_the_same_issue_numbers_do_not_affect_each_other):
    try:
        fn()
    except Exception:
        h.test_result(fn.__name__, False, traceback.format_exc())
    else:
        h.test_result(fn.__name__, True)

h.summarize_and_exit()
