#!/usr/bin/env python3
"""T18: flow3-check-minutes' rule for a measured check event: both timings, else unmeasured."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402

_spec = importlib.util.spec_from_file_location("flow3_check_minutes", ROOT / "scripts" / "flow3-check-minutes.py")
assert _spec is not None and _spec.loader is not None
minutes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(minutes)

h = Harness("Flow v3 check minutes: measured rule")

BASE = {"ts": "2026-12-05T10:00:00Z", "kind": "check", "mode": "fast", "ok": True, "repo": "a"}
# (name, event, measured)
CASES = [
    ("both timings", {**BASE, "flow": "f1", "duration_secs": 60.0, "queue_wait_secs": 30.0}, True),
    ("missing queue_wait_secs", {**BASE, "flow": "f2", "duration_secs": 60.0}, False),
]

for name, event, measured in CASES:
    got = minutes.aggregate([event])["repos"]["a"]["modes"]["fast"]
    want_total = {"median": 1.0, "total": 1.0} if measured else {"median": None, "total": None}
    h.test_result("aggregate: %s" % name,
                  got["flows"] == int(measured) and got["unmeasured"] == int(not measured)
                  and got["check_minutes"] == want_total, "got %r" % (got,))

# The ticket metrics apply the same rule as the script.
try:
    from scripts.flow3.ticket_metrics import check_timed
except ImportError as exc:
    h.test_result("ticket_metrics.check_timed exists", False, str(exc))
else:
    for name, event, measured in CASES:
        h.test_result("check_timed: %s" % name, check_timed(event) is measured)

h.summarize_and_exit()
