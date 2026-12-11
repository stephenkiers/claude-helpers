#!/usr/bin/env python3
"""
Tower timings in the orchestrator loop: run_forever records one tick record per tick (including
failing ticks) and writes the timing fields into orchestrator.json; a direct tick() records nothing;
an unwritable timing log never stops the loop. Fake gateway, temporary TOWER_HOME and FLOW3_HOME.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-orch-timings-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import reader, store  # noqa: E402

TOWER = TMP / "tower"
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)

h = Harness("Tower orchestrator timings")

try:
    from scripts.tower import timings  # noqa: E402
    from scripts.tower.orchestrator import Orchestrator  # noqa: E402
except Exception as exc:  # expected before the implementation exists
    h.test_result("scripts.tower.timings imports", False, repr(exc))
    h.summarize_and_exit()


class FakeGateway:
    # acquire() reads this flag (main's #675 registry migration); dry run skips the migration so the test
    # writes nothing under $FLOW3_HOME. Reading a flag is not a gateway call.
    dry_run = True

    def __getattr__(self, name: str) -> Any:
        raise AssertionError("gateway.%s must not be called" % name)


def make_flow(repo: str, issue: int, title: str) -> FlowDir:
    flow = FlowDir.create(repo, issue, title, TMP / "root")
    flow.set_flow_state(FlowState(stage="implement", status="running"))
    flow.event("start", note="fake")
    return flow


def timing_rows(repo: str) -> List[Dict[str, Any]]:
    path = TOWER / repo / "timings.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def status(repo: str) -> Dict[str, Any]:
    data = store.read_json(TOWER / repo / "orchestrator.json", {})
    return data if isinstance(data, dict) else {}


def scenario(name: str, fn: Callable[[], None]) -> None:
    try:
        fn()
    except Exception:
        h.test_result("%s ran without an unexpected exception" % name, False, traceback.format_exc())


# ---- T9: one tick, a fake clock --------------------------------------------------------------------
def t9() -> None:
    repo = "timed"
    make_flow(repo, 1, "One")
    make_flow(repo, 2, "Two")
    state = {"t": 1000.0, "reads": 0}
    real_snapshot = reader.snapshot

    def snapshot(r: str, *a: Any, **k: Any) -> Any:
        state["t"] += 0.1  # every read of the flows takes exactly 100 ms on the fake clock
        state["reads"] += 1
        return real_snapshot(r, *a, **k)

    old_clock, reader.snapshot = timings.clock, snapshot
    timings.clock = lambda: state["t"]
    try:
        Orchestrator(repo, str(TMP / "repos" / repo), FakeGateway(), {}).run_forever(poll_secs=7, max_ticks=1)
    finally:
        timings.clock, reader.snapshot = old_clock, real_snapshot

    rows = [r for r in timing_rows(repo) if r.get("kind") == "tick"]
    h.test_result("run_forever(max_ticks=1) writes exactly one tick record", len(rows) == 1, repr(rows))
    row = rows[0] if rows else {}
    expected_ms = round(100.0 * state["reads"], 1)
    h.test_result("the tick record has the exact elapsed ms", row.get("ms") == expected_ms,
                  repr((row, expected_ms)))
    read_ms = row.get("read_ms")
    h.test_result("the tick record has a read_ms that is whole reads of 100 ms, within the tick",
                  isinstance(read_ms, (int, float)) and 0 < read_ms <= expected_ms and
                  round(read_ms) % 100 == 0, repr(row))
    h.test_result("the tick record's flows is the fixture's flow count", row.get("flows") == 2, repr(row))
    h.test_result("the tick record names the repo", row.get("repo") == repo, repr(row))
    st = status(repo)
    h.test_result("orchestrator.json gets last_tick_ms and last_read_ms matching the record",
                  st.get("last_tick_ms") == row.get("ms") and st.get("last_read_ms") == row.get("read_ms"),
                  repr(st))
    h.test_result("orchestrator.json gets poll_secs as passed", st.get("poll_secs") == 7, repr(st))
    h.test_result("latest_tick reads the same values back",
                  timings.latest_tick(repo).get("tick_ms") == row.get("ms") and
                  timings.latest_tick(repo).get("poll_secs") == 7, repr(timings.latest_tick(repo)))


# ---- T10: a raising tick is still recorded ---------------------------------------------------------
def t10() -> None:
    repo = "failing"
    real_snapshot = reader.snapshot

    def boom(r: str, *a: Any, **k: Any) -> Any:
        raise RuntimeError("snapshot blew up")

    reader.snapshot = boom
    try:
        Orchestrator(repo, str(TMP / "repos" / repo), FakeGateway(), {}).run_forever(poll_secs=0, max_ticks=3)
        raised = ""
    except Exception as exc:
        raised = repr(exc)
    finally:
        reader.snapshot = real_snapshot
    h.test_result("run_forever keeps going when ticks raise", not raised, raised)
    rows = [r for r in timing_rows(repo) if r.get("kind") == "tick"]
    h.test_result("every failing tick is still recorded as a tick record", len(rows) == 3, repr(rows))
    h.test_result("failing tick records carry a non-negative ms",
                  all(isinstance(r.get("ms"), (int, float)) and r["ms"] >= 0 for r in rows), repr(rows))
    st = status(repo)
    h.test_result("orchestrator.json has timing fields after failing ticks",
                  isinstance(st.get("last_tick_ms"), (int, float)) and st.get("poll_secs") == 0, repr(st))
    h.test_result("the failure is still recorded as last_error", "snapshot blew up" in str(st.get("last_error")),
                  repr(st))


# ---- T11: direct tick writes nothing; unwritable log does not stop the loop -------------------------
def t11() -> None:
    repo = "direct"
    make_flow(repo, 3, "Three")
    orch = Orchestrator(repo, str(TMP / "repos" / repo), FakeGateway(), {})
    orch.tick(NOW)
    h.test_result("a direct tick(now) writes no timings.jsonl", not (TOWER / repo / "timings.jsonl").exists())

    repo = "unwritable"
    make_flow(repo, 4, "Four")
    (TOWER / repo).mkdir(parents=True, exist_ok=True)
    timings.log_path(repo).mkdir()  # a directory where the log file should be
    orch = Orchestrator(repo, str(TMP / "repos" / repo), FakeGateway(), {})
    count = {"n": 0}
    original = orch.tick

    def counting(now: datetime) -> Any:
        count["n"] += 1
        return original(now)

    orch.tick = counting  # type: ignore[method-assign]
    try:
        orch.run_forever(poll_secs=0, max_ticks=3)
        raised = ""
    except Exception as exc:
        raised = repr(exc)
    h.test_result("run_forever with an unwritable timings log completes all its ticks",
                  not raised and count["n"] == 3, raised or repr(count))


scenario("T9", t9)
scenario("T10", t10)
scenario("T11", t11)

h.summarize_and_exit()
