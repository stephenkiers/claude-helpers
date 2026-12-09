#!/usr/bin/env python3
"""
gate_slot takes one check-queue turn with the gate priority per run, and its wait line says who it is behind.
The scratch caller (_verify_base_in_scratch) runs scratch_setup, gate_setup and every step inside one slot.

The check queue's slot() is replaced on merge_queue's own reference to the check_queue module, so the
test proves the real call path reached it. run_step is replaced so nothing is executed.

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
from workflow.merge_queue import MergeQueueConfig, Step, StepOutcome, VerifyBaseOutcome, _verify_base_in_scratch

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


# --- through the production caller (_verify_base_in_scratch): priority, label, held env, wait line ---
HELD = {merge_queue.check_queue.HELD_ENV: "held-key"}


@contextlib.contextmanager
def fake_slot_holding(*args, **kwargs):
    """fake_slot, but yield a held turn so the test can see the held env reach the step."""
    with fake_slot(*args, **kwargs):
        yield dict(HELD)


run_step = MagicMock(return_value=StepOutcome(success=True))
append_log = MagicMock()
stderr = io.StringIO()

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    scratch, state, main = root / "scratch", root / "state", root / "main"
    (scratch / ".git").mkdir(parents=True)
    (state / "logs").mkdir(parents=True)
    main.mkdir()
    with patch.object(merge_queue.check_queue, "slot", fake_slot_holding), \
            patch.object(merge_queue, "run_step", run_step), \
            patch.object(merge_queue, "append_queue_log", append_log), \
            patch.object(merge_queue, "get_scratch_dir", return_value=scratch), \
            patch.object(merge_queue, "ensure_state_dir", return_value=state), \
            patch.object(merge_queue.Runner, "run_git", return_value="dummy_sha\n"), \
            patch.object(merge_queue, "effective_gate_timeout", return_value=60), \
            contextlib.redirect_stderr(stderr):
        caller_outcome = _verify_base_in_scratch(
            "dummy_sha", MergeQueueConfig(base="main", steps=[Step(cmd="true")]), main_worktree=main)

h.test_result("the production caller still runs the step after the turn",
              run_step.call_count == 1 and caller_outcome == VerifyBaseOutcome.VERIFIED,
              f"calls={run_step.call_count} outcome={caller_outcome}")
step_env = run_step.call_args.kwargs.get("env") or {} if run_step.call_args else {}
h.test_result("the step runs with the held check-queue env",
              step_env.get(merge_queue.check_queue.HELD_ENV) == "held-key", repr(step_env.get(merge_queue.check_queue.HELD_ENV)))

h.test_result("gate_slot called check_queue.slot once", len(calls) == 1, repr(calls))
priority = calls[0].get("priority") if calls else None
h.test_result("gate_slot asks for the gate priority",
              priority == merge_queue.check_queue.PRIORITY_GATE == 1, repr(priority))
h.test_result("gate_slot asks for the merge-gate label",
              calls[0].get("label") == "merge-gate" if calls else False, repr(calls))

line = next((ln for ln in stderr.getvalue().splitlines() if ln.startswith("merge gate:")), "")
h.test_result("the merge-gate wait line carries the position and limit",
              "waiting for a check-queue turn, position 1 (limit 1)" in line, repr(stderr.getvalue()))
h.test_result("the merge-gate wait line says who it is behind and where",
              "behind holder-label in wt-holder" in line, repr(line))


# --- the scratch caller takes the slot once and runs every step inside it ---
inside = False
slot_entries = []
recorded = []


@contextlib.contextmanager
def counting_slot(cwd):
    """Stand in for gate_slot: count entries and expose 'inside' while the with-block runs."""
    global inside
    slot_entries.append(cwd)
    inside = True
    try:
        yield {}
    finally:
        inside = False


def recording_run_step(cmd, cwd, log_path, timeout_secs=None, lock_fd_to_inherit=None, env=None):
    recorded.append((cmd, inside))
    return StepOutcome(success=True)


with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp).resolve()
    scratch, state, main = root / "scratch", root / "state", root / "main"
    (scratch / ".git").mkdir(parents=True)
    (state / "logs").mkdir(parents=True)
    main.mkdir()
    config = MergeQueueConfig(
        base="main",
        scratch_setup=["scratch-setup-cmd"],
        gate_setup=["gate-setup-cmd"],
        steps=[Step(cmd="step-one-cmd"), Step(cmd="step-two-cmd")],
    )
    with patch.object(merge_queue, "gate_slot", counting_slot), \
            patch.object(merge_queue, "run_step", side_effect=recording_run_step), \
            patch.object(merge_queue, "get_scratch_dir", return_value=scratch), \
            patch.object(merge_queue, "ensure_state_dir", return_value=state), \
            patch.object(merge_queue.Runner, "run_git", return_value="dummy_sha\n"), \
            patch.object(merge_queue, "effective_gate_timeout", return_value=60):
        scratch_outcome = _verify_base_in_scratch("dummy_sha", config, main_worktree=main)

cmds = [c for c, _ in recorded]
h.test_result("scratch caller verifies the base", scratch_outcome == VerifyBaseOutcome.VERIFIED,
              f"outcome={scratch_outcome}")
h.test_result("scratch caller takes the check-queue slot exactly once",
              len(slot_entries) == 1, f"entries={len(slot_entries)}")
h.test_result("scratch caller runs every step inside the slot",
              len(recorded) == 4 and all(flag for _, flag in recorded), repr(recorded))
h.test_result("scratch caller runs scratch_setup, gate_setup and every step",
              cmds == ["scratch-setup-cmd", "gate-setup-cmd", "step-one-cmd", "step-two-cmd"], repr(cmds))

h.summarize_and_exit()
