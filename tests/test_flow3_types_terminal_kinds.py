#!/usr/bin/env python3
"""Tests for scripts/flow3/types.py: the terminal and closing event kind sets."""

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import types as flow3_types  # noqa: E402

h = Harness("flow3 types: terminal event kinds")

for name, expected in (
    ("TERMINAL_EVENT_KINDS", {"finish", "merged_elsewhere", "superseded"}),
    ("CLOSING_EVENT_KINDS", {"merged_elsewhere", "superseded"}),
):
    actual = getattr(flow3_types, name, None)
    h.test_result(
        f"{name} is a frozenset of {sorted(expected)}",
        isinstance(actual, frozenset) and actual == expected,
        f"got {actual!r}",
    )

h.summarize_and_exit()
