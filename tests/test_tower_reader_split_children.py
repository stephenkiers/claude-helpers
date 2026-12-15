#!/usr/bin/env python3
"""
Tower: reader.flow_detail() carries split_children [{number, title, depends_on}] and split_complete.
A full split gives every child and True; a partial filing gives the filed children and False; a legacy filed
record gives depends_on None; a flow with no split gives [] and None. None of it depends on the stop file.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-reader-split-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import split_record  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import reader  # noqa: E402

CHILDREN = [{"number": 11, "title": "First", "depends_on": []},
            {"number": 12, "title": "Second", "depends_on": [11]}]


def detail(repo: str, filed: Optional[List[Dict[str, Any]]], done: bool, record: bool) -> Dict[str, Any]:
    """flow_detail of a fresh flow for issue 5 whose plan data has this split state."""
    flow = FlowDir.create(repo, 5, "Parent", TMP / "root")
    flow.set_flow_state(FlowState(stage="plan", status="running"))
    if filed is not None:
        split: Dict[str, Any] = {"choice": "split", "filed": filed}
        if done:
            split["done"] = True
        flow.set_data("plan", {"split": split})
    if record:
        split_record.write(repo, {"parent": 5, "parent_flow": flow.path.name, "group_id": "epic-5",
                                  "children": CHILDREN, "decided_text": {}, "rulings": [], "directions": []})
    flow.event("stage_start")
    return reader.flow_detail(repo, flow.path.name)


h = Harness("Tower reader: split children")

full = detail("full", [{"number": c["number"], "title": c["title"]} for c in CHILDREN], True, True)
h.test_result("a full split lists every child with its dependencies", full["split_children"] == CHILDREN,
              repr(full.get("split_children")))
h.test_result("a full split is complete", full["split_complete"] is True, repr(full.get("split_complete")))

part = detail("part", [{"number": 11, "title": "First"}], False, False)
h.test_result("a partial filing lists the filed children",
              [(c["number"], c["title"]) for c in part["split_children"]] == [(11, "First")],
              repr(part.get("split_children")))
h.test_result("a partial filing is not complete", part["split_complete"] is False, repr(part.get("split_complete")))

legacy = detail("legacy", [{"number": 11, "title": "First"}, {"number": 12, "title": "Second"}], True, False)
h.test_result("a legacy filed record gives depends_on None",
              [c["depends_on"] for c in legacy["split_children"]] == [None, None], repr(legacy.get("split_children")))

none = detail("none", None, False, False)
h.test_result("a flow with no split gives [] and None",
              none["split_children"] == [] and none["split_complete"] is None, repr(none))

stopped = detail("stopped", [{"number": c["number"], "title": c["title"]} for c in CHILDREN], True, True)
h.test_result("no stop file is needed for the split fields",
              not (Path(stopped["worktree"] or "/nonexistent")).exists() and stopped["stop"] is None
              and stopped["split_children"] == CHILDREN and stopped["split_complete"] is True, repr(stopped))

h.summarize_and_exit()
