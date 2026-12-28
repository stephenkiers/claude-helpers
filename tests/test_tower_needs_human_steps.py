#!/usr/bin/env python3
"""Tower needs-you entries for flows that have human steps: real flow folders, read by the Tower reader."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = Path(temp_dir(prefix="tower-needs-steps-")).resolve()
os.environ["TOWER_HOME"] = str(_TMP / "tower")
os.environ["FLOW3_HOME"] = str(_TMP / "flow3")
os.environ["HOME"] = str(_TMP / "userhome")
(_TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import engine, human_steps as hs  # noqa: E402
from scripts.flow3.provider import Issue  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, FlowStop, StageResult  # noqa: E402
from scripts.tower import needs, reader  # noqa: E402

h = Harness("Tower needs-you: human steps")


def new_flow(repo: str, number: int, *lines: str) -> FlowDir:
    flow = FlowDir.create(repo, number, "Errand ticket", _TMP / repo)
    body = "Wire up payments.\n\n## Human steps\n" + "".join("- [ ] %s\n" % line for line in lines)
    hs.sync(flow, Issue(number=number, title="Errand ticket", body=body, state="open", depends_on=()))
    return flow


def entries(repo: str) -> list:
    res = needs.queue({repo: reader.snapshot(repo)}, {}, {}, datetime.now(timezone.utc), with_entries=True)
    return res["entries"]


def test_parked_on_three_steps() -> None:
    flow = new_flow("parked", 1, "Create the cloud project", "Register the domain", "Sign the form")

    def worktree(f: FlowDir) -> StageResult:
        return StageResult("needs_human" if hs.enter_gate(f, "before_build") else "done")

    engine.run_flow(flow, Event("start"), {"worktree": worktree}, lambda f: f)
    before = entries("parked")
    ok = (len(before) == 1 and before[0]["kind"] == "human_steps" and before[0]["issue"] == 1
          and len((before[0].get("steps") or {}).get("steps") or []) == 3 and bool(before[0].get("since")))
    h.test_result("T28 a flow parked on three steps is one human_steps entry with three steps", ok, str(before))

    hs.complete(flow, hs.load(flow).steps[0].id, None, now=datetime.now(timezone.utc).isoformat())
    after = entries("parked")
    ok = (len(after) == 1 and after[0]["kind"] == "human_steps"
          and (after[0]["steps"]["total"], after[0]["steps"]["done"]) == (3, 1)
          and after[0]["since"] == before[0]["since"])
    h.test_result("T28 finishing one step keeps the entry and its since time", ok, str((before, after)))


def test_merge_gate_with_open_step() -> None:
    flow = new_flow("gated", 2, "Turn on billing (before merge)")
    hs.enter_gate(flow, "before_merge")
    flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
    flow.event("merge_gate")
    got = entries("gated")
    steps = ((got[0].get("steps") if got else None) or {}).get("steps") or []
    ok = (len(got) == 1 and got[0]["kind"] == "merge_gate"
          and [(s["text"], s["status"]) for s in steps] == [("Turn on billing", "open")])
    h.test_result("T28 a merge gate with an open step is one merge_gate entry carrying the steps", ok, str(got))


def test_stopped_card_carries_steps() -> None:
    """A stopped card shows the steps panel too; a stopped flow with no steps gets None."""
    def failing(_f: FlowDir) -> StageResult:
        raise FlowStop("check", "the check failed", resumable=True)

    with_steps = new_flow("stopsteps", 3, "Create the cloud project", "Register the domain")
    engine.run_flow(with_steps, Event("start"), {"worktree": failing}, lambda f: f)
    got = [e for e in entries("stopsteps") if e["kind"] == "stop"]
    steps = (got[0].get("steps") or {}).get("steps") or [] if got else []
    h.test_result("a stopped flow with steps carries them on its entry", len(steps) == 2, str(got))

    plain = FlowDir.create("stopplain", 4, "Plain ticket", _TMP / "stopplain")
    engine.run_flow(plain, Event("start"), {"worktree": failing}, lambda f: f)
    got = [e for e in entries("stopplain") if e["kind"] == "stop"]
    h.test_result("a stopped flow without steps gets steps None", len(got) == 1 and got[0].get("steps") is None, str(got))


for scenario in (test_parked_on_three_steps, test_merge_gate_with_open_step, test_stopped_card_carries_steps):
    try:
        scenario()
    except Exception as exc:  # report a crash as a failure and still run the other scenario
        h.test_result(scenario.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
