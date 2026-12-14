#!/usr/bin/env python3
"""A pinned resume after a dead driver names the dead driver's last event, not its own driver_start."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = temp_dir(prefix="flow3-dead-last-")
os.environ["FLOW3_HOME"] = _TMP

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import engine  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, StageResult  # noqa: E402

h = Harness("flow3 engine dead driver last event")
ROOT = Path(_TMP) / "proj"
STAGES: Dict[str, Any] = {name: (lambda c: StageResult("done")) for name in
                          ("worktree", "plan", "spec_tests", "implement", "review", "fix", "ship", "merge")}

# What the dead driver wrote, oldest first. Its last row is what driver_died must name. The timestamps are in the
# past so that they cannot coincide with the resuming driver's own driver_start.
OLD_START = {"ts": "2020-01-01T00:00:00+00:00", "kind": "driver_start", "code_head": "a" * 40, "failed_imports": []}
OLD_STAGE = {"ts": "2020-01-01T00:05:00+00:00", "kind": "stage_start", "stage": "implement"}

for issue, label, rows in ((1, "died in a stage", [OLD_START, OLD_STAGE]),
                           (2, "died right after its own driver_start", [OLD_START])):
    flow = FlowDir.create("proj", issue, "Dead driver", ROOT)
    flow.set_flow_state(FlowState(stage="implement", status="running"))
    with (flow.path / "events.jsonl").open("a") as out:
        out.writelines(json.dumps(row) + "\n" for row in rows)

    engine.run_flow(flow, Event("resume"), STAGES, lambda f: f, pin=True)

    events = flow.events()
    kinds = [e["kind"] for e in events]
    died = [e for e in events if e["kind"] == "driver_died"]
    starts = [i for i, e in enumerate(events) if e["kind"] == "driver_start"]
    h.test_result("%s: the resume writes its own driver_start before one driver_died" % label,
                  len(died) == 1 and len(starts) == 2 and starts[-1] < kinds.index("driver_died"), str(kinds))
    h.test_result("%s: driver_died names the dead driver's last event and time" % label,
                  len(died) == 1 and died[0]["last_event"] == rows[-1]["kind"] and died[0]["last_ts"] == rows[-1]["ts"],
                  str(died))

h.summarize_and_exit()
