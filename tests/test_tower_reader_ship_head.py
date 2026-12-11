#!/usr/bin/env python3
"""
Tower: a merge_gates item from reader.snapshot() carries "head", the sha in state.json data.ship.head
when it matches ^[0-9a-f]{7,64}$, else None (fake flow state only).
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-reader-head-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import reader  # noqa: E402

FULL_SHA = "0123456789abcdef0123456789abcdef01234567"


def gate_item(repo: str, ship: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The one merge_gates item of a fresh repo whose only flow has this data.ship (None: no data.ship)."""
    flow = FlowDir.create(repo, 1, "Gate", TMP / "root")
    flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
    if ship is not None:
        flow.set_data("ship", ship)
    flow.event("merge_gate")
    gates = reader.snapshot(repo)["merge_gates"]
    return gates[0] if len(gates) == 1 else {}


h = Harness("Tower reader: merge gate head")

for n, (label, sha) in enumerate((("a full sha", FULL_SHA), ("a 7-character sha", "0123abc"),
                                  ("a 64-character sha", "ab" * 32))):
    item = gate_item("valid%d" % n, {"pr": 5, "head": sha})
    h.test_result("merge gate head is %s from data.ship.head" % label, item.get("head") == sha, repr(item))

invalid = (
    ("no data.ship at all", None),
    ("data.ship without head", {"pr": 5}),
    ("an empty string", {"head": ""}),
    ("a non-hex string", {"head": "not-a-commit-sha"}),
    ("a too-short hex string", {"head": "abc123"}),
    ("a too-long hex string", {"head": "a" * 65}),
    ("a number", {"head": 1234567}),
    ("a list", {"head": [FULL_SHA]}),
    ("an object", {"head": {"sha": FULL_SHA}}),
    ("null", {"head": None}),
)
for n, (label, ship) in enumerate(invalid):
    item = gate_item("invalid%d" % n, ship)
    h.test_result("merge gate head is None for %s" % label,
                  "head" in item and item["head"] is None, repr(item))

h.summarize_and_exit()
