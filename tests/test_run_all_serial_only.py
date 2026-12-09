#!/usr/bin/env python3
"""No suite is serial-only: the last four run in the parallel pool."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

import run_all  # noqa: E402

h = Harness("run_all serial-only")

for name in ("test_fleet.py", "test_flow3_fleet.py",
             "test_flow3_slot_priority.py", "test_flow3_slot_priority_extra.py"):
    h.test_result(f"{name} is not serial-only", name not in run_all.SERIAL_ONLY)

h.test_result("SERIAL_ONLY is empty", run_all.SERIAL_ONLY == frozenset())

h.summarize_and_exit()
