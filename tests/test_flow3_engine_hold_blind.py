#!/usr/bin/env python3
"""A hold stops a flow at the next stage boundary: a resume under a hold runs nothing; a hold placed by a stage
lets that stage finish and stops before the next one."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = temp_dir(prefix="flow3-engine-hold-")
os.environ["FLOW3_HOME"] = _TMP

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import engine, hold, record  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, StageResult, make_stop  # noqa: E402

h = Harness("flow3 engine hold")
ROOT = Path(_TMP) / "proj"
NAMES = ("worktree", "plan", "spec_tests", "implement", "review", "fix", "ship", "merge")


def stopped_flow(issue: int, stage: str) -> FlowDir:
    flow = FlowDir.create("proj", issue, "Held flow", ROOT)
    flow.set_flow_state(FlowState(stage=stage, status="stopped",
                                  stop=make_stop("runner", "paused", stage, "flow3 resume %d" % issue)))
    return flow


def stages(calls: List[str], on_call: Dict[str, Any]) -> Dict[str, Any]:
    def make(name: str) -> Any:
        def fn(ctx: Any) -> StageResult:
            calls.append(name)
            if name in on_call:
                on_call[name]()
            return StageResult("done")
        return fn
    return {n: make(n) for n in NAMES}


# 1. A hold already covers the flow: the resume calls no stage function.
flow = stopped_flow(11, "implement")
hold.place("proj", "ticket", 11, reason="pause")
calls: List[str] = []
engine.run_flow(flow, Event("resume"), stages(calls, {}), lambda f: f)
stop = record.read_stop(flow) or {}
kinds = [e["kind"] for e in flow.events()]
h.test_result("held resume calls no stage function", calls == [], str(calls))
h.test_result("held resume leaves status stopped with cls held",
              flow.flow_state().status == "stopped" and stop.get("cls") == "held", str(stop))
h.test_result("held resume writes a held event and no stage_start",
              "held" in kinds and "stage_start" not in kinds, str(kinds))

# 2. A stage places the hold while it runs: it completes, and the next stage is not called.
flow = stopped_flow(12, "plan")
calls = []
engine.run_flow(flow, Event("resume"),
                stages(calls, {"plan": lambda: hold.place("proj", "ticket", 12, reason="mid-run")}),
                lambda f: f)
events = flow.events()
ends = [e for e in events if e["kind"] == "stage_end"]
stop = record.read_stop(flow) or {}
h.test_result("only the stage that placed the hold ran", calls == ["plan"], str(calls))
h.test_result("that stage ended done", len(ends) == 1 and ends[0]["stage"] == "plan" and ends[0]["outcome"] == "done",
              str(ends))
h.test_result("the flow then stops with cls held",
              flow.flow_state().status == "stopped" and stop.get("cls") == "held"
              and any(e["kind"] == "held" for e in events), str(stop))

h.summarize_and_exit()
