#!/usr/bin/env python3
"""The watcher: a detached driver that has not yet taken the run lock, pruning, corrupt and dropped touches."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="flow3-watch-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import watch  # noqa: E402
from scripts.flow3.paths import flow_home, watch_file  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.workflow.fsutil import atomic_write_text, nonblocking_flock  # noqa: E402

h = Harness("Flow v3 watch")
REPO = "watchtest"

# ---- T1: a detached driver that has launched but not yet taken the run lock -------------------------
launched = FlowDir.create(REPO, 21, "Launched", TMP)
launched.set_flow_state(FlowState(stage="plan", status="running"))
launch_file = launched.path / watch.LAUNCH_FILE


def write_launch(pid: int, ts: float) -> None:
    atomic_write_text(launch_file, json.dumps({"pid": pid, "ts": ts}))


write_launch(os.getpid(), time.time())
h.test_result("an alive launch pid with no lock gives '' (still running)", watch.verdict(launched) == "",
              watch.verdict(launched))

dead = subprocess.Popen([sys.executable, "-c", "pass"])
dead.wait()
write_launch(dead.pid, time.time())
h.test_result("a dead launch pid gives 'died'", watch.verdict(launched) == "died", watch.verdict(launched))

write_launch(os.getpid(), time.time() - watch.WAIT_TIMEOUT_SECS - 60)
h.test_result("a stale launch ts is ignored even with a live pid: 'died'",
              watch.verdict(launched) == "died", watch.verdict(launched))

launch_file.unlink()

# ---- T2: entries older than WATCH_PRUNE_SECS are dropped, recent ones kept ----------------------------
os.environ["FLOW3_HOME"] = str(TMP / "prune")
flow_home()
now = datetime.now(timezone.utc)
old_ts = (now - timedelta(days=31)).isoformat()
recent_ts = (now - timedelta(days=1)).isoformat()
atomic_write_text(watch_file(), json.dumps({
    "%s/old" % REPO: {"ts": old_ts, "issue": 1, "kind": "call", "stage": "plan", "status": "running", "pid": 1},
    "%s/recent" % REPO: {"ts": recent_ts, "issue": 2, "kind": "call", "stage": "plan", "status": "running",
                         "pid": 1},
}))
watch.touch(REPO, "new", 3, "call", "plan", "running")
kept = json.loads(watch_file().read_text())
h.test_result("touch prunes an entry older than 30 days",
              "%s/old" % REPO not in kept, sorted(kept))
h.test_result("touch keeps a recent entry and writes its own",
              "%s/recent" % REPO in kept and "%s/new" % REPO in kept, sorted(kept))

# ---- T3: a corrupt watch.json is moved aside, not erased, with one stderr line ----------------------
os.environ["FLOW3_HOME"] = str(TMP / "corrupt")
flow_home()
watch_file().write_text("{ not json")
err = io.StringIO()
with contextlib.redirect_stderr(err):
    watch.touch(REPO, "after", 4, "call", "plan", "running")
aside = watch_file().with_name("watch.json.corrupt")
h.test_result("a corrupt watch.json is kept as watch.json.corrupt",
              aside.is_file() and aside.read_text() == "{ not json", str(aside))
h.test_result("the corrupt case prints one stderr line and the new entry is written",
              "corrupt" in err.getvalue() and watch.read_entry(REPO, "after") is not None, err.getvalue())

# ---- T4: a touch dropped on lock contention prints a stderr line and does not raise ------------------
os.environ["FLOW3_HOME"] = str(TMP / "contend")
flow_home()
saved_wait = watch.LOCK_WAIT_SECS
watch.LOCK_WAIT_SECS = 0.05
err = io.StringIO()
raised = None
try:
    with nonblocking_flock(flow_home() / "watch.json.lock"):
        with contextlib.redirect_stderr(err):
            watch.touch(REPO, "held", 5, "call", "plan", "running")
except Exception as exc:  # noqa: BLE001
    raised = exc
finally:
    watch.LOCK_WAIT_SECS = saved_wait
h.test_result("a touch that cannot get the lock does not raise", raised is None, repr(raised))
h.test_result("a dropped touch names the flow and the reason on stderr",
              "dropped for %s/held" % REPO in err.getvalue() and "lock" in err.getvalue(), err.getvalue())

# ---- T5: the died screen says what happened, and names the resume command ---------------------------
crashed = FlowDir.create(REPO, 31, "Crashed", TMP)
crashed.set_flow_state(FlowState(stage="implement", status="running"))
text = watch.render(crashed, "died")
h.test_result("a crashed driver's died screen gives the last stage and status, not 'nothing waiting'",
              "last stage implement, status running" in text and "nothing waiting" not in text
              and "--detach" in text, text)

answered = FlowDir.create(REPO, 32, "Answered", TMP)
answered.set_flow_state(FlowState(stage="plan", status="waiting_human"))
text = watch.render(answered, "died")
h.test_result("a died screen with every card answered says the answers are saved",
              "your answers are saved but no driver picked them up" in text, text)

h.summarize_and_exit()
