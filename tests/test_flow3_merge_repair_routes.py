#!/usr/bin/env python3
"""Tests for scripts/flow3/driver.py: the routes into and out of the merge_repair stage (#1509).

Run with: python3 tests/test_flow3_merge_repair_routes.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = temp_dir(prefix="flow3-test-")
os.environ["FLOW3_HOME"] = _TMP

from _test_harness import Harness  # noqa: E402

from dataclasses import replace  # noqa: E402

from scripts.flow3 import driver  # noqa: E402
from scripts.flow3.types import Event, FlowState  # noqa: E402

h = Harness("flow3 merge repair routes")
RC = "python3 -m scripts.flow3 resume r 1"

# (name, from stage, stage_done info, expected stage, expected status, expected action)
ROUTES = (
    ("merge with repair -> merge_repair", "merge", {"repair": True}, "merge_repair", "running", "run_stage"),
    ("merge_repair merged -> merge", "merge_repair", {"merged": True}, "merge", "running", "run_stage"),
    ("merge_repair again -> merge_repair", "merge_repair", {"again": True}, "merge_repair", "running", "run_stage"),
    ("merge_repair with nothing -> merge gate", "merge_repair", {}, "merge_gate", "merge_gate", "merge_gate"),
)

for name, start, info, stage, status, action in ROUTES:
    state = replace(FlowState(), stage=start, status="running", review_round=2, sendbacks=1)
    try:
        new, act = driver.step(state, Event("stage_done", stage=start, info=dict(info)), RC)
    except Exception as exc:  # noqa: BLE001
        h.test_result(name, False, repr(exc))
        continue
    ok = (new.stage, new.status, act.kind) == (stage, status, action)
    if action == "run_stage":
        ok = ok and act.stage == stage
    # A repair is not a review round or a send-back.
    ok = ok and (new.review_round, new.sendbacks) == (2, 1)
    h.test_result(name, ok, f"got {new} {act}")

h.summarize_and_exit()
