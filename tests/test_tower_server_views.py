#!/usr/bin/env python3
"""Tower's /api/views (#1508), socket-free (TowerApp.handle), under temporary homes."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-server-views-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "claude-helpers")
for sub in ("userhome", "flow3", "tower"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.tower_view import default_filter  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

PORT = 8791
FILE = TMP / "tower" / "views.json"
h = Harness("Tower server: saved filters")
app = tower_server.TowerApp(PORT, dist_dir=TMP / "no-dist")
GOOD = {"Host": "127.0.0.1:%d" % PORT, "X-Tower-Token": app.token}
BOARD, NEEDS = default_filter()["board"], default_filter()["needs"]


def call(method, body=None, headers=GOOD, to=app):
    status, _, data = to.handle(method, "/api/views", headers, b"" if body is None else json.dumps(body).encode())
    return status, json.loads(data.decode())


for method in ("GET", "POST"):
    s, o = call(method, {"op": "delete", "id": "x"}, {"Host": GOOD["Host"]})
    h.test_result("%s without the token is 401" % method, s == 401, "%s %r" % (s, o))
s, o = call("POST", {"op": "delete", "id": "x"}, {**GOOD, "Origin": "http://example.com"})
h.test_result("a post from another site is 403", s == 403, "%s %r" % (s, o))
s, o = call("GET")
h.test_result("GET with no file is missing, with Default", (s, o) == (200, {"state": "missing", "muted": [],
                                                                         "filters": [default_filter()]}), repr(o))
h.test_result("GET writes nothing", not FILE.exists())
VIEW = FILE.with_name("view.json")
VIEW.write_text(json.dumps({"repos": {"beta": {"shown": False}, "alpha": {"shown": False}, "gamma": {"shown": True}}}))
s, o = call("GET")
h.test_result("with no file, GET names the repos view.json still hides", o.get("muted") == ["alpha", "beta"], repr(o))

# ---- a disk that refuses the write ----
LOCK = FILE.with_name("views.lock")
LOCK.mkdir()
s, o = call("POST", {"op": "create", "name": "Alpha", "repos": None, "board": BOARD, "needs": NEEDS})
h.test_result("a write the disk refuses is 500, in words", (s, o) == (500, {
    "error": "The saved filters could not be written (Is a directory), so nothing was saved."}), "%s %r" % (s, o))
h.test_result("and makes no filters file", not FILE.exists())
LOCK.rmdir()

# ---- every body the page can post (the web test checks the page posts these key sets) ----
posts = json.loads((ROOT / "tower-web" / "src" / "fixtures" / "views-posts.json").read_text())
h.test_result("the fixture has one body for each op",
              [p["op"] for p in posts] == ["create", "update", "rename", "delete"])
fid = ""
for body in posts:
    if "id" in body:
        body = {**body, "id": fid}
    s, o = call("POST", body)
    fid = o.get("id", fid)
    h.test_result("the fixture's %s is accepted, and only create returns an id" % body["op"],
                  s == 200 and o["state"] == "ok" and ("id" in o) == (body["op"] == "create"), "%s %r" % (s, o))
    now = {f["id"]: f for f in o.get("filters", [])}
    want = {k: v for k, v in body.items() if k != "op"}
    h.test_result("the reply shows the %s" % body["op"], (fid not in now) if body["op"] == "delete"
                  else {**now.get(fid, {}), **want} == now.get(fid), repr(o))
    h.test_result("GET agrees with the reply to %s" % body["op"],
                  call("GET")[1] == {k: v for k, v in o.items() if k != "id"})

# ---- refusals ----
s, o = call("POST", {"op": "create", "name": "Alpha", "repos": ["alpha"], "board": BOARD, "needs": NEEDS})
alpha = o["id"]
before = FILE.read_bytes()
update = {"op": "update", "id": alpha, "repos": None, "board": BOARD, "needs": NEEDS}
for label, body, want in (
        ("an unknown op", {"op": "copy", "id": alpha}, 400),
        ("an op that is not text", {"op": ["create"]}, 400),
        ("an extra key", {**update, "name": "x"}, 400),
        ("a missing key", {"op": "rename", "id": alpha}, 400),
        ("an id that is not text", {"op": "delete", "id": None}, 400),
        ("a wrong type in board", {**update, "board": {**BOARD, "needsMe": "yes"}}, 400),
        ("renaming default", {"op": "rename", "id": "default", "name": "Mine"}, 400),
        ("deleting default", {"op": "delete", "id": "default"}, 400),
        ("updating an unknown id", {**update, "id": "f-ffffffff"}, 404),
        ("renaming an unknown id", {"op": "rename", "id": "f-ffffffff", "name": "x"}, 404),
        ("deleting an unknown id", {"op": "delete", "id": "f-ffffffff"}, 404)):
    s, o = call("POST", body)
    h.test_result("%s is %d with a message" % (label, want), s == want and bool(o.get("error")), "%s %r" % (s, o))
s, o = call("POST", {"op": "create", "name": " alpha", "repos": None, "board": BOARD, "needs": NEEDS})
h.test_result("a duplicate name is 409 and names it", (s, o) == (409, {"error": 'A filter named "Alpha" already exists.'}),
              "%s %r" % (s, o))
h.test_result("once a file is there, GET names no hidden repos", "muted" not in call("GET")[1])
h.test_result("no refusal changed the file", FILE.read_bytes() == before)

again = tower_server.TowerApp(PORT, dist_dir=TMP / "no-dist")
h.test_result("a restarted server returns the saved filters", again.token == app.token
              and [f["name"] for f in call("GET", to=again)[1]["filters"]] == ["Default", "Alpha"])

# ---- a file that cannot be used ----
for state, text in (("unreadable", "{"), ("newer", '{"version": 99}')):
    FILE.write_text(text)
    s, o = call("GET")
    h.test_result("%s: GET says so, with a reason and Default" % state,
                  s == 200 and o["state"] == state and bool(o["error"]) and o["filters"] == [default_filter()], repr(o))
    s, o = call("POST", update)
    h.test_result("%s: a change is 409 and leaves the file alone" % state, s == 409 and FILE.read_text() == text,
                  "%s %r" % (s, o))
h.summarize_and_exit()
