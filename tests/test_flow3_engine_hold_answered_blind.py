#!/usr/bin/env python3
"""A flow waiting on a human, answered while held, keeps its recorded answers and stops with cls held. Once the hold
is lifted, a resume runs the stage."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
from pathlib import Path
from typing import Any, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = temp_dir(prefix="flow3-engine-hold-answered-")
os.environ["FLOW3_HOME"] = _TMP

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import engine, hold, record  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, StageResult  # noqa: E402

h = Harness("flow3 engine hold answered")
ROOT = Path(_TMP) / "proj"
NAMES = ("worktree", "plan", "spec_tests", "implement", "review", "fix", "ship", "merge")
calls: List[str] = []
seen: List[str] = []

flow = FlowDir.create("proj", 21, "Answered while held", ROOT)
flow.set_flow_state(FlowState(stage="plan", status="waiting_human"))
batch_file = flow.path / "questions.json"
batch_file.write_text(json.dumps({"stage": "plan", "created": "2026-01-01T00:00:00Z", "status": "open",
                                  "cards": [{"id": "q1", "status": "answered",
                                             "answer": {"text": "use option a"}}]}))
before = batch_file.read_text()


def make(name: str) -> Any:
    def fn(ctx: Any) -> StageResult:
        calls.append(name)
        if batch_file.exists():
            seen.append(batch_file.read_text())
        return StageResult("done")
    return fn


stages = {n: make(n) for n in NAMES}

hold.place("proj", "ticket", 21, reason="pause")
engine.run_flow(flow, Event("answered"), stages, lambda f: f)
stop = record.read_stop(flow) or {}
h.test_result("answered while held runs no stage", calls == [], str(calls))
h.test_result("answered while held ends stopped with cls held",
              flow.flow_state().status == "stopped" and stop.get("cls") == "held", str(stop))
h.test_result("the recorded answers are kept", batch_file.exists() and batch_file.read_text() == before)

hold.lift("proj", "ticket", 21)
engine.run_flow(flow, Event("resume"), stages, lambda f: f)
h.test_result("after the hold is lifted, resume runs the stage", calls[:1] == ["plan"], str(calls))
h.test_result("the stage still sees the recorded answers", bool(seen) and seen[0] == before)

h.summarize_and_exit()
