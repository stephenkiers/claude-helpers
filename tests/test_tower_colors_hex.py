#!/usr/bin/env python3
"""Tower colors: valid_color also accepts '#' plus six hex digits, returned lowercased."""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.tower.colors import VIEW_COLORS, valid_color  # noqa: E402

h = Harness("Tower colors: hex")

CASES = [
    ("#ABCDEF", "#abcdef"),
    ("#abcdef", "#abcdef"),
    *[(name, name) for name in VIEW_COLORS],
    ("#fff", None),
    ("#12345", None),
    ("#1234567", None),
    ("#12345678", None),
    ("123456", None),
    ("#gggggg", None),
    ("#123456\n", None),
    (" #123456", None),
    ("rgb(1,2,3)", None),
    ("red;background:url(x)", None),
    (3, None),
    (None, None),
    (["red"], None),
]

for value, expected in CASES:
    got = valid_color(value)
    h.test_result(f"valid_color({value!r}) returns {expected!r}", got == expected, repr(got))

h.summarize_and_exit()
