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
import threading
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

# ---- accept: an unconfirmed cancel keeps a killed record; no passing result is ever accepted from it ----
case = TMP / "killed-accept"
scratch = case / "scratch"
state_dir = scratch / "optimistic"
pinned = state_dir / "wt"
pinned.mkdir(parents=True)
write_state(state_dir, make_state(999998, "Mon Jan  1 00:00:00 2001", pinned, case / "ticket"))
with mock.patch.object(oc, "kill_and_confirm", lambda p, s, term_wait=5.0, kill_wait=5.0: False):
    code_k, out_k = capture(oc.cancel, state_dir)
record_k = json.loads((state_dir / "state.json").read_text())
h.test_result("killed-accept: unconfirmed cancel keeps state.json with status killed",
              code_k == 1 and record_k["status"] == "killed", out_k)
(state_dir / "result.json").write_text(json.dumps(result_record))
with mock.patch.object(oc.checks, "worktree_tree", lambda w: "tree1"), \
        mock.patch.object(oc.checks, "plan_check_run", lambda *a, **k: plan), \
        mock.patch.object(oc, "run_digest", lambda w, p: "dig1"), \
        mock.patch.object(oc, "_is_clean", lambda w: True), \
        mock.patch.object(oc, "is_alive", lambda p, s: False):
    code_a, out_a = capture(oc.accept, state_dir)
payload_a = json.loads(out_a)
h.test_result("killed-accept: a passing result on a killed record is no-record no-result, and writes no check-exit",
              code_a == 0 and payload_a["verdict"] == "no-record" and payload_a["reason"] == "no-result"
              and not (scratch / "check-exit").exists(), out_a)
(state_dir / "result.json").unlink()
with mock.patch.object(oc.checks, "worktree_tree", lambda w: "tree1"), \
        mock.patch.object(oc.checks, "plan_check_run", lambda *a, **k: plan), \
        mock.patch.object(oc, "run_digest", lambda w, p: "dig1"), \
        mock.patch.object(oc, "_is_clean", lambda w: True), \
        mock.patch.object(oc, "is_alive", lambda p, s: True):
    code_n, out_n = capture(oc.accept, state_dir)
payload_n = json.loads(out_n)
h.test_result("killed-accept: a killed record with no result is no-record no-result, not running",
              payload_n["verdict"] == "no-record" and payload_n["reason"] == "no-result", out_n)

# ---- accept: cleanliness is read after the result, so a dirty tree after the result read is refused ----
case = TMP / "clean-race"
scratch = case / "scratch"
state_dir = scratch / "optimistic"
write_state(state_dir, make_state(1, "x", state_dir / "wt", case / "ticket"))
(state_dir / "result.json").write_text(json.dumps(result_record))
result_read = []
real_read_result = oc._read_result


def spy_read_result(directory):
    value = real_read_result(directory)
    result_read.append(True)
    return value


with mock.patch.object(oc.checks, "worktree_tree", lambda w: "tree1"), \
        mock.patch.object(oc.checks, "plan_check_run", lambda *a, **k: plan), \
        mock.patch.object(oc, "run_digest", lambda w, p: "dig1"), \
        mock.patch.object(oc, "_read_result", spy_read_result), \
        mock.patch.object(oc, "_is_clean", lambda w: not result_read), \
        mock.patch.object(oc, "is_alive", lambda p, s: False):
    code_c, out_c = capture(oc.accept, state_dir)
payload_c = json.loads(out_c)
h.test_result("accept: a tree dirtied after the result is read is refused as dirty",
              payload_c["verdict"] == "no-record" and payload_c["reason"] == "dirty"
              and not (scratch / "check-exit").exists(), out_c)

# ---- kill_and_confirm: an empty start time for a live leader is never signalled ----
leader = subprocess.Popen(["sleep", "60"], start_new_session=True)
signalled = []
try:
    with mock.patch.object(oc.check_queue, "_start_time", lambda pid: ""), \
            mock.patch.object(oc.os, "killpg", lambda pg, sig: signalled.append((pg, sig))):
        out_e = oc.kill_and_confirm(leader.pid, "Mon Jan  1 00:00:00 2001", term_wait=0.1, kill_wait=0.1)
finally:
    leader.kill()
    leader.wait()
h.test_result("kill_and_confirm: empty start time for a live leader sends no signal and returns False",
              # Signal 0 only asks whether the group exists, so it is not counted.
              out_e is False and all(sig == 0 for _, sig in signalled), "ret=%r signalled=%r" % (out_e, signalled))

# ---- kill_and_confirm: an empty start time with the leader gone and members left is signalled ----
leader = subprocess.Popen(["sh", "-c", "sleep 60 & exit 0"], start_new_session=True)
leader.wait()
with mock.patch.object(oc.check_queue, "_start_time", lambda pid: ""):
    out_g = oc.kill_and_confirm(leader.pid, "Mon Jan  1 00:00:00 2001", term_wait=5.0, kill_wait=5.0)
h.test_result("kill_and_confirm: empty start time with the leader gone and members left is killed and confirmed",
              out_g is True and not oc._group_exists(leader.pid), "ret=%r" % (out_g,))

# ---- status: a result written before the liveness read is reported as passed, not dead-without-result ----
case = TMP / "status-race"
state_dir = case / "scratch" / "optimistic"
write_state(state_dir, make_state(1, "x", state_dir / "wt", case / "ticket"))


def status_finishes(pgid, pid_start):
    (state_dir / "result.json").write_text(json.dumps(result_record))
    return False


with mock.patch.object(oc, "group_still_ours", status_finishes):
    code_st, out_st = capture(oc.status, state_dir)
h.test_result("status: a result written during the liveness check is passed",
              code_st == 0 and json.loads(out_st)["state"] == "passed", out_st)

# ---- contend: a killed record whose group is still alive is cancelled on a serial-only path ----
case = TMP / "contend-killed"
scratch = case / "scratch"
state_dir = scratch / "optimistic"
ticket = case / "ticket"
(ticket / "tests").mkdir(parents=True)
(ticket / "tests" / "run_all.py").write_text('SERIAL_ONLY = {"test_serial.py"}\n')
survivor = subprocess.Popen(["sleep", "60"], start_new_session=True)
survivor_start = oc.check_queue._start_time(survivor.pid)
killed_state = make_state(survivor.pid, survivor_start, state_dir / "wt", ticket)
killed_state["status"] = "killed"
write_state(state_dir, killed_state)
# The survivor is our child, so reap it as it dies: an unreaped zombie still counts as a live group.
threading.Thread(target=survivor.wait, daemon=True).start()
try:
    code_cn, out_cn = capture(oc.contend, scratch, ticket, ["tests/test_serial.py"])
    survivor_gone = survivor.wait(timeout=10) is not None
finally:
    survivor.kill()
    survivor.wait()
h.test_result("contend: a killed record with a live group is cancelled, not a bare ok",
              out_cn.strip() == "cancelled" and code_cn == 0 and survivor_gone, out_cn)

# ---- contend: the leader is gone and a member remains, so the group is cancelled on a serial-only path ----
case = TMP / "contend-orphan"
scratch = case / "scratch"
state_dir = scratch / "optimistic"
ticket = case / "ticket"
(ticket / "tests").mkdir(parents=True)
(ticket / "tests" / "run_all.py").write_text('SERIAL_ONLY = {"test_serial.py"}\n')
orphan = subprocess.Popen(["sh", "-c", "sleep 60 & exit 0"], start_new_session=True)
orphan_start = oc.check_queue._start_time(orphan.pid)
orphan.wait()
write_state(state_dir, make_state(orphan.pid, orphan_start, state_dir / "wt", ticket))
code_or, out_or = capture(oc.contend, scratch, ticket, ["tests/test_serial.py"])
h.test_result("contend: an orphaned group (leader gone, member left) is cancelled, not a bare ok",
              out_or.strip() == "cancelled" and code_or == 0 and not oc._group_exists(orphan.pid),
              "exit=%r out=%r" % (code_or, out_or))

# ---- CLI: accept with a relative --scratch exits 0 with a no-record verdict and creates nothing ----
proc_a = subprocess.run([sys.executable, str(SCRIPT), "accept", "--scratch", "relative/scratch"],
                        cwd=str(cli_cwd), capture_output=True, text=True)
verdict_a = json.loads(proc_a.stdout) if proc_a.stdout.strip() else {}
h.test_result("cli: accept with a relative --scratch exits 0 with a no-record verdict and creates nothing",
              proc_a.returncode == 0 and verdict_a.get("verdict") == "no-record" and list(cli_cwd.iterdir()) == [],
              "exit=%r stdout=%r" % (proc_a.returncode, proc_a.stdout))

h.summarize_and_exit()
