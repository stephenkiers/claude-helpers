#!/usr/bin/env python3
"""Tests for scripts/flow3/agents.py and the agent records runner.run keeps. No real model is called.

Run with: python3 tests/test_flow3_agents.py
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, List
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

from _test_harness import Harness, REPO_ROOT  # noqa: E402

sys.path.insert(0, str(REPO_ROOT))
from scripts.flow3 import agents, runner  # noqa: E402
from scripts.flow3.types import CallSpec  # noqa: E402


def sleeper() -> "subprocess.Popen[bytes]":
    return subprocess.Popen(["sleep", "60"], start_new_session=True)


def cleanup(proc: "subprocess.Popen[bytes]") -> None:
    if proc.poll() is None:
        proc.kill()
    proc.wait()


def mismatch(agents_dir: Path, pid: int) -> None:
    """Make the record claim a start time the live pid does not have."""
    path = agents_dir / ("%d.json" % pid)
    data = json.loads(path.read_text())
    data["started"] = "not-the-start-time"
    path.write_text(json.dumps(data))


def test_stop_all(h: Harness, tmp: Path) -> None:
    d = tmp / "t11"
    proc = sleeper()
    # This process is the parent, so reap the child as soon as it dies; otherwise it lingers as a zombie.
    reaper = threading.Thread(target=proc.wait, daemon=True)
    try:
        agents.record(d, proc.pid, "judge", "L1")
        reaper.start()
        stopped, failures = agents.stop_all(d)
        reaper.join(5)
        h.test_result("T11 process is gone", not reaper.is_alive())
        h.test_result("T11 returned in stopped", [r.pid for r in stopped] == [proc.pid], repr(stopped))
        h.test_result("T11 no failures", failures == [], repr(failures))
        h.test_result("T11 record file removed", not (d / ("%d.json" % proc.pid)).exists())
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def test_stop_all_sigkill(h: Harness, tmp: Path) -> None:
    d = tmp / "t14"
    # The shell ignores SIGTERM and the sleep it runs inherits that ignore, so only SIGKILL stops the group.
    proc = subprocess.Popen(["sh", "-c", "trap '' TERM; sleep 60"], start_new_session=True)
    try:
        agents.record(d, proc.pid, "judge", "L1")
        time.sleep(0.3)
        stopped, failures = agents.stop_all(d, grace=0.5)
        proc.wait(5)
        h.test_result("T14 ignoring SIGTERM is killed", proc.poll() is not None, repr(proc.returncode))
        h.test_result("T14 returned in stopped", [r.pid for r in stopped] == [proc.pid], repr(stopped))
        h.test_result("T14 no failures", failures == [], repr(failures))
        h.test_result("T14 record file removed", not (d / ("%d.json" % proc.pid)).exists())
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()


def test_stop_all_permission(h: Harness, tmp: Path) -> None:
    d = tmp / "t15"
    proc = sleeper()
    try:
        agents.record(d, proc.pid, "judge", "L1")
        with mock.patch.object(agents.os, "killpg", side_effect=PermissionError("denied")):
            stopped, failures = agents.stop_all(d, grace=0.2)
        h.test_result("T15 nothing reported stopped", stopped == [], repr(stopped))
        h.test_result("T15 failure returned", len(failures) == 1 and "could not be signalled" in failures[0],
                      repr(failures))
        h.test_result("T15 record kept", (d / ("%d.json" % proc.pid)).exists())
        h.test_result("T15 process still alive", proc.poll() is None, repr(proc.returncode))
    finally:
        cleanup(proc)


def test_stale_records(h: Harness, tmp: Path) -> None:
    for name in ("live", "stop_all"):
        for case in ("mismatched", "exited"):
            d = tmp / ("t12-%s-%s" % (name, case))
            label = "T12 %s, %s record" % (name, case)
            proc = sleeper()
            try:
                agents.record(d, proc.pid, "judge", "L1")
                if case == "mismatched":
                    mismatch(d, proc.pid)
                else:
                    cleanup(proc)
                if name == "live":
                    listed = agents.live(d)
                    h.test_result(label + " not listed", listed == [], repr(listed))
                else:
                    stopped, failures = agents.stop_all(d, grace=1.0)
                    h.test_result(label + " not stopped, no failures", stopped == [] and failures == [],
                                  repr((stopped, failures)))
                h.test_result(label + " dropped", not (d / ("%d.json" % proc.pid)).exists())
                if case == "mismatched":
                    # A signal takes a moment to act, so give a wrongly signalled process time to die.
                    time.sleep(0.2)
                    h.test_result(label + " process still alive", proc.poll() is None, repr(proc.returncode))
            finally:
                cleanup(proc)


class Sink:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.count = 0

    def next_call_dir(self, role: str) -> Path:
        self.count += 1
        d = self.path / "calls" / ("%03d-%s" % (self.count, role))
        d.mkdir(parents=True)
        return d

    def event(self, kind: str, **fields: Any) -> None:
        pass


def test_runner_records(h: Harness, tmp: Path) -> None:
    release = tmp / "release"
    event = {"type": "result", "subtype": "success", "is_error": False, "result": "ok", "session_id": "S1"}
    script = tmp / "slow_claude.py"
    # Stays running until the test has looked at the records (bounded, so it can never hang).
    script.write_text(
        "#!%s\n"
        "import os, time\n"
        "end = time.time() + 20\n"
        "while not os.path.exists(%r) and time.time() < end:\n"
        "    time.sleep(0.05)\n"
        "print(%r)\n" % (sys.executable, str(release), json.dumps([event])))
    script.chmod(0o755)
    os.environ["FLOW3_HOME"] = str(tmp / "home")
    os.environ["FLOW3_CLAUDE_BIN"] = str(script)
    os.environ.pop("FLOW3_SLOTS", None)
    work = tmp / "work"
    work.mkdir()
    flow = Sink(tmp / "flow")
    flow.path.mkdir()
    records = flow.path / "agents"
    results: List[Any] = []
    spec = CallSpec(role="judge", prompt="do the thing", schema={}, cwd=work, label="L1")
    thread = threading.Thread(target=lambda: results.append(runner.run(spec, flow)), daemon=True)
    thread.start()
    seen: List[Any] = []
    deadline = time.time() + 10
    try:
        while not seen and thread.is_alive() and time.time() < deadline:
            seen = agents.live(records)
            time.sleep(0.05)
    finally:
        release.write_text("go")
        thread.join(30)
    h.test_result("T13 one record with the spec's role while running", [r.role for r in seen] == ["judge"],
                  repr(seen))
    h.test_result("T13 run returned ok", bool(results) and results[0].ok, repr(results))
    left = list(records.glob("*.json"))
    h.test_result("T13 no record after run returns", left == [], repr(left))


def main() -> None:
    h = Harness("Flow v3 agents")
    tmp = Path(tempfile.mkdtemp(prefix="flow3-agents-"))
    test_stop_all(h, tmp)
    test_stop_all_sigkill(h, tmp)
    test_stop_all_permission(h, tmp)
    test_stale_records(h, tmp)
    test_runner_records(h, tmp)
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
