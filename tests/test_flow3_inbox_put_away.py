#!/usr/bin/env python3
"""What the Flow v3 inbox carries so a waiting item can be put away."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-inbox-put-away-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import human_steps as hs, inbox, put_away, signoff, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, make_stop  # noqa: E402

h = Harness("flow3 inbox: put away")
REPO = "repo-i"


def new_flow(issue, status):
    """A flow in this status with no driver, one unsigned follow-up and one queued ticket waiting on it."""
    flow = FlowDir.create(REPO, issue, "Ticket", TMP / "no-root")
    stage = "merge_gate" if status == "merge_gate" else "implement"
    stop = make_stop("human", "taken over", stage, "resume") if status == "stopped" else None
    flow.set_flow_state(FlowState(stage=stage, status=status, stop=stop))
    ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    (flow.path / "events.jsonl").write_text(json.dumps({"ts": ts, "kind": "stage_start", "stage": stage}) + "\n")
    flow.set_data(signoff.KEY, {"items": [{"id": "f1", "status": "pending", "title": "A follow-up",
                                           "source": "review", "severity": "high"}]})
    tickets.add(REPO, issue + 100, "Waiter", requires=[issue])
    return flow


flows = {1: new_flow(1, "waiting_human"), 2: new_flow(2, "waiting_human"), 3: new_flow(3, "merge_gate"),
         4: new_flow(4, "stopped"), 5: new_flow(5, "running")}
card = {"id": "q-1-plan", "status": "open", "kind": "detail", "decision": "Which store?", "options": []}
(flows[1].path / "questions.json").write_text(json.dumps(
    {"stage": "plan", "created": "2026-12-01T00:00:00+00:00", "status": "open", "cards": [card], "auto": {}}))
hs.propose(flows[2], [{"do": "Register the domain"}], preselect_build=False, text_sha="abc")

data = inbox.collect(REPO)

for label, section, issue in (("a question", "questions", 1), ("human steps", "human_steps", 2),
                              ("a merge gate", "merge_gates", 3), ("a stop", "stops", 4),
                              ("a dead driver", "stops", 5)):
    item = next((i for i in data[section] if i["issue"] == issue), {})
    info = item.get("put_away_info")
    h.test_result("%s carries the put-away summary" % label, info == put_away.summary(flows[issue]),
                  json.dumps(info))
    if section in ("questions", "human_steps"):
        h.test_result("%s carries its follow-ups and who waits on it" % label,
                      [r["id"] for r in item.get("followups") or []] == ["f1"]
                      and item.get("waited_on_by") == [issue + 100],
                      json.dumps([item.get("followups"), item.get("waited_on_by")]))

h.summarize_and_exit()
