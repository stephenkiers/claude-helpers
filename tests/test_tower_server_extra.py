#!/usr/bin/env python3
"""Tower T10 extra: drives server.TowerApp.handle directly (no socket), plus the HTTP adapter's wiring.

Covers the acceptance lines (no token 401, Host evil.example 403, foreign Origin 403, traversal 404
including encoded variants, unknown-repo command 400 writing nothing) and the snapshot, view, command,
receipt, precedents, timeline, disk and static-file behaviours, without binding a port.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import io
import json
import os
import stat
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-server-extra-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "claude-helpers")  # run_all.py sets its own; pin it here
for sub in ("userhome", "flow3", "tower"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import reader, tickets, timeline  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

FLOW3 = TMP / "flow3"
TOWER = TMP / "tower"
NOW = datetime.now(timezone.utc)
PORT = 8787
h = Harness("Tower server (socket-free core)")


def make_flow(repo: str, issue: int, title: str, stage: str, status: str, worktree: str = "") -> FlowDir:
    flow = FlowDir.create(repo, issue, title, TMP / "root")
    flow.set_flow_state(FlowState(stage=stage, status=status))
    if worktree:
        flow.set("worktree", worktree)
    flow.event("start", note="fake")
    return flow


def add_open_batch(flow: FlowDir, card_ids: List[str]) -> None:
    cards = [{"id": cid, "status": "open", "kind": "choice", "themes": ["auth"], "question": "Which %s?" % cid,
              "options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]} for cid in card_ids]
    (flow.path / "questions.json").write_text(json.dumps(
        {"stage": "plan", "created": NOW.isoformat(), "status": "open", "cards": cards}))


WT = TMP / "wt" / "alpha-1"
WT.mkdir(parents=True)
(WT / "f.txt").write_text("x\n")
a_wait = make_flow("alpha", 1, "Alpha waiting", "plan", "waiting_human", worktree=str(WT))
add_open_batch(a_wait, ["q1"])
make_flow("alpha", 2, "Alpha gate", "merge_gate", "merge_gate")
b_wait = make_flow("beta", 1, "Beta waiting", "plan", "waiting_human")
add_open_batch(b_wait, ["bq1"])
recent = (NOW - timedelta(days=1)).isoformat()
(FLOW3 / "alpha" / "decisions.jsonl").write_text(json.dumps(
    {"ts": recent, "flow": "9-x", "issue": 9, "stage": "plan", "id": "q-auth", "question": "alpha: auth?",
     "kind": "choice", "themes": ["auth"], "answer": "a", "source": "human", "overruled": False}) + "\n")
(FLOW3 / "beta" / "decisions.jsonl").write_text(json.dumps(
    {"ts": recent, "flow": "7-z", "issue": 7, "stage": "plan", "id": "q-auth", "question": "beta: auth?",
     "kind": "choice", "themes": ["auth"], "answer": "b", "source": "human", "overruled": False}) + "\n")
tickets.add("alpha", 1, title="Alpha waiting", priority="high")
tickets.add("alpha", 900, title="E1", requires=[1], kind="epic")
timeline.observe("alpha", reader.snapshot("alpha")["flows"], NOW - timedelta(minutes=5))
(TOWER / "alpha" / "receipts").mkdir(parents=True, exist_ok=True)
(TOWER / "alpha" / "receipts" / "r1.json").write_text(json.dumps({"id": "r1"}))
(TOWER / "secret.json").write_text(json.dumps({"leak": True}))
(TOWER / "gamma").mkdir()
(TOWER / "gamma" / "control.json").write_text(json.dumps({"paused": False}))  # registered: counts as a repo
(TOWER / "stale-backup").mkdir()  # a stray folder without control.json: not a repo

DIST = TMP / "dist"
(DIST / "assets" / "sub").mkdir(parents=True)
(DIST / "index.html").write_text("<!doctype html><p>tower</p>")
(DIST / "assets" / "app-1.js").write_text("console.log(1)")
(DIST / "assets" / "app-1.css").write_text("p{}")
(DIST / "assets" / ".hidden.js").write_text("hidden")
(DIST / "assets" / "sub" / "deep.js").write_text("deep")
os.symlink(str(TOWER / "token"), str(DIST / "assets" / "link.js"))

FLOW3_BEFORE = {(str(p), p.stat().st_mtime_ns) for p in FLOW3.rglob("*") if p.is_file()}
app = tower_server.TowerApp(PORT, dist_dir=DIST)
TOKEN = app.token
GOOD = {"Host": "127.0.0.1:%d" % PORT, "X-Tower-Token": TOKEN}


def call(method: str, path: str, headers: Optional[Dict[str, str]] = None,
         body: Any = None) -> Tuple[int, Dict[str, str], bytes]:
    raw = body if isinstance(body, bytes) else (json.dumps(body).encode() if body is not None else b"")
    s, hd, d = app.handle(method, path, GOOD if headers is None else headers, raw)
    return s, {k.lower(): v for k, v in hd.items()}, d


def js(d: bytes) -> Any:
    try:
        return json.loads(d.decode())
    except ValueError:
        return None


def is_err(hd: Dict[str, str], d: bytes) -> bool:
    o = js(d)
    return (hd.get("content-type", "").startswith("application/json") and isinstance(o, dict)
            and isinstance(o.get("error"), str) and bool(o["error"]) and "\n" not in o["error"])


def tree() -> Set[str]:
    return {str(p.relative_to(TOWER)) for p in TOWER.rglob("*")}


_: Any = None  # throwaway slot of the (status, headers, body) tuples
CMD = {"repo": "alpha", "kind": "resume", "payload": {"issue": 2}}

# ---- token -------------------------------------------------------------------------------------
tok = TOWER / "token"
h.test_result("token file created with mode 0600", tok.is_file() and stat.S_IMODE(tok.stat().st_mode) == 0o600)
h.test_result("token file holds the token", tok.read_text().strip() == TOKEN and len(TOKEN) >= 16)
h.test_result("a second app reuses the token", tower_server.TowerApp(PORT, dist_dir=DIST).token == TOKEN)
s, hd, d = call("GET", "/api/snapshot", {"Host": "127.0.0.1:%d" % PORT})
h.test_result("no token -> 401 one-line JSON error", s == 401 and is_err(hd, d), "%s %r" % (s, d))
s, _, _ = call("GET", "/api/snapshot", {"Host": "127.0.0.1:%d" % PORT, "X-Tower-Token": TOKEN + "x"})
h.test_result("wrong token -> 401", s == 401, str(s))
s, _, _ = call("GET", "/api/snapshot", {"host": "127.0.0.1:%d" % PORT, "x-tower-token": TOKEN})
h.test_result("header names are case-insensitive", s == 200, str(s))
before = tree()
s, _, _ = call("POST", "/api/command", {"Host": "127.0.0.1:%d" % PORT}, CMD)
h.test_result("command without token -> 401, writes nothing", s == 401 and tree() == before, str(s))

# ---- host / origin -----------------------------------------------------------------------------
for host in ("evil.example", "evil.example:%d" % PORT, "127.0.0.1:%d" % (PORT + 1), "127.0.0.1", ""):
    s, hd, d = call("GET", "/api/snapshot", {"Host": host, "X-Tower-Token": TOKEN})
    h.test_result("Host %r -> 403 JSON error" % host, s == 403 and is_err(hd, d), str(s))
s, _, _ = call("GET", "/api/snapshot", {"Host": "localhost:%d" % PORT, "X-Tower-Token": TOKEN})
h.test_result("Host localhost:<port> accepted", s == 200, str(s))
for origin in ("http://evil.example", "http://127.0.0.1:%d.evil.example" % PORT, "null",
               "https://127.0.0.1:%d" % PORT, "http://127.0.0.1:%d/" % PORT):
    s, hd, d = call("GET", "/api/snapshot", dict(GOOD, Origin=origin))
    h.test_result("Origin %r -> 403 JSON error" % origin, s == 403 and is_err(hd, d), str(s))
for origin in ("http://127.0.0.1:%d" % PORT, "http://localhost:%d" % PORT):
    s, _, _ = call("GET", "/api/snapshot", dict(GOOD, Origin=origin))
    h.test_result("own Origin %s accepted" % origin, s == 200, str(s))
before = tree()
s, _, _ = call("POST", "/api/command", dict(GOOD, Host="evil.example"), CMD)
h.test_result("command with Host evil.example -> 403, writes nothing", s == 403 and tree() == before, str(s))
s, _, _ = call("POST", "/api/command", dict(GOOD, Origin="http://evil.example"), CMD)
h.test_result("command with foreign Origin -> 403, writes nothing", s == 403 and tree() == before, str(s))

# ---- traversal and static ----------------------------------------------------------------------
for path in ("/../../etc/passwd", "/%2e%2e/%2e%2e/etc/passwd", "/%2E%2E/%2E%2E/etc/passwd",
             "/..%2f..%2fetc%2fpasswd", "//etc/passwd", "/index.html", "/.token", "/a/../token",
             "/assets/../../token", "/assets/%2e%2e/%2e%2e/token", "/assets/..%2f..%2ftoken",
             "/assets/%252e%252e/token", "/assets/..\\..\\token", "/assets/sub/deep.js", "/assets/sub",
             "/assets/.hidden.js", "/assets/", "/assets/link.js", "/assets/app-1.js/", "/assets/%61pp-1.js",
             "/assets/missing.js"):
    s, _, d = call("GET", path, {"Host": "127.0.0.1:%d" % PORT})
    h.test_result("GET %s -> 404, no leak" % path, s == 404 and TOKEN.encode() not in d, "%s %r" % (s, d[:80]))
s, _, _ = call("GET", "/../../etc/passwd")
h.test_result("traversal -> 404 even with the token", s == 404, str(s))
# F23: client routes (no dot in the last segment) get index.html, never a file from disk.
for path in ("/board", "/needs-you", "/precedents/alpha", "/etc/passwd", "/token", "/board/"):
    s, hd, d = call("GET", path, {"Host": "127.0.0.1:%d" % PORT})
    h.test_result("GET %s -> index.html (client route), no leak" % path,
                  s == 200 and d == b"<!doctype html><p>tower</p>" and hd["content-type"].startswith("text/html")
                  and TOKEN.encode() not in d, "%s %r" % (s, d[:80]))
s, _, d = call("GET", "/api/../token")
h.test_result("/api/../token with the token -> 404, no leak", s == 404 and TOKEN.encode() not in d, str(s))
s, hd, d = call("GET", "/", {"Host": "127.0.0.1:%d" % PORT})
h.test_result("GET / serves index.html as text/html without token",
              s == 200 and d == b"<!doctype html><p>tower</p>" and hd["content-type"].startswith("text/html"))
s, hd, d = call("GET", "/?x=1", {"Host": "127.0.0.1:%d" % PORT})
h.test_result("GET /?query still serves the page", s == 200, str(s))
s, hd, d = call("GET", "/assets/app-1.js", {"Host": "127.0.0.1:%d" % PORT})
h.test_result("listed js asset served with javascript type", s == 200 and d == b"console.log(1)"
              and "javascript" in hd["content-type"], "%s %r" % (s, hd))
s, hd, _ = call("GET", "/assets/app-1.css", {"Host": "127.0.0.1:%d" % PORT})
h.test_result("css asset served as text/css", s == 200 and hd["content-type"].startswith("text/css"))
(DIST / "assets" / "late.js").write_text("late")
s, _, _ = call("GET", "/assets/late.js", {"Host": "127.0.0.1:%d" % PORT})
h.test_result("asset added after start -> 404", s == 404, str(s))
s, _, _ = call("POST", "/", {"Host": "127.0.0.1:%d" % PORT}, b"x")
h.test_result("POST / -> 404", s == 404, str(s))
nodist = tower_server.TowerApp(PORT, dist_dir=TMP / "no-dist")
s, _, d = nodist.handle("GET", "/", {"Host": "127.0.0.1:%d" % PORT})
text = d.decode().strip()
h.test_result("missing dist: one-line npm run build page", s in (200, 503) and "npm run build" in text
              and "tower-web" in text and "\n" not in text, "%s %r" % (s, text))
s, _, _ = nodist.handle("GET", "/assets/app-1.js", {"Host": "127.0.0.1:%d" % PORT})
h.test_result("missing dist: asset -> 404", s == 404, str(s))

# ---- unknown repo / invalid commands -----------------------------------------------------------
for bad in ("zeta", "../alpha", "..", "", "a/b", "-x", ".", "a\\b", 7, None):
    before = tree()
    s, hd, d = call("POST", "/api/command", None, {"repo": bad, "kind": "resume", "payload": {"issue": 1}})
    h.test_result("command for repo %r -> 400, writes nothing" % (bad,),
                  s == 400 and is_err(hd, d) and tree() == before, "%s %r" % (s, d))
h.test_result("no zeta directory", not (TOWER / "zeta").exists())
for label, body in (("bad priority", {"repo": "alpha", "kind": "set_priority", "payload": {"issue": 2, "priority": "x"}}),
                    ("unknown kind", {"repo": "alpha", "kind": "boom", "payload": {}}),
                    ("missing field", {"repo": "alpha", "kind": "reply", "payload": {"issue": 1}}),
                    ("list payload", {"repo": "alpha", "kind": "resume", "payload": [1]}),
                    ("list body", [1]), ("not json", b"{nope"), ("bad utf8", b"\xff\xfe")):
    before = tree()
    s, hd, d = call("POST", "/api/command", None, body)
    h.test_result("invalid command (%s) -> 400 JSON error, writes nothing" % label,
                  s == 400 and is_err(hd, d) and tree() == before, "%s %r" % (s, d))
s, _, _ = call("PUT", "/api/command", None, CMD)
h.test_result("PUT /api/command -> 405", s == 405, str(s))
s, hd, d = call("GET", "/api/command")
h.test_result("GET /api/command without repo and id -> 400", s == 400 and is_err(hd, d), str(s))
s, hd, d = call("GET", "/api/nope")
h.test_result("unknown /api path -> 404 JSON error", s == 404 and is_err(hd, d), str(s))

# ---- F4: no orchestrator -> 409 ----------------------------------------------------------------
before = tree()
s, hd, d = call("POST", "/api/command", None, {"repo": "alpha", "kind": "set_priority",
                                               "payload": {"issue": 2, "priority": "urgent"}})
h.test_result("valid command with no live orchestrator -> 409, writes nothing",
              s == 409 and is_err(hd, d) and (js(d) or {}).get("error") == "no orchestrator running for alpha"
              and tree() == before, "%s %r" % (s, d))


def live(repo: str, pid: int = os.getpid(), running: bool = True) -> None:
    """Mark the repo's orchestrator as alive the way Orchestrator.acquire does (orchestrator.json)."""
    (TOWER / repo).mkdir(parents=True, exist_ok=True)
    (TOWER / repo / "orchestrator.json").write_text(json.dumps(
        {"pid": pid, "running": running, "last_tick": None, "last_error": None}))


live("alpha", running=False)
s, _, _ = call("POST", "/api/command", None, CMD)
h.test_result("an orchestrator.json that says not running -> 409", s == 409, str(s))
live("alpha", pid=2 ** 22 + 12345)
s, _, _ = call("POST", "/api/command", None, CMD)
h.test_result("an orchestrator.json whose pid is gone -> 409", s == 409, str(s))
for repo_name in ("alpha", "beta", "gamma"):
    live(repo_name)

# ---- valid command -----------------------------------------------------------------------------
s, _, d = call("POST", "/api/command", None, {"repo": "alpha", "kind": "set_priority",
                                               "payload": {"issue": 2, "priority": "urgent"}})
cid = (js(d) or {}).get("id")
files = sorted((TOWER / "alpha" / "commands").glob("*-%s.json" % cid)) if cid else []
row = json.loads(files[0].read_text()) if files else {}
h.test_result("valid command -> 200 {id} and one command file",
              s == 200 and len(files) == 1 and row.get("kind") == "set_priority", "%s %r" % (s, d))
s, _, _ = call("POST", "/api/command", None, {"repo": "gamma", "kind": "pause", "payload": {"paused": True}})
h.test_result("repo with only a Tower directory is known", s == 200 and len(list((TOWER / "gamma" / "commands").glob("*.json"))) == 1)

# ---- GET /api/command (lifecycle status) -------------------------------------------------------
s, _, d = call("GET", "/api/command?repo=alpha&id=%s" % cid)
rec = js(d) or {}
h.test_result("GET /api/command returns the pending record in the contract shape",
              s == 200 and rec.get("id") == cid and rec.get("kind") == "set_priority" and rec.get("status") == "pending"
              and set(rec) == {"id", "kind", "status", "detail", "submitted_at", "finished_at", "receipt_id", "issue", "action"},
              "%s %r" % (s, d))
s, hd, d = call("GET", "/api/command?repo=alpha&id=deadbeef")
h.test_result("GET /api/command for an unknown id -> 404", s == 404 and is_err(hd, d), str(s))
s, _, _ = call("GET", "/api/command?repo=alpha&id=..%2Fsecret")
h.test_result("GET /api/command with a bad id -> 400", s == 400, str(s))
s, _, _ = call("GET", "/api/command?repo=zeta&id=%s" % cid)
h.test_result("GET /api/command for an unknown repo -> 400", s == 400, str(s))

# ---- snapshot ----------------------------------------------------------------------------------
s, hd, d = call("GET", "/api/snapshot")
snap = js(d) or {}
h.test_result("snapshot 200 JSON with all keys", s == 200 and all(k in snap for k in ("repos", "view", "flows", "needs", "counts")))
h.test_result("snapshot repos are alpha, beta, gamma", snap.get("repos") == ["alpha", "beta", "gamma"], repr(snap.get("repos")))
h.test_result("snapshot view defaults to {'repos': {}}", snap.get("view") == {"repos": {}})
af = {r["issue"]: r for r in snap.get("flows", {}).get("alpha", [])}
h.test_result("alpha row 1 has priority high and epic #900 E1", af.get(1, {}).get("priority") == 65
              and af.get(1, {}).get("epic") == "#900 E1")
h.test_result("alpha row 2 defaults priority normal, epic None",
              af.get(2, {}).get("priority") == 30 and "epic" in af.get(2, {}) and af[2]["epic"] is None)
ins = af.get(1, {}).get("in_state_secs")
h.test_result("in_state_secs about 5 minutes", isinstance(ins, (int, float)) and 240 <= ins <= 3600, repr(ins))
h.test_result("stale is a bool on every row", all(isinstance(r.get("stale"), bool)
                                                  for rs in snap["flows"].values() for r in rs))
h.test_result("gamma has an empty flow list", snap["flows"].get("gamma") == [])
top = snap.get("needs", {}).get("top", [])
cards = {(e["repo"], c["id"]): c for e in top for c in e.get("cards", [])}
h.test_result("alpha card similar holds only alpha rows", [x.get("question") for x in cards.get(("alpha", "q1"), {}).get("similar", [])] == ["alpha: auth?"],
              repr(cards.get(("alpha", "q1"))))
h.test_result("beta card similar holds only beta rows", [x.get("question") for x in cards.get(("beta", "bq1"), {}).get("similar", [])] == ["beta: auth?"])
h.test_result("counts is a dict with flow total", isinstance(snap.get("counts"), dict) and snap["counts"].get("flows") == 3)
orchs = snap.get("orchestrators") or {}
h.test_result("snapshot orchestrators has liveness per repo",
              set(orchs) == {"alpha", "beta", "gamma"} and orchs["alpha"].get("alive") is True
              and set(orchs["alpha"]) == {"alive", "last_tick", "last_error", "repo_root", "root_exists", "suggested_root", "controllable"}, repr(orchs))
cmds = snap.get("commands") or {}
h.test_result("snapshot commands lists recent records per repo, newest first",
              set(cmds) == {"alpha", "beta", "gamma"} and [r.get("id") for r in cmds.get("alpha", [])][:1] == [cid]
              and cmds["alpha"][0].get("status") == "pending", repr(cmds.get("alpha"))[:300])
gate = [e for e in top if e.get("kind") == "merge"]
h.test_result("merge-gate entries carry flow and head keys",
              bool(gate) and all("flow" in e and "head" in e for e in gate), repr(gate)[:300])
h.test_result("snapshot has an empty repo_errors map when every repo reads", snap.get("repo_errors") == {},
              repr(snap.get("repo_errors")))
_orig_load = tickets.load


def _broken_load(repo: str) -> Any:
    if repo == "beta":
        raise RuntimeError("beta tickets are broken")
    return _orig_load(repo)


tickets.load = _broken_load  # type: ignore[assignment]
try:
    s, _, d = call("GET", "/api/snapshot")
finally:
    tickets.load = _orig_load  # type: ignore[assignment]
bad_snap = js(d) or {}
h.test_result("one repo failing does not take the snapshot down (F13)",
              s == 200 and "beta" in (bad_snap.get("repo_errors") or {}) and bad_snap["flows"].get("beta") == []
              and len(bad_snap["flows"].get("alpha") or []) == 2, "%s %r" % (s, (bad_snap.get("repo_errors"))))

# ---- view --------------------------------------------------------------------------------------
s, _, _ = call("POST", "/api/view", None, {"repo": "beta", "shown": False})
h.test_result("POST /api/view -> 200 and writes view.json",
              s == 200 and json.loads((TOWER / "view.json").read_text()) == {"repos": {"beta": {"shown": False}}})
call("POST", "/api/view", None, {"repo": "alpha", "shown": True})
h.test_result("second view change keeps the other repo", json.loads((TOWER / "view.json").read_text())
              == {"repos": {"beta": {"shown": False}, "alpha": {"shown": True}}})
view_before = (TOWER / "view.json").read_text()
bad_views: List[Dict[str, Any]] = [{"repo": "alpha", "shown": "no"}, {"repo": "alpha", "shown": 1}, {"repo": "zeta", "shown": True},
             {"shown": True}]
for view_body in bad_views:
    s, hd, d = call("POST", "/api/view", None, view_body)
    h.test_result("bad view %r -> 400, view unchanged" % (view_body,), s == 400 and is_err(hd, d)
                  and (TOWER / "view.json").read_text() == view_before, str(s))
snap2 = js(call("GET", "/api/snapshot")[2]) or {}
h.test_result("snapshot view reflects view.json", snap2.get("view") == json.loads(view_before))
h.test_result("beta is hidden in view.json and its entries are still sent",
              snap2["view"]["repos"]["beta"]["shown"] is False
              and any(e["repo"] == "beta" for e in snap2["needs"]["entries"]), repr(snap2["needs"]["entries"]))

# ---- precedents, timeline, receipt, disk -------------------------------------------------------
s, _, d = call("GET", "/api/precedents?repo=alpha")
prec = js(d)
h.test_result("precedents alpha -> alpha rows only", s == 200 and isinstance(prec, list) and len(prec) == 1
              and prec[0].get("question") == "alpha: auth?", "%s %r" % (s, d[:200]))
for q in ("", "?repo=", "?repo=..", "?repo=zeta", "?repo=alpha&repo=beta"):
    s, hd, d = call("GET", "/api/precedents" + q)
    h.test_result("precedents %r -> 400" % q, s == 400 and is_err(hd, d), str(s))
s, _, d = call("GET", "/api/timeline?repo=alpha&flow=%s" % a_wait.name)
tl = js(d)
h.test_result("timeline returns the flow's rows", s == 200 and isinstance(tl, list) and len(tl) == 1
              and tl[0].get("flow") == a_wait.name, repr(tl))
s, _, _ = call("GET", "/api/timeline?repo=alpha")
h.test_result("timeline without flow -> 400", s == 400, str(s))
s, _, d = call("GET", "/api/receipt?repo=alpha&id=r1")
h.test_result("receipt returns its JSON", s == 200 and js(d) == {"id": "r1"}, "%s %r" % (s, d))
s, hd, d = call("GET", "/api/receipt?repo=alpha&id=nope")
h.test_result("missing receipt -> 404 JSON error", s == 404 and is_err(hd, d), str(s))
for bad in ("..%2F..%2Fsecret", "../../secret", "..%2Fsecret", "%2e%2e", "a.b", "a%00b"):
    s, _, d = call("GET", "/api/receipt?repo=alpha&id=%s" % bad)
    h.test_result("receipt id %s -> 400/404, no leak" % bad, s in (400, 404) and b"leak" not in d, "%s %r" % (s, d))
s, _, d = call("GET", "/api/disk?repo=alpha")
dk = js(d)
h.test_result("disk lists the alpha flow with a worktree", s == 200 and isinstance(dk, list)
              and [r.get("issue") for r in dk] == [1] and dk[0].get("worktree") == str(WT), repr(dk)[:300])
s, _, _ = call("GET", "/api/disk?repo=zeta")
h.test_result("disk for an unknown repo -> 400", s == 400, str(s))

# ---- HTTP adapter wiring (no socket) -----------------------------------------------------------
class FakeConn:
    """Enough of a socket for BaseHTTPRequestHandler: reads a canned request, collects the reply."""

    def __init__(self, raw: bytes) -> None:
        self.inp = io.BytesIO(raw)
        self.out = bytearray()

    def makefile(self, mode: str, *args: Any, **kwargs: Any) -> Any:
        return self.inp if "r" in mode else io.BytesIO()

    def sendall(self, data: bytes) -> None:
        self.out.extend(data)

    def settimeout(self, value: Any) -> None:
        return None

    def setsockopt(self, *args: Any) -> None:
        return None


class FakeServer:
    app = app


def raw_http(raw: bytes) -> Tuple[int, bytes]:
    conn = FakeConn(raw)
    tower_server._Handler(conn, ("127.0.0.1", 50000), FakeServer())  # type: ignore[arg-type]
    head, _sep, rest = bytes(conn.out).partition(b"\r\n\r\n")
    return int(head.split(b" ")[1]), rest


host_line = b"Host: 127.0.0.1:%d\r\n" % PORT
st, bd = raw_http(b"GET /api/snapshot HTTP/1.1\r\n" + host_line + b"Connection: close\r\n\r\n")
h.test_result("adapter: no token -> 401", st == 401 and b"error" in bd, "%s %r" % (st, bd[:80]))
st, bd = raw_http(b"GET /../../etc/passwd HTTP/1.1\r\n" + host_line + b"Connection: close\r\n\r\n")
h.test_result("adapter: traversal -> 404", st == 404, str(st))
cbody = json.dumps({"repo": "zeta", "kind": "resume", "payload": {"issue": 1}}).encode()
before = tree()
st, bd = raw_http(b"POST /api/command HTTP/1.1\r\n" + host_line + b"X-Tower-Token: " + TOKEN.encode()
                  + b"\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(cbody) + cbody)
h.test_result("adapter: unknown-repo command -> 400, writes nothing", st == 400 and tree() == before, str(st))
cbody = json.dumps({"repo": "beta", "kind": "resume", "payload": {"issue": 1}}).encode()
st, bd = raw_http(b"POST /api/command HTTP/1.1\r\n" + host_line + b"X-Tower-Token: " + TOKEN.encode()
                  + b"\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(cbody) + cbody)
h.test_result("adapter: valid command body is read and submitted", st == 200 and "id" in (js(bd) or {}),
              "%s %r" % (st, bd[:80]))
st, bd = raw_http(b"GET / HTTP/1.1\r\n" + host_line + b"Connection: close\r\n\r\n")
h.test_result("adapter: page served", st == 200 and b"tower" in bd, str(st))
bad_len = (b"POST /api/command HTTP/1.1\r\n" + host_line + b"X-Tower-Token: " + TOKEN.encode()
           + b"\r\nContent-Length: nope\r\n\r\n{}")
conn = FakeConn(bad_len)
tower_server._Handler(conn, ("127.0.0.1", 50000), FakeServer())  # type: ignore[arg-type]
head_raw = bytes(conn.out).partition(b"\r\n\r\n")[0].lower()
h.test_result("adapter: a bad Content-Length -> 400 and the connection is closed (F32)",
              head_raw.startswith(b"http/1.1 400") and b"connection: close" in head_raw, repr(head_raw[:200]))

# ---- token race (F56) and TOWER_HOME restore (F52) ---------------------------------------------
race_home = TMP / "race"
race_home.mkdir()
(race_home / "token").write_text("winner-token\n")
h.test_result("ensure_token keeps an existing token", tower_server.ensure_token(race_home) == "winner-token")
_real_link = os.link


def _late_link(src: Any, dst: Any, *a: Any, **k: Any) -> None:
    Path(dst).write_text("other-process-token\n")  # another process won the race just before us
    _real_link(src, dst, *a, **k)


fresh_home = TMP / "race2"
os.link = _late_link  # type: ignore[assignment]
try:
    got_tok = tower_server.ensure_token(fresh_home)
finally:
    os.link = _real_link  # type: ignore[assignment]
h.test_result("ensure_token losing the race returns the winner's token",
              got_tok == "other-process-token" and (fresh_home / "token").read_text().strip() == got_tok, got_tok)
h.test_result("ensure_token leaves no temp file", [p.name for p in fresh_home.iterdir()] == ["token"],
              repr([p.name for p in fresh_home.iterdir()]))
before_home = os.environ.get("TOWER_HOME")
try:
    srv = tower_server.make_server(0, dist_dir=DIST, home=TMP / "other-home")
    h.test_result("make_server exports TOWER_HOME while serving", os.environ.get("TOWER_HOME") == str(TMP / "other-home"))
    srv.server_close()
except OSError:
    pass  # no socket here; the restore on a failed bind is still checked below
h.test_result("make_server's TOWER_HOME is restored afterwards (F52)", os.environ.get("TOWER_HOME") == before_home,
              repr(os.environ.get("TOWER_HOME")))
h.test_result("make_server is exported", callable(getattr(tower_server, "make_server", None)))
h.test_result("server class is a ThreadingHTTPServer",
              issubclass(tower_server.TowerServer, tower_server.ThreadingHTTPServer))
h.test_result("the server never wrote under FLOW3_HOME",
              {(str(p), p.stat().st_mtime_ns) for p in FLOW3.rglob("*") if p.is_file()} == FLOW3_BEFORE)


# ---- the real http.server handler, over a socketpair (no port needed) ----------------------------
def via_handler(raw_request: bytes) -> Tuple[int, bytes]:
    """Send one raw HTTP request through tower_server._Handler and return (status, body)."""
    import socket
    import threading

    class _Srv:
        pass

    srv = _Srv()
    srv.app = app  # type: ignore[attr-defined]
    a, b = socket.socketpair()
    b.settimeout(10)

    def serve() -> None:
        try:
            tower_server._Handler(a, ("127.0.0.1", 1), srv)  # type: ignore[arg-type]
        finally:
            a.close()  # EOF for the reader below

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    chunks: List[bytes] = []
    try:
        b.sendall(raw_request)
        b.shutdown(socket.SHUT_WR)
        while True:
            chunk = b.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        t.join(5)
        b.close()
    raw = b"".join(chunks)
    head, _, body = raw.partition(b"\r\n\r\n")
    return int(head.split(b" ", 2)[1]), body


host_line = ("Host: 127.0.0.1:%d\r\n" % PORT).encode()
s, body = via_handler(b"GET //etc/passwd HTTP/1.1\r\n" + host_line + b"Connection: close\r\n\r\n")
h.test_result("real handler: GET //etc/passwd gets 404 (Python 3.12+ collapses // in self.path)",
              s == 404 and b"root:" not in body, "%s %r" % (s, body[:120]))
s, body = via_handler(b"GET / HTTP/1.1\r\n" + host_line + b"Connection: close\r\n\r\n")
h.test_result("real handler: GET / serves index.html", s == 200 and body == (DIST / "index.html").read_bytes(),
              "%s %r" % (s, body[:120]))
s, body = via_handler(("GET /api/snapshot HTTP/1.1\r\n%sX-Tower-Token: %s\r\nConnection: close\r\n\r\n"
                       % (host_line.decode(), TOKEN)).encode())
h.test_result("real handler: snapshot with the token gets 200 JSON",
              s == 200 and isinstance(json.loads(body.decode()), dict), "%s %r" % (s, body[:120]))

# ---- POST /api/view color tests ---
# Tests 1-6 from plan
s, _, _ = call("POST", "/api/view", None, {"repo": "alpha", "color": "yellow"})
h.test_result("POST /api/view with color='yellow' returns 200", s == 200)
view_data = json.loads((TOWER / "view.json").read_text())
h.test_result("color is stored in view.json", view_data.get("repos", {}).get("alpha", {}).get("color") == "yellow")

# Test 2: shown parameter leaves color unchanged
s, _, _ = call("POST", "/api/view", None, {"repo": "beta", "shown": False})
s, _, _ = call("POST", "/api/view", None, {"repo": "beta", "color": "blue"})
view_data = json.loads((TOWER / "view.json").read_text())
h.test_result("color='blue' post leaves shown=False unchanged",
              view_data.get("repos", {}).get("beta", {}).get("shown") is False)

s, _, _ = call("POST", "/api/view", None, {"repo": "alpha", "shown": True})
view_data = json.loads((TOWER / "view.json").read_text())
h.test_result("shown=True post leaves color='yellow' unchanged",
              view_data.get("repos", {}).get("alpha", {}).get("color") == "yellow")

# Test 3: Invalid colors return 400 without echoing
view_before = (TOWER / "view.json").read_text()
bad_colors: List[Dict[str, Any]] = [
    {"repo": "alpha", "color": "mauve"},
    {"repo": "alpha", "color": ""},
    {"repo": "alpha", "color": 3},
]
for view_body in bad_colors:
    s, hd, d = call("POST", "/api/view", None, view_body)
    h.test_result("bad color %r -> 400" % (view_body,), s == 400 and is_err(hd, d))
    h.test_result("bad color error does not echo input", b"mauve" not in d and b'"3"' not in d)
    h.test_result("bad color error is the fixed palette message",
                  (js(d) or {}).get("error") == "color must be a palette name, #rrggbb or null", repr(d))
    h.test_result("bad color -> view unchanged", (TOWER / "view.json").read_text() == view_before)

# Test 4: Body without both keys returns 400
s, hd, d = call("POST", "/api/view", None, {"repo": "alpha"})
h.test_result("POST /api/view with only repo -> 400", s == 400 and is_err(hd, d))
h.test_result("400 message mentions shown or color", b"shown or color" in d.lower() or b"color" in d.lower())
h.test_result("400 message is exactly 'shown or color is required'",
              (js(d) or {}).get("error") == "shown or color is required", repr(d))

# Combined bodies: shown and color together apply both; a bad shown with a good colour writes nothing
s, _, _ = call("POST", "/api/view", None, {"repo": "beta", "shown": True, "color": "teal"})
view_data = json.loads((TOWER / "view.json").read_text())
h.test_result("shown and color together -> 200 and both stored",
              s == 200 and view_data["repos"]["beta"].get("shown") is True
              and view_data["repos"]["beta"].get("color") == "teal", "%s %r" % (s, view_data["repos"].get("beta")))
view_before = (TOWER / "view.json").read_text()
s, hd, d = call("POST", "/api/view", None, {"repo": "beta", "shown": "yes", "color": "red"})
h.test_result("invalid shown with a valid colour -> 400 'shown must be a boolean'",
              s == 400 and (js(d) or {}).get("error") == "shown must be a boolean", "%s %r" % (s, d))
h.test_result("invalid shown with a valid colour -> view unchanged", (TOWER / "view.json").read_text() == view_before)
s, hd, d = call("POST", "/api/view", None, {"repo": "beta", "shown": False, "color": "mauve"})
h.test_result("valid shown with an invalid colour -> 400 and view unchanged",
              s == 400 and (TOWER / "view.json").read_text() == view_before, "%s %r" % (s, d))

# Test 5: color=null removes the color
s, _, _ = call("POST", "/api/view", None, {"repo": "alpha", "color": None})
h.test_result("POST /api/view with color=null returns 200", s == 200)
view_data = json.loads((TOWER / "view.json").read_text())
h.test_result("color=null removes color from entry", "color" not in view_data.get("repos", {}).get("alpha", {}))

# Test 6: Hand-edited unknown color becomes null in snapshot
(TOWER / "view.json").write_text(json.dumps({"repos": {"gamma": {"color": "unknown-color"}}}))
s, _, d = call("GET", "/api/snapshot")
snap_data = js(d) or {}
h.test_result("snapshot with a hand-edited unknown colour -> 200", s == 200, "%s %r" % (s, d[:200]))
h.test_result("hand-edited unknown color in view.json becomes null in repo_meta",
              snap_data.get("repo_meta", {}).get("gamma", {}).get("color") is None)
h.test_result("repo_meta carries gamma with color None (indexed directly)",
              "gamma" in snap_data["repo_meta"] and snap_data["repo_meta"]["gamma"]["color"] is None,
              repr(snap_data.get("repo_meta")))

# R6: One validated colour source - check Snapshot.view is also stripped
(TOWER / "view.json").write_text(json.dumps({"repos": {"gamma": {"color": "unknown-color"}}}))
s, _, d = call("GET", "/api/snapshot")
snap_data = js(d) or {}
view_in_snapshot = snap_data.get("view", {}).get("repos", {}).get("gamma", {})
h.test_result("unknown color is stripped from Snapshot.view as well",
              "color" not in view_in_snapshot or view_in_snapshot.get("color") is None)
h.test_result("Snapshot.view keeps gamma's entry, without the colour (indexed directly)",
              s == 200 and "gamma" in snap_data["view"]["repos"] and "color" not in snap_data["view"]["repos"]["gamma"],
              "%s %r" % (s, snap_data.get("view")))

# A valid stored colour and a github flow.yaml reach repo_meta (L25)
CONFIG_HOME = Path(os.environ["FLOW3_CONFIG_HOME"])  # pinned at the top of this file
CONFIG_HOME.mkdir(exist_ok=True)
(CONFIG_HOME / "acme.alpha.flow.yaml").write_text('base: "main"\nprovider: "github"\n')
(CONFIG_HOME / "repos.beta.flow.yaml").write_text('base: "main"\nprovider: "local"\n')
(TOWER / "view.json").write_text(json.dumps({"repos": {"alpha": {"color": "teal"}}}))
s, _, d = call("GET", "/api/snapshot")
snap_data = js(d) or {}
h.test_result("snapshot -> 200 with repo_meta", s == 200 and isinstance(snap_data.get("repo_meta"), dict),
              "%s %r" % (s, d[:200]))
h.test_result("a valid stored colour reaches repo_meta and view",
              snap_data["repo_meta"]["alpha"]["color"] == "teal"
              and snap_data["view"]["repos"]["alpha"]["color"] == "teal", repr(snap_data.get("repo_meta")))
h.test_result("a github flow.yaml gives repo_meta an issue_url_base",
              snap_data["repo_meta"]["alpha"]["issue_url_base"] == "https://github.com/acme/alpha/issues/",
              repr(snap_data["repo_meta"]["alpha"]))
h.test_result("a provider: local flow.yaml gives no issue_url_base",
              snap_data["repo_meta"]["beta"]["issue_url_base"] is None, repr(snap_data["repo_meta"]["beta"]))
h.test_result("a repo without a flow.yaml gives no issue_url_base",
              snap_data["repo_meta"]["gamma"]["issue_url_base"] is None, repr(snap_data["repo_meta"]["gamma"]))

# ---- needs.entries enrichment cap (plan tests 7 and 8) ----------------------------------------
(TOWER / "view.json").write_text(json.dumps({"repos": {}}))
for n in range(1, 5):
    f = make_flow("delta", n, "Delta waiting %d" % n, "plan", "waiting_human")
    add_open_batch(f, ["d%d" % n])
    tickets.add("delta", n, title="Delta waiting %d" % n, priority="urgent")
make_flow("delta", 5, "Delta gate", "merge_gate", "merge_gate")
similar_calls: List[str] = []
head_calls: List[Any] = []
real_similar = tower_server.precedents.similar
real_head_of = app._head_of


def spy_similar(repo: str, card: Dict[str, Any], **kw: Any) -> Any:
    similar_calls.append(str(card.get("id")))
    return real_similar(repo, card, **kw)


def spy_head_of(repo: str, flow: Any, *a: Any) -> Any:
    head_calls.append((repo, flow))
    return real_head_of(repo, flow, *a)


tower_server.precedents.similar = spy_similar  # type: ignore[assignment]
app._head_of = spy_head_of  # type: ignore[method-assign]
try:
    snap_data = js(call("GET", "/api/snapshot")[2]) or {}
finally:
    tower_server.precedents.similar = real_similar  # type: ignore[assignment]
    app._head_of = real_head_of  # type: ignore[method-assign]
entries = (snap_data.get("needs") or {}).get("entries") or []
top = (snap_data.get("needs") or {}).get("top") or []
h.test_result("needs.entries carries every waiting ticket, top keeps 3",
              sum(1 for e in entries if e.get("repo") == "delta") == 5 and len(entries) > 5 and len(top) == 3,
              "entries=%d top=%d" % (len(entries), len(top)))


def enriched_by_repo(rows: List[Dict[str, Any]]) -> Dict[str, List[Any]]:
    """Each repo's ``enriched`` flags, in the order of the list."""
    out: Dict[str, List[Any]] = {}
    for row in rows:
        out.setdefault(str(row.get("repo")), []).append(row.get("enriched"))
    return out


h.test_result("each repo's first 3 entries are enriched and the rest are not",
              all(flags == [True] * min(3, len(flags)) + [False] * (len(flags) - 3)
                  for flags in enriched_by_repo(entries).values())
              and enriched_by_repo(entries).get("delta") == [True] * 3 + [False] * 2,
              str(enriched_by_repo(entries)))
h.test_result("unenriched entries' cards carry similar == []",
              all(c.get("similar") == [] for e in entries if not e.get("enriched") for c in e.get("cards") or [])
              and any(e.get("cards") for e in entries if not e.get("enriched")))
h.test_result("top and the first 3 entries agree", top == entries[:3])
h.test_result("needs.top is capped at ENRICH_LIMIT", len(top) == tower_server.ENRICH_LIMIT, str(len(top)))
card_tsx = (ROOT / "tower-web" / "src" / "components" / "Card.tsx").read_text()
h.test_result("Card.tsx's muted line names the same cap as ENRICH_LIMIT",
              "Similar past decisions load for the first %d tickets of each repo in Needs you order." % tower_server.ENRICH_LIMIT
              in card_tsx)
h.test_result("precedents.similar runs only for cards of each repo's first 3 entries",
              sorted(similar_calls) == sorted(str(c.get("id")) for e in entries if e.get("enriched")
                                              for c in e.get("cards") or [])
              and [c for c in sorted(similar_calls) if c.startswith("d")] == ["d1", "d2", "d3"], str(similar_calls))
gate_positions = [i for i, e in enumerate(entries) if e.get("kind") == "merge"]
h.test_result("merge gates sit at position 4 or later in this fixture",
              bool(gate_positions) and min(gate_positions) >= 3, str(gate_positions))
h.test_result("_head_of is never called while building the snapshot, for any entry", head_calls == [], str(head_calls))

# ---- a busy repo does not use another repo's enrichment slots ----------------------------------
for busy in ("alpha", "beta"):
    for n in range(101, 106):
        f = make_flow(busy, n, "Busy %d" % n, "plan", "waiting_human")
        add_open_batch(f, ["%s-%d" % (busy, n)])
snap_data = js(call("GET", "/api/snapshot")[2]) or {}
by_repo = enriched_by_repo((snap_data.get("needs") or {}).get("entries") or [])
h.test_result("with 5 or more waiting in two repos, each repo gets its own 3 enriched entries",
              all(len(by_repo.get(r, [])) >= 5 and by_repo[r] == [True] * 3 + [False] * (len(by_repo[r]) - 3)
                  for r in ("alpha", "beta")), str(by_repo))

h.summarize_and_exit()
