#!/usr/bin/env python3
"""A suite run directly re-runs itself under a throwaway HOME when it imports _test_harness (#794).

Each case writes a tiny probe suite into a temp dir and runs it directly, with sentinel ambient values
and its own TMPDIR, so nothing here can touch the real home.
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

import _test_harness  # noqa: E402
from _test_harness import Harness  # noqa: E402

h = Harness("Harness isolation for directly run suites")

# The "started" line is written before the harness import, so there is one per process that runs.
PROBE = """\
import json, os, signal, sys, time
from pathlib import Path
sys.path.insert(0, {root!r})
sys.path.insert(0, {tests!r})
out = Path(__file__).resolve().parent.parent
with open(str(out / "started"), "a") as f:
    f.write("%d\\n" % os.getpid())

import _test_harness

from scripts.workflow import check_queue, repo_identity

report = {{
    "pid": os.getpid(),
    "env": dict(os.environ),
    "queue_root": str(check_queue.queue_root()),
    "config_home": str(repo_identity.config_home()),
    "home": str(Path.home()),
}}
(out / "report.tmp").write_text(json.dumps(report))
os.replace(str(out / "report.tmp"), str(out / "report.json"))
mode = sys.argv[1]
if mode == "sleep":
    time.sleep(60)
    sys.exit(0)
if mode == "selfkill":
    os.kill(os.getpid(), signal.SIGKILL)
sys.exit(int(mode))
"""


class Case:
    """One probe suite with its own sentinel HOME and TMPDIR."""

    def __init__(self, base):
        self.dir = Path(base).resolve()
        self.sentinel = self.dir / "sentinel-home"
        self.tmpdir = self.dir / "tmp"
        self.sentinel.mkdir()
        self.tmpdir.mkdir()
        (self.dir / "tests").mkdir()
        self.probe = self.dir / "tests" / "test_probe.py"
        self.probe.write_text(PROBE.format(root=str(ROOT), tests=str(ROOT / "tests")))
        self.env = {k: v for k, v in os.environ.items()
                    if k != "CLAUDE_TESTS_ISOLATED" and not k.startswith("CLAUDE_CHECK_")}
        self.env.update({
            "HOME": str(self.sentinel),
            "TMPDIR": str(self.tmpdir),
            "CLAUDE_CHECK_QUEUE_DIR": str(self.sentinel / "check-queue"),
            "FLOW3_CONFIG_HOME": str(self.sentinel / "config"),
            "FLOW3_HOME": str(self.sentinel / "flow3"),
            "TOWER_HOME": str(self.sentinel / "tower"),
            "CLAUDE_CODE_SESSION_ID": "00000000-0000-4000-8000-000000000794",
        })

    def command(self, mode):
        return [sys.executable, str(self.probe), mode]

    def run(self, mode="0"):
        return subprocess.run(self.command(mode), env=self.env, cwd=str(self.dir), timeout=60,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)

    def report(self):
        path = self.dir / "report.json"
        return json.loads(path.read_text()) if path.exists() else None

    def process_count(self):
        path = self.dir / "started"
        return len(path.read_text().split()) if path.exists() else 0

    def in_isolation_dir(self, path):
        """Whether path is inside a directory made under this case's TMPDIR."""
        return self.tmpdir in Path(os.path.realpath(path)).parents


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


# ---- T1, T2, T3: the env a directly run suite sees ---------------------------------------------------
with tempfile.TemporaryDirectory() as base:
    case = Case(base)
    result = case.run()
    report = case.report()
    h.test_result("probe runs to completion", result.returncode == 0 and report is not None,
                  f"exit {result.returncode}: {result.stderr}")
    if report is not None:
        env = report["env"]
        names = ("HOME", "CLAUDE_CHECK_QUEUE_DIR", "FLOW3_CONFIG_HOME")
        values = [os.path.realpath(env.get(name, "/")) for name in names]
        common = os.path.commonpath(values)
        h.test_result("T1: HOME, queue dir and config home are under one temp dir",
                      case.in_isolation_dir(common), str(values))
        h.test_result("T1: CLAUDE_TESTS_ISOLATED=1 is set", env.get("CLAUDE_TESTS_ISOLATED") == "1",
                      str(env.get("CLAUDE_TESTS_ISOLATED")))
        for name in ("CLAUDE_CODE_SESSION_ID", "FLOW3_HOME", "TOWER_HOME"):
            h.test_result(f"T1: {name} is absent", name not in env, str(env.get(name)))
        for key in ("queue_root", "config_home", "home"):
            h.test_result(f"T2: {key} is inside the temp dir", case.in_isolation_dir(report[key]),
                          report[key])
        h.test_result("T2: the sentinel HOME stays empty", not list(case.sentinel.iterdir()),
                      str(list(case.sentinel.iterdir())))
        queue_dir = env.get("CLAUDE_CHECK_QUEUE_DIR", "")
        h.test_result("T3: an ambient CLAUDE_CHECK_QUEUE_DIR is overridden in the child",
                      queue_dir != case.env["CLAUDE_CHECK_QUEUE_DIR"] and case.in_isolation_dir(queue_dir or "/"),
                      queue_dir)

# ---- T4: exit codes ----------------------------------------------------------------------------------
for code in (0, 1, 3):
    with tempfile.TemporaryDirectory() as base:
        case = Case(base)
        result = case.run(str(code))
        h.test_result(f"T4: exit {code} passes through the re-run",
                      result.returncode == code and case.process_count() == 2,
                      f"exit {result.returncode}, processes {case.process_count()}: {result.stderr}")

# ---- T5: SIGTERM -------------------------------------------------------------------------------------
with tempfile.TemporaryDirectory() as base:
    case = Case(base)
    parent = subprocess.Popen(case.command("sleep"), env=case.env, cwd=str(case.dir),
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        deadline = time.monotonic() + 30
        while case.report() is None and parent.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        report = case.report()
        h.test_result("T5: the suite runs in a child of the started process",
                      report is not None and report["pid"] != parent.pid)
        if report is not None and report["pid"] != parent.pid:
            parent.send_signal(signal.SIGTERM)
            try:
                rc = parent.wait(timeout=30)
            except subprocess.TimeoutExpired:
                rc = None
            h.test_result("T5: the parent dies by SIGTERM (143 in a shell)", rc == -signal.SIGTERM, f"exit {rc}")
            deadline = time.monotonic() + 5
            while alive(report["pid"]) and time.monotonic() < deadline:
                time.sleep(0.05)
            h.test_result("T5: the child is stopped", not alive(report["pid"]))
            home = report["env"].get("HOME", "")
            h.test_result("T5: the temp dir is gone",
                          case.in_isolation_dir(home) and not os.path.exists(home)
                          and not list(case.tmpdir.iterdir()),
                          f"HOME {home}, left {list(case.tmpdir.iterdir())}")
    finally:
        # The probe has its own process group, so this also stops a child the parent left behind.
        try:
            os.killpg(parent.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        parent.wait()

# ---- T5b: SIGINT to the whole process group (what Ctrl-C does from a terminal) ------------------------
with tempfile.TemporaryDirectory() as base:
    case = Case(base)
    parent = subprocess.Popen(case.command("sleep"), env=case.env, cwd=str(case.dir),
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        deadline = time.monotonic() + 30
        while case.report() is None and parent.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        report = case.report()
        h.test_result("T5b: the suite runs in a child of the started process",
                      report is not None and report["pid"] != parent.pid)
        if report is not None and report["pid"] != parent.pid:
            os.killpg(parent.pid, signal.SIGINT)
            try:
                rc = parent.wait(timeout=30)
            except subprocess.TimeoutExpired:
                rc = None
            h.test_result("T5b: the parent exits non-zero after SIGINT", rc is not None and rc != 0,
                          f"exit {rc}")
            deadline = time.monotonic() + 5
            while alive(report["pid"]) and time.monotonic() < deadline:
                time.sleep(0.05)
            h.test_result("T5b: the child is stopped", not alive(report["pid"]))
            h.test_result("T5b: the TMPDIR is empty", not list(case.tmpdir.iterdir()),
                          f"left {list(case.tmpdir.iterdir())}")
    finally:
        try:
            os.killpg(parent.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        parent.wait()

# ---- T7: a signal the parent inherited as ignored stays ignored --------------------------------------
def ignore_hup():
    signal.signal(signal.SIGHUP, signal.SIG_IGN)


with tempfile.TemporaryDirectory() as base:
    case = Case(base)
    parent = subprocess.Popen(case.command("sleep"), env=case.env, cwd=str(case.dir),
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True,
                              preexec_fn=ignore_hup)
    try:
        deadline = time.monotonic() + 30
        while case.report() is None and parent.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        report = case.report()
        h.test_result("T7: the suite runs in a child of the SIGHUP-ignoring process",
                      report is not None and report["pid"] != parent.pid)
        if report is not None and report["pid"] != parent.pid:
            os.killpg(parent.pid, signal.SIGHUP)
            time.sleep(1)
            h.test_result("T7: SIGHUP does not stop the parent", parent.poll() is None,
                          f"exit {parent.poll()}")
            h.test_result("T7: SIGHUP does not stop the child", alive(report["pid"]))
    finally:
        try:
            os.killpg(parent.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        parent.wait()

# ---- T7b: a child killed by SIGKILL does not make the parent traceback --------------------------------
with tempfile.TemporaryDirectory() as base:
    case = Case(base)
    result = case.run("selfkill")
    h.test_result("T7b: the parent dies by SIGKILL (-9)", result.returncode == -signal.SIGKILL,
                  f"exit {result.returncode}: {result.stderr}")
    h.test_result("T7b: no traceback from the parent", "Traceback" not in result.stderr,
                  result.stderr)

# ---- T8: a SIGINT that arrives before the child exists is queued, even on a TTY ----------------------
class _FakeTTY:
    def isatty(self):
        return True


class _FakeChild:
    def __init__(self):
        self.signals = []

    def send_signal(self, signum):
        self.signals.append(signum)

    def poll(self):
        return 0

    def wait(self):
        return 0


fake_child = _FakeChild()


def _popen_after_sigint(*args, **kwargs):
    # Raise SIGINT inside Popen, before it returns; the sleep lets the Python handler run now.
    os.kill(os.getpid(), signal.SIGINT)
    time.sleep(0.05)
    return fake_child


with mock.patch.object(_test_harness.subprocess, "Popen", _popen_after_sigint), \
        mock.patch.object(sys, "stdin", _FakeTTY()):
    try:
        t8_code = _test_harness.run_isolated([__file__])
    except KeyboardInterrupt:
        t8_code = "KeyboardInterrupt"
h.test_result("T8: run_isolated returns the child's exit code", t8_code == 0, str(t8_code))
h.test_result("T8: the queued SIGINT reaches the child exactly once",
              fake_child.signals == [signal.SIGINT], str(fake_child.signals))

# ---- T6: already isolated ----------------------------------------------------------------------------
with tempfile.TemporaryDirectory() as base:
    case = Case(base)
    case.run()
    h.test_result("T6: without the marker a second process runs", case.process_count() == 2,
                  f"processes {case.process_count()}")

with tempfile.TemporaryDirectory() as base:
    case = Case(base)
    case.env["CLAUDE_TESTS_ISOLATED"] = "1"
    result = case.run()
    report = case.report()
    h.test_result("T6: with the marker only one process runs",
                  result.returncode == 0 and case.process_count() == 1,
                  f"exit {result.returncode}, processes {case.process_count()}: {result.stderr}")
    names = ("HOME", "TMPDIR", "CLAUDE_CHECK_QUEUE_DIR", "FLOW3_CONFIG_HOME", "FLOW3_HOME",
             "TOWER_HOME", "CLAUDE_CODE_SESSION_ID", "CLAUDE_TESTS_ISOLATED")
    seen = report["env"] if report else {}
    changed = [name for name in names if seen.get(name) != case.env[name]]
    h.test_result("T6: with the marker the env is unchanged", not changed, str(changed))

h.summarize_and_exit()
