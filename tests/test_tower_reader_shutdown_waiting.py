#!/usr/bin/env python3
"""T9: Tower's reader during a shutdown: a waiting flow is held and not Needs You; a skipped flow shows why."""
import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-reader-shutdown-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import record, shutdown  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, make_stop  # noqa: E402
from scripts.tower import needs, reader  # noqa: E402

h = Harness("Tower reader shutdown waiting")
REPO = "proj"
WAITING, SKIPPED = 6201, 6202
SKIP_REASON = "worktree was deleted"
HOLD_KEYS = {"id", "repo", "scope", "target", "reason", "placed_at", "placed_by"}


def parked(issue: int) -> FlowDir:
    flow = FlowDir.create(REPO, issue, "Flow %d" % issue, TMP / "root")
    stop = make_stop("held", "parked at a step boundary", "worktree", "flow3 resume %s %d" % (REPO, issue))
    flow.set_flow_state(FlowState(stage="worktree", status="stopped", stop=stop))
    record.write_stop(flow, stop)
    return flow


def view() -> Any:
    """(flow rows by issue, Needs You entries by issue), as Tower builds them."""
    snap = reader.snapshot(REPO)
    queue = needs.queue({REPO: snap}, {}, {}, datetime.now(timezone.utc), top=0, with_entries=True)
    return {r["issue"]: r for r in snap["flows"]}, {e["issue"]: e for e in queue["entries"]}


def shutdown_holds(row: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [x for x in row.get("held_by") or [] if x.get("scope") == "shutdown"]


def check_waiting(phase: str) -> None:
    rows, entries = view()
    holds = shutdown_holds(rows[WAITING])
    h.test_result(phase + ": a waiting flow has one shutdown held_by entry",
                  len(holds) == 1 and HOLD_KEYS <= set(holds[0]) and holds[0]["repo"] == REPO, repr(holds))
    h.test_result(phase + ": a waiting flow is not in Needs You", WAITING not in entries, repr(entries))
    h.test_result(phase + ": a waiting flow has no shutdown_skip", not rows[WAITING].get("shutdown_skip"),
                  repr(rows[WAITING]))


waiting, skipped = parked(WAITING), parked(SKIPPED)

shutdown.begin([])
shutdown.add_pending(REPO, WAITING, waiting.name)
check_waiting("draining")

shutdown.add_pending(REPO, SKIPPED, skipped.name)
shutdown.mark(REPO, SKIPPED, "skipped", reason=SKIP_REASON)
shutdown.set_phase("starting")
check_waiting("starting")

rows, entries = view()
h.test_result("a skipped flow has no waiting entry", not shutdown_holds(rows[SKIPPED]), repr(rows[SKIPPED]))
h.test_result("a skipped flow stays in Needs You", SKIPPED in entries, repr(entries))
h.test_result("a skipped flow's row carries shutdown_skip",
              rows[SKIPPED].get("shutdown_skip") == SKIP_REASON, repr(rows[SKIPPED]))
h.test_result("a skipped flow's Needs You entry carries shutdown_skip",
              entries.get(SKIPPED, {}).get("shutdown_skip") == SKIP_REASON, repr(entries.get(SKIPPED)))

h.summarize_and_exit()
