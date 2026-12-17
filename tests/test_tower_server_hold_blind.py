#!/usr/bin/env python3
"""
Tower server hold preview (#1206): GET /api/hold-preview lists an epic's member issues with their running
flag, answers 400 for an invalid scope, and the snapshot carries the repo's holds and held_by on covered
flow rows. Drives TowerApp.handle directly (no socket).
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-server-hold-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "claude-helpers")
for sub in ("userhome", "flow3", "tower"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import hold  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402
from scripts.tower import tickets  # noqa: E402

PORT = 8788
REPO = "hotel"
EPIC = 10
MEMBERS = [11, 12]
h = Harness("Tower server: hold preview")

tickets.add(REPO, EPIC, "The epic", "normal", MEMBERS, kind="epic")
for n in MEMBERS:
    tickets.add(REPO, n, "Member %d" % n, "normal")
    flow = FlowDir.create(REPO, n, "Member %d" % n, TMP / "root")
    flow.set_flow_state(FlowState(stage="build", status="running"))
    flow.event("start", note="fake")

placed, _ = hold.place(REPO, "epic", EPIC, reason="freeze")

app = tower_server.TowerApp(PORT, dist_dir=TMP / "no-dist")
HEADERS = {"Host": "127.0.0.1:%d" % PORT, "X-Tower-Token": app.token}


def get(path: str) -> Tuple[int, Any]:
    status, _, body = app.handle("GET", path, HEADERS)
    try:
        return status, json.loads(body)
    except ValueError:
        return status, None


status, doc = get("/api/hold-preview?repo=%s&scope=epic&target=%d" % (REPO, EPIC))
doc = doc if isinstance(doc, dict) else {}
covers: Dict[Any, Dict[str, Any]] = {c.get("issue"): c for c in doc.get("covers") or [] if isinstance(c, dict)}
h.test_result("epic preview returns 200", status == 200, "%s %r" % (status, doc))
h.test_result("epic preview covers exactly the member issues", sorted(covers) == MEMBERS, repr(doc))
h.test_result("each covered issue carries a boolean running flag",
              bool(covers) and all(isinstance(c.get("running"), bool) for c in covers.values()), repr(covers))
h.test_result("epic preview echoes scope and target and the existing hold",
              doc.get("scope") == "epic" and doc.get("target") == EPIC
              and (doc.get("existing") or {}).get("id") == placed.id, repr(doc))

for bad in ("scope=galaxy&target=1", "scope=epic&target=abc", "scope=epic"):
    status, _ = get("/api/hold-preview?repo=%s&%s" % (REPO, bad))
    h.test_result("invalid input %r gives 400" % bad, status == 400, str(status))

status, snap = get("/api/snapshot")
snap = snap if isinstance(snap, dict) else {}
repo_holds = (snap.get("holds") or {}).get(REPO) or []
h.test_result("snapshot lists the repo's holds", [x.get("id") for x in repo_holds] == [placed.id], repr(snap.get("holds")))
rows = {r.get("issue"): r for r in (snap.get("flows") or {}).get(REPO) or []}
h.test_result("covered flow rows carry held_by",
              all(placed.id in [getattr(x, "id", x) if not isinstance(x, dict) else x.get("id")
                                for x in (rows.get(n) or {}).get("held_by") or []] for n in MEMBERS),
              repr({n: (rows.get(n) or {}).get("held_by") for n in MEMBERS}))

h.summarize_and_exit()
