#!/usr/bin/env python3
"""`wait`: block on a flow until it needs the human, using the run lock and the watch file (fake stages)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import fcntl
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-wait-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
PLAN = TMP / "fake-plan.json"
os.environ["FLOW3_FAKE_PLAN"] = str(PLAN)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, detach, repoconfig, watch  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, make_stop  # noqa: E402
from tests import flow3_fake_stages  # noqa: E402

STAGES = flow3_fake_stages.REGISTRY


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_repo(name):
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    cfg = clone / ".claude" / "flow.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('provider: "local"\ncheck:\n  full: "true"\n')
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    for n in range(1, 9):
        (issues / ("%d.md" % n)).write_text("# Ticket %d\n\nBody of %d.\n" % (n, n))
    return clone


def call(argv, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    old = sys.stdin
    sys.stdin = io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv, stages=STAGES)
    finally:
        sys.stdin = old
    return rc, out.getvalue(), err.getvalue()


def plan(doc):
    PLAN.write_text(json.dumps(doc))


def hold(flow):
    fd = os.open(str(flow.path / ".run.lock"), os.O_WRONLY | os.O_CREAT)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


class Fake:
    """An injected clock and sleep: sleeping moves the clock, and `on_sleep` runs first."""

    def __init__(self, on_sleep=None):
        self.now = time.time()
        self.sleeps = []
        self.on_sleep = on_sleep

    def clock(self):
        return self.now

    def sleep(self, secs):
        self.sleeps.append(secs)
        if self.on_sleep is not None:
            self.on_sleep(len(self.sleeps))
        self.now += secs


def wait(flow, **kw):
    fake = kw.pop("fake", None) or Fake()
    kw.setdefault("grace", 0)
    kw.setdefault("timeout", 100)
    kw.setdefault("poll", 1.0)
    return watch.wait_flow(flow, sleep=fake.sleep, clock=fake.clock, **kw), fake


def manual(issue, title, stage, status, stop=None):
    flow = FlowDir.create(REPO, issue, title, proj)
    flow.set_flow_state(FlowState(stage=stage, status=status, stop=stop))
    flow.event("seed")
    return flow


h = Harness("Flow v3 wait")

proj = make_repo("proj")
REPO = repoconfig.repo_name(proj)
call(["doctor", "--repo-root", str(proj)])

plan({"2": {"plan": {"mode": "stop"}}, "3": {"plan": {"mode": "needs_human"}},
      "4": {"plan": {"mode": "needs_human"}}})
for n in (2, 3, 4, 5):
    call(["run", str(n), "--repo-root", str(proj)])
launched = []
real_launch = detach.launch_detached
detach.launch_detached = lambda args, log: launched.append(list(args)) or 4300
call(["answer", "4", "--repo", REPO], "q-4-plan: go\n")  # every card answered, nobody driving
detach.launch_detached = real_launch
stopped, waiting, answered, gate = (FlowDir.find(REPO, n) for n in (2, 3, 4, 5))

# ---- T3: stopped, nobody running ---------------------------------------------------------------------
verdict, _ = wait(stopped, grace=5)
h.test_result("a stopped flow with no lock holder gives 'stopped' once grace has passed", verdict == "stopped", verdict)
rc, out, err = call(["wait", "2", "--repo", REPO, "--grace", "0"])
h.test_result("wait prints FLOW stopped, then the stop screen, and exits 0",
              rc == 0 and out.splitlines()[0] == "FLOW stopped" and "STOPPED" in out
              and "fake stop at plan" in out, out + err)

# ---- T4: a held run lock means running, whatever the state says --------------------------------------
fd = hold(stopped)
h.test_result("verdict is empty while the lock is held", watch.verdict(stopped) == "")
verdict, _ = wait(stopped, timeout=3)
h.test_result("a held lock gives 'running' on timeout even when the state says stopped", verdict == "running", verdict)
os.close(fd)

busy = manual(20, "Busy one", "implement", "running")
fd = hold(busy)
with mock.patch.object(watch, "WAIT_POLL_SECS", 0.1):
    rc, out, err = call(["wait", "20", "--repo", REPO, "--timeout", "1", "--grace", "0"])
heartbeat = [ln for ln in out.splitlines()[1:] if busy.name in ln and "implement" in ln]
h.test_result("running output starts FLOW running and has a heartbeat with the flow name and stage",
              rc == 0 and out.splitlines()[0] == "FLOW running" and heartbeat, out + err)
os.close(fd)

# ---- T5: the stale-state guard -----------------------------------------------------------------------
guarded = manual(22, "Guarded", "plan", "stopped", make_stop("human", "paused", "plan", "resume it"))
ts_before = watch.read_entry(REPO, guarded.name)["ts"]
seen = {}


def late_event(count):
    if count == 1:
        time.sleep(0.02)
        guarded.event("late_write")
        seen["ts"] = watch.read_entry(REPO, guarded.name)["ts"]


verdict, fake = wait(guarded, grace=5, fake=Fake(late_event))
h.test_result("with grace not yet passed, wait returns only after a new event moved the watch ts",
              verdict == "stopped" and fake.sleeps and seen.get("ts") not in (None, ts_before), "%s %s" % (verdict, seen))

# ---- T6: a dead driver -------------------------------------------------------------------------------
dead = manual(23, "Dead", "implement", "running")
verdict, _ = wait(dead)
h.test_result("status running with no lock holder gives 'died'", verdict == "died", verdict)
verdict, _ = wait(answered)
h.test_result("waiting_human with every card answered and no lock holder gives 'died'", verdict == "died", verdict)
text = watch.render(dead, "died")
h.test_result("the died text names driver.log and the resume command",
              "driver.log" in text and "resume" in text and "%s 23" % REPO in text, text)
rc, out, err = call(["wait", "23", "--repo", REPO, "--grace", "0"])
h.test_result("the CLI reports FLOW died with driver.log and resume",
              rc == 0 and out.splitlines()[0] == "FLOW died" and "driver.log" in out and "resume" in out, out + err)

# ---- T7: waiting, merge gate, done --------------------------------------------------------------------
verdict, _ = wait(waiting)
h.test_result("waiting_human with an open card gives 'waiting'", verdict == "waiting", verdict)
rc, out, err = call(["wait", "3", "--repo", REPO, "--grace", "0"])
h.test_result("the waiting output shows the card and how to answer",
              rc == 0 and out.splitlines()[0] == "FLOW waiting" and "q-3-plan" in out and "answer 3" in out, out + err)
verdict, _ = wait(gate)
h.test_result("merge_gate gives 'merge-gate'", verdict == "merge-gate", verdict)
h.test_result("the merge-gate text has the gate hint", "gate 5" in watch.render(gate, "merge-gate"),
              watch.render(gate, "merge-gate"))
finished = manual(24, "Finished", "done", "done")
verdict, _ = wait(finished)
h.test_result("done gives 'done'", verdict == "done", verdict)

# ---- T8: running, then stopped on the next poll -------------------------------------------------------
changing = manual(25, "Changing", "implement", "running")
state = {"fd": hold(changing)}


def finish(count):
    if count == 1:
        changing.set_flow_state(FlowState(stage="implement", status="stopped",
                                          stop=make_stop("human", "paused", "implement", "resume it")))
        changing.event("stopped")
        os.close(state["fd"])


verdict, fake = wait(changing, fake=Fake(finish))
h.test_result("a flow that stops while waited on gives 'stopped' on the next poll",
              verdict == "stopped" and len(fake.sleeps) >= 1, "%s %s" % (verdict, fake.sleeps))

# ---- T9: the CLI front door ---------------------------------------------------------------------------
rc, out, err = call(["wait", "999", "--repo", REPO])
h.test_result("wait for an unknown issue is one error line and exit 1", rc == 1 and err.count("\n") == 1, err)
rc, out, err = call(["wait", "2", "--repo", REPO, "--grace", "0", "--json"])
doc = json.loads(out) if rc == 0 else {}
h.test_result("wait --json prints verdict, issue, status, stage and text",
              rc == 0 and doc.get("verdict") == "stopped" and doc.get("issue") == 2
              and doc.get("status") == "stopped" and doc.get("stage") == "plan" and doc.get("text"), out + err)

launched.clear()
detach.launch_detached = lambda args, log: launched.append(list(args)) or 4301
plan({})
rc, out, err = call(["run", "7", "--repo-root", str(proj), "--detach"])
detach.launch_detached = real_launch
h.test_result("run --detach says it is in the background and points at wait",
              rc == 0 and launched and "running in the background" in out and "wait 7" in out, out + err)

h.summarize_and_exit()
