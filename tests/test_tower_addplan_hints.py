#!/usr/bin/env python3
"""Spec tests: epic add plan hints for sub-issue links written in prose (issue #1375).

No gh and no network: GitHub is a fake provider object.
"""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import datetime
import io
import os
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-addplan-hints-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_GH_BIN"] = "/usr/bin/false"  # no test may reach a real gh
for _d in ("flow3", "tower", "userhome"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402
from scripts.flow3.provider import ProviderError  # noqa: E402
from scripts.tower import addplan, cli, commands  # noqa: E402

h = Harness("Tower add plan hints (#1375)")


def check(cond: object, msg: object = "") -> None:
    if not cond:
        raise AssertionError(str(msg))


def eq(got: object, want: object, label: str = "") -> None:
    check(got == want, f"{label}: got {got!r}, want {want!r}")


def scenario(fn):
    try:
        fn()
    except BaseException:
        h.test_result(fn.__name__, False, traceback.format_exc())
    else:
        h.test_result(fn.__name__, True)
    return fn


class Fake:
    def __init__(self, issues, subs) -> None:
        self.issues, self.subs = issues, subs

    def get_issue(self, number):
        if number not in self.issues:
            raise ProviderError(f"issue #{number} not found")
        title, body, state = self.issues[number]
        return SimpleNamespace(number=number, title=title, body=body, state=state)

    def blocked_by(self, number):
        return []

    def sub_issues(self, number):
        return list(self.subs.get(number, []))

    def issue_states(self, numbers):
        return {n: self.issues[n][2] for n in numbers if n in self.issues}


@scenario
def test_t10_missed_links_table():
    line = "After #2 lands"
    cases = [
        (line, {2, 3}, [], [(2, line)]),
        (line, {2, 3}, [2], []),
        (line, {3, 4}, [], []),
        ("```\nAfter #2 lands\n```", {2, 3}, [], []),
        ("Wait for #3", {2, 3}, [], [(3, "Wait for #3")]),
        ("- Needs the parser from #3", {2, 3}, [], [(3, "- Needs the parser from #3")]),
        ("After #2 and #4", {2, 4}, [], [(2, "After #2 and #4"), (4, "After #2 and #4")]),
    ]
    for body, members, found, want in cases:
        eq(addplan.missed_links(body, members, found), want, repr((body, members, found)))


@scenario
def test_t11_build_hint_for_unrecorded_sub_issue():
    provider = Fake({1: ("Epic", "", "open"),
                     2: ("Two", "", "open"),
                     3: ("Three", "After #2 lands", "open"),
                     4: ("Four", "Needs #2.", "open")}, subs={1: [2, 3, 4]})
    plan = addplan.build("hints.t11", 1, provider, epic=True)
    hints = plan["hints"]
    eq(len(hints), 1, "one hint")
    eq((hints[0]["issue"], hints[0]["mentions"], hints[0]["launched"]), (3, [2], False), "hint")
    eq(plan["incomplete"], False, "incomplete")
    eq(plan["warnings"], [], "warnings")
    plain = addplan.build("hints.t11b", 2, provider)
    eq(plain["hints"], [], "non-epic")


def _t13_registry(repo: str) -> None:
    tickets.ensure(repo, 4, "Four", state="done", source="flow3")
    tickets.add(repo, 5, "Five", requires=[9])
    tickets.add(repo, 6, "Six")
    tickets.mark_launched(repo, 6, datetime.datetime.now(datetime.timezone.utc))


def _t13_provider() -> Fake:
    issues = {1: ("Epic", "", "open"), 2: ("Two", "", "open"), 9: ("Nine", "", "open")}
    issues.update({n: (f"T{n}", "After #2", "closed" if n == 3 else "open") for n in (3, 4, 5, 6)})
    return Fake(issues, subs={1: [2, 3, 4, 5, 6]})


@scenario
def test_t13_hint_rules_for_recorded_sub_issues():
    repo = "hints.t13"
    _t13_registry(repo)
    plan = addplan.build(repo, 1, _t13_provider(), epic=True)
    got = {x["issue"]: x for x in plan["hints"]}
    eq(sorted(got), [5, 6], "hinted issues")
    eq(got[5]["requires"], [9], "queued requires")
    eq(got[5]["launched"], False, "queued launched")
    eq(got[6]["launched"], True, "launched flag")


@scenario
def test_t13_cli_prints_hold_for_launched_hint():
    repo = "hints.t13cli"
    _t13_registry(repo)
    prov = _t13_provider()
    out = io.StringIO()
    real = addplan.provider_for
    addplan.provider_for = lambda _repo: prov
    try:
        rc = cli.main(["add", "1", "--repo", repo, "--epic", "--yes"], stdout=out, stderr=io.StringIO())
    finally:
        addplan.provider_for = real
    text = out.getvalue()
    eq(rc, 0, text)
    lines = text.splitlines()
    check(any(f"hold 6 --repo {repo}" in ln for ln in lines), text)
    check("requires 6" not in text, text)
    eq(sum(f"requires 5 --repo {repo} --on 9,2" in ln for ln in lines), 1, text)


@scenario
def test_t14_closed_sub_issues_get_no_hint_whatever_tower_holds():
    repo = "hints.t14"
    now = datetime.datetime.now(datetime.timezone.utc)
    tickets.add(repo, 3, "Three")  # queued, closed on GitHub
    tickets.add(repo, 4, "Four")
    tickets.mark_launched(repo, 4, now)  # launched, closed on GitHub
    tickets.add(repo, 5, "Five")
    tickets.set_state(repo, 5, "ready_to_close")
    provider = Fake({1: ("Epic", "", "open"), 2: ("Two", "", "open"),
                     3: ("Three", "After #2 lands", "closed"), 4: ("Four", "After #2 lands", "closed"),
                     5: ("Five", "After #2 lands", "closed")}, subs={1: [2, 3, 4, 5]})
    plan = addplan.build(repo, 1, provider, epic=True)
    eq(plan["hints"], [], "closed sub-issues get no hint")


@scenario
def test_t14_closed_sub_issue_with_running_flow_gets_no_hint():
    repo = "hints.t14b"
    tickets.add(repo, 3, "Three")
    tickets.add(repo, 4, "Four")
    tickets.mark_launched(repo, 4, datetime.datetime.now(datetime.timezone.utc))
    provider = Fake({1: ("Epic", "", "open"), 2: ("Two", "", "open"),
                     3: ("Three", "After #2 lands", "closed"), 4: ("Four", "After #2 lands", "closed")},
                    subs={1: [2, 3, 4]})
    real = addplan._running_flows
    addplan._running_flows = lambda _repo: {3: "implement", 4: "review"}
    try:
        plan = addplan.build(repo, 1, provider, epic=True)
    finally:
        addplan._running_flows = real
    eq(plan["hints"], [], "closed sub-issues with running flows get no hint")


@scenario
def test_t14_closed_running_sub_issue_without_a_live_row_does_not_crash():
    repo = "hints.t14c"
    tickets.add(repo, 5, "Five")
    tickets.remove(repo, 5)  # a removed row
    provider = Fake({1: ("Epic", "", "open"), 2: ("Two", "", "open"),
                     5: ("Five", "After #2 lands", "closed"), 6: ("Six", "After #2 lands", "closed")},
                    subs={1: [2, 5, 6]})  # 6 has a flow dir and no row at all
    real = addplan._running_flows
    addplan._running_flows = lambda _repo: {5: "implement", 6: "implement"}
    try:
        plan = addplan.build(repo, 1, provider, epic=True)
    finally:
        addplan._running_flows = real
    eq(plan["hints"], [], "no hint and no KeyError for a closed sub-issue with a flow")


@scenario
def test_t15_pending_add_keeps_its_hint():
    repo = "hints.t15"
    commands.submit(repo, "add", {"issue": 3, "title": "Three", "requires": [], "related": []}, ttl_secs=None)
    provider = Fake({1: ("Epic", "", "open"), 2: ("Two", "", "open"),
                     3: ("Three", "After #2 lands", "open")}, subs={1: [2, 3]})
    plan = addplan.build(repo, 1, provider, epic=True)
    got = {x["issue"]: x for x in plan["hints"]}
    eq(sorted(got), [3], "hint for the pending add")
    eq((got[3]["mentions"], got[3]["launched"]), ([2], False), "pending add is queued")


@scenario
def test_t16_hint_requires_reflect_a_pending_edit():
    repo = "hints.t16"
    tickets.add(repo, 3, "Three")
    commands.submit(repo, "set_requires", {"issue": 3, "requires": [9]}, ttl_secs=None)
    provider = Fake({1: ("Epic", "", "open"), 2: ("Two", "", "open"), 9: ("Nine", "", "open"),
                     3: ("Three", "After #2 lands", "open")}, subs={1: [2, 3]})
    plan = addplan.build(repo, 1, provider, epic=True)
    got = {x["issue"]: x for x in plan["hints"]}
    eq(sorted(got), [3], "hint still given")
    eq((got[3]["requires"], got[3]["launched"]), ([9], False), "requires from the pending edit")


h.summarize_and_exit()
