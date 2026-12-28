#!/usr/bin/env python3
"""Tower set_requires command kind: payload validation (#1375)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-commands-requires-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import commands  # noqa: E402

h = Harness("Tower set_requires command validation")


def refused(payload):
    try:
        commands.validate("set_requires", payload)
    except ValueError:
        return True
    return False


h.test_result("set_requires is a known kind with fields issue and requires",
              commands.KINDS.get("set_requires") == ("issue", "requires"), repr(commands.KINDS.get("set_requires")))

for label, payload in [("a list of issues", {"issue": 5, "requires": [1, 2]}),
                       ("an empty list", {"issue": 5, "requires": []})]:
    h.test_result("set_requires accepts " + label, not refused(payload))

for label, payload in [
    ("a missing requires", {"issue": 5}),
    ("a non-list requires", {"issue": 5, "requires": 3}),
    ("a string requires", {"issue": 5, "requires": "1,2"}),
    ("a bool item", {"issue": 5, "requires": [True]}),
    ("a string item", {"issue": 5, "requires": ["1"]}),
    ("item 0", {"issue": 5, "requires": [0]}),
    ("item 2147483648", {"issue": 5, "requires": [2147483648]}),
    ("one bad item among good ones", {"issue": 5, "requires": [1, 0]}),
]:
    h.test_result("set_requires refuses " + label, refused(payload))

h.summarize_and_exit()
