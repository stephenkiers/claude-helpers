#!/usr/bin/env python3
"""
Tower timings hardening: a restart clears old timings, a partial tick reports no read_ms, tick and
snapshot count the same flows, a failed snapshot read records flows null, and summaries skip it.
Fake gateway, temporary TOWER_HOME and FLOW3_HOME.
"""
import json
import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir("tower-timings-hardening-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for sub in ("userhome", "flow3", "tower"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import reader  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

TOWER = TMP / "tower"
h = Harness("Tower timings hardening")

try:
    from scripts.tower import timings  # noqa: E402
    from scripts.tower.orchestrator import Orchestrator  # noqa: E402
except Exception as exc:  # expected before the implementation exists
    h.test_result("scripts.tower.timings imports", False, repr(exc))
    h.summarize_and_exit()


class FakeGateway:
    dry_run = True  # acquire() reads this flag; dry run skips the registry migration

    def __getattr__(self, name: str) -> Any:
        raise AssertionError("gateway.%s must not be called" % name)


def make_flow(repo: str, issue: int) -> None:
    flow = FlowDir.create(repo, issue, "Issue %d" % issue, TMP / "root")
    flow.set_flow_state(FlowState(stage="implement", status="running"))
    flow.event("start", note="fake")


def register(repo: str) -> None:
    (TOWER / repo).mkdir(parents=True, exist_ok=True)
    (TOWER / repo / "control.json").write_text(json.dumps({"paused": False}))


def orchestrator(repo: str) -> Any:
    return Orchestrator(repo, str(TMP / "repos" / repo), FakeGateway(), {})


def new_app() -> Any:
    return tower_server.TowerApp(8787, dist_dir=TMP / "no-dist")


def rows(repo: str, kind: str) -> List[Dict[str, Any]]:
    path = TOWER / repo / "timings.jsonl"
    if not path.is_file():
        return []
    parsed = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return [r for r in parsed if r.get("kind") == kind]


def status(repo: str) -> Dict[str, Any]:
    return json.loads((TOWER / repo / "orchestrator.json").read_text())


def with_snapshot(fake: Callable[..., Any], fn: Callable[[], None]) -> None:
    real = reader.snapshot
    reader.snapshot = fake
    try:
        fn()
    finally:
        reader.snapshot = real


def scenario(name: str, fn: Callable[[], None]) -> None:
    try:
        fn()
    except Exception:
        h.test_result("%s ran without an unexpected exception" % name, False, traceback.format_exc())


# ---- T1: a restart clears old timings ---------------------------------------------------------------
def t1() -> None:
    repo = "restarted"
    register(repo)
    (TOWER / repo / "orchestrator.json").write_text(
        json.dumps({"last_tick_ms": 900, "last_read_ms": 800, "poll_secs": 5}))
    orch = orchestrator(repo)
    orch.acquire()
    try:
        st = status(repo)
        h.test_result("T1: after acquire orchestrator.json says running", st.get("running") is True, repr(st))
        h.test_result("T1: acquire nulls the old timing fields",
                      all(st.get(k) is None for k in ("last_tick_ms", "last_read_ms", "poll_secs")), repr(st))
        latest = timings.latest_tick(repo)
        h.test_result("T1: latest_tick returns all None",
                      latest == {"tick_ms": None, "read_ms": None, "poll_secs": None}, repr(latest))
        got = new_app().snapshot()["timings"]["repos"].get(repo) or {}
        h.test_result("T1: the server snapshot shows no read or tick time and not slow",
                      "read_ms" in got and got["read_ms"] is None and "tick_ms" in got
                      and got["tick_ms"] is None and got.get("slow") is False, repr(got))
    finally:
        orch.release()


# ---- T2: a partial tick reports no read_ms ----------------------------------------------------------
def t2() -> None:
    repo = "partial"
    make_flow(repo, 1)
    real = reader.snapshot
    calls = {"n": 0}

    def second_fails(r: str) -> Any:
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("second read blew up")
        return real(r)

    with_snapshot(second_fails, lambda: orchestrator(repo).run_forever(poll_secs=0, max_ticks=1))
    ticks = rows(repo, "tick")
    h.test_result("T2: a partial tick's record has read_ms null",
                  len(ticks) == 1 and "read_ms" in ticks[0] and ticks[0]["read_ms"] is None, repr(ticks))
    st = status(repo)
    h.test_result("T2: a partial tick leaves last_read_ms null",
                  "last_read_ms" in st and st["last_read_ms"] is None, repr(st))

    repo = "complete"
    make_flow(repo, 1)
    orchestrator(repo).run_forever(poll_secs=0, max_ticks=1)
    ticks = rows(repo, "tick")
    read_ms = ticks[0].get("read_ms") if len(ticks) == 1 else None
    h.test_result("T2: with both reads succeeding read_ms is a number >= 0",
                  isinstance(read_ms, (int, float)) and read_ms >= 0, repr(ticks))


# ---- T3: tick and snapshot count the same flows -----------------------------------------------------
def t3() -> None:
    repo = "counted"
    for issue in (1, 2, 3):
        make_flow(repo, issue)
    register(repo)
    real = reader.snapshot

    def one_unreadable(r: str) -> Any:
        snap = real(r)
        if r == repo:
            snap["flows"] = [f if f["issue"] != 3 else
                             {"name": f["name"], "repo": r, "status": "unreadable", "error": "ValueError: bad"}
                             for f in snap["flows"]]
        return snap

    def run() -> None:
        orchestrator(repo).run_forever(poll_secs=0, max_ticks=1)
        new_app().snapshot()

    with_snapshot(one_unreadable, run)
    for kind in ("tick", "snapshot"):
        got = rows(repo, kind)
        h.test_result("T3: the %s record counts only the 2 readable flows" % kind,
                      len(got) == 1 and got[0].get("flows") == 2, repr(got))


# ---- T4: a failed snapshot read records flows null --------------------------------------------------
def t4() -> None:
    repo = "broken"
    register(repo)
    real = reader.snapshot

    def broken(r: str) -> Any:
        if r == repo:
            raise RuntimeError("cannot read flows")
        return real(r)

    out: Dict[str, Any] = {}
    with_snapshot(broken, lambda: out.update(snap=new_app().snapshot()))
    h.test_result("T4: the server snapshot still returns",
                  repo in (out.get("snap") or {}).get("repos", []), repr(sorted(out.get("snap") or {})))
    got = rows(repo, "snapshot")
    h.test_result("T4: the failed repo's snapshot record has flows null",
                  len(got) == 1 and "flows" in got[0] and got[0]["flows"] is None, repr(got))


# ---- T5: summaries skip failed reads ----------------------------------------------------------------
def t5() -> None:
    repo = "summed"
    timings.record(repo, "snapshot", 10.0, None)
    timings.record(repo, "snapshot", 20.0, 0)
    timings.record(repo, "tick", 30.0, 1, read_ms=5.0)
    recent = timings.read_recent(repo)
    snapshot_ms = [r.get("ms") for r in recent.get("snapshot", [])]
    h.test_result("T5: read_recent keeps only the flows-0 snapshot row", snapshot_ms == [20.0], repr(recent))
    tick_ms = [r.get("ms") for r in recent.get("tick", [])]
    h.test_result("T5: read_recent keeps the tick row", tick_ms == [30.0], repr(recent))
    logged = rows(repo, "snapshot")
    h.test_result("T5: the flows-null row is still in the log file",
                  [r.get("flows") for r in logged] == [None, 0], repr(logged))
    proc = subprocess.run([sys.executable, "-m", "scripts.tower", "timings"], cwd=str(ROOT),
                          capture_output=True, text=True, timeout=60, check=False)
    found = [ln.split() for ln in proc.stdout.splitlines() if ln.split()[:2] == [repo, "snapshot"]]
    h.test_result("T5: tower timings shows snapshot n == 1",
                  proc.returncode == 0 and len(found) == 1 and found[0][2] == "1",
                  repr((proc.returncode, proc.stdout, proc.stderr)))


scenario("T1", t1)
scenario("T2", t2)
scenario("T3", t3)
scenario("T4", t4)
scenario("T5", t5)

h.summarize_and_exit()
