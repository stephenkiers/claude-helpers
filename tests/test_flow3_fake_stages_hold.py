#!/usr/bin/env python3
"""The `hold` key of the fake stages: a stage blocks until a file exists (or gives up)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-fake-hold-")).resolve()
PLAN = TMP / "fake-plan.json"
LOG = TMP / "fake-log.txt"
os.environ["FLOW3_FAKE_PLAN"] = str(PLAN)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402

from scripts.flow3.types import FlowStop  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

STAGE = flow3_fake_stages.REGISTRY["plan"]


class Ctx:
    """The only part of a stage context a "done" fake stage reads."""

    def __init__(self, issue):
        self.flow = {"issue": issue}


def events(issue):
    """The "start"/"end" words logged for this issue, in order."""
    if not LOG.exists():
        return []
    rows = [line.split() for line in LOG.read_text(encoding="utf-8").splitlines()]
    return [row[3] for row in rows if row[1] == str(issue)]


def start_stage(issue):
    """Run the stage on a daemon thread, so a stuck stage cannot hang the suite."""
    box = {}

    def target():
        try:
            box["result"] = STAGE(Ctx(issue))
        except BaseException as exc:  # reported by the test
            box["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, box


def test_hold_waits_for_file(h):
    gate = TMP / "gate"
    PLAN.write_text(json.dumps({"1": {"plan": {"hold": str(gate), "hold_secs": 20}}}))
    thread, box = start_stage(1)
    deadline = time.monotonic() + 10
    while "start" not in events(1) and time.monotonic() < deadline:
        time.sleep(0.02)
    thread.join(0.5)
    h.test_result("T2 stage is still blocked while the hold file is missing", thread.is_alive(), repr(box))
    h.test_result("T2 only start is logged before the file exists", events(1) == ["start"], repr(events(1)))
    gate.write_text("")
    thread.join(10)
    h.test_result("T2 stage returns once the file exists", not thread.is_alive())
    result = box.get("result")
    h.test_result("T2 stage returns done", result is not None and result.kind == "done", repr(box))
    h.test_result("T2 end is logged after release", events(1) == ["start", "end"], repr(events(1)))


def test_hold_gives_up(h):
    PLAN.write_text(json.dumps({"2": {"plan": {"hold": str(TMP / "never"), "hold_secs": 0.3}}}))
    thread, box = start_stage(2)
    thread.join(10)
    h.test_result("T3 stage stops waiting after hold_secs", not thread.is_alive())
    h.test_result("T3 stage raises FlowStop", isinstance(box.get("error"), FlowStop), repr(box))
    h.test_result("T3 start and end are both logged", events(2) == ["start", "end"], repr(events(2)))


def test_no_hold_returns_promptly(h):
    PLAN.write_text(json.dumps({"3": {"plan": {"mode": "done"}}}))
    thread, box = start_stage(3)
    thread.join(5)
    h.test_result("T4 stage without hold returns promptly", not thread.is_alive())
    result = box.get("result")
    h.test_result("T4 stage without hold returns done", result is not None and result.kind == "done", repr(box))


def main():
    h = Harness("Flow v3 fake stages: hold")
    test_hold_waits_for_file(h)
    test_hold_gives_up(h)
    test_no_hold_returns_promptly(h)
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
