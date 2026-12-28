#!/usr/bin/env python3
"""The stop record's failing_tests: written to stop.json, read back, cut to 10, empty when absent."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = temp_dir(prefix="flow3-test-")
os.environ["FLOW3_HOME"] = _TMP

from _test_harness import Harness  # noqa: E402

import json  # noqa: E402

from scripts.flow3 import record, state  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import make_stop  # noqa: E402

h = Harness("flow3 failing tests field")
flow = FlowDir.create("proj", 1, "Failing", Path(_TMP) / "proj")


def round_trip(names):
    """Write a check stop carrying `names`; return (the stop made, the raw stop.json, the stop read back)."""
    stop = make_stop("check", "lint is red", "fix", "resume", failing_tests=names)
    record.write_stop(flow, stop)
    raw = json.loads((flow.path / "stop.json").read_text())
    return stop, raw, state._stop_from_dict(raw)


_names = ["tests/test_a.py::test_one", "tests/test_b.py::test_two"]
_stop, _raw, _back = round_trip(_names)
h.test_result("failing_tests is written to stop.json as a list", _raw.get("failing_tests") == _names, repr(_raw))
h.test_result("failing_tests reads back from stop.json",
              _back.failing_tests == tuple(_names) and _back == _stop, repr(_back))

_many = ["tests/test_a.py::test_%d" % i for i in range(12)]
_stop, _raw, _back = round_trip(_many)
h.test_result("failing_tests is cut to the first 10",
              _stop.failing_tests == tuple(_many[:10]) and _raw.get("failing_tests") == _many[:10]
              and _back.failing_tests == tuple(_many[:10]), repr(_raw))

_old = {"cls": "check", "reason": "lint failed", "stage": "fix", "evidence": None, "tried": [],
        "resume_command": "resume"}
_loaded = state._stop_from_dict(_old)
h.test_result("a stop record without failing_tests loads with an empty tuple", _loaded.failing_tests == (),
              repr(_loaded))

h.summarize_and_exit()
