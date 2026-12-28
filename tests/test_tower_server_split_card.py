#!/usr/bin/env python3
"""
Tower server split card (#1145): the snapshot's flow row for a split parent carries `split` (its parts and
can_start), with a split record or without one (legacy), and `closed` once the parent's row is done. Other flow
rows carry no `split`. Drives TowerApp.handle directly (no socket).
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-server-split-card-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "claude-helpers")
for sub in ("userhome", "flow3", "tower", "root"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import split_record, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, StopInfo  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

PORT = 8788
REPO = "india"
# parent issue -> its two parts. 7 has a split record; 8 is a legacy split (filed list only).
PARENTS = {7: [21, 22], 8: [31, 32]}
RUNNING, STOPPED = 40, 41
h = Harness("Tower server: split card (#1145)")


def make_flow(issue: int, state: FlowState) -> FlowDir:
    flow = FlowDir.create(REPO, issue, "Issue %d" % issue, TMP / "root")
    flow.set_flow_state(state)
    return flow


def stopped(cls: str) -> FlowState:
    stop = StopInfo(cls=cls, reason=cls, stage="plan", evidence=None, tried=(), resume_command="resume")
    return FlowState(stage="plan", status="stopped", stop=stop)


for parent, numbers in PARENTS.items():
    children = [{"number": n, "title": "Part %d" % n, "depends_on": []} for n in numbers]
    flow = make_flow(parent, stopped("split"))
    flow.set_data("plan", {"split": {"choice": "split", "done": True, "filed": children}})
    if parent == 7:
        split_record.write(REPO, {"parent": parent, "parent_flow": flow.path.name, "group_id": "epic-7",
                                  "children": children, "decided_text": {}, "rulings": [], "directions": []})
make_flow(RUNNING, FlowState(stage="implement", status="running"))
make_flow(STOPPED, stopped("runner"))

app = tower_server.TowerApp(PORT, dist_dir=TMP / "no-dist")
HEADERS = {"Host": "127.0.0.1:%d" % PORT, "X-Tower-Token": app.token}


def flow_rows() -> Dict[int, Dict[str, Any]]:
    status, _, body = app.handle("GET", "/api/snapshot", HEADERS)
    assert status == 200, status
    return {r.get("issue"): r for r in json.loads(body)["flows"].get(REPO) or []}


rows = flow_rows()
for parent, numbers in PARENTS.items():
    card = (rows.get(parent) or {}).get("split") or {}
    parts = [(p.get("issue"), p.get("title")) for p in card.get("parts") or []]
    h.test_result("split parent #%d carries its parts and can_start" % parent,
                  parts == [(n, "Part %d" % n) for n in numbers] and card.get("parent") == parent
                  and card.get("can_start") is True and card.get("closed") is False, repr(card))

for issue in (RUNNING, STOPPED):
    row = rows.get(issue)
    h.test_result("flow #%d that was not split carries no split card" % issue,
                  row is not None and row.get("split") is None, repr(row))

for parent, numbers in PARENTS.items():
    try:
        tickets.add(REPO, parent, "Issue %d" % parent, requires=numbers, kind="epic")
        tickets.set_state(REPO, parent, "done")
        card = (flow_rows().get(parent) or {}).get("split") or {}
        ok, detail = card.get("closed") is True and card.get("can_start") is False, repr(card)
    except Exception as exc:
        ok, detail = False, repr(exc)
    h.test_result("split parent #%d is closed once its row is done" % parent, ok, detail)

h.summarize_and_exit()
