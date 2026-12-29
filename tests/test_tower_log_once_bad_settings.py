#!/usr/bin/env python3
"""Tower: a bad settings file is logged once per distinct problem, not on every tick or poll.

Covers the orchestrator tick (control.json), the page snapshot (view.json) and the snapshot's own
read of control.json (which must not warn at all: control_problem() shows it instead).
Socket-free (TowerApp.handle). Everything runs under a temporary HOME, FLOW3_HOME and TOWER_HOME.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-log-once-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "claude-helpers")
for sub in ("userhome", "flow3", "tower"):
    (TMP / sub).mkdir()
for name in ("CLAUDECODE", "FLOW3_ROLE"):  # the suite may itself run inside a Claude session
    os.environ.pop(name, None)

from _test_harness import Harness  # noqa: E402

from scripts.tower import server as tower_server  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

h = Harness("Tower: bad settings logged once")
TOWER = TMP / "tower"
PORT = 8790
NOW = datetime.now(timezone.utc)


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())

    def take(self):
        out, self.messages = self.messages, []
        return out


cap = Capture()
logging.getLogger("tower").addHandler(cap)


class FakeGateway:
    def __init__(self):
        self.launched = []

    def run_detached(self, repo_root, issue, title, priority, repo=None):
        self.launched.append(issue)
        return {"exit": 0, "stdout": "", "stderr": "", "dry_run": False}


# ---- the orchestrator tick: one warning per distinct bad control.json ---------------------------
REPO = "repo-log"
orch = Orchestrator(REPO, TMP / "no-root", FakeGateway(), {"max_running": 10}, issue_states=lambda numbers: {})
CONTROL = orch.dir / "control.json"
orch.dir.mkdir(parents=True, exist_ok=True)  # the constructor does no I/O; the repo folder must exist first
CONTROL.write_text("{not json")
cap.take()
orch.tick(NOW)
orch.tick(NOW)
first = [m for m in cap.take() if "control.json not rewritten" in m]
h.test_result("tick: two passes on the same bad control.json log one warning", len(first) == 1, repr(first))

CONTROL.write_text("{}")  # repaired: a good read clears the remembered problem
orch.tick(NOW)
cap.take()
CONTROL.write_text("{still not json")  # broken again: logged again
orch.tick(NOW)
again = [m for m in cap.take() if "control.json not rewritten" in m]
h.test_result("tick: repairing then breaking the file logs the warning again", len(again) == 1, repr(again))

# ---- the page snapshot: view.json and control.json -----------------------------------------------
(TOWER / "alpha").mkdir()
(TOWER / "alpha" / "control.json").write_text("{}")  # registers the repo
VIEW = TOWER / "view.json"
app = tower_server.TowerApp(PORT, dist_dir=TMP / "no-dist")
GOOD = {"Host": "127.0.0.1:%d" % PORT, "X-Tower-Token": app.token}


def snapshot() -> dict:
    s, _, d = app.handle("GET", "/api/snapshot", GOOD, b"")
    assert s == 200, (s, d)
    return json.loads(d.decode())


VIEW.write_text("{broken")
cap.take()
snapshot()
snapshot()
view_logs = [m for m in cap.take() if "view.json" in m]
h.test_result("snapshot: two polls on the same bad view.json log one warning", len(view_logs) == 1, repr(view_logs))

VIEW.write_text('{"repos":{}}')  # repaired
snapshot()
cap.take()
VIEW.write_text("{broken again")
snapshot()
view_again = [m for m in cap.take() if "view.json" in m]
h.test_result("snapshot: repairing then breaking view.json logs it again", len(view_again) == 1, repr(view_again))

# A bad control.json: the snapshot reports it through last_error and does not warn on every poll.
(TOWER / "alpha" / "control.json").write_text("{broken")
cap.take()
snap = snapshot()
snapshot()
ctl_logs = [m for m in cap.take() if "control.json" in m]
h.test_result("snapshot: polls on a bad control.json do not warn about it", not ctl_logs, repr(ctl_logs))
last = (snap.get("orchestrators") or {}).get("alpha", {}).get("last_error") or ""
h.test_result("snapshot: the bad control.json is still reported as last_error",
              last.startswith("Cannot start new tickets: Tower cannot tell whether this repo is paused."), repr(last))

h.summarize_and_exit()
