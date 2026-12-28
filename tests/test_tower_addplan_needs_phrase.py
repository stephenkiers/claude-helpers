#!/usr/bin/env python3
"""Spec tests: a 'Needs #N' line counts as a requirement (issue #1375).

No gh and no network: GitHub is a fake provider object.
"""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-needs-phrase-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_GH_BIN"] = "/usr/bin/false"  # no test may reach a real gh
for _d in ("flow3", "tower", "userhome", "root"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.provider import ProviderError  # noqa: E402
from scripts.tower import addplan  # noqa: E402

h = Harness("Tower Needs phrase (#1375)")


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
def test_t1_body_requirements_needs_phrase():
    cases = [
        ("Needs #4 and #7.", [4, 7]),
        ("- Needs: #4", [4]),
        ("**Needs** #4", [4]),
        ("- [ ] Needs #4", [4]),
        ("needs #4", [4]),
        ("Requires #4", [4]),
        ("Blocked by #4", [4]),
        ("Depends on #4", [4]),
        ("Needs a decision on #5", []),
        ("Needed #5", []),
        ("Needsx #5", []),
        ("This needs #5 to land first", []),
        ("```\nNeeds #5\n```", []),
    ]
    for body, want in cases:
        eq(addplan.body_requirements(body), want, repr(body))


@scenario
def test_t3_epic_build_reads_needs_between_sub_issues():
    provider = Fake({1: ("Epic", "", "open"),
                     2: ("Two", "", "open"),
                     3: ("Three", "Needs #2.", "open")}, subs={1: [2, 3]})
    plan = addplan.build("needs-phrase.repo", 1, provider, epic=True)
    got = {p["issue"]: p for p in plan["accept"]}
    eq(got[3]["requires"], [2], "requires")
    eq(got[3]["requires_source"], {"2": "body"}, "requires_source")


h.summarize_and_exit()
