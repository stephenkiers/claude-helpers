#!/usr/bin/env python3
"""Tests for scripts/flow3/driver.py: stage_done flags for tickets that have human steps."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = temp_dir(prefix="flow3-test-")
os.environ["FLOW3_HOME"] = _TMP

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import driver  # noqa: E402
from scripts.flow3.types import Action, Event, FlowState  # noqa: E402

h = Harness("flow3 driver: human steps")
RC = "python3 -m scripts.flow3 resume r 1"

PLAN = ("plan", "running", Action("run_stage", stage="plan"))
MERGED = ("done", "done", Action("finish"))
GATE = ("merge_gate", "merge_gate", Action("merge_gate"))

# (name, stage, info, expected stage (None: not checked), expected status, expected action)
CASES = [
    ("worktree steps_only -> done", "worktree", {"steps_only": True}, None, "done", Action("finish")),
    ("worktree without flags -> plan", "worktree", {}, *PLAN),
    ("worktree steps_only false -> plan", "worktree", {"steps_only": False}, *PLAN),
    ("merge human_steps -> merge gate", "merge", {"human_steps": True}, *GATE),
    ("merge without flags -> done", "merge", {}, *MERGED),
    ("merge human_steps false -> done", "merge", {"human_steps": False}, *MERGED),
]

for name, stage, info, want_stage, want_status, want_action in CASES:
    state = FlowState(stage=stage, status="running")
    new, act = driver.step(state, Event("stage_done", stage=stage, info=info), RC)
    ok = (new.status == want_status and act == want_action
          and (want_stage is None or new.stage == want_stage))
    h.test_result(name, ok, f"got {new} {act}")

h.summarize_and_exit()
