#!/usr/bin/env python3
"""
Tower: reader.flow_detail() carries "suite_scan" (state, missing, line, tooltip, hint) for a merged flow
that has one, and leaves the key out for a flow without one or with a malformed one (fake flow state only).
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-reader-scan-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import reader  # noqa: E402

HEAD = "0123456789abcdef0123456789abcdef01234567"
SHOWN = ("state", "missing", "line", "tooltip", "hint")
NONE = object()  # the flow records no scan at all

MISSING = {"state": "missing", "files": ["tests/test_a.py"], "missing": ["tests/test_a.py"],
           "why": "other test files are listed", "line": "tests/test_a.py is not in the suite output",
           "tooltip": "Other test files are listed.", "hint": "Check the suite runs it."}
ASSUMED = {"state": "assumed", "files": ["tests/test_a.py"], "missing": [],
           "why": "no test file is named", "line": "assumed passed",
           "tooltip": "The test passed, but we did not see its name.", "hint": "Print test file names."}
SEEN = {"state": "seen", "files": ["tests/test_a.py"], "missing": [], "why": "",
        "line": "seen in the suite output", "tooltip": "", "hint": ""}

h = Harness("Tower reader: flow detail suite_scan")


def detail(issue: int, scan: Any) -> Dict[str, Any]:
    """flow_detail of a merged flow recording this scan, both on data.merge and as data.suite_scan."""
    flow = FlowDir.create("alpha", issue, "Merged", TMP / "root")
    flow.set_flow_state(FlowState(stage="done", status="done"))
    merge: Dict[str, Any] = {"attempts": 1, "merged": True, "merged_sha": HEAD, "warnings": []}
    if scan is not NONE:
        merge["suite_scan"] = scan
        flow.set_data("suite_scan", dict(scan, head=HEAD) if isinstance(scan, dict) else scan)
    flow.set_data("merge", merge)
    return reader.flow_detail("alpha", flow.name)


for issue, scan in enumerate((MISSING, ASSUMED, SEEN), start=1):
    got = detail(issue, scan).get("suite_scan")
    h.test_result("flow detail carries the %s scan" % scan["state"],
                  got == {key: scan[key] for key in SHOWN}, repr(got))

left_out = (
    ("no scan", NONE),
    ("a null scan", None),
    ("a string", "assumed passed"),
    ("a list", [MISSING]),
    ("an empty object", {}),
    ("an unknown state", dict(MISSING, state="banana")),
    ("no state", {k: v for k, v in MISSING.items() if k != "state"}),
    ("missing that is not a list", dict(MISSING, missing="tests/test_a.py")),
    ("a line that is not a string", dict(MISSING, line=7)),
)
for issue, (label, scan) in enumerate(left_out, start=10):
    out = detail(issue, scan)
    h.test_result("flow detail leaves suite_scan out for %s" % label,
                  out.get("status") == "done" and "suite_scan" not in out, repr(out.get("suite_scan")))

h.summarize_and_exit()
