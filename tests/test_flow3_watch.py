#!/usr/bin/env python3
"""The watcher: a detached driver that has not yet taken the run lock, pruning, corrupt and dropped touches."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-watch-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, detach, inbox, watch  # noqa: E402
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
asides = sorted(watch_file().parent.glob("watch.json.corrupt.*"))
h.test_result("a corrupt watch.json is kept as watch.json.corrupt.<epoch>",
              len(asides) == 1 and asides[0].read_text() == "{ not json", str(asides))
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

# ---- T6: a read error on watch.json drops the touch and leaves the file alone; a second corrupt file keeps the first
os.environ["FLOW3_HOME"] = str(TMP / "readerr")
flow_home()
watch_file().write_text(json.dumps({"%s/keep" % REPO: {"ts": "2026-01-01T00:00:00+00:00", "issue": 9,
                                                        "kind": "call", "stage": "plan", "status": "running",
                                                        "pid": 1}}))
real_read_bytes = Path.read_bytes


def read_bytes_eio(self, *args, **kwargs):
    if self.name == "watch.json":
        raise OSError(5, "simulated read error")
    return real_read_bytes(self, *args, **kwargs)


err = io.StringIO()
Path.read_bytes = read_bytes_eio
try:
    with contextlib.redirect_stderr(err):
        watch.touch(REPO, "io", 6, "call", "plan", "running")
finally:
    Path.read_bytes = real_read_bytes
h.test_result("a read error on watch.json does not move it aside and keeps its entries",
              not list(watch_file().parent.glob("watch.json.corrupt.*"))
              and "%s/keep" % REPO in json.loads(watch_file().read_text()), str(list(watch_file().parent.iterdir())))
h.test_result("a read error drops the touch with one stderr line",
              "dropped for %s/io" % REPO in err.getvalue(), err.getvalue())

os.environ["FLOW3_HOME"] = str(TMP / "corrupt2")
flow_home()
watch_file().write_text("{ first")
with contextlib.redirect_stderr(io.StringIO()):
    watch.touch(REPO, "c1", 7, "call", "plan", "running")
watch_file().write_text("{ second")
with contextlib.redirect_stderr(io.StringIO()):
    watch.touch(REPO, "c2", 8, "call", "plan", "running")
kept_asides = sorted(p.read_text() for p in watch_file().parent.glob("watch.json.corrupt.*"))
h.test_result("a second corrupt watch.json never overwrites the first aside",
              kept_asides == ["{ first", "{ second"], str(kept_asides))

# ---- T6b: a watch.json whose bytes are not valid UTF-8 is corrupt: moved aside, and the new entry written ----
os.environ["FLOW3_HOME"] = str(TMP / "badbytes")
flow_home()
watch_file().write_bytes(b"\xff\xfe")
err = io.StringIO()
with contextlib.redirect_stderr(err):
    watch.touch(REPO, "bytes", 10, "call", "plan", "running")
bad_asides = sorted(watch_file().parent.glob("watch.json.corrupt.*"))
h.test_result("a non-UTF-8 watch.json is moved aside with its original bytes",
              len(bad_asides) == 1 and bad_asides[0].read_bytes() == b"\xff\xfe", str(bad_asides))
h.test_result("a non-UTF-8 watch.json is replaced, so the new entry is written and later touches work",
              "corrupt" in err.getvalue() and watch.read_entry(REPO, "bytes") is not None, err.getvalue())
with contextlib.redirect_stderr(io.StringIO()):
    watch.touch(REPO, "bytes2", 11, "call", "plan", "running")
h.test_result("a touch after recovery from non-UTF-8 bytes keeps the new entries",
              watch.read_entry(REPO, "bytes") is not None and watch.read_entry(REPO, "bytes2") is not None,
              str(watch_file().read_text()))

# ---- T7: pid liveness: EPERM means alive; ESRCH means gone; a JSON true launch pid is never trusted ------
real_kill = os.kill


def kill_eperm(pid, sig):
    raise PermissionError(1, "Operation not permitted")


def kill_esrch(pid, sig):
    raise ProcessLookupError(3, "No such process")


os.kill = kill_eperm
try:
    eperm_alive = watch._pid_alive(os.getpid())
finally:
    os.kill = real_kill
os.kill = kill_esrch
try:
    esrch_alive = watch._pid_alive(os.getpid())
finally:
    os.kill = real_kill
h.test_result("EPERM from kill(pid, 0) means the process is alive", eperm_alive is True, repr(eperm_alive))
h.test_result("ESRCH from kill(pid, 0) means the process is gone", esrch_alive is False, repr(esrch_alive))

eperm = FlowDir.create(REPO, 51, "Eperm", TMP)
eperm.set_flow_state(FlowState(stage="plan", status="running"))
atomic_write_text(eperm.path / watch.LAUNCH_FILE, json.dumps({"pid": os.getpid(), "ts": time.time()}))
os.kill = kill_eperm
try:
    eperm_verdict = watch.verdict(eperm)
finally:
    os.kill = real_kill
h.test_result("a launch pid that raises EPERM is a live driver: verdict ''", eperm_verdict == "",
              repr(eperm_verdict))

truepid = FlowDir.create(REPO, 52, "TruePid", TMP)
truepid.set_flow_state(FlowState(stage="plan", status="running"))
atomic_write_text(truepid.path / watch.LAUNCH_FILE, json.dumps({"pid": True, "ts": time.time()}))
h.test_result("a JSON true launch pid is rejected (true would read as pid 1)",
              watch._launch_pending(truepid) is False and watch.verdict(truepid) == "died",
              repr(watch._launch_pending(truepid)))

# ---- T8: the launch file is trusted only for LAUNCH_GRACE_SECS; holding the lock never deletes it ---------
stale = FlowDir.create(REPO, 53, "Stale", TMP)
stale.set_flow_state(FlowState(stage="plan", status="running"))
atomic_write_text(stale.path / watch.LAUNCH_FILE,
                  json.dumps({"pid": os.getpid(), "ts": time.time() - watch.LAUNCH_GRACE_SECS - 5}))
h.test_result("a launch file older than LAUNCH_GRACE_SECS is ignored even with a live pid",
              watch.verdict(stale) == "died", watch.verdict(stale))

locked = FlowDir.create(REPO, 54, "Locked", TMP)
locked.set_flow_state(FlowState(stage="plan", status="running"))
locked_launch = locked.path / watch.LAUNCH_FILE
atomic_write_text(locked_launch, json.dumps({"pid": os.getpid(), "ts": time.time()}))
with nonblocking_flock(locked.path / ".run.lock"):
    locked_verdict = watch.verdict(locked)
h.test_result("a driver holding the run lock gives '' and the launch file is left in place",
              locked_verdict == "" and locked_launch.exists(), repr(locked_verdict))

# ---- T9: a failed launch write prints one stderr line and falls back to the lock-only check -----------
fallback = FlowDir.create(REPO, 55, "Fallback", TMP)
fallback.set_flow_state(FlowState(stage="plan", status="running"))
real_atomic_write = watch.atomic_write_text


def write_eio(path, text):
    raise OSError(28, "simulated write error")


watch.atomic_write_text = write_eio
err = io.StringIO()
try:
    with contextlib.redirect_stderr(err):
        watch.mark_launched(fallback, os.getpid())
finally:
    watch.atomic_write_text = real_atomic_write
h.test_result("a failed launch write prints one stderr line and writes no launch file",
              "could not record the launch" in err.getvalue() and not (fallback.path / watch.LAUNCH_FILE).exists(),
              err.getvalue())
h.test_result("with no launch file, verdict falls back to the lock-only check ('died' when no lock is held)",
              watch.verdict(fallback) == "died", watch.verdict(fallback))

# ---- T10: render names --repo on the waiting and merge-gate screens; the died label is 'Log:' -----------
waiting = FlowDir.create(REPO, 61, "Waiting", TMP)
waiting.set_flow_state(FlowState(stage="plan", status="waiting_human"))
text = watch.render(waiting, "waiting")
h.test_result("the waiting screen's answer command names --repo and the driver",
              "%s answer 61 --repo %s" % (inbox.DRIVER, REPO) in text, text)

gate = FlowDir.create(REPO, 62, "Gate", TMP)
gate.set_flow_state(FlowState(stage="plan", status="merge_gate"))
text = watch.render(gate, "merge-gate")
h.test_result("the merge-gate screen's gate and merge commands name --repo",
              "gate 62 --repo %s" % REPO in text and "merge 62 --repo %s" % REPO in text, text)

text = watch.render(crashed, "died")
h.test_result("the died screen labels the driver log 'Log:', not 'Last log lines:'",
              "Log: " in text and "Last log lines" not in text, text)

# ---- T11: verdict re-checks the lock after reading the status ---------------------------------------
racer = FlowDir.create(REPO, 71, "Racer", TMP)
racer.set_flow_state(FlowState(stage="plan", status="running"))
lock_calls = []
real_is_running = inbox.is_running


def racing_is_running(flow):
    lock_calls.append(flow.name)
    return len(lock_calls) > 1  # free on the first look, held on the re-check


inbox.is_running = racing_is_running
try:
    racer_verdict = watch.verdict(racer)
finally:
    inbox.is_running = real_is_running
h.test_result("a driver that takes the lock between the two lock checks gives '' (re-check honoured)",
              racer_verdict == "" and len(lock_calls) == 2, "%r after %d checks" % (racer_verdict, len(lock_calls)))

# ---- T12: the detach hint names --repo, and the detach writes the launch record -----------------------
detached = FlowDir.create(REPO, 81, "Detached", TMP)
detached.set_flow_state(FlowState(stage="plan", status="running"))
real_launch = detach.launch_detached
detach.launch_detached = lambda args, log: 4242
out = io.StringIO()
try:
    with contextlib.redirect_stdout(out):
        cli._detach(detached, [])
finally:
    detach.launch_detached = real_launch
h.test_result("the detach hint names --repo for wait",
              "wait 81 --repo %s" % REPO in out.getvalue(), out.getvalue())
h.test_result("detaching writes the launch record with the driver's pid",
              json.loads((detached.path / watch.LAUNCH_FILE).read_text())["pid"] == 4242,
              str(detached.path))

# ---- r2-4: verdict never deletes a newer launch record --------------------------------------------------
newer = FlowDir.create(REPO, 91, "Newer", TMP)
newer.set_flow_state(FlowState(stage="plan", status="running"))
watch.mark_launched(newer, 111)
watch.mark_launched(newer, os.getpid())  # a newer launch overwrites the older record
watch.verdict(newer)
newer_doc = json.loads((newer.path / watch.LAUNCH_FILE).read_text())
h.test_result("verdict never deletes a newer launch record",
              newer_doc.get("pid") == os.getpid(), repr(newer_doc))

h.summarize_and_exit()
