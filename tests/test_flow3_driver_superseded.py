#!/usr/bin/env python3
"""Tests for scripts/flow3/driver.py: the closing events (superseded, merged_elsewhere) end a flow."""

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
from scripts.flow3 import types as flow3_types  # noqa: E402
from scripts.flow3.types import Action, Event, FlowState, make_stop  # noqa: E402

h = Harness("flow3 driver: superseded")
RC = "python3 -m scripts.flow3 resume r 1"
CLOSING = getattr(flow3_types, "CLOSING_EVENT_KINDS", frozenset())


def S(stage: str, status: str, **kw: object) -> FlowState:
    return replace(FlowState(), stage=stage, status=status, **kw)  # type: ignore[arg-type]


def check(name: str, state: FlowState, kind: str, expected: FlowState) -> None:
    before = copy.deepcopy(state)
    try:
        new, act = driver.step(state, Event(kind), RC)
    except Exception as exc:  # noqa: BLE001
        h.test_result(name, False, repr(exc))
        return
    ok = new == expected and act == Action("finish") and state == before
    h.test_result(name, ok, f"got {new} {act}")


# Without this, a missing or empty set would make the loop below pass by running nothing.
h.test_result("superseded is a closing event", "superseded" in CLOSING, f"got {sorted(CLOSING)}")

OPEN_STATES = (
    S("worktree", "running"),
    S("plan", "stopped", stop=make_stop("human", "taken over by hand", "plan", RC)),
    S("review", "waiting_human", review_round=1, sendbacks=1),
    S("merge_gate", "merge_gate", review_round=1),
)

for kind in sorted(CLOSING):
    for state in OPEN_STATES:
        check(f"{kind} at ({state.stage}, {state.status}) -> done, stop cleared, counts kept",
              state, kind, replace(state, stage="done", status="done", stop=None))

done_state = S("done", "done", review_round=1)
check("superseded on a done flow leaves it unchanged", done_state, "superseded", done_state)

# 'finish' is terminal but not closing: the driver must not accept it as an event.
h.test_result("finish is not a closing event", bool(CLOSING) and "finish" not in CLOSING, f"got {sorted(CLOSING)}")
try:
    got = driver.step(S("plan", "running"), Event("finish"), RC)
except ValueError:
    h.test_result("finish event on a running plan raises ValueError", True, "")
else:
    h.test_result("finish event on a running plan raises ValueError", False, f"got {got}")

h.summarize_and_exit()
