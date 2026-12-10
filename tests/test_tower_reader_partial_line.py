#!/usr/bin/env python3
"""
Tower reader: a truncated last events line, row/detail agreement, and malformed state.json documents.
"""
import fcntl
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-reader-partial-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import reader  # noqa: E402

CREATED = "2026-01-01T00:00:00+00:00"
EVENTS: List[Dict[str, Any]] = [
    {"ts": "2026-01-01T00:01:00+00:00", "kind": "stage_start", "stage": "implement"},
    {"ts": "2026-01-01T00:02:00+00:00", "kind": "call", "cost_usd": 1.25},
    {"ts": "2026-01-01T00:03:00+00:00", "kind": "call", "cost_usd": 0.5},
]
# cut off mid-write: no closing brace, no newline
PARTIAL = '{"ts": "2026-01-01T00:09:00+00:00", "kind": "call", "cost_usd": 7'
SHARED = ("cost_usd", "created", "last_activity", "alive", "issue", "title", "stage", "status")


def make_flow(repo: str, issue: int, title: str, stage: str, status: str, tail: str = "") -> FlowDir:
    flow = FlowDir.create(repo, issue, title, TMP / "root")
    flow.set_flow_state(FlowState(stage=stage, status=status))
    flow.set("created", CREATED)
    text = "".join(json.dumps(e) + "\n" for e in EVENTS) + tail
    (flow.path / "events.jsonl").write_text(text)
    return flow


def rows_by_name(repo: str) -> Dict[str, Dict[str, Any]]:
    return {r["name"]: r for r in reader.snapshot(repo)["flows"]}


def detail_of(repo: str, name: str) -> Dict[str, Any]:
    """flow_detail, or {"raised": ...} so that a failure is reported and the other tests still run."""
    try:
        return reader.flow_detail(repo, name)
    except Exception as exc:
        return {"raised": repr(exc)}


h = Harness("Tower reader: partial events line")

# ---- T4: a truncated last line ------------------------------------------------------------------
partial = make_flow("alpha", 1, "Partial running", "implement", "running", tail=PARTIAL)
row = rows_by_name("alpha").get(partial.name, {})
h.test_result("a flow with a partial last events line is listed and not unreadable",
              bool(row) and row.get("status") == "running", repr(row))
h.test_result("its cost_usd counts the complete lines only", row.get("cost_usd") == 1.75, repr(row))
h.test_result("its last_activity is the last complete line's ts",
              row.get("last_activity") == "2026-01-01T00:03:00+00:00", repr(row))
h.test_result("its elapsed_secs runs to the last complete line", row.get("elapsed_secs") == 180.0, repr(row))
detail = detail_of("alpha", partial.name)
h.test_result("flow_detail succeeds for the flow with a partial line",
              "raised" not in detail and detail.get("cost_usd") == 1.75 and detail.get("total_secs") == 180.0,
              repr(detail))

# ---- T9: flow_detail agrees with the snapshot row ------------------------------------------------
make_flow("alpha", 2, "Waiting", "plan", "waiting_human")
make_flow("alpha", 3, "Gate", "merge_gate", "merge_gate")
make_flow("alpha", 4, "Stopped", "fix", "stopped", tail=PARTIAL)
live = make_flow("alpha", 5, "Live", "implement", "running")
(live.path / ".run.lock").write_text("")
held = os.open(str(live.path / ".run.lock"), os.O_RDWR)
try:
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    rows = rows_by_name("alpha")
    h.test_result("all five flows are listed", len(rows) == 5, repr(sorted(rows)))
    h.test_result("the flow whose run lock is held reads alive", rows.get(live.name, {}).get("alive") is True,
                  repr(rows.get(live.name)))
    for name, row in sorted(rows.items()):
        detail = detail_of("alpha", name)
        differs = {k: (row.get(k), detail.get(k)) for k in SHARED
                   if k not in row or k not in detail or row[k] != detail[k]}
        h.test_result("flow_detail matches the row for %s" % name, not differs,
                      "%r %s" % (differs, detail.get("raised", "")))
        h.test_result("total_secs equals elapsed_secs for %s" % name,
                      "elapsed_secs" in row and detail.get("total_secs") == row["elapsed_secs"],
                      "%r %r" % (row.get("elapsed_secs"), detail.get("total_secs")))
finally:
    os.close(held)

# ---- T10: malformed state.json documents ---------------------------------------------------------
good = make_flow("beta", 1, "Good", "implement", "running")
broken: List[FlowDir] = []
for issue, key, value in ((2, "issue", [1, 2]), (3, "flow", "running"), (4, "flow", ["plan", "running"])):
    flow = make_flow("beta", issue, "Broken %d" % issue, "plan", "running")
    flow.set(key, value)
    broken.append(flow)
try:
    rows = rows_by_name("beta")
    raised = ""
except Exception as exc:
    rows, raised = {}, repr(exc)
h.test_result("snapshot does not raise on a malformed state.json", not raised, raised)
for flow in broken:
    h.test_result("%s is an unreadable row" % flow.name,
                  rows.get(flow.name, {}).get("status") == "unreadable", repr(rows.get(flow.name)))
h.test_result("the good flow is still listed as running", rows.get(good.name, {}).get("status") == "running",
              repr(rows.get(good.name)))

h.summarize_and_exit()
