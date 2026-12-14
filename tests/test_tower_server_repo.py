#!/usr/bin/env python3
"""Tower manage-orchestrators API: POST /api/repo, root_exists in the snapshot, and _suggest_root order.

Socket-free (TowerApp.handle). Everything runs under a temporary HOME, FLOW3_HOME and TOWER_HOME.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-server-repo-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for sub in ("userhome", "flow3", "tower"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import server as tower_server  # noqa: E402

TOWER = TMP / "tower"
HOME = TMP / "userhome"
PORT = 8788
h = Harness("Tower server: repo registration")
app = tower_server.TowerApp(PORT, dist_dir=TMP / "nodist")
GOOD = {"Host": "127.0.0.1:%d" % PORT, "X-Tower-Token": app.token}


def post(body: Any) -> Tuple[int, Any]:
    s, _, d = app.handle("POST", "/api/repo", GOOD, json.dumps(body).encode())
    return s, json.loads(d.decode())


def snap() -> Dict[str, Any]:
    s, _, d = app.handle("GET", "/api/snapshot", GOOD, b"")
    assert s == 200, s
    out: Dict[str, Any] = json.loads(d.decode())
    return out


def control(repo: str) -> Optional[Dict[str, Any]]:
    p = TOWER / repo / "control.json"
    return json.loads(p.read_text()) if p.is_file() else None


work = TMP / "checkout"
work.mkdir()

# ---- success -----------------------------------------------------------------------------------
s, o = post({"repo": "newrepo", "repo_root": str(work)})
h.test_result("register: 200 with ok/repo/repo_root", s == 200 and o == {"ok": True, "repo": "newrepo",
              "repo_root": str(work)}, "%s %r" % (s, o))
h.test_result("register: control.json written", control("newrepo") == {"repo_root": str(work)}, str(control("newrepo")))
h.test_result("register: nothing started (no orchestrator.json)", not (TOWER / "newrepo" / "orchestrator.json").exists())
h.test_result("register: supervisor is not needed", app.supervisor is None)
h.test_result("register: repo with only control.json is in known_repos", "newrepo" in app.known_repos())
sn = snap()
h.test_result("register: repo appears in the snapshot", "newrepo" in sn["repos"] and "newrepo" in sn["orchestrators"],
              str(sn["repos"]))

# keeps other keys, including paused; tilde expanded; symlinks not resolved
(TOWER / "keep").mkdir()
(TOWER / "keep" / "control.json").write_text(json.dumps({"paused": True, "other": 1, "repo_root": "/old"}))
link = TMP / "link"
os.symlink(str(work), str(link))
s, o = post({"repo": "keep", "repo_root": str(link)})
h.test_result("register: keeps paused and other keys, stores the symlink path unresolved",
              s == 200 and control("keep") == {"paused": True, "other": 1, "repo_root": str(link)}, str(control("keep")))
(HOME / "tilde").mkdir()
s, o = post({"repo": "tilded", "repo_root": "~/tilde"})
h.test_result("register: ~ is expanded", s == 200 and o["repo_root"] == str(HOME / "tilde"), "%s %r" % (s, o))

# ---- rejections --------------------------------------------------------------------------------
before = sorted(str(p) for p in TOWER.rglob("*"))
cases = [
    ("bad name", {"repo": "../x", "repo_root": str(work)}, 400, "invalid repo"),
    ("non-string name", {"repo": 3, "repo_root": str(work)}, 400, "invalid repo"),
    ("missing dir", {"repo": "r1", "repo_root": str(TMP / "nope")}, 400, "repo_root is not a directory: "),
    ("a file, not a dir", {"repo": "r1", "repo_root": str(TMP / "tower" / "token")}, 400, "not a directory"),
    ("relative path", {"repo": "r1", "repo_root": "some/dir"}, 400, "absolute"),
    ("non-string root", {"repo": "r1", "repo_root": 5}, 400, "non-empty string"),
    ("empty root", {"repo": "r1", "repo_root": "  "}, 400, "non-empty string"),
    ("missing root", {"repo": "r1"}, 400, "non-empty string"),
]
for name, body, want, frag in cases:
    s, o = post(body)
    h.test_result("reject: %s -> %d" % (name, want), s == want and frag in str(o.get("error")), "%s %r" % (s, o))
h.test_result("reject: nothing written", sorted(str(p) for p in TOWER.rglob("*")) == before)

# running orchestrator -> 409, control.json untouched
(TOWER / "run").mkdir()
(TOWER / "run" / "control.json").write_text(json.dumps({"repo_root": "/old", "paused": False}))
(TOWER / "run" / "orchestrator.json").write_text(json.dumps(
    {"pid": os.getpid(), "running": True, "last_tick": None, "last_error": None}))
s, o = post({"repo": "run", "repo_root": str(work)})
h.test_result("running orchestrator -> 409, control.json unchanged",
              s == 409 and o["error"] == "stop the orchestrator before changing its path"
              and control("run") == {"repo_root": "/old", "paused": False}, "%s %r" % (s, o))
s, _, _ = app.handle("GET", "/api/repo", GOOD, b"")
h.test_result("GET /api/repo -> 405", s == 405, str(s))

# ---- root_exists -------------------------------------------------------------------------------
orchs = snap()["orchestrators"]
h.test_result("root_exists True for an existing dir", orchs["newrepo"]["root_exists"] is True, str(orchs["newrepo"]))
(TOWER / "gone").mkdir()
(TOWER / "gone" / "control.json").write_text(json.dumps({"repo_root": str(TMP / "vanished")}))
(TOWER / "noroot").mkdir()
(TOWER / "noroot" / "control.json").write_text(json.dumps({"paused": False}))
orchs = snap()["orchestrators"]
h.test_result("root_exists False when the path is missing", orchs["gone"]["root_exists"] is False, str(orchs["gone"]))
h.test_result("root_exists None when no root is recorded", orchs["noroot"]["root_exists"] is None, str(orchs["noroot"]))

# ---- _suggest_root order -----------------------------------------------------------------------
repos = HOME / "Repositories"
sug = tower_server.TowerApp._suggest_root
h.test_result("suggest: nothing -> None", sug("alpha") is None)
(repos / "alpha").mkdir(parents=True)
h.test_result("suggest: bare dir is the last resort", sug("alpha") == str(repos / "alpha"))
(repos / "other-org" / "alpha" / "worktrees" / "main").mkdir(parents=True)
h.test_result("suggest: generic org glob beats the bare dir", sug("alpha") == str(repos / "other-org" / "alpha" / "worktrees" / "main"))
(repos / "a-org" / "alpha" / "worktrees" / "main").mkdir(parents=True)
h.test_result("suggest: glob matches are sorted, first wins", sug("alpha") == str(repos / "a-org" / "alpha" / "worktrees" / "main"))
(repos / "alpha-co" / "alpha" / "worktrees" / "main").mkdir(parents=True)
h.test_result("suggest: <repo>-co layout beats the glob", sug("alpha") == str(repos / "alpha-co" / "alpha" / "worktrees" / "main"))
(repos / "alpha" / "worktrees" / "main").mkdir(parents=True)
h.test_result("suggest: <repo>/worktrees/main beats everything", sug("alpha") == str(repos / "alpha" / "worktrees" / "main"))
h.test_result("suggest: glob chars in a name do not match widely", sug("al*") is None)

# ---- remove ------------------------------------------------------------------------------------
def remove(repo: str) -> Tuple[int, Any]:
    s, _, d = app.handle("POST", "/api/repo/remove", GOOD, json.dumps({"repo": repo}).encode())
    return s, json.loads(d.decode())


FLOW3 = TMP / "flow3"
(FLOW3 / "idle").mkdir()
(FLOW3 / "idle" / "keep.txt").write_text("history")
(TOWER / "idle").mkdir()
(TOWER / "idle" / "control.json").write_text("{}")
s, o = remove("idle")
moved = Path(o.get("moved_to", ""))
h.test_result("remove: 200 and the repo leaves the board", s == 200 and "idle" not in app.known_repos(), "%s %r" % (s, o))
h.test_result("remove: both folders are kept under _removed",
              moved.parent == FLOW3 / "_removed" and (moved / "flow3" / "keep.txt").read_text() == "history"
              and (moved / "tower" / "control.json").is_file(), str(moved))

(FLOW3 / "broken" / "1-a").mkdir(parents=True)
(FLOW3 / "broken" / "1-a" / "state.json").write_text("not json")
s, o = remove("broken")
h.test_result("remove: an unreadable flow is refused", s == 409 and (FLOW3 / "broken").is_dir(), "%s %r" % (s, o))

(TOWER / "cmd" / "commands" / "pending").mkdir(parents=True)
(TOWER / "cmd" / "control.json").write_text("{}")
tower_server.commands.submit("cmd", "pause", {"paused": True})
s, o = remove("cmd")
h.test_result("remove: an open command is refused", s == 409 and (TOWER / "cmd").is_dir(), "%s %r" % (s, o))

(TOWER / "live").mkdir()
(TOWER / "live" / "control.json").write_text("{}")
(TOWER / "live" / "orchestrator.json").write_text(json.dumps({"running": True, "pid": os.getpid()}))
s, o = remove("live")
h.test_result("remove: a running orchestrator is refused", s == 409 and (TOWER / "live").is_dir(), "%s %r" % (s, o))

(FLOW3 / "slots").mkdir()
(TOWER / "slots").mkdir()
(TOWER / "slots" / "control.json").write_text("{}")
s, o = remove("slots")
h.test_result("remove: never moves a flow3 scratch folder", s == 200 and (FLOW3 / "slots").is_dir(), "%s %r" % (s, o))
s, o = remove("nosuch")
h.test_result("remove: unknown repo is 400", s == 400, "%s %r" % (s, o))

h.summarize_and_exit()
