#!/usr/bin/env python3
"""
Tower server snapshot timings: snapshot()["timings"] reports the previous build's duration and each
repo's latest tick timings (from orchestrator.json); every build appends one 'snapshot' record per
repo; an unwritable timing log never breaks the snapshot. Fake flow3 state, temporary TOWER_HOME.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-server-timings-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for sub in ("userhome", "flow3", "tower"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

TOWER = TMP / "tower"
h = Harness("Tower server timings")

try:
    from scripts.tower import timings  # noqa: E402
except Exception as exc:  # expected before the implementation exists
    h.test_result("scripts.tower.timings imports", False, repr(exc))
    h.summarize_and_exit()


def make_flow(repo: str, issue: int, title: str) -> None:
    flow = FlowDir.create(repo, issue, title, TMP / "root")
    flow.set_flow_state(FlowState(stage="implement", status="running"))
    flow.event("start", note="fake")


def register(repo: str) -> None:
    (TOWER / repo).mkdir(parents=True, exist_ok=True)
    (TOWER / repo / "control.json").write_text(json.dumps({"paused": False}))


def rows(repo: str) -> List[Dict[str, Any]]:
    path = TOWER / repo / "timings.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def write_orch(repo: str, **fields: Any) -> None:
    register(repo)
    (TOWER / repo / "orchestrator.json").write_text(json.dumps(fields))


def new_app() -> Any:
    return tower_server.TowerApp(8787, dist_dir=TMP / "no-dist")


def with_clock(fn: Callable[[], None]) -> None:
    state = {"t": 100.0}

    def fake() -> float:
        state["t"] += 0.1
        return state["t"]

    old = timings.clock
    timings.clock = fake
    try:
        fn()
    finally:
        timings.clock = old


def scenario(name: str, fn: Callable[[], None]) -> None:
    try:
        fn()
    except Exception:
        h.test_result("%s ran without an unexpected exception" % name, False, traceback.format_exc())


def t12() -> None:
    make_flow("snapa", 1, "One")
    make_flow("snapa", 2, "Two")
    make_flow("snapb", 1, "Three")
    register("snapc")  # known, no flows
    out: Dict[str, Any] = {}

    def run() -> None:
        app = new_app()
        out["first"] = app.snapshot()
        out["after_first"] = {r: rows(r) for r in ("snapa", "snapb", "snapc")}
        out["second"] = app.snapshot()
        out["after_second"] = {r: rows(r) for r in ("snapa", "snapb", "snapc")}

    with_clock(run)
    first, second = out["first"], out["second"]
    h.test_result("first snapshot has timings.snapshot_ms None",
                  (first.get("timings") or {}).get("snapshot_ms", "missing") is None, repr(first.get("timings")))
    first_rows = {r: [x for x in v if x.get("kind") == "snapshot"] for r, v in out["after_first"].items()}
    h.test_result("first call appends one snapshot record per known repo",
                  all(len(v) == 1 for v in first_rows.values()), repr(first_rows))
    h.test_result("snapshot records carry each repo's flow count",
                  [first_rows[r][0].get("flows") for r in ("snapa", "snapb", "snapc")] == [2, 1, 0]
                  if all(first_rows.values()) else False, repr(first_rows))
    built_ms = first_rows["snapa"][0].get("ms") if first_rows["snapa"] else None
    got = (second.get("timings") or {}).get("snapshot_ms")
    per_repo_ms = [first_rows[r][0].get("ms") for r in ("snapa", "snapb", "snapc") if first_rows[r]]
    h.test_result("each repo's snapshot record carries its own positive build time",
                  len(per_repo_ms) == 3 and all(isinstance(m, (int, float)) and m > 0 for m in per_repo_ms),
                  repr(per_repo_ms))
    h.test_result("second call's snapshot_ms is the first whole build's duration (>= any one repo's own time)",
                  isinstance(got, (int, float)) and got > 0 and isinstance(built_ms, (int, float))
                  and got >= max(m for m in per_repo_ms if isinstance(m, (int, float))),
                  repr((got, per_repo_ms)))
    h.test_result("second call appends another record per repo",
                  all(len([x for x in v if x.get("kind") == "snapshot"]) == 2 for v in out["after_second"].values()),
                  repr(out["after_second"]))


def t13() -> None:
    app = new_app()
    write_orch("slowrepo", pid=os.getpid(), running=True, last_tick=None, last_error=None,
               last_tick_ms=45, last_read_ms=520, poll_secs=5)
    write_orch("edgerepo", pid=os.getpid(), running=True, last_tick=None, last_error=None,
               last_tick_ms=45, last_read_ms=500, poll_secs=5)
    write_orch("deadrepo", pid=os.getpid(), running=False, last_tick=None, last_error=None,
               last_tick_ms=45, last_read_ms=520, poll_secs=5)
    register("norepo")
    repos = app.snapshot()["timings"]["repos"]
    h.test_result("slow read on a live orchestrator reports every field and slow true",
                  repos.get("slowrepo") == {"tick_ms": 45, "read_ms": 520, "poll_secs": 5,
                                            "threshold_ms": 500.0, "slow": True}, repr(repos.get("slowrepo")))
    edge = repos.get("edgerepo") or {}
    h.test_result("a read of exactly the threshold is not slow",
                  edge.get("read_ms") == 500 and edge.get("slow") is False, repr(edge))
    dead = repos.get("deadrepo") or {}
    h.test_result("an orchestrator that is not alive is never slow",
                  dead.get("read_ms") == 520 and dead.get("slow") is False, repr(dead))
    h.test_result("no orchestrator.json gives all None and slow false",
                  repos.get("norepo") == {"tick_ms": None, "read_ms": None, "poll_secs": None,
                                          "threshold_ms": None, "slow": False}, repr(repos.get("norepo")))


def t14() -> None:
    make_flow("blocked", 1, "One")
    register("blocked")
    (TOWER / "blocked" / "timings.jsonl").mkdir()  # a directory where the log file should be
    snap = new_app().snapshot()
    h.test_result("snapshot still returns when the timings log cannot be written",
                  isinstance(snap, dict) and "blocked" in (snap.get("repos") or [])
                  and "blocked" in (snap.get("flows") or {}) and len(snap["flows"]["blocked"]) == 1
                  and "timings" in snap, repr(sorted(snap)) if isinstance(snap, dict) else repr(snap))


scenario("T12", t12)
scenario("T13", t13)
scenario("T14", t14)
h.summarize_and_exit()
