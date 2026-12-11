#!/usr/bin/env python3
"""Tower supervisor: start and stop one repo's orchestrator from the API, and what counts as a repo."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-supervisor-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for sub in ("userhome", "flow3", "tower", "checkout"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import orchestrator  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402
from scripts.tower.supervisor import Supervisor  # noqa: E402

PORT = 8787
h = Harness("Tower supervisor")
DIST = TMP / "dist"
DIST.mkdir()
app = tower_server.TowerApp(PORT, dist_dir=DIST)
HEAD = {"Host": "127.0.0.1:%d" % PORT, "X-Tower-Token": app.token}


def post(path: str, body: dict):
    s, _, d = app.handle("POST", path, HEAD, json.dumps(body).encode())
    return s, json.loads(d.decode())


def wait_for(cond, secs: float = 5.0) -> bool:
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


class Gw:
    def run_detached(self, *a, **k):
        return {"dry_run": True}

    def __getattr__(self, name):
        return lambda *a, **k: {"dry_run": True}


s, d = post("/api/orchestrator", {"repo": "alpha", "action": "start", "repo_root": str(TMP / "checkout")})
h.test_result("no supervisor -> 409", s == 409, "%s %r" % (s, d))

app.supervisor = Supervisor(Gw(), poll_secs=0.05)
s, d = post("/api/orchestrator", {"repo": "alpha", "action": "start"})
h.test_result("a first start without repo_root -> 400", s == 400, "%s %r" % (s, d))
s, d = post("/api/orchestrator", {"repo": "alpha", "action": "start", "repo_root": str(TMP / "nope")})
h.test_result("a repo_root that is not a directory -> 409", s == 409, "%s %r" % (s, d))
s, d = post("/api/orchestrator", {"repo": "alpha", "action": "bogus"})
h.test_result("unknown action -> 400", s == 400, str(s))
s, d = post("/api/orchestrator", {"repo": "../x", "action": "start", "repo_root": str(TMP)})
h.test_result("bad repo name -> 400", s == 400, str(s))

s, d = post("/api/orchestrator", {"repo": "alpha", "action": "start", "repo_root": str(TMP / "checkout")})
h.test_result("start -> 200", s == 200 and d.get("ok") is True, "%s %r" % (s, d))
h.test_result("the orchestrator reads as alive", wait_for(lambda: orchestrator.liveness("alpha")["alive"]))
h.test_result("its root is remembered in control.json", wait_for(
    lambda: (TMP / "tower" / "alpha" / "control.json").is_file()
    and json.loads((TMP / "tower" / "alpha" / "control.json").read_text()).get("repo_root") == str(TMP / "checkout")))
s, d = post("/api/orchestrator", {"repo": "alpha", "action": "start"})
h.test_result("starting a running one -> 409", s == 409, "%s %r" % (s, d))
h.test_result("a registered repo is a known repo", "alpha" in app.known_repos())

s, d = post("/api/orchestrator", {"repo": "alpha", "action": "stop"})
h.test_result("stop -> 200", s == 200, "%s %r" % (s, d))
h.test_result("it reads as not running", not orchestrator.liveness("alpha")["alive"])
s, d = post("/api/orchestrator", {"repo": "alpha", "action": "start"})
h.test_result("a remembered root restarts without repo_root", s == 200, "%s %r" % (s, d))
h.test_result("alive again", wait_for(lambda: orchestrator.liveness("alpha")["alive"]))
post("/api/orchestrator", {"repo": "alpha", "action": "stop"})

(TMP / "tower" / "stale-backup").mkdir()
(TMP / "tower" / "stale-backup" / "x.state.json").write_text("{}")
h.test_result("a stray folder under the tower home is not a repo", "stale-backup" not in app.known_repos())

h.summarize_and_exit()
