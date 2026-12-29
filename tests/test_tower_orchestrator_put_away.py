#!/usr/bin/env python3
"""Tower orchestrator: a flow that was put away (`flow3 abandon`) is not launched again."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-orch-put-away-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
for name in ("CLAUDECODE", "FLOW3_ROLE"):  # the suite may itself run inside a Claude session
    os.environ.pop(name, None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

h = Harness("Tower orchestrator: put away")
REPO = "repo-p"
NOW = datetime.now(timezone.utc)
HOUR_AGO = NOW - timedelta(hours=1)
CONTROL = 200  # a queued ticket with no flow: shows that the pass does launch


class FakeGateway:
    def __init__(self):
        self.launched = []

    def run_detached(self, repo_root, issue, title, priority, repo=None):
        self.launched.append(issue)
        return {"exit": 0, "stdout": "", "stderr": "", "dry_run": False}


def launched_flow(issue, stage, status):
    """A flow Tower launched an hour ago, quiet since then (so a `running` one is dead)."""
    tickets.add(REPO, issue, "Ticket")
    flow = FlowDir.create(REPO, issue, "Ticket", TMP / "no-root")
    flow.set_flow_state(FlowState(stage=stage, status=status))
    (flow.path / "events.jsonl").write_text(
        json.dumps({"ts": HOUR_AGO.isoformat(), "kind": "stage_start", "stage": stage}) + "\n")
    tickets.mark_launched(REPO, issue, HOUR_AGO)
    return flow


waiting = launched_flow(101, "plan", "waiting_human")
(waiting.path / "questions.json").write_text(json.dumps(
    {"stage": "plan", "created": "2026-12-01T00:00:00+00:00", "status": "open", "auto": {},
     "cards": [{"id": "q1", "status": "open", "kind": "detail", "decision": "Which store?", "options": []}]}))
launched_flow(102, "merge_gate", "merge_gate")
launched_flow(103, "implement", "running")

refused = []
for issue in (101, 102, 103):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = cli.main(["abandon", str(issue), "--yes", "--repo", REPO], stages={})
    if rc != 0:
        refused.append((issue, out.getvalue()))
h.test_result("T18 the waiting, merge-gate and dead flows are each put away", not refused, str(refused))

tickets.add(REPO, CONTROL, "Still queued")
gateway = FakeGateway()
orch = Orchestrator(REPO, TMP / "no-root", gateway, {"max_running": 10}, issue_states=lambda numbers: {})
orch.tick(NOW)
# A second pass past any launch backoff: a row left behind would be retried by now.
orch.tick(NOW + timedelta(hours=1))
h.test_result("T18 an orchestrator pass launches none of the put-away flows",
              gateway.launched == [CONTROL], str(gateway.launched))

h.summarize_and_exit()
