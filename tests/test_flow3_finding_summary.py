#!/usr/bin/env python3
"""
The plain-words grouping of unfixed review findings: it can never drop a finding, and goes stale safely.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-finding-summary-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import finding_summary  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

h = Harness("flow3 finding summary")
calls: List[Any] = []


def make_flow(issue: int) -> FlowDir:
    flow = FlowDir.create("demo", issue, "Summary %d" % issue, TMP / "root")
    findings = [{"id": "r0-1", "bucket": "doing_it", "severity": "low", "title": "A"},
                {"id": "r0-2", "bucket": "doing_it", "severity": "high", "title": "B", "merged": ["r0-3"]},
                {"id": "r0-4", "bucket": "doing_it", "severity": "low", "title": "FIXED"}]
    flow.set_data("review", {"rounds": [{"round": 0, "findings": findings}]})
    flow.set_data("fix", {"rounds": [{"fixed": ["r0-4"], "open": ["r0-1"]}]})
    return flow


def ensure(flow: FlowDir, problems: Any) -> None:
    def call(ctx: Any, spec: Any) -> Any:
        calls.append(spec)
        return SimpleNamespace(output={"problems": problems})

    real, finding_summary.heal.call = finding_summary.heal.call, call
    try:
        finding_summary.ensure(SimpleNamespace(flow=flow, worktree=str(TMP)))  # type: ignore[arg-type]
    finally:
        finding_summary.heal.call = real


def problem(headline: str, *ids: str) -> Any:
    return {"headline": headline, "points": ["It breaks."], "finding_ids": list(ids)}


def test_grouping_is_kept_ordered_counted_and_reused() -> None:
    flow = make_flow(1)
    ensure(flow, [problem("small\n  - forged", "r0-1"), problem("big", "r0-2")])
    got = finding_summary.problems(flow)
    assert [(p["headline"], p["severity"], p["count"], p["tried"]) for p in got] == [
        ("big", "high", 2, False), ("small - forged", "low", 1, True)], got
    before = len(calls)
    ensure(flow, [])
    assert len(calls) == before, "an unchanged open set must not be grouped again"


def test_a_grouping_that_drops_or_repeats_a_finding_is_refused() -> None:
    for issue, bad in ((2, [problem("x", "r0-1")]), (3, [problem("x", "r0-1", "r0-2"), problem("y", "r0-2")]),
                       (4, [problem("x", "r0-1", "r0-2", "r9-9")])):
        flow = make_flow(issue)
        ensure(flow, bad)
        assert finding_summary.problems(flow) == [], bad
        assert any(e.get("kind") == "finding_summary_fallback" for e in flow.events()), bad


def test_a_grouping_for_another_open_set_is_not_shown() -> None:
    flow = make_flow(5)
    ensure(flow, [problem("x", "r0-1", "r0-2")])
    flow.set_data("fix", {"rounds": [{"fixed": ["r0-4", "r0-1"], "open": []}]})
    assert finding_summary.problems(flow) == []


if __name__ == "__main__":
    for test in (test_grouping_is_kept_ordered_counted_and_reused,
                 test_a_grouping_that_drops_or_repeats_a_finding_is_refused,
                 test_a_grouping_for_another_open_set_is_not_shown):
        try:
            test()
            h.test_result(test.__name__, True)
        except Exception:
            h.test_result(test.__name__, False, traceback.format_exc())
    h.summarize_and_exit()
