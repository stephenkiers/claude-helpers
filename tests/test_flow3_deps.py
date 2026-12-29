#!/usr/bin/env python3
"""The one fence walker in scripts/flow3/deps.py (#1197): fences that look closed but are not."""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import deps  # noqa: E402

h = Harness("Flow v3 dependency fences")

CASES = [
    ("a ~~~ line inside a backtick fence does not close it", "```\n~~~\nDepends on #5\n```\n", []),
    ("a longer fence holds a shorter one", "````\n```\nDepends on #5\n````\n", []),
    ("an inline-code line does not open a fence", "```x``` is inline\nDepends on #5\n", [5]),
]
for name, body, want in CASES:
    got = deps.body_requirements(body)
    h.test_result(name, got == want, repr(got))

# a finished split (#1145): its dependents wait for the parent, and are not reported as blocked
split_row = {"issue": 7, "status": "stopped", "split_into": [8, 9]}
SPLITS = [
    ("a finished split is not met, and says why", [split_row], "split"),
    ("a done row that was split into parts still reads as split", [dict(split_row, status="done")], "split"),
    ("a done flow for the same issue wins over the split", [split_row, {"issue": 7, "status": "done"}], "done"),
    ("another stopped flow wins over the split", [{"issue": 7, "status": "stopped"}, split_row], "stopped"),
]
for name, rows, want_flow in SPLITS:
    ev = deps.evidence(flows=rows, states={7: "open"})
    v = deps.met(7, ev)
    h.test_result(name, ev.flows.get(7) == want_flow and v["met"] == (want_flow == "done")
                  and (want_flow == "done" or v["why"] == want_flow), repr((ev.flows, v)))
h.test_result("a split requirement does not block its dependents", "split" not in deps.BLOCKING_WHYS,
              repr(deps.BLOCKING_WHYS))

h.summarize_and_exit()
