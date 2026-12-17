#!/usr/bin/env python3
"""A draining shutdown parks a flow before its next stage and records it; a flow that finishes or stops for
questions on its own is not recorded. The driver leaves its pid in .driver.json once it holds the run lock."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = temp_dir(prefix="flow3-engine-shutdown-")
os.environ["FLOW3_HOME"] = _TMP

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import engine, record, shutdown  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, StageResult, make_stop  # noqa: E402

h = Harness("flow3 engine shutdown park")
ROOT = Path(_TMP) / "proj"
NAMES = ("worktree", "plan", "spec_tests", "implement", "review", "fix", "ship", "merge")


def drain_during(issue: int, stage: str, result: str = "done"):
    """Resume a flow stopped at `stage`; a shutdown begins while that stage runs, and the stage returns `result`.
    Returns (flow, stages called, the .driver.json seen while the stage ran)."""
    flow = FlowDir.create("proj", issue, "Draining flow", ROOT)
    flow.set_flow_state(FlowState(stage=stage, status="stopped",
                                  stop=make_stop("runner", "paused", stage, "flow3 resume %d" % issue)))
    calls: List[str] = []
    seen: Dict[str, Any] = {}

    def make(name: str) -> Any:
        def fn(ctx: Any) -> StageResult:
            calls.append(name)
            if name != stage:
                return StageResult("done")
            pid_file = flow.path / ".driver.json"
            if pid_file.exists():
                seen.update(json.loads(pid_file.read_text(encoding="utf-8")))
            shutdown.begin([])
            return StageResult(result)
        return fn

    engine.run_flow(flow, Event("resume"), {n: make(n) for n in NAMES}, lambda f: f)
    return flow, calls, seen


# 1. Draining begins mid-stage: that stage finishes, the flow parks before the next one and is recorded.
flow, calls, seen = drain_during(21, "plan")
stop = record.read_stop(flow) or {}
h.test_result("only the running stage ran", calls == ["plan"], str(calls))
h.test_result("the flow is parked as held",
              flow.flow_state().status == "stopped" and stop.get("cls") == "held", str(stop))
h.test_result("the parked flow is recorded as waiting", shutdown.waiting_entry("proj", 21) is not None)
h.test_result(".driver.json holds the driver's pid and a ts while the stage runs",
              seen.get("pid") == os.getpid() and bool(seen.get("ts")), str(seen))
shutdown.clear()

# 2. A flow that finishes, or stops for questions, while draining is not recorded.
for issue, stage, result, status in ((22, "merge", "done", "done"),
                                     (23, "plan", "needs_human", "waiting_human")):
    flow, calls, _ = drain_during(issue, stage, result)
    rec = shutdown.load()
    h.test_result("a draining flow ends %s" % status, flow.flow_state().status == status,
                  str(flow.flow_state()))
    h.test_result("a flow that ends %s is not recorded" % status,
                  rec is not None and not rec.entries and shutdown.waiting_entry("proj", issue) is None, str(rec))
    shutdown.clear()

h.summarize_and_exit()
