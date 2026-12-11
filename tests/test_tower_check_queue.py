#!/usr/bin/env python3
"""Tower test lineup: GET /api/check-queue (scripts/tower/lineup.py) over a fake check queue and fake flow3 state.

Contract under test:
  GET /api/check-queue -> a JSON list, running tickets first then waiting ones in grant order (a gate
  ticket is granted before an older normal one), per queue. Each row has repo, label, worktree, state
  ("running" | "waiting"), position (1-based among waiting, else None), priority ("gate" | "normal"),
  limit, waiting_secs, running_secs, behind and flow (the flow whose recorded worktree is the ticket's
  cwd after os.path.realpath on both sides, as {repo, name, issue, title}, else None).
  It needs the token like every /api route, never returns a pid or start time, and an empty or missing
  queue directory is an empty list, not an error. Results are cached for a couple of seconds.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-check-queue-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
for d in ("userhome", "flow3", "tower"):
    (TMP / d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import lineup  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

QUEUE = TMP / "queue"
h = Harness("Tower check queue lineup")

PORT = 4321
TOKEN_HOST = {"host": "127.0.0.1:%d" % PORT}
app = tower_server.TowerApp(PORT, dist_dir=TMP / "no-dist", home=TMP / "tower")
TOKEN = app.token


def get(token: Optional[str] = TOKEN, path: str = "/api/check-queue") -> Tuple[int, Any]:
    headers = dict(TOKEN_HOST)
    if token is not None:
        headers["x-tower-token"] = token
    status, _, body = app.handle("GET", path, headers)
    return status, json.loads(body.decode("utf-8"))


def fresh() -> None:
    """Drop the server's cached lineup so the next request reads the queue again."""
    app._lineup = lineup.Lineup(ttl=0.0)


def make_flow(repo: str, issue: int, title: str, worktree: Path) -> FlowDir:
    flow = FlowDir.create(repo, issue, title, TMP / "root")
    flow.set_flow_state(FlowState(stage="verify", status="running"))
    flow.set("worktree", str(worktree))
    flow.event("start", note="fake")
    return flow


def ticket(name: str, cwd: Path, label: str, enqueued: float, priority: Optional[int] = 0,
           granted: Optional[float] = None, pid: Optional[int] = None) -> None:
    body: Dict[str, Any] = {"pid": os.getpid() if pid is None else pid, "started": "", "cwd": str(cwd),
                            "label": label, "enqueued": enqueued, "limit": 1, "limit_source": "default"}
    if priority is not None:
        body["priority"] = priority
    if granted is not None:
        body["granted"] = granted
    (QUEUE / "alpha-key").mkdir(parents=True, exist_ok=True)
    (QUEUE / "alpha-key" / name).write_text(json.dumps(body))


# ---- missing or empty queue -------------------------------------------------------------------------
fresh()
s, data = get()
h.test_result("a missing queue directory is an empty list", s == 200 and data == [], "%s %r" % (s, data))
QUEUE.mkdir()
(QUEUE / "alpha-key").mkdir()
fresh()
s, data = get()
h.test_result("an empty queue directory is an empty list", s == 200 and data == [], "%s %r" % (s, data))

# ---- fixtures: two flows, one worktree reached through a symlink ------------------------------------
WT_ALPHA = TMP / "wt" / "alpha-7"
WT_BETA = TMP / "wt" / "beta-9"
WT_OTHER = TMP / "wt" / "stray"
for d in (WT_ALPHA, WT_BETA, WT_OTHER):
    d.mkdir(parents=True)
LINK_ALPHA = TMP / "wt" / "alpha-link"
LINK_ALPHA.symlink_to(WT_ALPHA)
f_alpha = make_flow("alpha", 7, "Alpha seven", WT_ALPHA)
f_beta = make_flow("beta", 9, "Beta nine", LINK_ALPHA.parent / "beta-9")

now = time.time()
dead = subprocess.Popen([sys.executable, "-c", "pass"])
dead.wait()
ticket("0000000001.json", LINK_ALPHA, "fast", now - 300, priority=0, granted=now - 120)
ticket("0000000002.json", WT_OTHER, "slow", now - 50, priority=0)
ticket("0000000003.json", WT_BETA, "merge-gate", now - 10, priority=1)
ticket("0000000004.json", WT_OTHER, "ghost", now - 500, priority=0, pid=dead.pid)

fresh()
s, data = get()
rows: List[Dict[str, Any]] = data if isinstance(data, list) else []
h.test_result("the lineup answers 200 with a list", s == 200 and isinstance(data, list), "%s %r" % (s, data))
labels = [r.get("label") for r in rows]
h.test_result("a dead owner's ticket is not listed", "ghost" not in labels, repr(labels))
h.test_result("running comes first, then waiting with the gate ticket ahead of the older normal one",
              labels == ["fast", "merge-gate", "slow"], repr(labels))
h.test_result("states are running then waiting",
              [r.get("state") for r in rows] == ["running", "waiting", "waiting"], repr(rows))
h.test_result("positions are 1-based among waiting tickets only",
              [r.get("position") for r in rows] == [None, 1, 2], repr([r.get("position") for r in rows]))
h.test_result("priority names are gate and normal",
              [r.get("priority") for r in rows] == ["normal", "gate", "normal"])
h.test_result("limit is passed through", all(r.get("limit") == 1 for r in rows))
run, gate, slow = (rows + [{}, {}, {}])[:3]
h.test_result("running seconds count from the grant, not the enqueue",
              isinstance(run.get("running_secs"), (int, float)) and 110 <= run["running_secs"] <= 140
              and run.get("waiting_secs") is None, repr(run))
h.test_result("waiting seconds count from the enqueue",
              isinstance(slow.get("waiting_secs"), (int, float)) and 45 <= slow["waiting_secs"] <= 80
              and slow.get("running_secs") is None, repr(slow))
h.test_result("the ticket directly ahead is named (running, then the earlier waiter)",
              (gate.get("behind") or {}).get("label") == "fast"
              and (slow.get("behind") or {}).get("label") == "merge-gate", repr((gate, slow)))
h.test_result("a running ticket has nothing ahead", run.get("behind") is None)

# ---- flow matching ----------------------------------------------------------------------------------
h.test_result("a ticket whose cwd is a symlink to the flow's worktree matches that flow",
              run.get("flow") == {"repo": "alpha", "name": f_alpha.name, "issue": 7, "title": "Alpha seven"},
              repr(run.get("flow")))
h.test_result("a flow whose recorded worktree is reached by a different spelling still matches",
              (gate.get("flow") or {}).get("name") == f_beta.name and (gate.get("flow") or {}).get("repo") == "beta",
              repr(gate.get("flow")))
h.test_result("a ticket in no flow's worktree has no flow", slow.get("flow") is None, repr(slow.get("flow")))
h.test_result("the behind entry carries the flow issue when the one ahead has a flow",
              (slow.get("behind") or {}).get("issue") == 9, repr(slow.get("behind")))

# ---- no leak ----------------------------------------------------------------------------------------
_, raw = get()
text = json.dumps(raw)
leaked = [k for r in rows for k in ("pid", "started", "child_pid", "child_started", "_file") if k in r]
h.test_result("no row carries a pid or start time", not leaked and '"pid"' not in text and '"started"' not in text,
              repr(leaked))
h.test_result("the pid value itself is not in the response", ("%d" % os.getpid()) not in text.replace("%.1f" % now, "").replace(TMP.name, ""),  # temp_dir names the folder after the pid
              text[:200])

# ---- auth -------------------------------------------------------------------------------------------
s, _ = get(token=None)
h.test_result("no token gets 401", s == 401, str(s))
s, _ = get(token="wrong")
h.test_result("a wrong token gets 401", s == 401, str(s))
status, _, _ = app.handle("GET", "/api/check-queue", {"host": "evil.example:80", "x-tower-token": TOKEN})
h.test_result("a bad Host gets 403", status == 403, str(status))
status, _, _ = app.handle("POST", "/api/check-queue", dict(TOKEN_HOST, **{"x-tower-token": TOKEN}), b"{}")
h.test_result("POST is refused (405)", status == 405, str(status))

# ---- the snapshot does not carry the lineup ---------------------------------------------------------
snap = app.snapshot()
h.test_result("the snapshot has no check-queue data", "check_queue" not in snap and "lineup" not in snap)

# ---- cache ------------------------------------------------------------------------------------------
app._lineup = lineup.Lineup(ttl=60.0)
s, first = get()
ticket("0000000005.json", WT_OTHER, "late", now - 1, priority=0)
s, second = get()
h.test_result("a second request inside the cache window reuses the first answer", first == second and len(second) == 3,
              "%d vs %d" % (len(first), len(second)))
fresh()
s, third = get()
h.test_result("after the cache is dropped the new ticket shows", len(third) == 4 and third[-1]["label"] == "late",
              repr([r["label"] for r in third]))

# ---- status failure ---------------------------------------------------------------------------------
def boom(_cwd: Any) -> Any:
    raise RuntimeError("queue exploded")


h.test_result("a failing status gives an empty list, not an error", lineup.build([], status=boom) == [])

h.summarize_and_exit()
