#!/usr/bin/env python3
"""Tower T10 extra: drives server.TowerApp.handle directly (no socket), plus the HTTP adapter's wiring.

Covers the acceptance lines (no token 401, Host evil.example 403, foreign Origin 403, traversal 404
including encoded variants, unknown-repo command 400 writing nothing) and the snapshot, view, command,
receipt, precedents, timeline, disk and static-file behaviours, without binding a port.
"""
import io
import json
import os
import stat
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="tower-server-extra-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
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
        {"stage": "plan", "created": "2026-01-01T00:00:00+00:00", "status": "open", "cards": cards}))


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
tickets.add("alpha", 1, title="Alpha waiting", priority="high", epic="E1")
timeline.observe("alpha", reader.snapshot("alpha")["flows"], NOW - timedelta(minutes=5))
(TOWER / "alpha" / "receipts").mkdir(parents=True, exist_ok=True)
(TOWER / "alpha" / "receipts" / "r1.json").write_text(json.dumps({"id": "r1"}))
(TOWER / "secret.json").write_text(json.dumps({"leak": True}))
(TOWER / "gamma").mkdir()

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
             "/..%2f..%2fetc%2fpasswd", "/etc/passwd", "//etc/passwd", "/token", "/index.html",
             "/assets/../../token", "/assets/%2e%2e/%2e%2e/token", "/assets/..%2f..%2ftoken",
             "/assets/%252e%252e/token", "/assets/..\\..\\token", "/assets/sub/deep.js", "/assets/sub",
             "/assets/.hidden.js", "/assets/", "/assets/link.js", "/assets/app-1.js/", "/assets/%61pp-1.js",
             "/assets/missing.js"):
    s, _, d = call("GET", path, {"Host": "127.0.0.1:%d" % PORT})
    h.test_result("GET %s -> 404, no leak" % path, s == 404 and TOKEN.encode() not in d, "%s %r" % (s, d[:80]))
s, _, _ = call("GET", "/../../etc/passwd")
h.test_result("traversal -> 404 even with the token", s == 404, str(s))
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
s, _, _ = call("GET", "/api/command")
h.test_result("GET /api/command -> 405", s == 405, str(s))
s, hd, d = call("GET", "/api/nope")
h.test_result("unknown /api path -> 404 JSON error", s == 404 and is_err(hd, d), str(s))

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

# ---- snapshot ----------------------------------------------------------------------------------
s, hd, d = call("GET", "/api/snapshot")
snap = js(d) or {}
h.test_result("snapshot 200 JSON with all keys", s == 200 and all(k in snap for k in ("repos", "view", "flows", "needs", "counts")))
h.test_result("snapshot repos are alpha, beta, gamma", snap.get("repos") == ["alpha", "beta", "gamma"], repr(snap.get("repos")))
h.test_result("snapshot view defaults to {'repos': {}}", snap.get("view") == {"repos": {}})
af = {r["issue"]: r for r in snap.get("flows", {}).get("alpha", [])}
h.test_result("alpha row 1 has priority high and epic E1", af.get(1, {}).get("priority") == "high"
              and af.get(1, {}).get("epic") == "E1")
h.test_result("alpha row 2 defaults priority normal, epic None",
              af.get(2, {}).get("priority") == "normal" and "epic" in af.get(2, {}) and af[2]["epic"] is None)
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
h.test_result("hidden beta leaves needs top", all(e["repo"] != "beta" for e in snap2["needs"]["top"]))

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
h.test_result("make_server is exported", callable(getattr(tower_server, "make_server", None)))
h.test_result("server class is a ThreadingHTTPServer",
              issubclass(tower_server.TowerServer, tower_server.ThreadingHTTPServer))
h.test_result("the server never wrote under FLOW3_HOME",
              {(str(p), p.stat().st_mtime_ns) for p in FLOW3.rglob("*") if p.is_file()} == FLOW3_BEFORE)

h.summarize_and_exit()
