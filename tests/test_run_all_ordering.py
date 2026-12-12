#!/usr/bin/env python3
"""run_all orders the pool slowest-first from recorded timings and keeps the timings file (check-speed)."""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

import run_all  # noqa: E402

h = Harness("run_all ordering")

known = {"test_b.py": 5.0, "test_c.py": 90.0, "test_d.py": 1.0}
order = [Path(s).name for s in run_all.longest_first(["test_b.py", "test_c.py", "test_d.py", "test_new.py"], known)]
h.test_result("unrecorded suites start first, then slowest first", order == ["test_new.py", "test_c.py", "test_b.py", "test_d.py"],
        str(order))

with tempfile.TemporaryDirectory() as tmp:
    store = Path(tmp) / run_all.TIMINGS_FILE_NAME
    h.test_result("a missing timings file loads as empty", run_all.load_timings(store) == {})
    store.write_text("not json")
    h.test_result("an unreadable timings file loads as empty", run_all.load_timings(store) == {})
    run_all.save_timings(store, {"test_a.py": 3.0, "test_b.py": 9.0}, {"test_b.py": 4.04})
    saved = json.loads(store.read_text())
    h.test_result("save merges this run over the previous timings", saved == {"test_a.py": 3.0, "test_b.py": 4.0}, str(saved))
    h.test_result("save leaves no temp file behind (only the store and its lock file)",
                  sorted(p.name for p in Path(tmp).iterdir()) == sorted([store.name, store.name + ".flock"]))
    run_all.save_timings(None, {}, {"test_a.py": 1.0})  # outside a git checkout: a no-op, never raises
    h.test_result("load_timings(None) is empty", run_all.load_timings(None) == {})

h.test_result("the moved suites are no longer serial-only",
        not ({"test_flow3_integration.py", "test_flow_guard_fail_closed.py", "test_tower_end_to_end.py"} & run_all.SERIAL_ONLY))

h.summarize_and_exit()
