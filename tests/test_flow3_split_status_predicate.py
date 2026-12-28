#!/usr/bin/env python3
"""scripts/flow3/split_status.py: which flows count as a finished split."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _test_harness import Harness  # noqa: E402

from scripts.flow3 import split_status  # noqa: E402

h = Harness("flow3 split status predicate")

# (name, status, stop class, expected)
CASES = [
    ("stopped on a split", "stopped", "split", True),
    ("stopped on the environment", "stopped", "environment", False),
    ("stopped for a human", "stopped", "human", False),
    ("stopped with no stop class", "stopped", None, False),
    ("running", "running", None, False),
    ("running with a split class", "running", "split", False),
    ("done", "done", None, False),
    ("done with a split class", "done", "split", False),
]
for name, status, stop_cls, want in CASES:
    got = split_status.finished_split(status, stop_cls)
    h.test_result("finished_split: %s" % name, got is want, "got %r" % got)

h.summarize_and_exit()
