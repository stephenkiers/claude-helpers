#!/usr/bin/env python3
"""Tower colors: scripts/tower/colors.py palette and validation.

Assumed interface (the implementer must conform):

  VIEW_COLORS: tuple[str, ...] = ("red", "orange", "yellow", "green", "teal", "blue", "purple", "pink")

  valid_color(value) -> str | None:
    Returns the name only when it is a str in VIEW_COLORS. Returns None otherwise.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-colors-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower.colors import VIEW_COLORS, valid_color  # noqa: E402

h = Harness("Tower colors")

# ---- palette -----------------------------------------------------------------------------------
h.test_result("VIEW_COLORS is a tuple", isinstance(VIEW_COLORS, tuple))
h.test_result("VIEW_COLORS has 8 names", len(VIEW_COLORS) == 8, len(VIEW_COLORS))
h.test_result("VIEW_COLORS includes red", "red" in VIEW_COLORS)
h.test_result("VIEW_COLORS includes yellow", "yellow" in VIEW_COLORS)
h.test_result("VIEW_COLORS includes purple", "purple" in VIEW_COLORS)

# ---- valid_color ------------------------------------------------------------------------------
h.test_result("valid_color('red') returns 'red'", valid_color("red") == "red")
h.test_result("valid_color('yellow') returns 'yellow'", valid_color("yellow") == "yellow")
h.test_result("valid_color('blue') returns 'blue'", valid_color("blue") == "blue")

h.test_result("valid_color('mauve') returns None", valid_color("mauve") is None)
h.test_result("valid_color('') returns None", valid_color("") is None)
h.test_result("valid_color(3) returns None", valid_color(3) is None)
h.test_result("valid_color(None) returns None", valid_color(None) is None)

h.test_result("valid_color('Red') returns None (case-sensitive)", valid_color("Red") is None)

h.test_result("every name in VIEW_COLORS is a string", all(isinstance(c, str) for c in VIEW_COLORS))
h.test_result("VIEW_COLORS names are unique", len(VIEW_COLORS) == len(set(VIEW_COLORS)))

# ---- Python <-> TypeScript parity (the web app's REPO_COLORS must equal VIEW_COLORS) -------------
_ts = (ROOT / "tower-web" / "src" / "components" / "repoColors.ts").read_text()
_m = re.search(r"export const REPO_COLORS = \[(.*?)\] as const;", _ts, re.S)
_ts_colors = tuple(re.findall(r'"([^"]*)"', _m.group(1))) if _m else None
h.test_result("repoColors.ts REPO_COLORS is found", _ts_colors is not None)
h.test_result("repoColors.ts REPO_COLORS equals VIEW_COLORS, in order",
              _ts_colors == VIEW_COLORS, repr(_ts_colors))

h.summarize_and_exit()
