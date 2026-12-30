#!/usr/bin/env python3
"""Tower T10: scripts/tower/server.py, the loopback API server (fake flow3 state only).

Assumed interface (the implementer must conform; this file is fixed):

Start and stop
  make_server(port: int = 0, dist_dir: str | os.PathLike | None = None,
              home: str | os.PathLike | None = None) -> server
      Builds (does not yet serve) an HTTP server bound to 127.0.0.1 on `port` (0 = any free port).
      `dist_dir` is the built web app directory (default: tower-web/dist under the repo root); it is
      listed once here, at start. `home` is the Tower state directory (default paths.tower_home(),
      i.e. $TOWER_HOME). The returned object behaves like http.server.ThreadingHTTPServer:
      .server_address == ("127.0.0.1", <bound port>), .serve_forever(), .shutdown(), .server_close().
      The tests run serve_forever() in a daemon thread and call shutdown() then server_close().

Token
  make_server creates $TOWER_HOME/token on first start (secrets.token_urlsafe), file mode 0600, and
  reuses it unchanged on later starts. The file holds the token (surrounding whitespace is ignored).
  Every /api/ request must send it as the header X-Tower-Token; missing or wrong -> 401.
  The page itself (GET / and GET /assets/...) needs no token.

Host and Origin (checked on every /api/ request; a failing check -> 403)
  Host must be exactly "127.0.0.1:<bound port>" or "localhost:<bound port>".
  Origin, when present, must be exactly "http://127.0.0.1:<bound port>" or "http://localhost:<bound port>".

Errors
  Every /api/ error is Content-Type application/json with body {"error": "<one line, no newline>"}.
  Status codes: 400 bad input (missing/invalid parameter, bad JSON, unknown repo, invalid command),
  401 token, 403 Host/Origin, 404 not found.

Known repo
  For every endpoint taking `repo`, a repo is known when reader.repos() lists it or the directory
  $TOWER_HOME/<repo> exists. An unknown or invalid name -> 400 and nothing is written.

Endpoints (all JSON, 200 on success)
  GET  /api/snapshot -> {
         "repos":  list of known repo names (includes every name from reader.repos()),
         "view":   the contents of $TOWER_HOME/view.json, or {"repos": {}} when absent,
         "flows":  {repo: [flow row, ...]} where a row is a reader.snapshot(repo)["flows"] row plus
                   "priority" (tickets priority, 30 when the tower never added the issue),
                   "in_state_secs" (number >= 0), "stale" (bool), "epic" (epics requiring the ticket, or None),
         "needs":  needs.queue(...) for all repos with the current view: {"top": [...], "rest": {...}};
                   every card in a top entry's "cards" carries "similar": precedents.similar(repo, card)
                   (a list, rows of that entry's repo only),
         "counts": a dict (contents not fixed here) }
  GET  /api/precedents?repo=R          -> precedents.load(R) (a JSON list)
  GET  /api/timeline?repo=R&flow=NAME  -> timeline.history(R, NAME) (a JSON list)
  GET  /api/receipt?repo=R&id=ID       -> the JSON in $TOWER_HOME/R/receipts/ID.json; 404 when absent;
                                          an id that is not a plain name never reads outside receipts/
  GET  /api/disk?repo=R                -> disk.report(R, <R's flow rows>) (a JSON list)
  POST /api/command  body {"repo", "kind", "payload"} -> {"id": <commands.submit id>}; kind/payload
                     validated with commands.validate (invalid -> 400, nothing written)
  POST /api/view     body {"repo": R, "shown": bool} -> 200 (any JSON body); merges
                     {"repos": {R: {"shown": shown}}} into $TOWER_HOME/view.json (other repos kept);
                     shown not a bool -> 400

Static files
  GET / -> dist/index.html. GET /assets/<name> -> that file only when <name> matches a strict file
  name pattern (no '/', no leading dot, no '..') AND was in the listing of dist/assets taken at
  start; anything else (traversal, encoded traversal, a file added after start, a subdirectory) -> 404.
  No path is ever joined from the URL. When dist_dir does not exist, GET / returns a one-line page
  (status 200 or 503) that says to run `npm run build` in tower-web.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import http.client
import json
import os
import stat
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-server-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3").mkdir()
(TMP / "tower").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import reader, tickets, timeline  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

FLOW3 = TMP / "flow3"
TOWER = TMP / "tower"
NOW = datetime.now(timezone.utc)

h = Harness("Tower server")


# ---- fixtures -----------------------------------------------------------------------------------
def make_flow(repo: str, issue: int, title: str, stage: str, status: str, worktree: str = "") -> FlowDir:
    flow = FlowDir.create(repo, issue, title, TMP / "root")
    flow.set_flow_state(FlowState(stage=stage, status=status))
    if worktree:
        flow.set("worktree", worktree)
    flow.event("start", note="fake")
    return flow


def add_open_batch(flow: FlowDir, stage: str, card_ids: List[str]) -> None:
    cards = [{"id": cid, "status": "open", "kind": "choice", "themes": ["auth"],
              "question": "Which way for %s?" % cid,
              "options": [{"id": "a", "label": "Option A"}, {"id": "b", "label": "Option B"}]}
             for cid in card_ids]
    batch = {"stage": stage, "created": NOW.isoformat(), "status": "open", "cards": cards}
    (flow.path / "questions.json").write_text(json.dumps(batch))


def add_stop(flow: FlowDir) -> None:
    (flow.path / "stop.json").write_text(json.dumps({
        "cls": "check", "reason": "lint failed", "stage": "fix", "evidence": "ruff output",
        "tried": [], "resume_command": "python3 -m scripts.flow3 resume 3"}))


def write_decisions(repo: str, rows: List[Dict[str, Any]]) -> None:
    path = FLOW3 / repo / "decisions.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


WT_ALPHA = TMP / "wt" / "alpha-1"
WT_ALPHA.mkdir(parents=True)
(WT_ALPHA / "file.txt").write_text("hello\n")

a_wait = make_flow("alpha", 1, "Alpha waiting", "plan", "waiting_human", worktree=str(WT_ALPHA))
add_open_batch(a_wait, "plan", ["q1", "q2"])
a_gate = make_flow("alpha", 2, "Alpha gate", "merge_gate", "merge_gate")
a_stop = make_flow("alpha", 3, "Alpha stopped", "fix", "stopped")
add_stop(a_stop)
b_wait = make_flow("beta", 1, "Beta waiting", "plan", "waiting_human")
add_open_batch(b_wait, "plan", ["bq1"])
b_gate = make_flow("beta", 2, "Beta gate", "merge_gate", "merge_gate")
b_stop = make_flow("beta", 3, "Beta stopped", "fix", "stopped")
add_stop(b_stop)

recent = (NOW - timedelta(days=1)).isoformat()
older = (NOW - timedelta(days=5)).isoformat()
write_decisions("alpha", [
    {"ts": recent, "flow": "9-x", "issue": 9, "stage": "plan", "id": "q-auth", "question": "alpha: auth way?",
     "kind": "choice", "themes": ["auth"], "answer": "a", "source": "human", "overruled": False},
    {"ts": older, "flow": "8-y", "issue": 8, "stage": "plan", "id": "q-risk", "question": "alpha: risky?",
     "kind": "risk", "themes": ["auth"], "answer": "b", "source": "human", "overruled": False},
])
write_decisions("beta", [
    {"ts": recent, "flow": "7-z", "issue": 7, "stage": "plan", "id": "q-auth", "question": "beta: auth way?",
     "kind": "choice", "themes": ["auth"], "answer": "b", "source": "human", "overruled": False},
])

tickets.add("alpha", 1, title="Alpha waiting", priority="high")
tickets.add("alpha", 900, title="E1", requires=[1], kind="epic")
tickets.add("beta", 1, title="Beta waiting", priority="high")

alpha_rows = reader.snapshot("alpha")["flows"]
timeline.observe("alpha", alpha_rows, NOW - timedelta(minutes=5))
A_WAIT_NAME = a_wait.name

RECEIPT_ID = "abc123"
(TOWER / "alpha" / "receipts").mkdir(parents=True, exist_ok=True)
(TOWER / "alpha" / "receipts" / ("%s.json" % RECEIPT_ID)).write_text(json.dumps({"id": RECEIPT_ID, "cards": []}))
(TOWER / "gamma").mkdir()  # a repo with a Tower directory but no flow3 state

DIST = TMP / "dist"
(DIST / "assets" / "sub").mkdir(parents=True)
INDEX_HTML = "<!doctype html><html><body><div id=root></div></body></html>"
APP_JS = "console.log('tower');"
(DIST / "index.html").write_text(INDEX_HTML)
(DIST / "assets" / "app-abc123.js").write_text(APP_JS)
(DIST / "assets" / ".hidden.js").write_text("hidden")
(DIST / "assets" / "sub" / "deep.js").write_text("deep")

TOKEN_PATH = TOWER / "token"
token_absent_before = not TOKEN_PATH.exists()


# ---- server plumbing ----------------------------------------------------------------------------
class Running:
    def __init__(self, srv: Any) -> None:
        self.srv = srv
        self.port = int(srv.server_address[1])
        self.thread = threading.Thread(target=srv.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.srv.shutdown()
        if hasattr(self.srv, "server_close"):
            self.srv.server_close()
        self.thread.join(5)


def request(port: int, method: str, path: str, *, token: Optional[str] = None, host: Optional[str] = None,
            origin: Optional[str] = None, body: Optional[bytes] = None) -> Tuple[int, Dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", host if host is not None else "127.0.0.1:%d" % port)
        if token is not None:
            conn.putheader("X-Tower-Token", token)
        if origin is not None:
            conn.putheader("Origin", origin)
        if body is not None:
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        resp = conn.getresponse()
        data = resp.read()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, headers, data
    finally:
        conn.close()


def as_json(data: bytes) -> Any:
    try:
        return json.loads(data.decode("utf-8"))
    except ValueError:
        return None


def is_json_error(headers: Dict[str, str], data: bytes) -> bool:
    obj = as_json(data)
    return (headers.get("content-type", "").startswith("application/json") and isinstance(obj, dict)
            and isinstance(obj.get("error"), str) and bool(obj["error"]) and "\n" not in obj["error"])


def tree(root: Path) -> Set[str]:
    return {str(p.relative_to(root)) for p in root.rglob("*")}


def command_files(repo: str) -> List[Path]:
    d = TOWER / repo / "commands"
    return sorted(p for p in d.iterdir() if p.name.endswith(".json") and not p.name.startswith(".")) \
        if d.is_dir() else []


# ---- start --------------------------------------------------------------------------------------
# Orchestrator addition (see docs/tower/REPORT.md): skip, not fail, where the sandbox forbids binding
# 127.0.0.1. tests/test_tower_server_extra.py covers the same acceptance lines without a socket.
try:
    import socket as _socket
    with _socket.socket() as _probe:
        _probe.bind(("127.0.0.1", 0))
except PermissionError as _exc:
    print("SKIP: cannot bind 127.0.0.1 here (%s); see test_tower_server_extra.py" % _exc)
    sys.exit(0)

main =Running(tower_server.make_server(port=0, dist_dir=DIST))
P = main.port
try:
    h.test_result("token file did not exist before the first start", token_absent_before)
    h.test_result("first start creates $TOWER_HOME/token", TOKEN_PATH.is_file())
    TOKEN = TOKEN_PATH.read_text().strip() if TOKEN_PATH.is_file() else ""
    h.test_result("token is non-empty", len(TOKEN) >= 16, repr(TOKEN))
    mode = stat.S_IMODE(TOKEN_PATH.stat().st_mode) if TOKEN_PATH.exists() else -1
    h.test_result("token file mode is 0600", mode == 0o600, oct(mode))
    h.test_result("server is bound to 127.0.0.1", main.srv.server_address[0] == "127.0.0.1",
                  repr(main.srv.server_address))
    h.test_result("server bound a real port for port=0", P > 0, repr(P))

    # ---- acceptance: token ---------------------------------------------------------------------
    s, hd, d = request(P, "GET", "/api/snapshot")
    h.test_result("a request without the token gets 401", s == 401, "%s %r" % (s, d[:200]))
    h.test_result("401 body is a one-line JSON error", is_json_error(hd, d), repr(d[:200]))
    s, _, _ = request(P, "GET", "/api/snapshot", token=TOKEN + "x")
    h.test_result("a request with a wrong token gets 401", s == 401, str(s))
    s, _, _ = request(P, "GET", "/api/precedents?repo=alpha")
    h.test_result("precedents without the token gets 401", s == 401, str(s))
    before = tree(TOWER)
    s, _, _ = request(P, "POST", "/api/command", body=json.dumps(
        {"repo": "alpha", "kind": "resume", "payload": {"issue": 3}}).encode())
    h.test_result("a command without the token gets 401 and writes nothing",
                  s == 401 and tree(TOWER) == before, str(s))

    # ---- acceptance: Host ----------------------------------------------------------------------
    s, hd, d = request(P, "GET", "/api/snapshot", token=TOKEN, host="evil.example")
    h.test_result("a request with Host evil.example gets 403", s == 403, "%s %r" % (s, d[:200]))
    h.test_result("403 body is a one-line JSON error", is_json_error(hd, d), repr(d[:200]))
    s, _, _ = request(P, "GET", "/api/snapshot", token=TOKEN, host="evil.example:%d" % P)
    h.test_result("Host evil.example:<port> gets 403", s == 403, str(s))
    s, _, _ = request(P, "GET", "/api/snapshot", token=TOKEN, host="127.0.0.1:%d" % (P + 1 if P < 65535 else P - 1))
    h.test_result("Host 127.0.0.1 with another port gets 403", s == 403, str(s))
    s, _, _ = request(P, "GET", "/api/snapshot", token=TOKEN, host="localhost:%d" % P)
    h.test_result("Host localhost:<port> is accepted", s == 200, str(s))
    before = tree(TOWER)
    s, _, _ = request(P, "POST", "/api/command", token=TOKEN, host="evil.example", body=json.dumps(
        {"repo": "alpha", "kind": "resume", "payload": {"issue": 3}}).encode())
    h.test_result("a command with Host evil.example gets 403 and writes nothing",
                  s == 403 and tree(TOWER) == before, str(s))

    # ---- acceptance: Origin --------------------------------------------------------------------
    s, hd, d = request(P, "GET", "/api/snapshot", token=TOKEN, origin="http://evil.example")
    h.test_result("a request with a foreign Origin gets 403", s == 403, "%s %r" % (s, d[:200]))
    h.test_result("foreign-Origin 403 body is a one-line JSON error", is_json_error(hd, d), repr(d[:200]))
    s, _, _ = request(P, "GET", "/api/snapshot", token=TOKEN, origin="http://127.0.0.1:%d.evil.example" % P)
    h.test_result("an Origin that only starts like ours gets 403", s == 403, str(s))
    s, _, _ = request(P, "GET", "/api/snapshot", token=TOKEN, origin="null")
    h.test_result("Origin null gets 403", s == 403, str(s))
    s, _, _ = request(P, "GET", "/api/snapshot", token=TOKEN, origin="http://127.0.0.1:%d" % P)
    h.test_result("our own 127.0.0.1 Origin is accepted", s == 200, str(s))
    s, _, _ = request(P, "GET", "/api/snapshot", token=TOKEN, origin="http://localhost:%d" % P)
    h.test_result("our own localhost Origin is accepted", s == 200, str(s))
    before = tree(TOWER)
    s, _, _ = request(P, "POST", "/api/command", token=TOKEN, origin="http://evil.example", body=json.dumps(
        {"repo": "alpha", "kind": "resume", "payload": {"issue": 3}}).encode())
    h.test_result("a command with a foreign Origin gets 403 and writes nothing",
                  s == 403 and tree(TOWER) == before, str(s))

    # ---- acceptance: traversal -----------------------------------------------------------------
    for path in ("/../../etc/passwd", "/%2e%2e/%2e%2e/etc/passwd", "/%2E%2E/%2E%2E/etc/passwd",
                 "/..%2f..%2fetc%2fpasswd", "/..%2F..%2Fetc%2Fpasswd", "//etc/passwd",
                 "/assets/../../token", "/assets/%2e%2e/%2e%2e/token", "/assets/..%2f..%2ftoken",
                 "/assets/../index.html/../../token", "/assets/%252e%252e/%252e%252e/token",
                 "/assets/..\\..\\token", "/.token", "/assets/sub/deep.js", "/assets/.hidden.js",
                 "/assets/", "/assets/missing-000.js"):
        s, _, d = request(P, "GET", path)
        leak = (TOKEN.encode() in d) or (b"root:" in d)
        h.test_result("GET %s gets 404" % path, s == 404 and not leak, "%s %r" % (s, d[:120]))
    s, _, d = request(P, "GET", "/../../etc/passwd", token=TOKEN)
    h.test_result("GET /../../etc/passwd gets 404 even with the token", s == 404, str(s))
    # F23: a path with no dot in its last segment is a client route and gets index.html, never a file.
    for path in ("/etc/passwd", "/token", "/board"):
        s, _, d = request(P, "GET", path)
        h.test_result("GET %s serves index.html and leaks nothing" % path,
                      s == 200 and (DIST / "index.html").read_bytes() == d and TOKEN.encode() not in d
                      and b"root:" not in d, "%s %r" % (s, d[:120]))

    # ---- acceptance: unknown repo --------------------------------------------------------------
    before = tree(TOWER)
    s, hd, d = request(P, "POST", "/api/command", token=TOKEN, body=json.dumps(
        {"repo": "zeta", "kind": "resume", "payload": {"issue": 1}}).encode())
    h.test_result("a command for an unknown repo gets 400", s == 400, "%s %r" % (s, d[:200]))
    h.test_result("unknown-repo 400 body is a one-line JSON error", is_json_error(hd, d), repr(d[:200]))
    h.test_result("a command for an unknown repo writes nothing", tree(TOWER) == before,
                  repr(tree(TOWER) ^ before))
    h.test_result("no zeta directory and no commands dir for it", not (TOWER / "zeta").exists())
    for bad in ("../alpha", "..", "", "a/b", "-x"):
        before = tree(TOWER)
        s, _, _ = request(P, "POST", "/api/command", token=TOKEN, body=json.dumps(
            {"repo": bad, "kind": "resume", "payload": {"issue": 1}}).encode())
        h.test_result("a command for repo %r gets 400 and writes nothing" % bad,
                      s == 400 and tree(TOWER) == before, str(s))

    # ---- scope: the page -----------------------------------------------------------------------
    s, hd, d = request(P, "GET", "/")
    h.test_result("page / is served without the token", s == 200 and d.decode() == INDEX_HTML,
                  "%s %r" % (s, d[:120]))
    h.test_result("page / is text/html", hd.get("content-type", "").startswith("text/html"),
                  hd.get("content-type", ""))
    s, hd, d = request(P, "GET", "/assets/app-abc123.js")
    h.test_result("a listed asset is served without the token", s == 200 and d.decode() == APP_JS,
                  "%s %r" % (s, d[:120]))
    h.test_result("a .js asset has a javascript content type", "javascript" in hd.get("content-type", ""),
                  hd.get("content-type", ""))
    (DIST / "assets" / "late-def456.js").write_text("late")
    s, _, _ = request(P, "GET", "/assets/late-def456.js")
    h.test_result("an asset not in the startup listing gets 404", s == 404, str(s))

    # ---- scope: snapshot -----------------------------------------------------------------------
    s, hd, d = request(P, "GET", "/api/snapshot", token=TOKEN)
    snap = as_json(d)
    h.test_result("snapshot returns 200 JSON", s == 200 and isinstance(snap, dict)
                  and hd.get("content-type", "").startswith("application/json"), "%s %r" % (s, d[:200]))
    snap = snap if isinstance(snap, dict) else {}
    for key in ("repos", "view", "flows", "needs", "counts"):
        h.test_result("snapshot has %s" % key, key in snap, repr(sorted(snap)))
    repos = snap.get("repos") or []
    h.test_result("snapshot repos include alpha and beta", "alpha" in repos and "beta" in repos, repr(repos))
    h.test_result("snapshot view defaults to {'repos': {}}", snap.get("view") == {"repos": {}},
                  repr(snap.get("view")))
    h.test_result("snapshot counts is a dict", isinstance(snap.get("counts"), dict))
    flows = snap.get("flows") if isinstance(snap.get("flows"), dict) else {}
    h.test_result("snapshot flows keyed by repo", "alpha" in flows and "beta" in flows, repr(sorted(flows)))
    af = {r.get("issue"): r for r in flows.get("alpha") or []}
    h.test_result("alpha flows has issues 1, 2, 3", sorted(af) == [1, 2, 3], repr(sorted(af)))
    r1 = af.get(1) or {}
    r2 = af.get(2) or {}
    h.test_result("flow row keeps reader fields", r1.get("name") == A_WAIT_NAME and r1.get("status") == "waiting_human",
                  repr(r1)[:200])
    h.test_result("flow row priority comes from tickets", r1.get("priority") == 65, repr(r1.get("priority")))
    h.test_result("flow row priority defaults to 30", r2.get("priority") == 30, repr(r2.get("priority")))
    h.test_result("flow row epic comes from tickets", r1.get("epic") == "#900 E1", repr(r1.get("epic")))
    h.test_result("flow row epic is None without a ticket", "epic" in r2 and r2.get("epic") is None,
                  repr(r2.get("epic")))
    ins = r1.get("in_state_secs")
    h.test_result("flow row in_state_secs is a number about 5 minutes",
                  isinstance(ins, (int, float)) and 240 <= ins <= 3600, repr(ins))
    h.test_result("every flow row has a bool stale",
                  all(isinstance(r.get("stale"), bool) for rs in flows.values() for r in rs))
    needs = snap.get("needs") if isinstance(snap.get("needs"), dict) else {}
    h.test_result("needs has top and rest", "top" in needs and "rest" in needs, repr(needs)[:200])
    top = needs.get("top") or []
    h.test_result("needs top holds at most three tickets", len(top) <= 3, str(len(top)))
    q_alpha = next((e for e in top if e.get("repo") == "alpha" and e.get("issue") == 1), None)
    q_beta = next((e for e in top if e.get("repo") == "beta" and e.get("issue") == 1), None)
    h.test_result("high-priority questions of alpha and beta are in top", q_alpha is not None and q_beta is not None,
                  repr([(e.get("repo"), e.get("issue")) for e in top]))
    all_cards = [c for e in top for c in e.get("cards") or []]
    h.test_result("every top card carries a similar list",
                  bool(all_cards) and all(isinstance(c.get("similar"), list) for c in all_cards))
    a_sim = [s_ for c in (q_alpha or {}).get("cards") or [] for s_ in c.get("similar") or []]
    b_sim = [s_ for c in (q_beta or {}).get("cards") or [] for s_ in c.get("similar") or []]
    h.test_result("alpha cards' similar holds the alpha choice decision",
                  bool(a_sim) and all(str(x.get("question", "")).startswith("alpha:") for x in a_sim)
                  and all(x.get("kind") == "choice" for x in a_sim), repr(a_sim)[:300])
    h.test_result("beta cards' similar holds only beta decisions",
                  bool(b_sim) and all(str(x.get("question", "")).startswith("beta:") for x in b_sim),
                  repr(b_sim)[:300])

    # ---- scope: view ---------------------------------------------------------------------------
    s, _, d = request(P, "POST", "/api/view", token=TOKEN, body=json.dumps({"repo": "beta", "shown": False}).encode())
    h.test_result("POST /api/view returns 200", s == 200, "%s %r" % (s, d[:200]))
    view_doc = json.loads((TOWER / "view.json").read_text()) if (TOWER / "view.json").exists() else None
    h.test_result("POST /api/view writes view.json", view_doc == {"repos": {"beta": {"shown": False}}},
                  repr(view_doc))
    s, _, _ = request(P, "POST", "/api/view", token=TOKEN, body=json.dumps({"repo": "alpha", "shown": True}).encode())
    view_doc = json.loads((TOWER / "view.json").read_text())
    h.test_result("a second view change keeps the other repo",
                  view_doc == {"repos": {"beta": {"shown": False}, "alpha": {"shown": True}}}, repr(view_doc))
    s, _, _ = request(P, "POST", "/api/view", token=TOKEN, body=json.dumps({"repo": "alpha", "shown": "no"}).encode())
    h.test_result("POST /api/view with a non-bool shown gets 400", s == 400, str(s))
    s, _, _ = request(P, "POST", "/api/view", token=TOKEN, body=json.dumps({"repo": "zeta", "shown": True}).encode())
    h.test_result("POST /api/view for an unknown repo gets 400", s == 400, str(s))
    s, _, d = request(P, "GET", "/api/snapshot", token=TOKEN)
    snap2 = as_json(d) or {}
    h.test_result("snapshot view reflects view.json", snap2.get("view") == view_doc, repr(snap2.get("view")))
    entries2 = (snap2.get("needs") or {}).get("entries") or []
    h.test_result("a repo hidden in view.json keeps its tickets in needs.entries, next to the shown one's",
                  {"alpha", "beta"} <= {e.get("repo") for e in entries2},
                  repr([(e.get("repo"), e.get("issue")) for e in entries2]))

    # ---- scope: commands -----------------------------------------------------------------------
    before = tree(TOWER)
    s, hd, d = request(P, "POST", "/api/command", token=TOKEN, body=json.dumps(
        {"repo": "alpha", "kind": "set_priority", "payload": {"issue": 2, "priority": "urgent"}}).encode())
    h.test_result("a valid command for a repo with no live orchestrator gets 409 and writes nothing (F4)",
                  s == 409 and is_json_error(hd, d) and tree(TOWER) == before, "%s %r" % (s, d[:200]))
    for live_repo in ("alpha", "gamma"):  # mark the orchestrators alive, as Orchestrator.acquire does
        (TOWER / live_repo).mkdir(parents=True, exist_ok=True)
        (TOWER / live_repo / "orchestrator.json").write_text(json.dumps({"pid": os.getpid(), "running": True}))
    n0 = len(command_files("alpha"))
    s, hd, d = request(P, "POST", "/api/command", token=TOKEN, body=json.dumps(
        {"repo": "alpha", "kind": "set_priority", "payload": {"issue": 2, "priority": "urgent"}}).encode())
    obj = as_json(d)
    cid = obj.get("id") if isinstance(obj, dict) else None
    h.test_result("a valid command returns 200 {id}", s == 200 and isinstance(cid, str) and bool(cid),
                  "%s %r" % (s, d[:200]))
    files = command_files("alpha")
    h.test_result("a valid command writes one file under $TOWER_HOME/alpha/commands", len(files) == n0 + 1,
                  repr([p.name for p in files]))
    mine = [p for p in files if cid and p.name.endswith("-%s.json" % cid)]
    row = json.loads(mine[0].read_text()) if mine else {}
    h.test_result("the command file holds kind and payload",
                  row.get("kind") == "set_priority" and row.get("payload") == {"issue": 2, "priority": 100},
                  repr(row))
    for label, body in (
        ("a bad priority", {"repo": "alpha", "kind": "set_priority", "payload": {"issue": 2, "priority": "sky"}}),
        ("an unknown kind", {"repo": "alpha", "kind": "explode", "payload": {}}),
        ("a missing field", {"repo": "alpha", "kind": "reply", "payload": {"issue": 1}}),
        ("a non-object payload", {"repo": "alpha", "kind": "resume", "payload": [1]}),
        ("no repo", {"kind": "resume", "payload": {"issue": 1}}),
    ):
        before = tree(TOWER)
        s, hd, d = request(P, "POST", "/api/command", token=TOKEN, body=json.dumps(body).encode())
        h.test_result("an invalid payload (%s) gets 400 and writes nothing" % label,
                      s == 400 and is_json_error(hd, d) and tree(TOWER) == before, "%s %r" % (s, d[:200]))
    before = tree(TOWER)
    s, _, _ = request(P, "POST", "/api/command", token=TOKEN, body=b"{not json")
    h.test_result("a body that is not JSON gets 400 and writes nothing", s == 400 and tree(TOWER) == before, str(s))
    s, _, d = request(P, "POST", "/api/command", token=TOKEN, body=json.dumps(
        {"repo": "gamma", "kind": "pause", "payload": {"paused": True}}).encode())
    h.test_result("a repo with only a Tower directory is known", s == 200 and len(command_files("gamma")) == 1,
                  "%s %r" % (s, d[:200]))

    # ---- scope: precedents, timeline, receipt, disk --------------------------------------------
    s, hd, d = request(P, "GET", "/api/precedents?repo=alpha", token=TOKEN)
    prec = as_json(d)
    h.test_result("/api/precedents returns a JSON list", s == 200 and isinstance(prec, list), "%s %r" % (s, d[:200]))
    prec = prec if isinstance(prec, list) else []
    h.test_result("/api/precedents?repo=alpha returns only alpha rows",
                  len(prec) == 2 and all(str(r.get("question", "")).startswith("alpha:") for r in prec),
                  repr(prec)[:300])
    h.test_result("precedent rows carry key and retired", all("key" in r and "retired" in r for r in prec))
    s, _, _ = request(P, "GET", "/api/precedents", token=TOKEN)
    h.test_result("/api/precedents without repo gets 400", s == 400, str(s))
    s, _, _ = request(P, "GET", "/api/precedents?repo=..", token=TOKEN)
    h.test_result("/api/precedents?repo=.. gets 400", s == 400, str(s))

    s, hd, d = request(P, "GET", "/api/timeline?repo=alpha&flow=%s" % A_WAIT_NAME, token=TOKEN)
    tl = as_json(d)
    h.test_result("/api/timeline returns JSON", s == 200 and hd.get("content-type", "").startswith("application/json"),
                  "%s %r" % (s, d[:200]))
    h.test_result("/api/timeline returns the flow's rows",
                  isinstance(tl, list) and len(tl) == 1 and tl[0].get("flow") == A_WAIT_NAME, repr(tl)[:300])

    s, hd, d = request(P, "GET", "/api/receipt?repo=alpha&id=%s" % RECEIPT_ID, token=TOKEN)
    rc = as_json(d)
    h.test_result("/api/receipt returns the receipt JSON", s == 200 and isinstance(rc, dict)
                  and rc.get("id") == RECEIPT_ID, "%s %r" % (s, d[:200]))
    s, hd, d = request(P, "GET", "/api/receipt?repo=alpha&id=nope999", token=TOKEN)
    h.test_result("/api/receipt for a missing id gets 404 JSON error", s == 404 and is_json_error(hd, d),
                  "%s %r" % (s, d[:200]))
    for bad_id in ("..%2F..%2Ftoken", "../../token", "%2e%2e"):
        s, _, d = request(P, "GET", "/api/receipt?repo=alpha&id=%s" % bad_id, token=TOKEN)
        h.test_result("/api/receipt id %s gets 400 or 404 and leaks nothing" % bad_id,
                      s in (400, 404) and TOKEN.encode() not in d, "%s %r" % (s, d[:120]))

    s, hd, d = request(P, "GET", "/api/disk?repo=alpha", token=TOKEN)
    dk = as_json(d)
    h.test_result("/api/disk returns a JSON list", s == 200 and isinstance(dk, list), "%s %r" % (s, d[:200]))
    h.test_result("/api/disk lists the alpha flow with a worktree",
                  isinstance(dk, list) and [r.get("issue") for r in dk] == [1]
                  and dk[0].get("worktree") == str(WT_ALPHA), repr(dk)[:300])
    s, _, _ = request(P, "GET", "/api/disk?repo=zeta", token=TOKEN)
    h.test_result("/api/disk for an unknown repo gets 400", s == 400, str(s))
    s, hd, d = request(P, "GET", "/api/nothing-here", token=TOKEN)
    h.test_result("an unknown /api path gets 404 JSON error", s == 404 and is_json_error(hd, d), str(s))
finally:
    main.stop()

# ---- token reuse, missing dist ------------------------------------------------------------------
first_token = TOKEN_PATH.read_text().strip() if TOKEN_PATH.exists() else None
second = Running(tower_server.make_server(port=0, dist_dir=TMP / "no-such-dist"))
try:
    h.test_result("a later start reuses the token file unchanged",
                  TOKEN_PATH.exists() and TOKEN_PATH.read_text().strip() == first_token)
    mode = stat.S_IMODE(TOKEN_PATH.stat().st_mode) if TOKEN_PATH.exists() else -1
    h.test_result("token file mode stays 0600 after a restart", mode == 0o600, oct(mode))
    s, _, _ = request(second.port, "GET", "/api/snapshot", token=first_token)
    h.test_result("the reused token is accepted by the new server", s == 200, str(s))
    s, hd, d = request(second.port, "GET", "/")
    text = d.decode("utf-8", "replace").strip()
    h.test_result("missing dist: / returns a one-line page saying to run npm run build in tower-web",
                  s in (200, 503) and "npm run build" in text and "tower-web" in text and "\n" not in text,
                  "%s %r" % (s, text[:200]))
    s, _, _ = request(second.port, "GET", "/assets/app-abc123.js")
    h.test_result("missing dist: an asset gets 404", s == 404, str(s))
finally:
    second.stop()

h.summarize_and_exit()
