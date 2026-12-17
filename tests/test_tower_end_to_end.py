#!/usr/bin/env python3
"""Tower T18: end-to-end walk over two fake repos, the socket-free API core and per-repo orchestrators.

No port is bound, no flow3 command is run, no model is called. The gateway is a fake that records its
calls (reply edits the fake questions.json the way flow3 would). All state lives in temporary directories.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

T0 = time.monotonic()
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-e2e-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for sub in ("userhome", "flow3", "tower"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

NOW = datetime.now(timezone.utc)
PORT = 8787
h = Harness("Tower end to end (fake flows)")
A_TITLE, B_TITLE = "Alpha-Zebra-Unique title", "Beta-Quokka-Unique title"


def make_flow(repo: str, issue: int, title: str, stage: str, status: str) -> FlowDir:
    flow = FlowDir.create(repo, issue, title, TMP / "root")
    flow.set_flow_state(FlowState(stage=stage, status=status))
    flow.event("start", note="fake")
    return flow


def write_batch(flow: FlowDir, qtext: str) -> None:
    cards = [{"id": "q1", "decision": qtext, "status": "open", "answer": None, "kind": "choice",
              "themes": ["auth"], "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]}]
    (flow.path / "questions.json").write_text(json.dumps(
        {"stage": "plan", "created": "2026-12-01T00:00:00+00:00", "status": "open", "cards": cards}))


class FakeGateway:
    def __init__(self) -> None:
        self.calls: List[tuple] = []

    @staticmethod
    def _ok(name: str) -> Dict[str, Any]:
        return {"argv": ["flow3", name], "exit": 0, "stdout": "", "stderr": "", "dry_run": False}

    def run_detached(self, repo_root: Any, issue: int, title: str, priority: Any,
                     repo: Optional[str] = None) -> Dict[str, Any]:
        self.calls.append(("run_detached", repo, issue, priority))
        return self._ok("run")

    def resume(self, repo: str, issue: int, priority: Any = None, *, auto: bool = False) -> Dict[str, Any]:
        self.calls.append(("resume", repo, issue))
        return self._ok("resume")

    def reply(self, repo: str, issue: int, text: str, priority: Any = None) -> Dict[str, Any]:
        self.calls.append(("reply", repo, issue, text))
        flow = FlowDir.find(repo, issue)
        assert flow is not None
        path = flow.path / "questions.json"
        batch = json.loads(path.read_text())
        for c in batch["cards"]:
            c["status"], c["answer"] = "answered", {"option_id": "a", "text": "A", "source": "human"}
        path.write_text(json.dumps(batch))
        return self._ok("reply")

    def answer_option(self, repo: str, issue: int, card: str, option: str,
                      priority: Any = None) -> Dict[str, Any]:
        self.calls.append(("answer_option", repo, issue, card, option))
        return self._ok("answer_option")

    def merge(self, repo: str, issue: int, action: str, notes: str) -> Dict[str, Any]:
        self.calls.append(("merge", repo, issue, action, notes))
        return self._ok("merge")

    def named(self, name: str, repo: Optional[str] = None) -> List[tuple]:
        return [c for c in self.calls if c[0] == name and (repo is None or c[1] == repo)]


# ---- fixtures: two fake repos --------------------------------------------------------------------
a_flow = make_flow("alpha", 1, A_TITLE, "plan", "waiting_human")
write_batch(a_flow, "Alpha-Zebra-Unique question?")
b_flow = make_flow("beta", 1, B_TITLE, "plan", "waiting_human")
write_batch(b_flow, "Beta-Quokka-Unique question?")
recent = (NOW - timedelta(days=1)).isoformat()
for repo, tag in (("alpha", "Alpha-Zebra"), ("beta", "Beta-Quokka")):
    (TMP / "flow3" / repo / "decisions.jsonl").write_text(json.dumps(
        {"ts": recent, "flow": "9-x", "issue": 9, "stage": "plan", "id": "q-auth",
         "question": "%s-Unique auth?" % tag, "kind": "choice", "themes": ["auth"], "answer": "a",
         "source": "human", "overruled": False}) + "\n")

app = tower_server.TowerApp(PORT, dist_dir=TMP / "nodist")
HDR = {"Host": "127.0.0.1:%d" % PORT, "X-Tower-Token": app.token}
gw = FakeGateway()
orch_a = Orchestrator("alpha", TMP / "root-alpha", gw, {"max_running": 1})
orch_b = Orchestrator("beta", TMP / "root-beta", gw, {"max_running": 3})
orch_a.acquire()
orch_b.acquire()


def get(path: str) -> Any:
    st, _, body = app.handle("GET", path, HDR, b"")
    return st, (json.loads(body) if body else None), body.decode()


def post(path: str, data: Dict[str, Any]) -> Any:
    st, _, body = app.handle("POST", path, HDR, json.dumps(data).encode())
    return st, json.loads(body)


def cmd(repo: str, kind: str, payload: Dict[str, Any]) -> str:
    st, out = post("/api/command", {"repo": repo, "kind": kind, "payload": payload})
    assert st == 200, (st, out)
    return str(out["id"])


try:
    # 1. snapshot shows both repos
    st, snap, text = get("/api/snapshot")
    h.test_result("1. snapshot lists both repos", st == 200 and {"alpha", "beta"} <= set(snap["repos"]), str(snap and snap["repos"]))
    h.test_result("1. snapshot has flows for both repos",
                  len(snap["flows"]["alpha"]) == 1 and len(snap["flows"]["beta"]) == 1)
    h.test_result("1. alpha question card is in the needs queue",
                  any(e.get("repo") == "alpha" for e in snap["needs"]["top"]), json.dumps(snap["needs"])[:200])
    h.test_result("1. snapshot reports not paused", snap["paused"] == {"alpha": False, "beta": False}, str(snap["paused"]))

    # 2. reply -> orchestrator -> gateway -> receipt
    rid = cmd("alpha", "reply", {"issue": 1, "text": "go with A"})
    h.test_result("2. reply is queued, gateway not yet called", not gw.named("reply"))
    res = orch_a.tick(NOW)
    h.test_result("2. tick consumed the reply without error", res["consumed"] == [rid] and not res["errors"], str(res))
    h.test_result("2. fake gateway saw the reply", gw.named("reply") == [("reply", "alpha", 1, "go with A")], str(gw.calls))
    st, rcpt, _ = get("/api/receipt?repo=alpha&id=%s" % rid)
    h.test_result("2. receipt endpoint returns the receipt", st == 200 and rcpt["command"] == rid and rcpt["issue"] == 1, str(rcpt))
    h.test_result("2. receipt shows the card answered", [(c["card"], c["after"]) for c in rcpt["cards"]] == [("q1", "answered")], str(rcpt))
    st, _, _ = get("/api/receipt?repo=beta&id=%s" % rid)
    h.test_result("2. the receipt is not visible under beta", st == 404, str(st))

    # 3. set_priority reorders launches (alpha: one slot)
    for issue in (11, 12, 13):
        cmd("alpha", "add", {"issue": issue, "title": "Alpha-Zebra-Unique queued %d" % issue})
    cmd("alpha", "set_priority", {"issue": 13, "priority": "urgent"})
    res = orch_a.tick(NOW + timedelta(seconds=1))
    h.test_result("3. the raised ticket launches first", res["launched"] == [13], str(res))
    h.test_result("3. gateway launch carries the new priority", gw.named("run_detached", "alpha") == [("run_detached", "alpha", 13, 100)],
                  str(gw.calls))
    st, snap, _ = get("/api/snapshot")
    pri = {t["issue"]: t["priority"] for t in snap["tickets"]["alpha"]}
    h.test_result("3. snapshot shows the priority", pri.get(13) == 100 and pri.get(11) == 30, str(pri))

    # 4. pause stops launches (beta: three slots)
    cmd("beta", "pause", {"paused": True})
    for issue in (21, 22):
        cmd("beta", "add", {"issue": issue, "title": "Beta-Quokka-Unique queued %d" % issue})
    res = orch_b.tick(NOW + timedelta(seconds=2))
    h.test_result("4. paused repo launches nothing", res["launched"] == [] and not gw.named("run_detached", "beta"), str(res))
    st, snap, _ = get("/api/snapshot")
    h.test_result("4. snapshot shows beta paused and alpha not", snap["paused"] == {"alpha": False, "beta": True}, str(snap["paused"]))
    cmd("beta", "pause", {"paused": False})
    res = orch_b.tick(NOW + timedelta(seconds=3))
    h.test_result("4. unpausing lets the queued tickets launch", sorted(res["launched"]) == [21, 22], str(res))

    # 5. a state change on disk reaches the timeline
    name = a_flow.path.name
    st, before, _ = get("/api/timeline?repo=alpha&flow=%s" % name)
    a_flow.set_flow_state(FlowState(stage="implement", status="running"))
    orch_a.tick(NOW + timedelta(seconds=4))
    st, rows, _ = get("/api/timeline?repo=alpha&flow=%s" % name)
    h.test_result("5. timeline records the first observation", len(before) == 1 and before[0]["to"] == "plan/waiting_human", str(before))
    h.test_result("5. timeline shows the state change",
                  st == 200 and rows[-1]["from"] == "plan/waiting_human" and rows[-1]["to"] == "implement/running", str(rows))

    # 6. isolation
    orch_b.tick(NOW + timedelta(seconds=5))
    a_marks = ("Alpha-Zebra", name, "alpha")
    b_name = b_flow.path.name
    b_marks = ("Beta-Quokka", b_name)
    beta_urls = ["/api/timeline?repo=beta&flow=%s" % b_name, "/api/precedents?repo=beta", "/api/disk?repo=beta"]
    for url in beta_urls:
        st, _, text = get(url)
        h.test_result("6. beta %s has no alpha data" % url.split("?")[0], st == 200 and not any(m in text for m in a_marks), text[:200])
    st, _, text = get("/api/timeline?repo=beta&flow=%s" % name)
    h.test_result("6. beta timeline for an alpha flow name is empty", st == 200 and json.loads(text) == [], text[:200])
    _, snap, _ = get("/api/snapshot")
    beta_view = json.dumps({"flows": snap["flows"]["beta"], "tickets": snap["tickets"]["beta"],
                            "needs": [e for e in snap["needs"]["top"] if e.get("repo") == "beta"]})
    h.test_result("6. beta slice of the snapshot has no alpha data", not any(m in beta_view for m in a_marks), beta_view[:200])
    alpha_view = json.dumps({"flows": snap["flows"]["alpha"], "tickets": snap["tickets"]["alpha"],
                             "needs": [e for e in snap["needs"]["top"] if e.get("repo") == "alpha"]})
    h.test_result("6. alpha slice of the snapshot has no beta data", not any(m in alpha_view for m in b_marks), alpha_view[:200])
    _, _, ptext = get("/api/precedents?repo=alpha")
    h.test_result("6. alpha precedents have no beta data and keep their own",
                  "Beta-Quokka" not in ptext and "Alpha-Zebra" in ptext, ptext[:200])
    _, brows, _ = get("/api/timeline?repo=beta&flow=%s" % b_name)
    h.test_result("6. beta own timeline is populated", len(brows) >= 1, str(brows))
    st, _, _ = get("/api/receipt?repo=beta&id=%s" % rid)
    h.test_result("6. alpha receipt id is unknown to beta", st == 404)
    h.test_result("6. gateway never saw beta launches for alpha tickets",
                  all(c[2] in (21, 22) for c in gw.named("run_detached", "beta")))
finally:
    orch_a.release()
    orch_b.release()

elapsed = time.monotonic() - T0
h.test_result("7. whole file ran in under 30 seconds (%.2fs)" % elapsed, elapsed < 30, "%.2fs" % elapsed)
h.summarize_and_exit()
