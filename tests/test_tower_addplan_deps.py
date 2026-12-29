#!/usr/bin/env python3
"""Tower add plan with the shared dependency reader (#1197): cycles, missing requirements, importability."""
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

TMP = Path(temp_dir(prefix="tower-addplan-deps-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for _d in ("flow3", "tower", "userhome"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.provider import LocalProvider, ProviderError  # noqa: E402
from scripts.tower import addplan, tickets  # noqa: E402

h = Harness("Tower add plan deps (#1197)")


def scenario(fn):
    try:
        fn()
    except BaseException:
        h.test_result(fn.__name__, False, traceback.format_exc())
    else:
        h.test_result(fn.__name__, True)
    return fn


class Provider(LocalProvider):
    """A local provider whose issue_states omits `missing` numbers, or raises when `fail` is set."""

    def __init__(self, name: str, issues: dict, missing=(), fail: bool = False) -> None:
        super().__init__(TMP / name, name)
        for n, body in issues.items():
            (self.data / "issues" / f"{n}.md").write_text(f"# Title {n}\n\n{body}\n", encoding="utf-8")
        self.missing, self.fail = set(missing), fail

    def issue_states(self, numbers):
        if self.fail:
            raise ProviderError("lookup failed")
        return {n: "open" for n in numbers if n not in self.missing}


@scenario
def test_cycle_through_existing_rows_raises_naming_the_loop():
    tickets.add("d1.repo", 2, "two", "normal", [3])
    tickets.add("d1.repo", 3, "three", "normal", [1])
    try:
        addplan.build("d1.repo", 1, Provider("pd1", {1: "", 2: "", 3: ""}), requires=[2])
    except ValueError as exc:
        assert "#2" in str(exc) and "#3" in str(exc), str(exc)
    else:
        raise AssertionError("expected ValueError for a cycle")


@scenario
def test_requirement_reported_missing_raises_naming_the_number():
    try:
        addplan.build("d2.repo", 1, Provider("pd2", {1: ""}, missing=[99]), requires=[99])
    except ValueError as exc:
        assert "99" in str(exc), str(exc)
    else:
        raise AssertionError("expected ValueError for a missing requirement")


@scenario
def test_requirement_in_registry_is_not_missing():
    tickets.add("d3.repo", 99, "ninety-nine")
    plan = addplan.build("d3.repo", 1, Provider("pd3", {1: ""}, missing=[99]), requires=[99])
    assert plan["accept"][-1]["requires"] == [99], plan


@scenario
def test_failed_lookup_is_only_a_warning():
    plan = addplan.build("d4.repo", 1, Provider("pd4", {1: ""}, fail=True), requires=[99])
    assert plan["accept"][-1]["requires"] == [99], plan
    assert any("99" in w for w in plan["warnings"]), plan


@scenario
def test_body_helpers_stay_importable():
    assert addplan.body_requirements("Requires: #5") == [5]
    assert addplan.task_list_refs("- [ ] #6\n- [x] #7") == [6, 7]


@scenario
def test_sub_issue_also_on_a_body_line_stays_sub_issue():
    p = Provider("pd5", {1: "Depends on #2", 2: ""})
    (p.data / "issues" / "1.subissues.json").write_text("[2]", encoding="utf-8")
    plan = addplan.build("d5.repo", 1, p, epic=True)
    assert plan["accept"][-1]["requires_source"] == {"2": "sub-issue"}, plan


@scenario
def test_imported_missing_requirement_is_a_warning():
    p = Provider("pd6", {1: "Depends on #2", 2: "Depends on #9999"}, missing=[9999])
    plan = addplan.build("d6.repo", 1, p)
    want = "dangling requirement #9999 (body of #2): the issue does not exist; fix that line"
    assert want in plan["warnings"], plan
    assert next(a for a in plan["accept"] if a["issue"] == 2)["requires"] == [9999], plan


h.summarize_and_exit()
