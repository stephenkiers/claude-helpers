"""
The flow state machine: one pure function (state, event) -> (state, action).

No I/O, no clock, no mutation of its inputs. `resume_command` is only copied into a StopInfo.
"""

import dataclasses
from typing import Optional, Tuple

from scripts.flow3.config import MAX_REVIEW_ROUNDS
from scripts.flow3.types import CLOSING_EVENT_KINDS, Action, Event, FlowState, make_stop

LOOP_EXTRA_ROUNDS = 2  # review rounds past the cap before a never-finishing fix loop is stopped (#1187)

# Stages whose completion simply moves to the next stage.
_NEXT = {
    "worktree": "plan",
    "plan": "spec_tests",
    "spec_tests": "implement",
    "implement": "review",
    "fix": "review",
}


def _bad(state: FlowState, event: Event) -> ValueError:
    return ValueError(
        f"invalid event {event.kind!r} in stage {state.stage!r} with status {state.status!r}")


def _run(state: FlowState, stage: str, review_round: Optional[int] = None,
         sendbacks: Optional[int] = None) -> Tuple[FlowState, Action]:
    """Move to `stage` as running, with any stop cleared; round and send-back counts only when given."""
    new = FlowState(
        stage=stage, status="running",
        review_round=state.review_round if review_round is None else review_round,
        sendbacks=state.sendbacks if sendbacks is None else sendbacks,
        stop=None,
    )
    return new, Action("run_stage", stage=stage)


def _check_stage(state: FlowState, event: Event) -> None:
    if event.stage != state.stage:
        raise ValueError(
            f"event {event.kind!r} is for stage {event.stage!r} but the flow is at {state.stage!r}")


def step(state: FlowState, event: Event, resume_command: str) -> Tuple[FlowState, Action]:
    """Apply one event. Raises ValueError for a mismatched stage or any pair not in the table.

    merged_elsewhere and superseded are valid in every status; on a done flow both return the state unchanged.
    """
    kind = event.kind

    if state.status == "done":
        return state, Action("finish")

    if kind in CLOSING_EVENT_KINDS:
        # The PR was merged outside flow3, or the issue closed, and the caller has checked it: close the flow from any status.
        return dataclasses.replace(state, stage="done", status="done", stop=None), Action("finish")

    if kind == "start":
        if (state.stage, state.status, state.review_round, state.sendbacks) != ("worktree", "running", 0, 0):
            raise _bad(state, event)
        return _run(state, "worktree")

    if kind == "stage_done":
        _check_stage(state, event)
        if state.status != "running":
            raise _bad(state, event)
        stage = state.stage
        if stage == "fix" and (bool(event.info.get("after_last_review")) or (
                state.sendbacks == 0 and state.review_round >= MAX_REVIEW_ROUNDS)):
            # The fix round after the last review round (the round cap, or the light path's one round, #945)
            # is not reviewed again. A send-back's own fix is reviewed (the fix step reports after_last_review
            # false for it), and the review after it is capped like any other (#1176).
            return _run(state, "ship")
        if stage == "fix" and state.review_round >= MAX_REVIEW_ROUNDS + LOOP_EXTRA_ROUNDS + state.sendbacks:
            # A fix stage that never reports after_last_review would loop review and fix forever (#1187). Past the
            # cap plus a fixed margin (each send-back legitimately adds one review round), stop and hand it to the human; taking over is the escape hatch.
            stop = make_stop("human", f"review and fix are still looping after {state.review_round} review rounds; "
                             "take over by hand", state.stage, resume_command)
            return dataclasses.replace(state, status="stopped", stop=stop), Action("stop", stop=stop)
        if stage == "worktree" and bool(event.info.get("steps_only")):
            # A ticket confirmed as steps-only: no plan, build, worktree or PR. Its steps decide when it is done.
            return dataclasses.replace(state, stage="done", status="done"), Action("finish")
        if stage in _NEXT:
            return _run(state, _NEXT[stage])
        if stage == "review":
            rounds = state.review_round + 1
            fix_needed = bool(event.info.get("fix_needed"))
            if fix_needed:  # reviews are capped, fixing never is (#1176)
                return _run(state, "fix", review_round=rounds)
            return _run(state, "ship", review_round=rounds)
        if stage == "ship":
            new = dataclasses.replace(state, stage="merge_gate", status="merge_gate")
            return new, Action("merge_gate")
        if stage == "merge_repair":
            if event.info.get("merged"):
                # The PR was merged by hand, or the repair left it ready: the merge stage does the post-merge work.
                return _run(state, "merge")
            if event.info.get("again"):
                # One round done and more left: the repair runs again, so holds and shutdowns apply between rounds.
                return _run(state, "merge_repair")
            # Anything else: the branch is green, so the merge gate asks again for the repaired head.
            new = dataclasses.replace(state, stage="merge_gate", status="merge_gate")
            return new, Action("merge_gate")
        if stage == "merge":
            if event.info.get("human_steps"):
                # A step still open before the merge: back to the merge gate, which refuses merge until it is done.
                new = dataclasses.replace(state, stage="merge_gate", status="merge_gate")
                return new, Action("merge_gate")
            if event.info.get("repair"):
                # The full check failed at merge: the repair step works on the branch before the gate asks again.
                return _run(state, "merge_repair")
            if event.info.get("reship"):
                # The branch left the approved commit: ship it again so the merge gate asks about the new head.
                return _run(state, "ship")
            new = dataclasses.replace(state, stage="done", status="done")
            return new, Action("finish")
        raise _bad(state, event)

    if kind == "stage_needs_human":
        _check_stage(state, event)
        if state.status != "running":
            raise _bad(state, event)
        return dataclasses.replace(state, status="waiting_human"), Action("park")

    if kind == "stage_failed":
        _check_stage(state, event)
        if state.status != "running":
            raise _bad(state, event)
        stop = make_stop(event.stop_cls, event.reason, state.stage, resume_command,
                         evidence=event.evidence, tried=list(event.tried), blocked=event.blocked,
                         resets_at=event.resets_at, failing_tests=list(event.failing_tests))
        return dataclasses.replace(state, status="stopped", stop=stop), Action("stop", stop=stop)

    if kind == "answered":
        if state.status != "waiting_human":
            raise _bad(state, event)
        return _run(state, state.stage)

    if kind == "merge_decision":
        if state.status != "merge_gate":
            raise _bad(state, event)
        if event.decision == "merge":
            return _run(state, "merge")
        if event.decision == "send_back":
            return _run(state, "fix", sendbacks=state.sendbacks + 1)
        if event.decision == "finish":
            # "Finish with Sonnet": one fix round over everything still open, then ship, not reviewed (#1176).
            return _run(state, "fix")
        if event.decision == "update":
            return _run(state, "ship")  # ship merges the base in, then the gate asks again
        if event.decision == "stop":
            reason = event.notes.strip() or "stopped by the human at the merge gate"
            stop = make_stop("human", reason, state.stage, resume_command)
            return dataclasses.replace(state, status="stopped", stop=stop), Action("stop", stop=stop)
        raise ValueError(f"unknown merge decision: {event.decision!r}")

    if kind == "resume":
        if event.commit and state.stage == "merge_repair" and state.status in ("stopped", "merge_gate", "running"):
            # A commit made in the repair step: the repair runs again and judges it. Never merge directly; the step
            # reads the PR state itself and finishes a PR that was merged by hand.
            return _run(state, "merge_repair")
        if event.commit and state.stage in ("merge", "merge_gate") and state.status in ("stopped", "merge_gate", "running"):
            # A commit made at the merge stage goes back through ship, whatever the status, and the merge gate asks again.
            # --commit is allowed on stopped, merge_gate and running flows (done and waiting_human are refused by
            # engine.resume_refusal). The engine also sets event.commit for a commit made by hand
            # (engine._moved_since_ship), so the gate never judges a stale head.
            return _run(state, "ship")
        if state.status == "stopped":
            if state.stage == "merge_gate":
                new = dataclasses.replace(state, status="merge_gate", stop=None)
                return new, Action("merge_gate")
            return _run(state, state.stage)
        if state.status == "waiting_human":
            return state, Action("park")
        if state.status == "merge_gate":
            return state, Action("merge_gate")
        if state.status == "running":
            # The process that was running this stage died. Stages are re-enterable: run it again.
            # (engine.run_flow holds a per-flow lock, so this never doubles a live run.)
            return _run(state, state.stage)
        raise _bad(state, event)

    raise _bad(state, event)
