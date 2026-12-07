#!/usr/bin/env python3
"""optimistic-check.py: review-fix behaviour. Accept liveness order, unconfirmed cancel, leader-gone kill,
empty start time, read-only missing scratch, and the scratch-path validation."""
import contextlib
import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="optimistic-check-fixes-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")

from _test_harness import Harness  # noqa: E402

SCRIPT = ROOT / "scripts" / "optimistic-check.py"
spec = importlib.util.spec_from_file_location("optimistic_check", SCRIPT)
oc = importlib.util.module_from_spec(spec)
sys.modules["optimistic_check"] = oc
spec.loader.exec_module(oc)

h = Harness("Optimistic check fixes")


def make_state(pgid, pid_start, pinned, ticket):
    return {"version": 1, "status": "running", "ticket_worktree": str(ticket), "main_worktree": "/m",
            "pinned_worktree": str(pinned), "head": "h" * 40, "tree": "tree1", "digest": "dig1",
            "command": "true", "timeout_secs": 60, "pgid": pgid, "pid_start": pid_start, "started_at": 1.0}


def write_state(state_dir, state):
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "state.json").write_text(json.dumps(state))


def capture(fn, *args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = fn(*args)
    return code, buf.getvalue()


# ---- decide_accept: a live run with a dirty pinned tree is running, not dirty ----
v = oc.decide_accept(
    {"version": 1, "status": "running", "ticket_worktree": "/t", "main_worktree": "/m", "pinned_worktree": "/p",
     "head": "h" * 40, "tree": "tree1", "digest": "dig1", "command": "true", "timeout_secs": 60, "pgid": 1,
     "pid_start": "x", "started_at": 1.0},
    None, True, "tree1", "dig1", False)
h.test_result("decide: live run with a dirty pinned tree is running", v.verdict == "running" and v.reason == "live",
              "got %r" % (tuple(v),))

# ---- accept: a result written during the slow checks (before the liveness read) is seen ----
case = TMP / "race"
scratch = case / "scratch"
state_dir = scratch / "optimistic"
write_state(state_dir, make_state(1, "x", state_dir / "wt", case / "ticket"))
plan = oc.checks.CheckRunPlan(command="true", source=None, timeout_secs=60, mode_executed="minimum",
                              fell_back_to_full=False, tree="tree1", key=None, digest=None, base=None,
                              changed=[], changed_source="")
result_record = {"exit_code": 0, "install_exit": 0, "install_secs": 0.1, "check_secs": 0.2, "timed_out": False}


def runner_finishes(pgid, pid_start):
    # The runner writes result.json and exits between the slow checks and the liveness read.
    (state_dir / "result.json").write_text(json.dumps(result_record))
    return False


with mock.patch.object(oc.checks, "worktree_tree", lambda w: "tree1"), \
        mock.patch.object(oc.checks, "plan_check_run", lambda *a, **k: plan), \
        mock.patch.object(oc, "run_digest", lambda w, p: "dig1"), \
        mock.patch.object(oc, "_is_clean", lambda w: True), \
        mock.patch.object(oc, "is_alive", runner_finishes):
    code, out = capture(oc.accept, state_dir)
payload = json.loads(out)
h.test_result("accept: result written before the liveness read is accepted",
              code == 0 and payload["verdict"] == "accepted" and payload["reason"] == "passed", out.strip())

# ---- kill_and_confirm: leader gone, members remain, group still ours ----
leader = subprocess.Popen(["sh", "-c", "sleep 60 & exit 0"], start_new_session=True)
leader_start = oc.check_queue._start_time(leader.pid)
leader.wait()
group_left = oc._group_exists(leader.pid)
killed = oc.kill_and_confirm(leader.pid, leader_start, term_wait=5.0, kill_wait=5.0) if leader_start else False
h.test_result("kill_and_confirm: leader gone with members left is killed and confirmed",
              bool(leader_start) and group_left and killed and not oc._group_exists(leader.pid),
              "start=%r group_left=%r killed=%r" % (leader_start, group_left, killed))

# ---- cancel: an unconfirmed kill keeps the record and the pinned worktree; a retry hits the same group ----
case = TMP / "unconfirmed"
state_dir = case / "scratch" / "optimistic"
pinned = state_dir / "wt"
pinned.mkdir(parents=True)
(pinned / "marker").write_text("x")
write_state(state_dir, make_state(999999, "Mon Jan  1 00:00:00 2001", pinned, case / "ticket"))
calls = []


def stuck(pgid, pid_start, term_wait=5.0, kill_wait=5.0):
    calls.append(pgid)
    return False


with mock.patch.object(oc, "kill_and_confirm", stuck), mock.patch.object(oc, "is_alive", lambda p, s: True):
    code1, out1 = capture(oc.cancel, state_dir)
    code2, out2 = capture(oc.cancel, state_dir)
record = json.loads((state_dir / "state.json").read_text())
h.test_result("cancel: unconfirmed kill exits 1 and keeps state.json with status killed",
              code1 == 1 and record["status"] == "killed" and record["pgid"] == 999999,
              "exit=%r out=%r" % (code1, out1))
h.test_result("cancel: unconfirmed kill keeps the pinned worktree", pinned.exists())
h.test_result("cancel: a retry targets the same pgid and still exits 1",
              code2 == 1 and calls == [999999, 999999] and json.loads(out2)["reason"] == "kill-unconfirmed",
              "exit=%r calls=%r out=%r" % (code2, calls, out2))

# ---- cancel, status and accept on a scratch with no optimistic directory create nothing ----
case = TMP / "empty"
scratch = case / "scratch"
code_c, out_c = capture(oc.cancel, scratch / "optimistic")
_, out_s = capture(oc.status, scratch / "optimistic")
_, out_a = capture(oc.accept, scratch / "optimistic")
h.test_result("cancel on a missing optimistic directory is a no-state no-op that creates nothing",
              code_c == 0 and json.loads(out_c) == {"cancelled": False, "confirmed": True, "reason": "no-state"}
              and not case.exists(), out_c)
h.test_result("status on a missing optimistic directory is none and creates nothing",
              json.loads(out_s) == {"state": "none"} and not case.exists(), out_s)
h.test_result("accept on a missing optimistic directory is no-record/no-state and creates nothing",
              json.loads(out_a)["verdict"] == "no-record" and json.loads(out_a)["reason"] == "no-state"
              and not case.exists(), out_a)

# ---- CLI: a placeholder or relative --scratch is refused with exit 2 and creates nothing ----
cli_cwd = TMP / "cli-cwd"
cli_cwd.mkdir()
for bad in ("<SCRATCH_PATH>", "relative/scratch"):
    proc = subprocess.run([sys.executable, str(SCRIPT), "cancel", "--scratch", bad], cwd=str(cli_cwd),
                          capture_output=True, text=True)
    h.test_result("cli: --scratch %r is refused with exit 2 and creates nothing" % bad,
                  proc.returncode == 2 and "must be an absolute path" in proc.stderr and list(cli_cwd.iterdir()) == [],
                  "exit=%r stderr=%r" % (proc.returncode, proc.stderr))

# ---- start: an empty start time is never recorded; the new group is killed and the start refused ----
case = TMP / "empty-start"
scratch = case / "scratch"
ticket = case / "ticket"
ticket.mkdir(parents=True)
children = []
discarded = []
real_popen = subprocess.Popen


def fake_popen(*args, **kwargs):
    child = real_popen(["sleep", "60"], start_new_session=True)
    children.append(child)
    return child


with mock.patch.object(oc, "_start_refusal", lambda t, m: (None, plan)), \
        mock.patch.object(oc, "_git", lambda repo, args: "abc"), \
        mock.patch.object(oc, "_discard_pinned", lambda t, p: discarded.append(p)), \
        mock.patch.object(oc.check_queue, "_start_time", lambda pid: ""), \
        mock.patch.object(oc.subprocess, "Popen", fake_popen):
    code_s, out_s = capture(oc.start, scratch, ticket, case / "main")
h.test_result("start: an empty start time is refused as spawn-failed with exit 3",
              code_s == 3 and out_s.strip() == "not-started: spawn-failed", out_s)
h.test_result("start: an empty start time writes no state.json",
              not (scratch / "optimistic" / "state.json").exists())
h.test_result("start: the runner group is SIGKILLed and the pinned worktree discarded",
              len(children) == 1 and children[0].returncode == -signal.SIGKILL and len(discarded) == 1,
              "children=%r discarded=%r" % ([c.returncode for c in children], discarded))

h.summarize_and_exit()
