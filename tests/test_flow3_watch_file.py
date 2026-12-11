#!/usr/bin/env python3
"""The shared watch file: every flow event touches watch.json, and a broken file never stops a flow."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import fcntl
import io
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-watchfile-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import watch  # noqa: E402
from scripts.flow3.paths import watch_file  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402

h = Harness("Flow v3 watch file")
REPO = "watchrepo"

# ---- T1: an event touches the flow's entry -----------------------------------------------------------
h.test_result("watch_file lives in the flow home", watch_file() == Path(os.environ["FLOW3_HOME"]) / "watch.json")

one = FlowDir.create(REPO, 1, "First", TMP)
two = FlowDir.create(REPO, 2, "Second", TMP)
one.set_flow_state(FlowState(stage="plan", status="running"))
two.set_flow_state(FlowState(stage="review", status="waiting_human"))

one.event("stage_start", stage="plan")
first = watch.read_entry(REPO, one.name)
h.test_result("an event creates the flow's entry with kind, stage and status",
              first is not None and first["kind"] == "stage_start" and first["stage"] == "plan"
              and first["status"] == "running" and first["issue"] == 1 and first["ts"], str(first))

time.sleep(0.02)
one.set_flow_state(FlowState(stage="implement", status="running"))
one.event("call", role="coder")
second = watch.read_entry(REPO, one.name)
h.test_result("a later event updates the entry: new ts, kind and stage",
              second is not None and second["ts"] != first["ts"] and second["kind"] == "call"
              and second["stage"] == "implement", str(second))

two.event("parked")
other = watch.read_entry(REPO, two.name)
again = watch.read_entry(REPO, one.name)
h.test_result("two flows get separate entries",
              other is not None and other["kind"] == "parked" and other["status"] == "waiting_human"
              and other["issue"] == 2 and again == second, "%s %s" % (other, again))

# ---- T2: a watch file that cannot be written never stops a flow -------------------------------------
os.environ["FLOW3_HOME"] = str(TMP / "home2")
bad = FlowDir.create(REPO, 3, "Third", TMP)
watch_file().mkdir()  # a directory where the file should be
try:
    bad.event("stage_start", stage="worktree")
    raised = None
except Exception as exc:  # noqa: BLE001
    raised = exc
h.test_result("event does not raise when watch.json cannot be written", raised is None, repr(raised))
h.test_result("the event is still appended to events.jsonl",
              [e["kind"] for e in bad.events()] == ["stage_start"], str(bad.events()))
watch_file().rmdir()

watch_file().write_text("{ this is not json")
h.test_result("a corrupt watch.json reads as no entry", watch.read_entry(REPO, bad.name) is None)
bad.event("call")
healed = watch.read_entry(REPO, bad.name)
h.test_result("the next touch overwrites a corrupt watch.json",
              healed is not None and healed["kind"] == "call", str(healed))

# ---- T3: a touch that cannot get the watch lock gives up without raising -----------------------------
os.environ["FLOW3_HOME"] = str(TMP / "home3")
held = FlowDir.create(REPO, 4, "Fourth", TMP)
lock_file = watch_file().with_name("watch.json.lock")
lock_file.parent.mkdir(parents=True, exist_ok=True)
holder = open(lock_file, "a+")
fcntl.flock(holder, fcntl.LOCK_EX)  # another writer holds the watch lock for the whole touch
saved_wait = watch.LOCK_WAIT_SECS
watch.LOCK_WAIT_SECS = 0.2  # keep the retry window short for the test
err = io.StringIO()
raised = None
started = time.monotonic()
try:
    with contextlib.redirect_stderr(err):
        watch.touch(REPO, held.name, 4, "call", "plan", "running")
except Exception as exc:  # noqa: BLE001
    raised = exc
finally:
    watch.LOCK_WAIT_SECS = saved_wait
    fcntl.flock(holder, fcntl.LOCK_UN)
    holder.close()
elapsed = time.monotonic() - started
h.test_result("touch does not raise when the watch lock stays held past LOCK_WAIT_SECS",
              raised is None, repr(raised))
h.test_result("touch gives up after about LOCK_WAIT_SECS instead of blocking",
              elapsed < 5.0, "%.2fs" % elapsed)
h.test_result("a dropped touch writes no entry", watch.read_entry(REPO, held.name) is None)
h.test_result("a dropped touch prints one stderr line saying why",
              err.getvalue().count("\n") == 1 and "watch lock held" in err.getvalue(), repr(err.getvalue()))

h.summarize_and_exit()
