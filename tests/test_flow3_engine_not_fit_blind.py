#!/usr/bin/env python3
"""A not_fit stop (judged or declined) cannot be resumed: not by a plain resume, not by resume --auto, and not by
releasing a hold. The refusal names the two ways out, run-anyway and remove."""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import hashlib
import io
import os
import sys
from pathlib import Path
from typing import Any, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = temp_dir(prefix="flow3-engine-not-fit-")
os.environ["FLOW3_HOME"] = _TMP

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, detach, engine, hold, record  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, StageResult, make_stop  # noqa: E402

h = Harness("flow3 engine not_fit")
ROOT = Path(_TMP) / "proj"
ROOT.mkdir()
NAMES = ("worktree", "plan", "spec_tests", "implement", "review", "fix", "ship", "merge")

RAN: List[str] = []
detach.launch_detached = lambda args, log: RAN.append("detached") or os.getpid()


def stage(ctx: Any) -> StageResult:
    RAN.append("stage")
    return StageResult("needs_human")


STAGES = {name: stage for name in NAMES}


def not_fit_flow(issue: int, state: str) -> FlowDir:
    flow = FlowDir.create("proj", issue, "Not for flow3", ROOT)
    flow.set_data("suitability", {
        "state": state, "text_sha": hashlib.sha256(b"Look into it.").hexdigest(), "verdict": "not_fit",
        "ticket_kind": "investigation", "reason": "It only asks to look.", "steps": [], "override_sha": ""})
    stop = make_stop("not_fit", "It only asks to look.", "worktree", "python3 -m scripts.flow3 run-anyway %d" % issue)
    flow.set_flow_state(FlowState(stage="worktree", status="stopped", stop=stop))
    record.write_stop(flow, stop)
    return flow


def call(argv: List[str]) -> Tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv, stages=STAGES)
    return rc, out.getvalue() + err.getvalue()


def names_ways_out(text: str) -> bool:
    return "run-anyway" in text and "remove" in text


def untouched(flow: FlowDir) -> bool:
    state = flow.flow_state()
    return (RAN == [] and state.status == "stopped" and (record.read_stop(flow) or {}).get("cls") == "not_fit")


for issue, state in ((21, "judged"), (22, "declined")):
    flow = not_fit_flow(issue, state)
    for flags in ([], ["--auto"]):
        RAN.clear()
        rc, out = call(["resume", "proj", str(issue)] + flags)
        h.test_result("%s: resume %s is refused, naming run-anyway and remove" % (state, " ".join(flags)),
                      rc != 0 and names_ways_out(out) and untouched(flow), "rc=%s ran=%s %s" % (rc, RAN, out))

    # Under a hold the resume is still refused: it must not turn into a held stop that a release would restart.
    hold.place("proj", "ticket", issue, reason="pause")
    RAN.clear()
    try:
        engine.run_flow(flow, Event("resume"), STAGES, lambda f: f)
        said = ""
    except engine.ResumeRefused as exc:
        said = str(exc)
    h.test_result("%s: a resume under a hold is refused and the stop stays not_fit" % state,
                  names_ways_out(said) and untouched(flow), "%r %s" % (said, record.read_stop(flow)))

    rc, out = call(["release", str(issue), "--repo", "proj"])
    h.test_result("%s: releasing the hold does not restart the flow" % state,
                  rc == 0 and untouched(flow), "rc=%s ran=%s %s" % (rc, RAN, out))

h.summarize_and_exit()
