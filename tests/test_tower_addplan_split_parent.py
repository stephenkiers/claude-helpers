#!/usr/bin/env python3
"""Tower's epic add plan accepts a split parent: a finished split is not a running flow (#1145). No gh, no network."""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import shutil
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-addplan-split-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for _d in ("flow3", "tower", "userhome", "root"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.provider import LocalProvider  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, StopInfo  # noqa: E402
from scripts.tower import addplan  # noqa: E402

h = Harness("Tower add plan on a split parent (#1145)")


def stopped(flow: FlowDir, cls: str) -> None:
    stop = StopInfo(cls=cls, reason="fake %s stop" % cls, stage="plan", evidence=None, tried=(),
                    resume_command="resume")
    flow.set_flow_state(FlowState(stage="plan", status="stopped", stop=stop))
    (flow.path / "stop.json").write_text(
        json.dumps({"cls": cls, "reason": stop.reason, "stage": "plan", "resume_command": "resume"}), encoding="utf-8")


def split_parent(repo: str) -> FlowDir:
    """Issue 7 with one flow, finished by splitting into #21 and #22."""
    flow = FlowDir.create(repo, 7, "Issue 7", TMP / "root")
    flow.set_data("plan", {"split": {"choice": "split", "done": True, "filed": [{"number": 21}, {"number": 22}]}})
    stopped(flow, "split")
    flow.event("stop", cls="split", stage="plan")
    return flow


def second_flow(first: FlowDir, name: str) -> FlowDir:
    """Another flow dir for the same issue (FlowDir.create refuses to make one), running."""
    path = first.path.parent / name
    shutil.copytree(first.path, path)
    (path / "stop.json").unlink()
    flow = FlowDir(path)
    flow.set_data("plan", {})
    flow.set_flow_state(FlowState(stage="implement", status="running"))
    return flow


def provider() -> LocalProvider:
    p = LocalProvider(TMP / "provider", "provider")
    for n in (7, 21, 22):
        (p.data / "issues" / f"{n}.md").write_text(f"# Title {n}\n", encoding="utf-8")
    return p


def refusal(repo: str) -> str:
    try:
        addplan.build(repo, 7, provider(), epic=True)
    except ValueError as exc:
        return str(exc)
    return ""


def check(name: str, fn) -> None:
    try:
        fn()
    except BaseException:
        h.test_result(name, False, traceback.format_exc())
    else:
        h.test_result(name, True)


def accepts_finished_split() -> None:
    split_parent("done.repo")
    plan = addplan.build("done.repo", 7, provider(), epic=True)
    root = plan["accept"][-1]
    assert (root["issue"], root.get("kind")) == (7, "epic"), plan


def still_refuses_live_flows() -> None:
    # A running flow beside the split, sorting before and after it, so flow order cannot decide.
    for repo, name in (("before.repo", "7-aaa"), ("after.repo", "7-zzz")):
        second_flow(split_parent(repo), name)
        got = refusal(repo)
        assert "running flow" in got and "cannot be an epic" in got, (repo, got)
    # A stop that is not a split is still a live flow.
    stopped(FlowDir.create("stop.repo", 7, "Issue 7", TMP / "root"), "runner")
    got = refusal("stop.repo")
    assert "cannot be an epic" in got, got


check("epic add plan accepts an issue whose only live flow is a finished split", accepts_finished_split)
check("epic add plan still refuses a running or otherwise stopped flow", still_refuses_live_flows)

h.summarize_and_exit()
