#!/usr/bin/env python3
"""
T16: the orchestrator's merge evidence for a closed requirement. A closed requirement with no merge keeps its
dependant queued and is saved (merged, unverified, strict) in issue_states.json; a failing merge lookup makes
the requirement unverified without failing the tick; strict_closed=False skips the lookup; an epic whose
sub-issue closed unmerged is ready to close, while a ticket requiring that sub-issue still waits; a ticket requiring a done epic row launches. Fake gateway, temp homes.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-orch-deps-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import commands, store, tickets  # noqa: E402

TOWER = TMP / "tower"
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)

h = Harness("Tower orchestrator merge evidence")

try:
    from scripts.tower.orchestrator import Orchestrator, saved_merge_evidence  # noqa: E402
except Exception as exc:  # expected before the implementation exists
    h.test_result("scripts.tower.orchestrator merge evidence imports", False, repr(exc))
    h.summarize_and_exit()


class FakeGateway:
    dry_run = True  # acquire() skips the registry migration; tick() never reads it as a launch refusal

    def __init__(self) -> None:
        self.launched: List[int] = []

    def run_detached(self, repo_root: Any, issue: int, title: str, priority: Any,
                     repo: Optional[str] = None) -> Dict[str, Any]:
        self.launched.append(issue)
        return {"argv": [], "exit": 0, "stdout": "", "stderr": "", "dry_run": False}


def ticket(repo: str, issue: int) -> Dict[str, Any]:
    return next((t for t in tickets.load(repo) if t["issue"] == issue), {})


def orch_for(repo: str, states: Dict[int, str], merge: Optional[Callable[[List[int]], dict]],
             strict: Optional[bool] = None) -> "tuple[Orchestrator, FakeGateway]":
    gw = FakeGateway()
    orch = Orchestrator(repo, str(TMP / "repos" / repo), gw, {"max_running": 5},
                        issue_states=lambda nums: {n: states[n] for n in nums if n in states},
                        merge_evidence=merge, strict_closed=strict)
    return orch, gw


def add(repo: str, issue: int, requires: Optional[List[int]] = None, epic: bool = False) -> None:
    payload: Dict[str, Any] = {"issue": issue, "title": "T%d" % issue, "requires": requires or []}
    if epic:
        payload["kind"] = "epic"
    commands.submit(repo, "add", payload)


def scenario(name: str, fn: Callable[[], None]) -> None:
    try:
        fn()
    except Exception:
        h.test_result("%s ran without an unexpected exception" % name, False, traceback.format_exc())


def t16_no_merge() -> None:
    repo = "nomerge"
    add(repo, 11, [10])
    calls: List[List[int]] = []

    def merge(nums: List[int]) -> dict:
        calls.append(list(nums))
        return {"merged": [], "unverified": {}}

    orch, gw = orch_for(repo, {10: "closed"}, merge)
    s = orch.tick(NOW)
    h.test_result("closed requirement with no merge: the dependant is not launched",
                  gw.launched == [] and s.get("launched") == [] and ticket(repo, 11).get("state") == "queued",
                  repr((s, ticket(repo, 11))))
    h.test_result("merge_evidence is asked about the closed requirement", any(10 in c for c in calls), repr(calls))
    doc = store.read_json(TOWER / repo / "issue_states.json", {})
    h.test_result("issue_states.json records merged, unverified and strict",
                  isinstance(doc, dict) and all(k in doc for k in ("merged", "unverified", "strict")),
                  json.dumps(doc))
    merged, unverified, strict = saved_merge_evidence(repo)
    h.test_result("saved_merge_evidence reads them back",
                  merged == frozenset() and unverified == {} and strict is True,
                  repr((merged, unverified, strict)))

    # the merge is later found: the dependant launches
    orch2, gw2 = orch_for(repo, {10: "closed"}, lambda nums: {"merged": [10], "unverified": {}})
    orch2.tick(NOW)
    h.test_result("once the requirement is merged the dependant launches", gw2.launched == [11], repr(gw2.launched))
    h.test_result("the merged set is saved", 10 in saved_merge_evidence(repo)[0], repr(saved_merge_evidence(repo)))


def t16_raises() -> None:
    repo = "raises"
    add(repo, 21, [20])

    def merge(nums: List[int]) -> dict:
        raise RuntimeError("provider down")

    orch, gw = orch_for(repo, {20: "closed"}, merge)
    try:
        s: Any = orch.tick(NOW)
        err = ""
    except Exception as exc:
        s, err = {}, repr(exc)
    h.test_result("a raising merge_evidence does not fail the tick", not err and isinstance(s, dict), err)
    h.test_result("the dependant is not launched", gw.launched == [], repr(gw.launched))
    merged, unverified, _ = saved_merge_evidence(repo)
    h.test_result("the requirement is saved as unverified", 20 in unverified and 20 not in merged,
                  repr((merged, unverified)))


def t16_not_strict() -> None:
    repo = "lenient"
    add(repo, 31, [30])
    calls: List[List[int]] = []

    def merge(nums: List[int]) -> dict:
        calls.append(list(nums))
        return {"merged": [], "unverified": {}}

    orch, gw = orch_for(repo, {30: "closed"}, merge, strict=False)
    orch.tick(NOW)
    h.test_result("strict_closed=False: merge_evidence is not called", calls == [], repr(calls))
    h.test_result("strict_closed=False: the dependant launches", gw.launched == [31], repr(gw.launched))
    h.test_result("strict_closed=False is saved", saved_merge_evidence(repo)[2] is False,
                  repr(saved_merge_evidence(repo)))


def t16_epics() -> None:
    repo = "epics"
    add(repo, 41, epic=True)  # sub-issue 42 is a requirement of epic 41
    add(repo, 40, [42], epic=True)
    add(repo, 43, [42])
    orch, gw = orch_for(repo, {42: "closed"}, lambda nums: {"merged": [], "unverified": {}})
    orch.tick(NOW)
    orch.tick(NOW)
    h.test_result("an epic whose sub-issue closed without merge is ready to close",
                  ticket(repo, 40).get("state") == "ready_to_close", repr(ticket(repo, 40)))
    h.test_result("a ticket requiring that sub-issue still waits",
                  gw.launched == [] and ticket(repo, 43).get("state") == "queued", repr((gw.launched, ticket(repo, 43))))

    repo = "epicdone"
    add(repo, 50, epic=True)
    orch, gw = orch_for(repo, {}, lambda nums: {"merged": [], "unverified": {}})
    orch.tick(NOW)
    tickets.set_state(repo, 50, "done")
    add(repo, 51, [50])
    orch.tick(NOW)
    h.test_result("a ticket requiring a done epic row launches", gw.launched == [51], repr(gw.launched))


def t16_reopened_and_cooloff() -> None:
    repo = "reopen"
    add(repo, 61, [60])
    add(repo, 63, [62])
    states = {60: "closed", 62: "closed"}
    calls: List[List[int]] = []

    def merge(nums: List[int]) -> dict:
        calls.append(list(nums))
        return {"merged": [n for n in nums if n == 60], "unverified": {}}

    orch, _ = orch_for(repo, states, merge)
    orch.tick(NOW)
    orch.tick(NOW + timedelta(minutes=1))
    h.test_result("neither a merged nor a just-checked requirement is checked on the next tick",
                  calls == [[60, 62]], repr(calls))
    orch.tick(NOW + timedelta(minutes=6))
    h.test_result("a not-merged requirement is checked again after the cool-off; a merged one is not",
                  calls == [[60, 62], [62]], repr(calls))
    states[60] = "open"
    orch.tick(NOW + timedelta(minutes=7))
    h.test_result("a reopened requirement is no longer merged", 60 not in saved_merge_evidence(repo)[0],
                  repr(saved_merge_evidence(repo)))


scenario("T16 reopened and cool-off", t16_reopened_and_cooloff)
scenario("T16 no merge", t16_no_merge)
scenario("T16 raises", t16_raises)
scenario("T16 not strict", t16_not_strict)
scenario("T16 epics", t16_epics)

h.summarize_and_exit()
