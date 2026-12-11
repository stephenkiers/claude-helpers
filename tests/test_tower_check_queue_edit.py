#!/usr/bin/env python3
"""Tower check queue editing: POST /api/check-queue/move, POST /api/check-queue/limit, GET /api/check-queue/limits,
the check_move and check_limit commands, and the new lineup row fields.

Both actions go through Tower's command log; the orchestrator calls scripts/workflow/check_queue.py (the single
owner of ticket files). A dry-run orchestrator records the command and acts on nothing. No pid leaves the server.
Everything runs against temporary CLAUDE_CHECK_QUEUE_DIR, TOWER_HOME, FLOW3_HOME and FLOW3_CONFIG_HOME.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-check-edit-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ.pop("CLAUDE_CHECK_MAX_CONCURRENT", None)
for d in ("userhome", "flow3", "tower", "queue"):
    (TMP / d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import commands, lineup  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402
from scripts.workflow import check_queue as cq  # noqa: E402

h = Harness("Tower check queue editing")
TOWER = TMP / "tower"
PORT = 4322
HOST = {"host": "127.0.0.1:%d" % PORT}

# A repo with an origin (limit editable) and one without (read-only), each registered with Tower.
alpha = TMP / "repos" / "alpha"
beta = TMP / "repos" / "beta"
for repo_dir in (alpha, beta):
    repo_dir.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True)
subprocess.run(["git", "-C", str(alpha), "remote", "add", "origin", "https://example.com/acme/alpha.git"], check=True)
for name, repo_dir in (("alpha", alpha), ("beta", beta)):
    (TOWER / name).mkdir()
    (TOWER / name / "control.json").write_text(json.dumps({"paused": False, "repo_root": str(repo_dir)}))
    (TOWER / name / "orchestrator.json").write_text(json.dumps(
        {"pid": os.getpid(), "running": True, "last_tick": None, "last_error": None}))

KEY = cq.queue_key(alpha)
assert KEY
STATE = cq.queue_root() / KEY
STATE.mkdir(parents=True)
ME = os.getpid()
STARTED = cq._start_time(ME)
BASE = time.time() - 100


def put(n: int, label: str, **extra: Any) -> str:
    body: Dict[str, Any] = {"pid": ME, "started": STARTED, "cwd": str(alpha), "label": label, "enqueued": BASE + n,
                            "limit": 1, "limit_source": "default", "priority": 0}
    body.update(extra)
    (STATE / ("%010d.json" % n)).write_text(json.dumps(body))
    return "%010d.json" % n


put(1, "run", granted=BASE + 1)
put(2, "w2")
put(3, "w3")
put(4, "old")
(STATE / ("%010d.json" % 4)).write_text(json.dumps(
    {"pid": ME, "started": STARTED, "cwd": str(alpha), "label": "old", "enqueued": BASE + 4, "limit": 1}))

app = tower_server.TowerApp(PORT, dist_dir=TMP / "no-dist", home=TOWER)
TOKEN = app.token


def call(method: str, path: str, body: Any = None, token: Optional[str] = TOKEN) -> Tuple[int, Any]:
    headers = dict(HOST)
    if token is not None:
        headers["x-tower-token"] = token
    raw = json.dumps(body).encode() if body is not None else b""
    status, _, data = app.handle(method, path, headers, raw)
    try:
        return status, json.loads(data.decode())
    except ValueError:
        return status, None


def fresh() -> None:
    app._lineup = lineup.Lineup(ttl=0.0)


def order() -> list:
    return [t["label"] for t in cq.grant_order(cq._read_tickets(STATE), 1)]


# ---- lineup rows --------------------------------------------------------------------------------
fresh()
s, rows = call("GET", "/api/check-queue")
by_label = {r["label"]: r for r in rows} if isinstance(rows, list) else {}
h.test_result("L1: rows carry key, ticket and enqueued", s == 200 and by_label.get("w2", {}).get("key") == KEY
              and by_label["w2"].get("ticket") == "%010d.json" % 2 and by_label["w2"].get("enqueued") == BASE + 2,
              repr(by_label.get("w2")))
h.test_result("L2: a waiting current-format ticket owned by a Tower repo is movable, a running one is not",
              by_label["w2"].get("movable") is True and by_label["run"].get("movable") is False
              and by_label["w2"].get("tower_repo") == "alpha", repr(by_label))
h.test_result("L3: a legacy ticket is not movable", by_label["old"].get("movable") is False, repr(by_label["old"]))
h.test_result("L4: rows carry moved, band and the typical and ceiling seconds keys",
              all(k in by_label["w2"] for k in ("moved", "band", "typical_secs", "ceiling_secs")))
h.test_result("L5: no pid or start time in the response", '"pid"' not in json.dumps(rows) and '"started"' not in json.dumps(rows))

# ---- limits -----------------------------------------------------------------------------------------
s, limits = call("GET", "/api/check-queue/limits")
lim = {r["repo"]: r for r in limits} if isinstance(limits, list) else {}
h.test_result("LM1: alpha is editable with min 0 and max 8", s == 200 and lim["alpha"]["editable"] is True
              and lim["alpha"]["min"] == 0 and lim["alpha"]["max"] == 8 and lim["alpha"]["value"] == 1, repr(lim))
h.test_result("LM2: a repo with no origin is read-only with a reason",
              lim["beta"]["editable"] is False and "origin" in lim["beta"]["reason"], repr(lim["beta"]))
s, _ = call("GET", "/api/check-queue/limits", token=None)
h.test_result("LM3: limits need the token", s == 401)

# ---- auth and validation on POST -------------------------------------------------------------------
move_body = {"key": KEY, "ticket": "%010d.json" % 3, "enqueued": BASE + 3, "to": "front"}
s, _ = call("POST", "/api/check-queue/move", move_body, token=None)
h.test_result("A1: move without a token is 401", s == 401)
s, _ = call("POST", "/api/check-queue/limit", {"repo": "alpha", "value": 2}, token=None)
h.test_result("A2: limit without a token is 401", s == 401)
status, _, _ = app.handle("POST", "/api/check-queue/move", {"host": "evil.example:80", "x-tower-token": TOKEN}, b"{}")
h.test_result("A3: a bad Host is 403", status == 403)
for label, body in (("bad to", dict(move_body, to="sideways")), ("bad ticket", dict(move_body, ticket="../x")),
                    ("bad key", dict(move_body, key="../etc")), ("no enqueued", {k: v for k, v in move_body.items() if k != "enqueued"})):
    s, _ = call("POST", "/api/check-queue/move", body)
    h.test_result("V1: move with %s is 400 or 404 and queues nothing" % label, s in (400, 404)
                  and not list((TOWER / "alpha").glob("commands/*.json")), str(s))
s, _ = call("POST", "/api/check-queue/move", dict(move_body, key="no-such-queue-key"))
h.test_result("V2: a queue key no Tower repo owns is 404", s == 404, str(s))
for value in (-1, 9, "3", 2.5, True, None):
    s, _ = call("POST", "/api/check-queue/limit", {"repo": "alpha", "value": value})
    h.test_result("V3: limit %r is rejected" % (value,), s == 400 and not list((TOWER / "alpha").glob("commands/*.json")), str(s))
s, _ = call("POST", "/api/check-queue/limit", {"repo": "nope", "value": 2})
h.test_result("V4: an unknown repo is 400", s == 400, str(s))
for value in (0, 8):
    h.test_result("V5: limit %d passes validation" % value, commands.validate("check_limit", {"value": value}) is None)
h.test_result("V6: the endpoints are POST only", call("GET", "/api/check-queue/move")[0] == 405)

# ---- no live orchestrator -> 409 ---------------------------------------------------------------------
(TOWER / "alpha" / "orchestrator.json").write_text(json.dumps({"pid": os.getpid(), "running": False}))
s, _ = call("POST", "/api/check-queue/move", move_body)
h.test_result("N1: move with no live orchestrator is 409", s == 409, str(s))
s, _ = call("POST", "/api/check-queue/limit", {"repo": "alpha", "value": 2})
h.test_result("N1: limit with no live orchestrator is 409", s == 409, str(s))
(TOWER / "alpha" / "orchestrator.json").write_text(json.dumps({"pid": os.getpid(), "running": True}))

# ---- the command log: queued, not acted on by the server --------------------------------------------
before = order()
s, data = call("POST", "/api/check-queue/move", move_body)
cid = (data or {}).get("id")
h.test_result("C1: a move is accepted as a command {id, repo}", s == 200 and cid and data.get("repo") == "alpha", repr(data))
h.test_result("C2: the server itself did not touch the queue", order() == before, repr(order()))
s, data2 = call("POST", "/api/check-queue/limit", {"repo": "alpha", "value": 3})
cid_limit = (data2 or {}).get("id")
h.test_result("C3: a limit change is accepted as a command", s == 200 and cid_limit, repr(data2))
h.test_result("C4: and nothing was written yet", cq.read_repo_limit(alpha) is None)


class Gateway:
    def __init__(self, dry: bool) -> None:
        self.dry_run = dry


# ---- dry run: recorded, nothing acted on -----------------------------------------------------------
dry = Orchestrator("alpha", str(alpha), Gateway(True), {})
summary = dry.tick(datetime.now(timezone.utc))
h.test_result("D1: a dry-run orchestrator consumed both commands", set(summary["consumed"]) >= {cid, cid_limit}, repr(summary))
h.test_result("D2: a dry run did not move or write the limit", order() == before and cq.read_repo_limit(alpha) is None,
              repr(order()))
st = commands.status("alpha", cid) or {}
h.test_result("D3: the command log records it as a dry run", st.get("status") == "dry_run", repr(st))

# ---- live: the orchestrator calls check_queue --------------------------------------------------------
s, data = call("POST", "/api/check-queue/move", move_body)
cid = data["id"]
s, data2 = call("POST", "/api/check-queue/limit", {"repo": "alpha", "value": 3})
cid_limit = data2["id"]
live = Orchestrator("alpha", str(alpha), Gateway(False), {})
summary = live.tick(datetime.now(timezone.utc))
h.test_result("O1: the move ran and w3 is now first in line", order()[0] == "w3" and cid not in summary["errors"],
              "%r %r" % (order(), summary))
h.test_result("O2: the limit was written to the per-repo file", cq.read_repo_limit(alpha) == 3 and cid_limit not in summary["errors"],
              repr(summary))
h.test_result("O3: priority was not touched", all(t.get("priority") in (0, None) for t in cq._read_tickets(STATE)))
h.test_result("O4: the move was logged as an event", "moved" in (STATE / "events.jsonl").read_text())

# stale move: the enqueued time no longer matches (a reused name)
s, data = call("POST", "/api/check-queue/move", dict(move_body, enqueued=BASE + 999))
live.tick(datetime.now(timezone.utc))
st = commands.status("alpha", data["id"]) or {}
h.test_result("O5: a stale move is refused with a plain reason", st.get("status") == "error"
              and "no longer waiting" in str(st.get("detail") or st), repr(st))
# a running ticket cannot be moved
s, data = call("POST", "/api/check-queue/move", dict(move_body, ticket="%010d.json" % 1, enqueued=BASE + 1))
live.tick(datetime.now(timezone.utc))
st = commands.status("alpha", data["id"]) or {}
h.test_result("O6: a running ticket is refused", st.get("status") == "error" and "running" in str(st), repr(st))

# env var makes the limit read-only for the orchestrator too
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "5"
s, data = call("POST", "/api/check-queue/limit", {"repo": "alpha", "value": 2})
live.tick(datetime.now(timezone.utc))
st = commands.status("alpha", data["id"]) or {}
h.test_result("O7: a read-only limit is refused and the file keeps its value",
              st.get("status") == "error" and "read-only" in str(st) and cq.read_repo_limit(alpha) == 3, repr(st))
del os.environ["CLAUDE_CHECK_MAX_CONCURRENT"]

# a move for another repo's queue is refused by the orchestrator even if the payload names the key
other = Orchestrator("beta", str(beta), Gateway(False), {})
commands.submit("beta", "check_move", {"key": KEY, "ticket": "%010d.json" % 2, "enqueued": BASE + 2, "to": "front"})
before = order()
other.tick(datetime.now(timezone.utc))
h.test_result("O8: an orchestrator only moves tickets of its own repo's queue", order() == before, repr(order()))

h.summarize_and_exit()
