#!/usr/bin/env python3
"""
gate_slot takes one check-queue turn with the gate priority per run, and its wait line says who it is behind.

The check queue's slot() is replaced on merge_queue's own reference to the check_queue module, so the
test proves the real call path reached it. run_step is replaced so nothing is executed. The slot wraps
the whole run (setup plus steps), so steps run inside one slot and the slot is taken once.

Run with: python3 tests/test_merge_queue_gate_slot.py
"""

import contextlib
import inspect
import io
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from _test_harness import Harness
from workflow import merge_queue
from workflow.merge_queue import StepOutcome, gate_slot

h = Harness("MERGE QUEUE GATE SLOT")

real_slot = inspect.signature(merge_queue.check_queue.slot)
calls = []


@contextlib.contextmanager
def fake_slot(*args, **kwargs):
    """Record the call, report one wait behind a running holder, and yield 'no turn held'."""
    bound = real_slot.bind(*args, **kwargs)
    bound.apply_defaults()
    calls.append(dict(bound.arguments))
    on_wait = bound.arguments.get("on_wait")
    if on_wait is not None:
        ahead = [merge_queue.check_queue.Ahead(label="holder-label", cwd="/somewhere/wt-holder")]
        on_wait(1, 1, ahead)
    yield {}


run_step = MagicMock(return_value=StepOutcome(success=True))
append_log = MagicMock()
stderr = io.StringIO()

with tempfile.TemporaryDirectory() as tmp:
    work = Path(tmp) / "wt"
    work.mkdir()
    with patch.object(merge_queue.check_queue, "slot", fake_slot), \
            patch.object(merge_queue, "run_step", run_step), \
            patch.object(merge_queue, "append_queue_log", append_log), \
            contextlib.redirect_stderr(stderr):
        with gate_slot(work) as held_env:
            # Two steps inside one slot: the slot is taken once for the whole run, not once per step.
            step_one = run_step("true", work, Path(tmp) / "one.log", timeout_secs=30)
            step_two = run_step("true", work, Path(tmp) / "two.log", timeout_secs=30)

h.test_result("gate_slot called check_queue.slot once for the whole run", len(calls) == 1, repr(calls))
priority = calls[0].get("priority") if calls else None
h.test_result("gate_slot asks for the gate priority",
              priority == merge_queue.check_queue.PRIORITY_GATE == 1, repr(priority))
h.test_result("gate_slot asks for the merge-gate label",
              calls[0].get("label") == "merge-gate" if calls else False, repr(calls))
h.test_result("gate_slot yields the held check-queue env", held_env == {}, repr(held_env))
h.test_result("steps inside the slot still run", run_step.call_count == 2
              and step_one.success and step_two.success, repr(run_step.call_count))

line = next((ln for ln in stderr.getvalue().splitlines() if ln.startswith("merge gate:")), "")
h.test_result("the merge-gate wait line carries the position and limit",
              "waiting for a check-queue turn, position 1 (limit 1)" in line, repr(stderr.getvalue()))
h.test_result("the merge-gate wait line says who it is behind and where",
              "behind holder-label in wt-holder" in line, repr(line))

h.summarize_and_exit()
