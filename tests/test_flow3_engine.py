#!/usr/bin/env python3
"""Tests for scripts/flow3/engine.py with fake stage functions (no model calls)."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = temp_dir(prefix="flow3-test-")
os.environ["FLOW3_HOME"] = _TMP

from _test_harness import Harness  # noqa: E402

from typing import Any, Dict, List, Tuple  # noqa: E402

from scripts.flow3 import cli, codepin, engine, record, repoconfig  # noqa: E402
from scripts.flow3.config import MAX_REVIEW_ROUNDS  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, FlowStop, StageResult  # noqa: E402

h = Harness("flow3 engine")
ROOT = Path(_TMP) / "proj"
calls: List[str] = []


def ctx(flow: FlowDir) -> Any:
    return flow


MAX_FAKE_CALLS = 40


def make_stages(behaviour: Dict[str, Any]) -> Dict[str, Any]:
    def mk(name: str) -> Any:
        def fn(c: Any) -> StageResult:
            calls.append(name)
            # A fake that breaks a step's contract can make the driver loop forever; fail fast instead of hanging.
            if len(calls) >= MAX_FAKE_CALLS and set(calls[-MAX_FAKE_CALLS:]) <= {"review", "fix"}:
                raise AssertionError(f"driver loop: {MAX_FAKE_CALLS} review/fix calls in a row, last {calls[-6:]}")
            b = behaviour.get(name)
            if callable(b):
                return b(c)  # type: ignore[no-any-return]
            return StageResult("done")
        return fn
    return {s: mk(s) for s in ("worktree", "plan", "spec_tests", "implement", "review", "fix", "ship", "merge")}


# 1. Full run: park -> answered -> merge_gate -> merge_decision -> finish
flow = FlowDir.create("proj", 1, "Full run", ROOT)
plan_runs = {"n": 0}


def plan(c: Any) -> StageResult:
    plan_runs["n"] += 1
    return StageResult("needs_human") if plan_runs["n"] == 1 else StageResult("done")


stages = make_stages({"plan": plan})
act = engine.run_flow(flow, Event("start"), stages, ctx)
h.test_result("parks at plan", act.kind == "park" and calls == ["worktree", "plan"] and flow.flow_state().status == "waiting_human", str(calls))
act = engine.run_flow(flow, Event("answered"), stages, ctx)
h.test_result("reaches merge_gate", act.kind == "merge_gate" and flow.flow_state().status == "merge_gate"
              and calls == ["worktree", "plan", "plan", "spec_tests", "implement", "review", "ship"], str(calls))
act = engine.run_flow(flow, Event("merge_decision", decision="merge"), stages, ctx)
h.test_result("finishes", act.kind == "finish" and flow.flow_state().status == "done" and calls[-1] == "merge")
kinds = [e["kind"] for e in flow.events()]
h.test_result("events: start/end, park, merge_gate, finish",
              kinds.count("stage_start") == kinds.count("stage_end") == 8 and "park" in kinds and "merge_gate" in kinds and "finish" in kinds, str(kinds))
ends = [e for e in flow.events() if e["kind"] == "stage_end"]
h.test_result("stage_end carries outcome", ends[1]["stage"] == "plan" and ends[1]["outcome"] == "needs_human" and ends[-1]["outcome"] == "done")
j = (flow.path / "journal.md").read_text()
h.test_result("journal entries", "Parked" in j and "merge gate" in j and "finished" in j)

# 2. Review/fix loop order, cap of two reviews (#1117)
calls.clear()
flow = FlowDir.create("proj", 2, "Loop", ROOT)
# Like the real fix step, the fake reports after_last_review once it fixed a review past the cap; a send-back's
# own fix (still at the cap) is reviewed again (#1176). Without it a send-back would loop review and fix forever.
stages = make_stages({"review": lambda c: StageResult("done", {"fix_needed": True}),
                      "fix": lambda c: StageResult("done", {
                          "after_last_review": c.flow_state().review_round > MAX_REVIEW_ROUNDS})})
act = engine.run_flow(flow, Event("start"), stages, ctx)
h.test_result("two reviews, a last fix, then ship", calls == ["worktree", "plan", "spec_tests", "implement", "review", "fix", "review", "fix", "ship"]
              and act.kind == "merge_gate", str(calls))
# send back: fix, one more review, the fix it asks for (fixing is never capped, #1176), ship
calls.clear()
act = engine.run_flow(flow, Event("merge_decision", decision="send_back"), stages, ctx)
h.test_result("send_back: fix, review, fix, ship", calls == ["fix", "review", "fix", "ship"] and act.kind == "merge_gate" and flow.flow_state().sendbacks == 1, str(calls))
act = engine.run_flow(flow, Event("merge_decision", decision="stop", notes="hold"), stages, ctx)
stop = record.read_stop(flow)
h.test_result("gate stop writes stop.json", act.kind == "stop" and stop is not None and stop["cls"] == "human" and stop["reason"] == "hold")

# 3. FlowStop -> stop.json -> resume reruns same stage
calls.clear()
flow = FlowDir.create("proj", 3, "Stopper", ROOT)
attempts = {"n": 0}


def impl(c: Any) -> StageResult:
    attempts["n"] += 1
    if attempts["n"] == 1:
        raise FlowStop("check", "lint is red", evidence="checks/001.log", tried=["fixer once", "fixer twice"])
    return StageResult("done")


stages = make_stages({"implement": impl})
act = engine.run_flow(flow, Event("start"), stages, ctx)
stop = record.read_stop(flow)
h.test_result("stop action", act.kind == "stop" and flow.flow_state().status == "stopped" and flow.flow_state().stage == "implement")
h.test_result("stop.json contents", stop is not None and stop["cls"] == "check" and stop["reason"] == "lint is red"
              and stop["evidence"] == "checks/001.log" and stop["tried"] == ["fixer once", "fixer twice"]
              and stop["resume_command"] == "python3 -m scripts.flow3 resume proj 3" and stop["stage"] == "implement", str(stop))
h.test_result("stop event and journal", any(e["kind"] == "stop" for e in flow.events()) and "lint is red" in (flow.path / "journal.md").read_text())
before = list(calls)
act = engine.run_flow(flow, Event("resume"), stages, ctx)
h.test_result("resume reruns implement and clears stop", record.read_stop(flow) is None and calls[len(before):][0] == "implement"
              and act.kind == "merge_gate", str(calls))

# 4. Unexpected exception -> runner stop with traceback file
flow = FlowDir.create("proj", 4, "Crasher", ROOT)


def boom(c: Any) -> StageResult:
    raise KeyError("missing")


act = engine.run_flow(flow, Event("start"), make_stages({"plan": boom}), ctx)
stop = record.read_stop(flow)
h.test_result("exception becomes runner stop", act.kind == "stop" and stop is not None and stop["cls"] == "runner"
              and stop["reason"].startswith("KeyError") and stop["stage"] == "plan", str(stop))
ev = Path(stop["evidence"]) if stop and stop["evidence"] else None
h.test_result("traceback file", ev is not None and ev.exists() and ev.parent.name == "errors" and ev.name.startswith("plan-")
              and "Traceback" in ev.read_text() and "boom" in ev.read_text())

# 5. Missing stage
flow = FlowDir.create("proj", 5, "Missing", ROOT)
stages = make_stages({})
del stages["plan"]
act = engine.run_flow(flow, Event("start"), stages, ctx)
stop = record.read_stop(flow)
h.test_result("missing stage -> runner stop", act.kind == "stop" and stop is not None and stop["cls"] == "runner" and "plan" in stop["reason"])

# 6. Invalid event propagates and leaves state alone
flow = FlowDir.create("proj", 6, "Invalid", ROOT)
try:
    engine.run_flow(flow, Event("answered"), make_stages({}), ctx)
    raised = False
except ValueError:
    raised = True
h.test_result("invalid event raises, state unchanged", raised and flow.flow_state().stage == "worktree" and flow.flow_state().status == "running")

# 7. resume_command, cli
h.test_result("resume_command", engine.resume_command(flow) == "python3 -m scripts.flow3 resume proj 6")
ROOT.mkdir(parents=True, exist_ok=True)
_REAL_DOCTOR_PASSED = repoconfig.doctor_passed  # restored before the summary
repoconfig.doctor_passed = lambda root: True  # type: ignore[assignment]  # the cli gate; doctor has its own tests
rc = cli.main(["start", "9", "--repo-root", str(ROOT), "--title", "From cli"], stages=make_stages({}), build_ctx=ctx)
h.test_result("cli start reaches gate, exit 0", rc == 0)
rc = cli.main(["start", "9", "--repo-root", str(ROOT)], stages=make_stages({}), build_ctx=ctx)
h.test_result("cli start twice is a usage error", rc == 1)
rc = cli.main(["start", "10", "--repo-root", str(ROOT), "--title", "Stops"], stages=make_stages({"plan": boom}), build_ctx=ctx)
h.test_result("cli stop exits 2", rc == 2)
h.test_result("cli bad usage exits 1", cli.main(["bogus"]) == 1 and cli.main([]) == 1)
h.test_result("cli resume unknown flow", cli.main(["resume", "proj", "999"]) == 1)
h.test_result("cli status/stop-screen/why", cli.main(["status", "--repo", "proj"]) == 0 and cli.main(["stop-screen", "10", "--repo", "proj"]) == 0
              and cli.main(["why", "10", "nothing", "--repo", "proj"]) == 0)
rc = cli.main(["resume", "proj", "10"], stages=make_stages({}), build_ctx=ctx)
h.test_result("cli resume completes", rc == 0 and record.read_stop(FlowDir.find("proj", 10)) is None)  # type: ignore[arg-type]
repoconfig.doctor_passed = _REAL_DOCTOR_PASSED

# 8. Git-backed resumes. Real repositories, fake stages. The merge stage is faked; the engine records the head
# after each merge-stage run, so the fake's own commits count as the flow's own.


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


def _commit(path: Path, text: str) -> str:
    (path / "f.txt").write_text(text + "\n")
    _git(path, "add", "f.txt")
    _git(path, "commit", "-q", "-m", text)
    return _git(path, "rev-parse", "HEAD")


def _repo(path: Path, branch: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "test@example.invalid")
    _git(path, "config", "user.name", "test")
    _commit(path, "first")
    _git(path, "checkout", "-q", "-b", branch)


def _flow_of(c: Any) -> FlowDir:
    return c if isinstance(c, FlowDir) else c.flow


def _ship_here(c: Any) -> StageResult:
    f = _flow_of(c)
    f.set_data("ship", {"head": _git(Path(str(f.get("worktree"))), "rev-parse", "HEAD"), "pr": 5})
    return StageResult("done")


def _hold_line(f: FlowDir) -> None:
    """What mergegate does once the stage has judged its tree: it records the commit it pushed as `judged` in the
    merge run. The engine records the merge head only when that commit is still the branch's HEAD."""
    head = _git(Path(str(f.get("worktree"))), "rev-parse", "HEAD")
    f.set_data("merge_run", {**(f.data("merge_run") or {}), "judged": head})


def _base_sync_then_stop(c: Any) -> StageResult:
    """The merge stage syncs base (a commit it makes itself), judges and pushes it, then stops."""
    f = _flow_of(c)
    _commit(Path(str(f.get("worktree"))), "base merged")
    _hold_line(f)
    raise FlowStop("merge-contended", "another merge held the merge line", tried=["waited"])


def _merged_unconfirmed(c: Any) -> StageResult:
    """The base sync and a fix commit the merge stage made, then `_confirm_merged` stops: the PR is merged."""
    f = _flow_of(c)
    wt = Path(str(f.get("worktree")))
    _commit(wt, "base merged")
    _commit(wt, "fix before confirm")
    _hold_line(f)
    raise FlowStop("merge", "the provider does not report PR #5 as merged; it said open")


def _first_then_done(first: Any) -> Any:
    n = {"n": 0}

    def fn(c: Any) -> StageResult:
        n["n"] += 1
        return first(c) if n["n"] == 1 else StageResult("done")
    return fn


MERGED = SimpleNamespace(pr_state=lambda number: "merged")
OPEN = SimpleNamespace(pr_state=lambda number: "open")


def _merge_stop(issue: int, first: Any, build: Any) -> FlowDir:
    """A flow stopped at the merge stage after `first` ran there, with the worktree on its own branch."""
    flow = FlowDir.create("proj", issue, "Merge stage", ROOT)
    wt = Path(_TMP) / ("wt%d" % issue)
    _repo(wt, "flow-%d" % issue)
    flow.set("worktree", str(wt))
    flow.set("branch", "flow-%d" % issue)
    stages = make_stages({"ship": _ship_here, "merge": _first_then_done(first)})
    engine.run_flow(flow, Event("start"), stages, build)
    act = engine.run_flow(flow, Event("merge_decision", decision="merge"), stages, build)
    h.test_result("merge stage stopped (issue %d)" % issue, act.kind == "stop" and flow.flow_state().stage == "merge")
    return flow


# 8a. A merge-stage stop after a base sync, and a plain resume: merge runs again, nothing goes back to ship.
flow = _merge_stop(31, _base_sync_then_stop, ctx)
before = len(calls)
act = engine.run_flow(flow, Event("resume"), make_stages({"ship": _ship_here}), ctx)
h.test_result("base sync at merge: plain resume reruns merge, not ship",
              calls[before:] == ["merge"] and act.kind == "finish", str(calls[before:]))

# 8b. Merged but unconfirmed, then a hand commit the merge gate never judged: the provider says merged, so the
# resume is refused (a merged PR never reroutes to ship, but its unjudged commit must not be lost). Nothing runs.
flow = _merge_stop(32, _merged_unconfirmed, lambda f: SimpleNamespace(flow=f, provider=MERGED))
_commit(Path(_TMP) / "wt32", "after confirm")
before = len(calls)
refused_msg = None
try:
    engine.run_flow(flow, Event("resume"), make_stages({"ship": _ship_here}),
                    lambda f: SimpleNamespace(flow=f, provider=MERGED))
except engine.ResumeRefused as exc:
    refused_msg = str(exc)
h.test_result("merged PR with a hand commit: resume refused, nothing runs",
              refused_msg is not None and "already merged" in refused_msg and "after confirm" in refused_msg
              and calls[before:] == [], str(refused_msg) + str(calls[before:]))

# #915 (2): following the refusal's own remedy clears it: the saved branch keeps the commit, and the resume finishes.
import re as _re  # noqa: E402
steps = _re.findall(r"^  (git -C .*)$", refused_msg or "", _re.M)
for line in steps:
    subprocess.run(line.replace("<new-branch>", "saved-32").split(), check=True, capture_output=True)
before = len(calls)
act = engine.run_flow(flow, Event("resume"), make_stages({"ship": _ship_here}),
                      lambda f: SimpleNamespace(flow=f, provider=MERGED))
saved = _git(Path(_TMP) / "wt32", "log", "--format=%s", "-1", "saved-32")
h.test_result("#915: following the refusal's remedy clears it; the resume finishes and the commit is kept",
              len(steps) == 2 and calls[before:] == ["merge"] and act.kind == "finish" and saved == "after confirm",
              str((steps, calls[before:], saved)))
h.test_result("#915: the refusal also names merged-elsewhere as the way to close the flow as it is",
              "merged-elsewhere 32" in (refused_msg or ""), str(refused_msg))

# #915 (3): a merge run killed after it judged and pushed its own base sync, before its `finally` recorded the merge
# head. What it leaves on disk: merge_run with its start, reference and judged, and no merge.head.
def _killed(issue: int, provider: Any) -> Tuple[FlowDir, Any]:
    build = lambda f: SimpleNamespace(flow=f, provider=provider)  # noqa: E731
    f = _merge_stop(issue, _base_sync_then_stop, build)
    shipped = str(f.data("ship")["head"])
    f.set_data("merge", {})
    f.set_data("merge_run", {"start": shipped, "reference": shipped,
                             "judged": _git(Path(_TMP) / ("wt%d" % issue), "rev-parse", "HEAD")})
    return f, build


for issue, provider, label in ((47, MERGED, "merged PR"), (48, OPEN, "open PR")):
    flow, build = _killed(issue, provider)
    before = len(calls)
    try:
        act = engine.run_flow(flow, Event("resume"), make_stages({"ship": _ship_here}), build)
        outcome = act.kind
    except engine.ResumeRefused as exc:
        outcome = "refused: %s" % exc
    h.test_result("#915: after a killed merge run (%s), its own base sync is not a hand commit: merge reruns, no "
                  "refusal, no re-ship" % label, calls[before:] == ["merge"] and outcome == "finish",
                  str((calls[before:], outcome)))

# 8b2. Merged but unconfirmed, HEAD still on the commit the merge stage recorded: the merged path reruns merge.
flow = _merge_stop(34, _merged_unconfirmed, lambda f: SimpleNamespace(flow=f, provider=MERGED))
before = len(calls)
act = engine.run_flow(flow, Event("resume"), make_stages({"ship": _ship_here}),
                      lambda f: SimpleNamespace(flow=f, provider=MERGED))
h.test_result("merged PR, no hand commit: resume reaches merge, nothing re-shipped",
              calls[before:] == ["merge"] and act.kind == "finish", str(calls[before:]))

# 8e. A hand commit at the merge gate, then merge, and the merge stage stops before it holds the merge line
# (merge-contended). The stage never judged that commit, so a plain resume goes back through ship.
def _line_timeout(c: Any) -> StageResult:
    raise FlowStop("merge-contended", "another merge held the merge line for 1800 s", tried=["waited"])


flow = FlowDir.create("proj", 38, "Hand commit at gate", ROOT)
wt38 = Path(_TMP) / "wt38"
_repo(wt38, "flow-38")
flow.set("worktree", str(wt38))
flow.set("branch", "flow-38")
stages = make_stages({"ship": _ship_here, "merge": _first_then_done(_line_timeout)})
engine.run_flow(flow, Event("start"), stages, ctx)
_commit(wt38, "hand commit at gate")
act = engine.run_flow(flow, Event("merge_decision", decision="merge"), stages, ctx)
h.test_result("merge stopped (issue 38)", act.kind == "stop" and flow.flow_state().stage == "merge")
before = len(calls)
engine.run_flow(flow, Event("resume"), make_stages({"ship": _ship_here}),
                lambda f: SimpleNamespace(flow=f, provider=OPEN))
h.test_result("hand commit at gate, merge-contended: resume goes to ship",
              calls[before:][:1] == ["ship"], str(calls[before:]))

# 8c. A hand commit after the merge stop, on an open PR: resume goes back through ship.
flow = _merge_stop(33, _base_sync_then_stop, lambda f: SimpleNamespace(flow=f, provider=OPEN))
_commit(Path(_TMP) / "wt33", "hand commit")
before = len(calls)
engine.run_flow(flow, Event("resume"), make_stages({"ship": _ship_here}),
                lambda f: SimpleNamespace(flow=f, provider=OPEN))
h.test_result("hand commit at merge: resume goes to ship", calls[before:][:1] == ["ship"], str(calls[before:]))

# 8d. A clean detached HEAD and a clean wrong branch are refused, and the refusal is recorded as resume_refused.
def _refused(flow: FlowDir) -> Tuple[Any, bool]:
    before = len(calls)
    try:
        engine.run_flow(flow, Event("resume"), make_stages({}), ctx)
    except engine.ResumeRefused as exc:
        return str(exc), len(calls) == before
    return None, len(calls) == before


def _halt(c: Any) -> StageResult:
    raise FlowStop("check", "lint is red", tried=["fixer once"])


def _stopped_off_branch(issue: int) -> FlowDir:
    flow = FlowDir.create("proj", issue, "Off branch", ROOT)
    wt = Path(_TMP) / ("wt%d" % issue)
    _repo(wt, "flow-%d" % issue)
    flow.set("worktree", str(wt))
    flow.set("branch", "flow-%d" % issue)
    engine.run_flow(flow, Event("start"), make_stages({"plan": _halt}), ctx)
    return flow


flow = _stopped_off_branch(35)
_git(Path(_TMP) / "wt35", "checkout", "-q", "--detach")
msg, unchanged = _refused(flow)
h.test_result("clean detached HEAD: resume refused, no stage runs", msg is not None and msg.startswith("resume refused")
              and unchanged and flow.flow_state().status == "stopped", str(msg))
msg, unchanged = _refused(flow)
stop = record.read_stop(flow)
h.test_result("repeated refusal replaces the earlier one on the stop",
              stop is not None and sum(1 for t in stop["tried"] if t.startswith("resume refused")) == 1, str(stop and stop["tried"]))
h.test_result("refusal recorded as resume_refused, not resume_commit",
              any(e.get("stage") == "resume_refused" for e in flow.events()) and not any(e.get("stage") == "resume_commit" for e in flow.events()))

flow = _stopped_off_branch(36)
_git(Path(_TMP) / "wt36", "checkout", "-q", "-b", "other")
msg, unchanged = _refused(flow)
h.test_result("clean wrong branch: resume refused, no stage runs", msg is not None and msg.startswith("resume refused")
              and unchanged, str(msg))

# #915 (1): a merge decision without --expect-head still pins the head the gate showed, so a hand commit made at the
# gate is shipped again and asked about, never merged unseen.
pinned: List[Any] = []
gate = FlowDir.create("proj", 915, "Merge pin", ROOT)
gate.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
gate.set_data("ship", {"head": "a" * 40, "pr": 1})
engine.run_flow(gate, Event("merge_decision", decision="merge"), make_stages(
    {"merge": lambda c: (pinned.append(c.data("merge_expect")), StageResult("done"))[1]}), ctx)
h.test_result("#915: a plain merge decision pins the ship head as the approved head",
              pinned == [{"head": "a" * 40}], str(pinned))
gate = FlowDir.create("proj", 916, "Merge pin recorded", ROOT)
gate.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
gate.set_data("ship", {"head": "a" * 40, "pr": 1})
gate.set_data("merge", {"head": "b" * 40, "ship_head": "a" * 40})
pinned.clear()
engine.run_flow(gate, Event("merge_decision", decision="merge"), make_stages(
    {"merge": lambda c: (pinned.append(c.data("merge_expect")), StageResult("done"))[1]}), ctx)
h.test_result("#915: after an earlier merge run, the recorded merge head is the one pinned",
              pinned == [{"head": "b" * 40}], str(pinned))

# #984: a resume of a flow still marked running (its driver died) records one driver_died event, then runs the stage
dead = FlowDir.create("proj", 984, "Dead driver", ROOT)
dead.set_flow_state(FlowState(stage="implement", status="running"))
dead.event("stage_start", stage="implement")
(dead.path / "driver.log").write_text("starting implement\nKilled: 9\n")
calls.clear()
act = engine.run_flow(dead, Event("resume"), make_stages({}), ctx)
died_rows = [e for e in dead.events() if e["kind"] == "driver_died"]
h.test_result("#984: resuming a running flow records exactly one driver_died event with its last event and log tail",
              len(died_rows) == 1 and died_rows[0]["stage"] == "implement" and died_rows[0]["last_event"] == "stage_start"
              and died_rows[0]["last_ts"] and died_rows[0]["log_tail"] == ["starting implement", "Killed: 9"],
              str(died_rows))
kinds = [e["kind"] for e in dead.events()]
h.test_result("#984: the event comes before the stage is re-run, and the stage then runs",
              calls[:1] == ["implement"] and kinds.index("driver_died") < len(kinds) - 1 - kinds[::-1].index("stage_start")
              and act.kind == "merge_gate", "%s %s" % (calls, kinds))
h.test_result("#984: the death is journaled", "after a dead driver" in (dead.path / "journal.md").read_text())
h.test_result("#984: a resume of a stopped flow records no driver_died",
              not any(e["kind"] == "driver_died" for e in FlowDir.find("proj", 3).events()))  # type: ignore[union-attr]

# 9. A stop from an unexpected error says so when the driver's code was updated during the run (#984 item 4).
# The head read is faked: the first read is the start, the second the one taken at the stop.
real_head = codepin.checkout_head
for number, heads, moved in ((9841, ["aaaaaaaaaaaa1", "bbbbbbbbbbbb2"], True),
                             (9842, ["aaaaaaaaaaaa1", "aaaaaaaaaaaa1"], False)):
    reads = list(heads)
    codepin.checkout_head = lambda: reads.pop(0) if reads else ""
    try:
        pinned = FlowDir.create("proj", number, "Updated checkout", ROOT)
        act = engine.run_flow(pinned, Event("start"), make_stages({"plan": boom}), ctx, pin=True)
    finally:
        codepin.checkout_head = real_head
    stop = record.read_stop(pinned)
    starts = [e for e in pinned.events() if e["kind"] == "driver_start"]
    h.test_result("#984: a pinned run records one driver_start with the start commit (%s)" % number,
                  len(starts) == 1 and starts[0]["code_head"] == heads[0], str(starts))
    note = "driver's code was updated during the run"
    h.test_result("#984: an unexpected error %s the code-update note when the head %s"
                  % (("carries", "moved") if moved else ("has no", "did not move")),
                  act.kind == "stop" and stop is not None and stop["cls"] == "runner" and stop["reason"].startswith("KeyError")
                  and (note in stop["reason"]) == moved and stop["resume_command"].endswith("resume proj %d" % number),
                  str(stop))
reads = ["aaaaaaaaaaaa1", "bbbbbbbbbbbb2"]
codepin.checkout_head = lambda: reads.pop(0) if reads else ""
try:
    pinned = FlowDir.create("proj", 9843, "Updated checkout, FlowStop", ROOT)
    engine.run_flow(pinned, Event("start"), make_stages({"implement": lambda c: (_ for _ in ()).throw(
        FlowStop("check", "lint is red"))}), ctx, pin=True)
finally:
    codepin.checkout_head = real_head
stop = record.read_stop(pinned)
h.test_result("#984: a FlowStop raised on purpose never carries the note",
              stop is not None and stop["reason"] == "lint is red", str(stop))
unpinned = FlowDir.create("proj", 9844, "Not pinned", ROOT)
engine.run_flow(unpinned, Event("start"), make_stages({}), ctx)
h.test_result("#984: an engine run without pin records no driver_start",
              not any(e["kind"] == "driver_start" for e in unpinned.events()))

# r0-3 / r0-24: a refused resume (driver_start, error, driver_start) after a dead driver. The dead driver's last
# real event is stage_start, not the refusal's error or the driver_start rows.
dead_last = FlowDir.create("proj", 9501, "dead driver last", ROOT)
dead_last.set_flow_state(FlowState(stage="implement", status="running"))
dead_rows = [
    {"ts": "2026-01-10T00:00:00+00:00", "kind": "transition", "status": "running"},
    {"ts": "2026-01-10T00:01:00+00:00", "kind": "stage_start", "stage": "implement"},
    {"ts": "2026-01-10T00:02:00+00:00", "kind": "driver_start"},
    {"ts": "2026-01-10T00:02:00+00:00", "kind": "error", "stage": engine.REFUSED_STAGE, "reason": "dirty tree"},
    {"ts": "2026-01-10T00:03:00+00:00", "kind": "driver_start"},
]
(dead_last.path / "events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in dead_rows))
engine._record_dead_driver(dead_last)
died = [e for e in dead_last.events() if e.get("kind") == "driver_died"]
h.test_result("r0-3: after a refused resume, driver_died names the dead driver's stage_start as last_event",
              len(died) == 1 and died[0].get("last_event") == "stage_start"
              and died[0].get("last_ts") == "2026-01-10T00:01:00+00:00", str(died))

# r0-16: a crashed resume left a driver_start with no driver_died; the next resume's pin is the second one.
crashed = FlowDir.create("proj", 9502, "crashed resume", ROOT)
crashed.set_flow_state(FlowState(stage="implement", status="running"))
crashed_rows = [
    {"ts": "2026-01-10T00:00:00+00:00", "kind": "transition", "status": "running"},
    {"ts": "2026-01-10T00:01:00+00:00", "kind": "stage_start", "stage": "implement"},
    {"ts": "2026-01-10T00:02:00+00:00", "kind": "driver_start"},
    {"ts": "2026-01-10T00:03:00+00:00", "kind": "driver_start"},
]
(crashed.path / "events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in crashed_rows))
engine._record_dead_driver(crashed)
died_c = [e for e in crashed.events() if e.get("kind") == "driver_died"]
h.test_result("r0-16: after a crashed resume, driver_died names the dead driver's stage_start as last_event",
              len(died_c) == 1 and died_c[0].get("last_event") == "stage_start"
              and died_c[0].get("last_ts") == "2026-01-10T00:01:00+00:00", str(died_c))

# r1-8 / r1-11: a failed --commit (COMMIT_FAILED_STAGE error) at the tail is bookkeeping, so it is skipped too.
commit_failed = FlowDir.create("proj", 9503, "commit failed tail", ROOT)
commit_failed.set_flow_state(FlowState(stage="merge", status="running"))
commit_rows = [
    {"ts": "2026-01-10T00:00:00+00:00", "kind": "transition", "status": "running"},
    {"ts": "2026-01-10T00:01:00+00:00", "kind": "stage_start", "stage": "merge"},
    {"ts": "2026-01-10T00:02:00+00:00", "kind": "driver_start"},
    {"ts": "2026-01-10T00:02:00+00:00", "kind": "error", "stage": engine.COMMIT_FAILED_STAGE, "reason": "git"},
    {"ts": "2026-01-10T00:03:00+00:00", "kind": "driver_start"},
]
(commit_failed.path / "events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in commit_rows))
engine._record_dead_driver(commit_failed)
died_cf = [e for e in commit_failed.events() if e.get("kind") == "driver_died"]
h.test_result("r1-8: a failed --commit at the tail is skipped, so driver_died names stage_start as last_event",
              len(died_cf) == 1 and died_cf[0].get("last_event") == "stage_start"
              and died_cf[0].get("last_ts") == "2026-01-10T00:01:00+00:00", str(died_cf))

# r1-21: dead driver, resume, failed --commit, resume again. The second driver_died must carry the original last event.
twice = FlowDir.create("proj", 9504, "dead driver then failed commit", ROOT)
twice.set_flow_state(FlowState(stage="merge", status="running"))
twice_rows = [
    {"ts": "2026-01-10T00:00:00+00:00", "kind": "transition", "status": "running"},
    {"ts": "2026-01-10T00:01:00+00:00", "kind": "stage_start", "stage": "merge"},
    {"ts": "2026-01-10T00:02:00+00:00", "kind": "driver_start"},
    {"ts": "2026-01-10T00:02:00+00:00", "kind": "driver_died", "stage": "merge",
     "last_event": "stage_start", "last_ts": "2026-01-10T00:01:00+00:00"},
    {"ts": "2026-01-10T00:02:00+00:00", "kind": "error", "stage": engine.COMMIT_FAILED_STAGE, "reason": "hook"},
    {"ts": "2026-01-10T00:03:00+00:00", "kind": "driver_start"},
]
(twice.path / "events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in twice_rows))
engine._record_dead_driver(twice)
died_t = [e for e in twice.events() if e.get("kind") == "driver_died"]
h.test_result("r1-21: after a failed commit, the second driver_died still names the original last event",
              len(died_t) == 2 and died_t[-1].get("last_event") == "stage_start"
              and died_t[-1].get("last_ts") == "2026-01-10T00:01:00+00:00", str(died_t))
# r2-3 / r2-6: the second journalled reason keeps the original event's stage (stage_start (merge)). The fixture writes
# the first driver_died straight into events.jsonl, so it has no journal line; only the second death, recorded by the
# _record_dead_driver call above, is journalled.
twice_lines = [ln for ln in (twice.path / "journal.md").read_text().splitlines() if "after a dead driver" in ln]
h.test_result("r2-3: the second dead-driver reason keeps the stage of the original event",
              len(twice_lines) == 1 and "stage_start (merge)" in twice_lines[-1], str(twice_lines))

# r0-20: failing test names travel from a raised FlowStop through the engine and driver.step to the saved stop.
# Removing the forwarding at engine.py (FlowStop -> Event) or driver.py (Event -> make_stop) must fail this test.
failing_name = "tests/test_a.py::test_one"
ft_flow = FlowDir.create("proj", 9601, "Failing names", ROOT)


def _red_check(c: Any) -> StageResult:
    raise FlowStop("check", "red", failing_tests=[failing_name])


act = engine.run_flow(ft_flow, Event("start"), make_stages({"plan": _red_check}), ctx)
ft_stop = record.read_stop(ft_flow)
ft_state_stop = ft_flow.flow_state().stop
h.test_result("r0-20: the stop action carries the failing test name",
              act.kind == "stop" and act.stop is not None and tuple(act.stop.failing_tests) == (failing_name,), str(act))
h.test_result("r0-20: stop.json holds the failing test name",
              ft_stop is not None and ft_stop.get("failing_tests") == [failing_name], str(ft_stop))
h.test_result("r0-20: the flow state's stop holds the failing test name",
              ft_state_stop is not None and tuple(ft_state_stop.failing_tests) == (failing_name,), str(ft_state_stop))

h.summarize_and_exit()
