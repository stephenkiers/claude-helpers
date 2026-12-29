#!/usr/bin/env python3
"""#1510: Tower's flow detail and the inbox item give the same plain wording for a check stop."""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import dataclasses
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-check-stop-copy-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import inbox, record  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import make_stop  # noqa: E402
from scripts.tower import reader  # noqa: E402

h = Harness("Tower check stop copy (#1510)")

REPO = "acme.widgets"
FAILING = ["tests/test_a.py::test_one", "tests/test_a.py::test_two"]
# (label, issue, tried, drop "tried" from stop.json, what_happened)
CASES = (
    ("no fix tried", 1, [], False, "A check failed and no automatic fix was tried for this failure."),
    ("two rounds", 2, ["fixer round 1", "fixer round 2"], False,
     "The check still fails after 2 automatic fix rounds."),
    ("tried removed", 3, ["fixer round 1"], True, "A check failed, so this ticket stopped."),
)


def test_same_copy(label, issue, tried, drop_tried, what):
    flow = FlowDir.create(REPO, issue, "Fix the date test", TMP)
    stop = make_stop("check", "the check failed", "fix", "resume", tried=tried, failing_tests=FAILING)
    record.write_stop(flow, stop)
    if drop_tried:
        doc = record.read_stop(flow)
        del doc["tried"]
        (flow.path / "stop.json").write_text(json.dumps(doc))
    flow.set_flow_state(dataclasses.replace(flow.flow_state(), status="stopped", stage="fix"))

    item = next(s for s in inbox.collect(REPO)["stops"] if s["issue"] == issue)
    detail = reader.flow_detail(REPO, flow.name)["stop"]

    h.test_result("%s: flow detail and inbox copy are equal" % label, detail["copy"] == item["copy"],
                  "%r != %r" % (detail["copy"], item["copy"]))
    h.test_result("%s: the copy says what happened" % label, detail["copy"]["what_happened"] == what,
                  repr(detail["copy"]))
    h.test_result("%s: the copy names the failing tests" % label,
                  (detail["copy"].get("failing") or {}).get("names") == FAILING, repr(detail["copy"]))
    h.test_result("%s: flow detail has no raw failing_tests key" % label, "failing_tests" not in detail,
                  repr(sorted(detail)))


if __name__ == "__main__":
    for case in CASES:
        try:
            test_same_copy(*case)
        except Exception as exc:  # report each case on its own
            h.test_result(case[0], False, repr(exc))
    h.summarize_and_exit()
