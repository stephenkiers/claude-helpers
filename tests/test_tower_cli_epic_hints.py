#!/usr/bin/env python3
"""Spec tests: `tower add` prints `requires` hints for prose links between epic sub-issues (#1375).

No gh and no network: GitHub is a fake provider object.
"""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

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

TMP = Path(temp_dir(prefix="tower-cli-epic-hints-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_GH_BIN"] = "/usr/bin/false"  # no test may reach a real gh
for _d in ("flow3", "tower", "userhome"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.provider import ProviderError  # noqa: E402
from scripts.tower import addplan, cli, commands  # noqa: E402

h = Harness("Tower epic hints CLI (#1375)")


def check(cond: object, msg: object = "") -> None:
    if not cond:
        raise AssertionError(str(msg))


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


def run(argv, provider):
    out, err = io.StringIO(), io.StringIO()
    real = addplan.provider_for
    addplan.provider_for = lambda _repo: provider
    try:
        rc = cli.main(argv, stdout=out, stderr=err)
    finally:
        addplan.provider_for = real
    return rc, out.getvalue(), err.getvalue()


def queued_adds(repo):
    return sorted(c["payload"]["issue"] for c in commands.pending(repo) if c["kind"] == "add")


@scenario
def test_t12_one_line_with_both_mentions():
    repo = "hintscli.t12"
    prov = Fake({1: ("Epic", "", "open"), 2: ("Two", "", "open"),
                 3: ("Three", "After #2 and #4.", "open"), 4: ("Four", "", "open")},
                subs={1: [2, 3, 4]})
    plan = addplan.build(repo, 1, prov, epic=True)
    hints = plan["hints"]
    check(len(hints) == 1 and hints[0]["issue"] == 3 and hints[0]["mentions"] == [2, 4], hints)
    rc, out, err = run(["add", "1", "--repo", repo, "--epic", "--yes"], prov)
    check(rc == 0, (rc, out, err))
    lines = [ln for ln in out.splitlines() if "requires 3 --repo" in ln]
    check(len(lines) == 1, out)
    check("--on 2,4" in lines[0], lines[0])


@scenario
def test_t14_epic_add_queues_and_prints_hint():
    repo = "hintscli.t14"
    prov = Fake({1: ("Epic", "", "open"), 2: ("Two", "", "open"),
                 3: ("Three", "After #2 lands", "open")}, subs={1: [2, 3]})
    rc, out, err = run(["add", "1", "--repo", repo, "--epic", "--yes"], prov)
    check(rc == 0, (rc, out, err))
    check({2, 3} <= set(queued_adds(repo)), queued_adds(repo))
    check("#3" in out and "#2" in out and "requires 3" in out, out)


@scenario
def test_t15_unreadable_provider_warns_and_queues():
    repo = "hintscli.t15"
    rc, out, err = run(["add", "5", "--repo", repo], None)
    text = (out + err).lower()
    check(rc == 0, (rc, out, err))
    check(any("warning" in ln and "not read" in ln for ln in text.splitlines()), text)
    check(queued_adds(repo) == [5], queued_adds(repo))


h.summarize_and_exit()
