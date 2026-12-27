#!/usr/bin/env python3
"""Tests for the engine on a flow that waits on human steps: a step finished while the flow is parking, and a
resume while steps are still open. The stages are fakes; the worktree one uses the real steps gate."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = temp_dir(prefix="flow3-engine-steps-")
os.environ["FLOW3_HOME"] = _TMP

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import engine, human_steps as hs  # noqa: E402
from scripts.flow3.provider import Issue  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, StageResult  # noqa: E402

h = Harness("flow3 engine: human steps")
NOW = "2026-12-26T10:00:00+00:00"


def new_flow(number: int, *texts: str) -> FlowDir:
    flow = FlowDir.create("proj", number, "Errand ticket", Path(_TMP) / "proj")
    body = "Wire up payments.\n\n## Human steps\n" + "".join("- [ ] %s\n" % t for t in texts)
    hs.sync(flow, Issue(number=number, title="Errand ticket", body=body, state="open", depends_on=()))
    return flow


def stages(calls: List[str], on_park: Callable[[FlowDir], None]) -> Dict[str, Any]:
    """`worktree` waits while the steps gate blocks; `on_park` runs after the gate blocked and before the stage
    returns. `plan` only records that it ran, and parks to end the run."""
    def worktree(flow: FlowDir) -> StageResult:
        calls.append("worktree")
        if hs.enter_gate(flow, "before_build"):
            on_park(flow)
            return StageResult("needs_human")
        return StageResult("done")

    def plan(flow: FlowDir) -> StageResult:
        calls.append("plan")
        return StageResult("needs_human")

    return {"worktree": worktree, "plan": plan}


def test_last_step_done_while_parking() -> None:
    flow = new_flow(1, "Create the cloud project")

    def finish_in_the_gap(f: FlowDir) -> None:
        hs.complete(f, hs.load(f).steps[0].id, None, now=NOW)

    calls: List[str] = []
    engine.run_flow(flow, Event("start"), stages(calls, finish_in_the_gap), lambda f: f)
    state = flow.flow_state()
    h.test_result("T19 a last step done while parking carries on to the plan",
                  "plan" in calls and state.stage == "plan", "%s %s" % (calls, state))


def test_resume_with_open_steps() -> None:
    flow = new_flow(2, "Create the cloud project", "Register the domain", "Sign the form")
    signed = hs.load(flow).steps[2]
    hs.complete(flow, signed.id, None, now=NOW)
    calls: List[str] = []
    fakes = stages(calls, lambda f: None)
    engine.run_flow(flow, Event("start"), fakes, lambda f: f)
    h.test_result("T19 open steps park the flow",
                  calls == ["worktree"] and flow.flow_state().status == "waiting_human", str(calls))

    calls.clear()
    try:
        engine.run_flow(flow, Event("resume"), fakes, lambda f: f)
        message = ""
    except engine.ResumeRefused as exc:
        message = str(exc)
    open_steps = [s for s in hs.load(flow).steps if s.status == "open"]
    h.test_result("T19 resume with open steps refuses and names each open one",
                  len(open_steps) == 2 and all(s.text in message or s.id in message for s in open_steps), message)
    h.test_result("T19 the refusal does not name the finished step",
                  bool(message) and signed.text not in message and signed.id not in message, message)
    h.test_result("T19 the refused resume runs no stage and leaves the flow waiting",
                  calls == [] and flow.flow_state().status == "waiting_human", str(calls))


def test_resume_commit_on_ready_park() -> None:
    flow = new_flow(3, "Create the cloud project")
    calls: List[str] = []
    fakes = stages(calls, lambda f: None)
    engine.run_flow(flow, Event("start"), fakes, lambda f: f)
    hs.complete(flow, hs.load(flow).steps[0].id, None, now=NOW)
    calls.clear()
    try:
        engine.run_flow(flow, Event("resume", commit=True), fakes, lambda f: f)
        message = ""
    except engine.ResumeRefused as exc:
        message = str(exc)
    h.test_result("F18 a resume with --commit on a parked flow with all steps done is refused, not made plain",
                  bool(message) and calls == [] and flow.flow_state().status == "waiting_human",
                  "%s %s" % (message, calls))
    engine.run_flow(flow, Event("resume"), fakes, lambda f: f)
    h.test_result("F18 a plain resume on the same flow still carries on", "plan" in calls, str(calls))


def test_step_done_after_the_park_check() -> None:
    flow = new_flow(4, "Create the cloud project")
    calls: List[str] = []
    fakes = stages(calls, lambda f: None)
    real = engine._run_flow
    runs: List[str] = []

    def late_done(f: FlowDir, *a: Any, **k: Any) -> Any:
        """The run ends parked, then the step is finished before the run lock is let go (the lost wakeup)."""
        action = real(f, *a, **k)
        if not runs:
            hs.complete(f, hs.load(f).steps[0].id, None, now=NOW)
        runs.append(action.kind)
        return action

    engine._run_flow = late_done  # type: ignore[assignment]
    try:
        engine.run_flow(flow, Event("start"), fakes, lambda f: f)
    finally:
        engine._run_flow = real  # type: ignore[assignment]
    h.test_result("F49 a step finished after the park-time check still wakes the flow",
                  "plan" in calls and flow.flow_state().stage == "plan", "%s %s" % (calls, flow.flow_state()))


for scenario in (test_last_step_done_while_parking, test_resume_with_open_steps, test_resume_commit_on_ready_park,
                 test_step_done_after_the_park_check):
    try:
        scenario()
    except Exception as exc:  # report a crash as a failure and still run the other scenario
        h.test_result(scenario.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
