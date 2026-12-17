#!/usr/bin/env python3
"""Tower and flow3: ticket priority is a whole number 0-100 at every boundary (#1129).

Covers the command queue and orchestrator (12), the add plan (13), the flow3 gateway's FLOW3_PRIORITY env
(14), Needs You ordering and hidden repos (15) and one end-to-end walk from `flow3 priority` to the runner
band of the next driver Tower starts (19). No model is called and no flow is driven: the gateway's runner
is a recording fake, and the only real subprocess is the `flow3 priority` registry command.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import subprocess
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-prio-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ.pop("FLOW3_PRIORITY", None)  # a leaked value would hide a missing one
for _d in ("flow3", "tower", "userhome", "root"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import runner as flow3_runner  # noqa: E402
from scripts.flow3.provider import LocalProvider  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import addplan, commands, needs, tickets  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402
from scripts.tower.flow3cli import Gateway  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

h = Harness("Tower priority is a number (#1129)")
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)
TOWER = TMP / "tower"


# ---- fixtures -----------------------------------------------------------------------------------
def scenario(fn):
    try:
        fn()
    except BaseException:
        h.test_result("%s ran without an unexpected exception" % fn.__name__, False, traceback.format_exc())
    return fn


def make_flow(repo: str, issue: int, title: str, stage: str = "implement", status: str = "running") -> FlowDir:
    flow = FlowDir.create(repo, issue, title, TMP / "root")
    flow.set_flow_state(FlowState(stage=stage, status=status))
    flow.event("start", note="fake")
    return flow


def ticket(repo: str, issue: int) -> Dict[str, Any]:
    return next((t for t in tickets.load(repo) if t["issue"] == issue), {})


def result_of(repo: str, cid: str) -> Dict[str, Any]:
    for which in ("commands-done", "commands-rejected"):
        d = TOWER / repo / which
        for p in sorted(d.glob("*-%s.json" % cid)) if d.exists() else []:
            row = json.loads(p.read_text())
            return row if isinstance(row, dict) else {}
    return {}


class FakeGateway:
    """Records launches; every call succeeds."""
    dry_run = False

    def __init__(self) -> None:
        self.launched: List[Tuple[int, Any]] = []

    def run_detached(self, repo_root, issue, title, priority, repo=None):
        self.launched.append((issue, priority))
        return {"argv": [], "exit": 0, "stdout": "", "stderr": "", "dry_run": False}


def orch(repo: str, gateway: Any, max_running: int = 10) -> Orchestrator:
    return Orchestrator(repo, TMP / "root", gateway, cfg={"max_running": max_running},
                        issue_states=lambda numbers: {n: "open" for n in numbers})


class Recorder:
    """A gateway runner that records (argv, env) and runs nothing."""

    def __init__(self) -> None:
        self.calls: List[Tuple[List[str], Dict[str, str]]] = []

    def __call__(self, argv, stdin_bytes, env, timeout, cwd):
        self.calls.append((list(argv), dict(env)))
        return 0, "", ""

    def last_env(self) -> Dict[str, str]:
        return self.calls[-1][1] if self.calls else {}


def provider(name: str, issues: Dict[int, str]) -> LocalProvider:
    p = LocalProvider(TMP / name, name)
    for n, body in issues.items():
        (p.data / "issues" / f"{n}.md").write_text(f"# Title {n}\n\n{body}\n", encoding="utf-8")
    return p


# ---- 12. the command queue and the orchestrator -------------------------------------------------
@scenario
def statement_12_commands():
    repo = "p12.repo"
    gw = FakeGateway()
    o = orch(repo, gw)
    commands.submit(repo, "pause", {"paused": True})  # apply commands, launch nothing

    c_add = commands.submit(repo, "add", {"issue": 1, "title": "One", "priority": "high"})
    o.tick(NOW)
    h.test_result("12 add with priority 'high' validates and applies as 65",
                  result_of(repo, c_add).get("result", {}).get("ok") is True and ticket(repo, 1).get("priority") == 65,
                  repr((result_of(repo, c_add), ticket(repo, 1))))
    h.test_result("12 add 'high' is stored as the int 65, not a word",
                  type(ticket(repo, 1).get("priority")) is int, repr(ticket(repo, 1)))

    c_set = commands.submit(repo, "set_priority", {"issue": 1, "priority": 70})
    o.tick(NOW)
    h.test_result("12 set_priority 70 sets 70",
                  result_of(repo, c_set).get("result", {}).get("ok") is True and ticket(repo, 1).get("priority") == 70,
                  repr((result_of(repo, c_set), ticket(repo, 1))))

    try:
        commands.submit(repo, "set_priority", {"issue": 1, "priority": 101})
        refused = False
    except ValueError:
        refused = True
    h.test_result("12 set_priority 101 is refused at submit", refused)

    # A set_priority 101 that reaches the queue anyway (hand-written file) is rejected on claim, never applied.
    cid = "abcdef0123456789"
    pending_dir = TOWER / repo / "commands"
    pending_dir.mkdir(parents=True, exist_ok=True)
    (pending_dir / ("%020d-%s.json" % (99999999999999999, cid))).write_text(json.dumps(
        {"id": cid, "kind": "set_priority", "payload": {"issue": 1, "priority": 101},
         "ts": 99999999999999999, "ttl_secs": None}))
    o.tick(NOW)
    rec = result_of(repo, cid)
    h.test_result("12 a queued set_priority 101 is rejected and leaves the ticket at 70",
                  rec.get("status") == "rejected" and ticket(repo, 1).get("priority") == 70,
                  repr((rec, ticket(repo, 1))))

    # An add on a row already at 70 (a live flow3 row) with no priority key, or a null one, keeps 70.
    for issue, payload in ((2, {"issue": 2, "title": "Two"}),
                           (3, {"issue": 3, "title": "Three", "priority": None})):
        make_flow(repo, issue, payload["title"])
        tickets.set_priority(repo, issue, 70)
        c = commands.submit(repo, "add", payload)
        o.tick(NOW)
        label = "no priority key" if "priority" not in payload else "a null priority"
        h.test_result("12 add with %s on a row at 70 leaves 70" % label,
                      result_of(repo, c).get("result", {}).get("ok") is True
                      and ticket(repo, issue).get("priority") == 70,
                      repr((result_of(repo, c), ticket(repo, issue))))


# ---- 13. the add plan -----------------------------------------------------------------------------
@scenario
def statement_13_addplan():
    repo = "p13.repo"
    p = provider("prov13", {1: "Requires: #2\nBlocked by #3", 2: "", 3: ""})
    plan = addplan.build(repo, 1, p)
    pulled = [a for a in plan["accept"] if a["issue"] != 1]
    h.test_result("13 build with no priority: pulled-in tickets carry no priority key",
                  [a["issue"] for a in pulled] and all("priority" not in a for a in pulled),
                  repr(plan["accept"]))
    root = [a for a in plan["accept"] if a["issue"] == 1]
    h.test_result("13 build with no priority: the root payload carries no priority key either",
                  root and "priority" not in root[0], repr(root))

    # #2 gets stored at 70 by flow3 before the plan is applied (flow3 started it meanwhile).
    make_flow(repo, 2, "Title 2")
    tickets.set_priority(repo, 2, 70)
    o = orch(repo, FakeGateway())
    commands.submit(repo, "pause", {"paused": True})
    ids = [commands.submit(repo, "add", dict(a)) for a in plan["accept"]]
    o.tick(NOW)
    h.test_result("13 applying the plan completes every add",
                  all(result_of(repo, c).get("result", {}).get("ok") is True for c in ids),
                  repr([result_of(repo, c) for c in ids]))
    h.test_result("13 a pulled-in ticket already stored at 70 stays 70 after the plan is applied",
                  ticket(repo, 2).get("priority") == 70, repr(ticket(repo, 2)))
    h.test_result("13 a pulled-in ticket new to the registry gets the default 30",
                  ticket(repo, 3).get("priority") == tickets.PRIORITY_DEFAULT == 30, repr(ticket(repo, 3)))

    # Epic variant: a sub-issue flow3 is running at 70 is adopted by the epic add and keeps 70.
    repo_e = "p13e.repo"
    pe = provider("prov13e", {10: "", 11: ""})
    (pe.data / "issues" / "10.subissues.json").write_text(json.dumps([11]))
    make_flow(repo_e, 11, "Title 11")
    tickets.set_priority(repo_e, 11, 70)
    eplan = addplan.build(repo_e, 10, pe, epic=True)
    sub = [a for a in eplan["accept"] if a["issue"] == 11]
    h.test_result("13 epic build offers the running sub-issue with no priority key",
                  bool(sub) and "priority" not in sub[0], repr(eplan["accept"]))
    oe = orch(repo_e, FakeGateway())
    commands.submit(repo_e, "pause", {"paused": True})
    eids = [commands.submit(repo_e, "add", dict(a)) for a in eplan["accept"]]
    oe.tick(NOW)
    h.test_result("13 an adopted sub-issue stored at 70 stays 70 after the epic plan is applied",
                  ticket(repo_e, 11).get("priority") == 70
                  and all(result_of(repo_e, c).get("result", {}).get("ok") is True for c in eids),
                  repr((ticket(repo_e, 11), [result_of(repo_e, c) for c in eids])))


# ---- 14. the gateway's FLOW3_PRIORITY env ---------------------------------------------------------
@scenario
def statement_14_gateway_env():
    rec = Recorder()
    gw = Gateway(dry_run=False, runner=rec)
    calls = {
        "run_detached": lambda p: gw.run_detached(str(TMP / "root"), 5, "Five", p, repo="g.repo"),
        "resume": lambda p: gw.resume("g.repo", 5, priority=p),
        "reply": lambda p: gw.reply("g.repo", 5, "go", priority=p),
        "answer_option": lambda p: gw.answer_option("g.repo", 5, "q1", "a", priority=p),
        "merge": lambda p: gw.merge("g.repo", 5, "merge", "", priority=p),
    }
    for name, call in calls.items():
        call(0)
        h.test_result("14 %s with priority 0 passes FLOW3_PRIORITY='0'" % name,
                      rec.last_env().get("FLOW3_PRIORITY") == "0", repr(rec.last_env().get("FLOW3_PRIORITY")))
        call(None)
        h.test_result("14 %s with priority None passes no FLOW3_PRIORITY" % name,
                      "FLOW3_PRIORITY" not in rec.last_env(), repr(rec.last_env().get("FLOW3_PRIORITY")))
        call(100)
        h.test_result("14 %s with priority 100 passes FLOW3_PRIORITY='100'" % name,
                      rec.last_env().get("FLOW3_PRIORITY") == "100", repr(rec.last_env().get("FLOW3_PRIORITY")))
        h.test_result("14 %s keeps HOME in the child env" % name,
                      rec.last_env().get("HOME") == os.environ["HOME"], repr(rec.last_env().get("HOME")))

    # Through the orchestrator: a ticket at 0 launches with FLOW3_PRIORITY="0".
    repo = "p14.repo"
    tickets.add(repo, 7, "Seven", 0)
    rec2 = Recorder()
    orch(repo, Gateway(dry_run=False, runner=rec2)).tick(NOW)
    runs = [c for c in rec2.calls if "run" in c[0]]
    h.test_result("14 the orchestrator launches a ticket at 0 with FLOW3_PRIORITY='0'",
                  len(runs) == 1 and runs[0][1].get("FLOW3_PRIORITY") == "0",
                  repr([(a, e.get("FLOW3_PRIORITY")) for a, e in rec2.calls]))


# ---- 15. Needs You ordering and hidden repos ------------------------------------------------------
def _item(repo: str, issue: int, hours: float = 1.0) -> Dict[str, Any]:
    return {"flow": "%d-x-abc" % issue, "repo": repo, "issue": issue, "title": "T%d" % issue,
            "stage": "implement", "since": (NOW - timedelta(hours=hours)).isoformat()}


def _question(repo: str, issue: int, hours: float = 1.0) -> Dict[str, Any]:
    item = _item(repo, issue, hours)
    item.update(cards=[{"id": "q1", "status": "open", "question": "Q?"}], markdown="", note="")
    return item


def _stop(repo: str, issue: int) -> Dict[str, Any]:
    item = _item(repo, issue)
    item.update(cls="check", reason="failed", evidence=None, resume_command="")
    return item


def _snap(repo: str, questions=(), stops=()) -> Dict[str, Any]:
    return {"repo": repo, "flows": [], "questions": list(questions), "merge_gates": [], "stops": list(stops)}


def _tk(issue: int, priority: int) -> Dict[str, Any]:
    return {"issue": issue, "title": "T%d" % issue, "priority": priority, "requires": [],
            "added": "2026-01-01T00:00:00+00:00", "state": "launched"}


@scenario
def statement_15_needs():
    # 65 waits longer, so only the priority can put 70 first.
    snaps = {"a": _snap("a", questions=[_question("a", 1, hours=1.0), _question("a", 2, hours=9.0)])}
    res = needs.queue(snaps, {"a": [_tk(1, 70), _tk(2, 65)]}, {}, NOW, top=5)
    h.test_result("15 Needs You orders a 70 entry before a 65 entry",
                  [e["issue"] for e in res["top"]] == [1, 2], repr([(e["issue"], e["priority"]) for e in res["top"]]))
    res2 = needs.queue({"a": _snap("a", questions=[_question("a", 2, hours=9.0), _question("a", 1)])},
                       {"a": [_tk(1, 70), _tk(2, 65)]}, {}, NOW, top=5)
    h.test_result("15 the 70-before-65 order does not depend on snapshot order",
                  [e["issue"] for e in res2["top"]] == [1, 2], repr([e["issue"] for e in res2["top"]]))

    view = {"repos": {"hid": {"shown": False}}}
    hidden = {"hid": _snap("hid", questions=[_question("hid", 1), _question("hid", 2)], stops=[_stop("hid", 3)])}
    res3 = needs.queue(hidden, {"hid": [_tk(1, 100), _tk(2, 99), _tk(3, 99)]}, view, NOW, top=10,
                       with_entries=True)
    shown = {e["issue"] for e in res3["entries"]}
    h.test_result("15 a hidden repo's card at 100 is not shown", 1 not in shown, repr(sorted(shown)))
    h.test_result("15 a hidden repo's card at 99 is not shown", 2 not in shown, repr(sorted(shown)))
    h.test_result("15 a hidden repo's stop at 99 is not shown", 3 not in shown, repr(sorted(shown)))
    h.test_result("15 a hidden repo's 99 card is not counted in rest either",
                  res3["rest"].get("hid", {}).get("question", 0) == 0, repr(res3["rest"]))


# ---- 19. end to end: flow3 priority -> Tower snapshot -> driver env -> runner band ------------------
@scenario
def statement_19_end_to_end():
    repo = "p19.repo"
    tickets.add(repo, 42, "Forty-two")  # queued Tower ticket at the default 30
    o = orch(repo, FakeGateway())
    commands.submit(repo, "pause", {"paused": True})
    o.tick(NOW)  # writes control.json, so the server knows the repo; launches nothing

    env = dict(os.environ)  # keeps HOME, FLOW3_HOME and TOWER_HOME
    env.pop("FLOW3_PRIORITY", None)
    proc = subprocess.run([sys.executable, "-m", "scripts.flow3", "priority", "42", "70", "--repo", repo],
                          cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120, check=False)
    h.test_result("19 `flow3 priority 42 70 --repo` exits 0", proc.returncode == 0,
                  "exit %s\n%s\n%s" % (proc.returncode, proc.stdout, proc.stderr))
    h.test_result("19 the registry holds 70 after `flow3 priority`", ticket(repo, 42).get("priority") == 70,
                  repr(ticket(repo, 42)))

    snap = tower_server.TowerApp(8765, dist_dir=None).snapshot()
    rows = [t for t in (snap.get("tickets") or {}).get(repo, []) if t.get("issue") == 42]
    h.test_result("19 Tower's snapshot reports 70 for the ticket",
                  len(rows) == 1 and rows[0].get("priority") == 70, repr(rows))

    rec = Recorder()
    o2 = orch(repo, Gateway(dry_run=False, runner=rec))
    commands.submit(repo, "pause", {"paused": False})
    summary = o2.tick(NOW)
    runs = [c for c in rec.calls if "run" in c[0]]
    got = runs[0][1].get("FLOW3_PRIORITY") if runs else None
    h.test_result("19 the next driver Tower starts for it receives FLOW3_PRIORITY='70'",
                  summary.get("launched") == [42] and len(runs) == 1 and got == "70",
                  repr((summary, [(a, e.get("FLOW3_PRIORITY")) for a, e in rec.calls])))

    saved = os.environ.get("FLOW3_PRIORITY")
    try:
        if got is not None:
            os.environ["FLOW3_PRIORITY"] = got
        band = flow3_runner.current_priority()
    finally:
        if saved is None:
            os.environ.pop("FLOW3_PRIORITY", None)
        else:
            os.environ["FLOW3_PRIORITY"] = saved
    h.test_result("19 that driver's runner band is high", got == "70" and band == "high", repr((got, band)))


h.summarize_and_exit()
