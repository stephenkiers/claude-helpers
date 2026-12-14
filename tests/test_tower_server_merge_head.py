#!/usr/bin/env python3
"""
Tower server snapshot: a merge gate past the enriched top 3 still carries "head" (its state.json
data.ship.head), and _head_of is not called to get it. Drives TowerApp.handle directly (no socket).
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-server-merge-head-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "claude-helpers")
for sub in ("userhome", "flow3", "tower"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402
from scripts.tower import tickets  # noqa: E402

PORT = 8787
REPO = "delta"
HEADS = {4: "0123456789abcdef0123456789abcdef01234567", 5: "89abcde"}
h = Harness("Tower server: merge gate head past the top 3")

# Three urgent questions fill the enriched top 3, so the normal-priority merge gates sort after them.
for n in range(1, 4):
    flow = FlowDir.create(REPO, n, "Waiting %d" % n, TMP / "root")
    flow.set_flow_state(FlowState(stage="plan", status="waiting_human"))
    card = {"id": "d%d" % n, "status": "open", "kind": "choice", "themes": ["auth"], "question": "Which?",
            "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]}
    (flow.path / "questions.json").write_text(json.dumps(
        {"stage": "plan", "created": datetime.now(timezone.utc).isoformat(), "status": "open", "cards": [card]}))
    flow.event("start", note="fake")
    tickets.add(REPO, n, title="Waiting %d" % n, priority="urgent")

for issue, sha in HEADS.items():
    flow = FlowDir.create(REPO, issue, "Gate %d" % issue, TMP / "root")
    flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
    # A recorded worktree, so a live head lookup would have something to look at.
    worktree = TMP / "wt" / str(issue)
    worktree.mkdir(parents=True)
    flow.set("worktree", str(worktree))
    flow.set_data("ship", {"pr": issue, "head": sha})
    flow.event("merge_gate")

app = tower_server.TowerApp(PORT, dist_dir=TMP / "no-dist")
head_calls: List[Any] = []
real_head_of = app._head_of


def spy_head_of(repo: str, flow_name: Any, *args: Any) -> Any:
    head_calls.append((repo, flow_name))
    return real_head_of(repo, flow_name, *args)


app._head_of = spy_head_of  # type: ignore[method-assign]
status, _, body = app.handle("GET", "/api/snapshot",
                             {"Host": "127.0.0.1:%d" % PORT, "X-Tower-Token": app.token})
entries = json.loads(body)["needs"]["entries"] if status == 200 else []
positions = [i for i, e in enumerate(entries) if e.get("kind") == "merge_gate"]
gates = [entries[i] for i in positions]

h.test_result("both merge gates sit at position 4 or later",
              len(positions) == 2 and min(positions) >= 3, "%s %s" % (status, positions))
h.test_result("the merge gates past the top 3 are not enriched",
              len(gates) == 2 and all(e.get("enriched") is False for e in gates), repr(gates))
h.test_result("each unenriched merge gate's head is its data.ship.head",
              {e.get("issue"): e.get("head") for e in gates} == HEADS, repr(gates))
h.test_result("_head_of is not called during the snapshot", status == 200 and head_calls == [], repr(head_calls))

h.summarize_and_exit()
