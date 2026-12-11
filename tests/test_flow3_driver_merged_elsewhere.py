#!/usr/bin/env python3
"""Tests for scripts/flow3/driver.py: the merged_elsewhere event closes a flow merged outside flow3."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = temp_dir(prefix="flow3-test-")
os.environ["FLOW3_HOME"] = _TMP

from _test_harness import Harness  # noqa: E402

import copy  # noqa: E402
from dataclasses import replace  # noqa: E402

from scripts.flow3 import driver  # noqa: E402
from scripts.flow3.types import Action, Event, FlowState, make_stop  # noqa: E402

h = Harness("flow3 driver: merged_elsewhere")
RC = "python3 -m scripts.flow3 resume r 1"


def S(stage: str, status: str, **kw: object) -> FlowState:
    return replace(FlowState(), stage=stage, status=status, **kw)  # type: ignore[arg-type]


def check(name: str, state: FlowState, expected: FlowState) -> None:
    before = copy.deepcopy(state)
    try:
        new, act = driver.step(state, Event("merged_elsewhere"), RC)
    except Exception as exc:  # noqa: BLE001
        h.test_result(name, False, repr(exc))
        return
    ok = new == expected and act == Action("finish") and state == before
    h.test_result(name, ok, f"got {new} {act}")


def closes(name: str, state: FlowState) -> None:
    check(name, state, replace(state, stage="done", status="done", stop=None))


closes("running at the first stage -> done", S("worktree", "running"))
closes("running mid-flow -> done, counts kept", S("fix", "running", review_round=2, sendbacks=1))
closes("waiting_human -> done", S("plan", "waiting_human"))
closes("merge_gate -> done", S("merge_gate", "merge_gate", review_round=1))
closes("stopped -> done with stop cleared",
       S("implement", "stopped", stop=make_stop("human", "taken over by hand", "implement", RC)))
closes("stopped at the merge gate -> done with stop cleared",
       S("merge_gate", "stopped", stop=make_stop("human", "merged by hand", "merge_gate", RC)))

done_state = S("done", "done", review_round=1)
check("done stays unchanged", done_state, done_state)

h.summarize_and_exit()
