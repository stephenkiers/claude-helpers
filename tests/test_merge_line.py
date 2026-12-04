#!/usr/bin/env python3
"""
Tests for scripts/workflow/merge_line.py: the one merge line per repo (hold, tickets, reaping,
re-entry, state_dir_for, record_base_verified). Real flocks, real subprocesses, no network.

Run with: python3 tests/test_merge_line.py
"""
import atexit
import fcntl
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.workflow import merge_line  # noqa: E402
from scripts.workflow.merge_line import (  # noqa: E402
    HELD_ENV, LineReentry, LineTimeout, hold, record_base_verified, state_dir_for)

h = Harness("merge line")
os.environ.pop(HELD_ENV, None)

# -- helpers ---------------------------------------------------------------------------------------

_procs: List[subprocess.Popen] = []


def _kill_all() -> None:
    for p in _procs:
        if p.poll() is None:
            p.kill()
            p.wait()


atexit.register(_kill_all)


def tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="mline-")).resolve()


def tickets(sd: Path) -> List[Path]:
    d = sd / "tickets"
    return sorted(p for p in d.iterdir() if p.is_file()) if d.is_dir() else []


def lock_is_held(path: Path) -> bool:
    """True when a nonblocking flock on path, from a fresh fd, fails."""
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def kw(pr: int = 1, **extra: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = dict(pr=pr, branch="b%d" % pr, worktree="/tmp/w%d" % pr, kind="queue")
    out.update(extra)
    return out


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: List[float] = []

    def sleep(self, secs: float) -> None:
        self.sleeps.append(secs)
        self.now += secs

    def clock(self) -> float:
        return self.now

    def args(self) -> Dict[str, Any]:
        return dict(sleep=self.sleep, clock=self.clock)


CHILD = r'''
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from scripts.workflow import merge_line
sd, name, pr, kind, gate, log, hold_secs = sys.argv[2:9]
pr = int(pr)
with merge_line.hold(Path(sd), pr=pr, branch="b%d" % pr, worktree="/tmp/w%d" % pr, kind=kind, flow=name,
                     poll_secs=0.05, max_wait_secs=60) as turn:
    t_in = time.monotonic()
    print("entered", flush=True)
    deadline = time.monotonic() + 60
    while gate != "-" and not os.path.exists(gate) and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(float(hold_secs))
    t_out = time.monotonic()
    if log != "-":
        with open(log, "a") as f:
            f.write(json.dumps({"name": name, "ticket": turn.ticket, "enter": t_in, "exit": t_out}) + "\n")
'''


def spawn(sd: Path, name: str, pr: int, kind: str = "queue", gate: str = "-", log: str = "-",
          hold_secs: float = 0.0) -> subprocess.Popen:
    env = {k: v for k, v in os.environ.items() if k != HELD_ENV}
    p = subprocess.Popen([sys.executable, "-c", CHILD, str(ROOT), str(sd), name, str(pr), kind, gate, log,
                          str(hold_secs)], stdout=subprocess.PIPE, universal_newlines=True, env=env,
                         cwd=str(ROOT))
    _procs.append(p)
    return p


def read_line(p: subprocess.Popen, timeout: float = 20.0) -> str:
    assert p.stdout is not None
    ready, _, _ = select.select([p.stdout], [], [], timeout)
    return p.stdout.readline().strip() if ready else ""


def wait_until(pred: Callable[[], bool], timeout: float = 20.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def case(name: str) -> Callable[[Callable[[], None]], Callable[[], None]]:
    def deco(fn: Callable[[], None]) -> Callable[[], None]:
        try:
            fn()
        except BaseException as exc:  # noqa: BLE001
            if isinstance(exc, KeyboardInterrupt):
                raise
            h.test_result(name, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
        else:
            h.test_result(name, True)
        return fn
    return deco


# -- T1 --------------------------------------------------------------------------------------------

@case("T1 hold yields while holding merge.lock; afterwards no ticket and the lock is free")
def _t1() -> None:
    sd = tmp()
    with hold(sd, **kw(1)):
        assert lock_is_held(sd / "merge.lock"), "merge.lock not held inside hold()"
    assert tickets(sd) == [], tickets(sd)
    assert not lock_is_held(sd / "merge.lock"), "merge.lock still held"


# -- T2 --------------------------------------------------------------------------------------------

class Boom(Exception):
    pass


@case("T2 an exception inside hold propagates unchanged; ticket unlinked, lock free")
def _t2() -> None:
    sd = tmp()
    err = Boom("kaboom")
    try:
        with hold(sd, **kw(1)):
            raise err
    except Boom as got:
        assert got is err
    assert tickets(sd) == []
    assert not lock_is_held(sd / "merge.lock")


@case("T2 a release failure does not replace the original exception")
def _t2b() -> None:
    sd = tmp()
    alloc = sd / "alloc.lock"
    err = Boom("original")
    try:
        try:
            with hold(sd, **kw(1)):
                if alloc.exists():
                    alloc.unlink()
                alloc.mkdir()  # a directory cannot be opened as the lock file
                raise err
        except Boom as got:
            assert got is err
    finally:
        if alloc.is_dir():
            alloc.rmdir()


# -- T3 --------------------------------------------------------------------------------------------

@case("T3 timeout: LineTimeout after 3 polls, ticket gone, no fd leaked")
def _t3() -> None:
    sd = tmp()
    holder = os.open(str(sd / "merge.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX)
    try:
        clk = FakeClock()
        before = len(os.listdir("/dev/fd"))
        got: Optional[LineTimeout] = None
        try:
            with hold(sd, **kw(1), max_wait_secs=3, poll_secs=1, **clk.args()):
                raise AssertionError("entered a held line")
        except LineTimeout as exc:
            got = exc
        after = len(os.listdir("/dev/fd"))
        assert got is not None
        assert len(clk.sleeps) == 3, clk.sleeps
        assert got.waited_secs >= 3, got.waited_secs
        assert tickets(sd) == [], tickets(sd)
        assert before == after, (before, after)
    finally:
        os.close(holder)


# -- T4 --------------------------------------------------------------------------------------------

@case("T4 a SIGKILLed holder is reaped; on_reap gets its pid and kind")
def _t4() -> None:
    sd = tmp()
    child = spawn(sd, "dead-flow", 11, kind="flow3", gate=str(sd / "never"))
    assert read_line(child) == "entered"
    child.send_signal(signal.SIGKILL)
    child.wait()
    reaped: List[Dict[str, Any]] = []
    t0 = time.monotonic()
    with hold(sd, **kw(12), poll_secs=0.1, max_wait_secs=10, on_reap=reaped.append):
        took = time.monotonic() - t0
    assert took < 3.0, took
    assert any(m.get("pid") == child.pid and m.get("kind") == "flow3" for m in reaped), reaped


# -- T5 --------------------------------------------------------------------------------------------

@case("T5 a killed waiter does not hold up the waiter behind it")
def _t5() -> None:
    sd = tmp()
    gate_a = sd / "release-a"
    a = spawn(sd, "A", 21, gate=str(gate_a))
    assert read_line(a) == "entered"
    b = spawn(sd, "B", 22, gate=str(sd / "never"))
    assert wait_until(lambda: len(tickets(sd)) >= 2)
    c = spawn(sd, "C", 23)
    assert wait_until(lambda: len(tickets(sd)) >= 3)
    b.send_signal(signal.SIGKILL)
    b.wait()
    gate_a.write_text("go")
    assert read_line(c, timeout=15) == "entered", "C did not enter after A released"
    assert c.wait(timeout=15) == 0


# -- T6 --------------------------------------------------------------------------------------------

@case("T6 arrival order is entry order and intervals never overlap (repeated)")
def _t6() -> None:
    for round_no in range(4):
        sd = tmp()
        log = sd / "log.jsonl"
        gate = sd / "go"
        procs = []
        for i in range(3):
            procs.append(spawn(sd, "c%d" % i, 30 + i, gate=str(gate), log=str(log), hold_secs=0.1))
            assert wait_until(lambda i=i: len(tickets(sd)) >= i + 1), "ticket %d never appeared" % i
        gate.write_text("go")
        for p in procs:
            assert p.wait(timeout=30) == 0
        rows = [json.loads(ln) for ln in log.read_text().splitlines()]
        assert len(rows) == 3, rows
        by_enter = sorted(rows, key=lambda r: r["enter"])
        assert [r["name"] for r in by_enter] == ["c0", "c1", "c2"], (round_no, by_enter)
        assert [r["ticket"] for r in by_enter] == sorted(r["ticket"] for r in rows), by_enter
        for prev, nxt in zip(by_enter, by_enter[1:]):
            assert prev["exit"] <= nxt["enter"], (round_no, prev, nxt)


# -- T7 --------------------------------------------------------------------------------------------

@case("T7 re-entry: HELD_ENV is the resolved state dir; nested hold raises at once; env restored")
def _t7() -> None:
    sd = tmp()
    link = tmp() / "link"
    link.symlink_to(sd)
    os.environ.pop(HELD_ENV, None)
    clk = FakeClock()
    with hold(link, **kw(1)):
        assert os.environ.get(HELD_ENV) == str(sd), os.environ.get(HELD_ENV)
        try:
            with hold(link, **kw(2), max_wait_secs=5, **clk.args()):
                raise AssertionError("nested hold entered")
        except LineReentry:
            pass
    assert clk.sleeps == [], clk.sleeps
    assert HELD_ENV not in os.environ
    os.environ[HELD_ENV] = "previous-value"
    try:
        with hold(sd, **kw(3)):
            pass
        assert os.environ.get(HELD_ENV) == "previous-value"
    finally:
        os.environ.pop(HELD_ENV, None)


# -- T8 --------------------------------------------------------------------------------------------

@case("T8 ticket carries pr, branch, worktree, enqueued_at, kind, flow, pid, since")
def _t8() -> None:
    sd = tmp()
    with hold(sd, **kw(5, kind="flow3", flow="my-flow")):
        files = tickets(sd)
        assert len(files) == 1, files
        data = json.loads(files[0].read_text())
    for key in ("pr", "branch", "worktree", "enqueued_at", "kind", "flow", "pid", "since"):
        assert key in data, (key, data)
    assert data["pr"] == 5 and data["branch"] == "b5" and data["worktree"] == "/tmp/w5"
    assert data["kind"] == "flow3" and data["flow"] == "my-flow" and data["pid"] == os.getpid()


LEGACY = {"pr": 77, "branch": "legacy", "worktree": "/tmp/legacy", "enqueued_at": 1700000000.0}


@case("T8 a live legacy ticket is waited on")
def _t8b() -> None:
    sd = tmp()
    (sd / "tickets").mkdir()
    legacy = sd / "tickets" / ("%012d" % 1)
    legacy.write_text(json.dumps(LEGACY))
    fd = os.open(str(legacy), os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        clk = FakeClock()
        got: Optional[LineTimeout] = None
        try:
            with hold(sd, **kw(78), max_wait_secs=2, poll_secs=1, **clk.args()):
                raise AssertionError("jumped a live legacy ticket")
        except LineTimeout as exc:
            got = exc
        assert got is not None and len(clk.sleeps) >= 1
        assert got.ahead.get("pr") == 77, got.ahead
    finally:
        os.close(fd)


@case("T8 a dead legacy ticket is reaped without error")
def _t8c() -> None:
    sd = tmp()
    (sd / "tickets").mkdir()
    (sd / "tickets" / ("%012d" % 1)).write_text(json.dumps(LEGACY))
    reaped: List[Dict[str, Any]] = []
    with hold(sd, **kw(78), max_wait_secs=5, poll_secs=0.05, on_reap=reaped.append):
        pass
    assert tickets(sd) == [], tickets(sd)


# -- T9 --------------------------------------------------------------------------------------------

@case("T9 a second hold on the same positive pr raises RuntimeError")
def _t9() -> None:
    sd = tmp()
    first = spawn(sd, "first", 7, gate=str(sd / "never"))
    assert read_line(first) == "entered"
    try:
        with hold(sd, **kw(7), max_wait_secs=2, poll_secs=0.05):
            raise AssertionError("duplicate PR entered")
    except RuntimeError:
        pass
    assert len(tickets(sd)) == 1, tickets(sd)


@case("T9 two holds with pr=0 do not refuse each other; the second waits")
def _t9b() -> None:
    sd = tmp()
    first = spawn(sd, "first", 0, gate=str(sd / "never"))
    assert read_line(first) == "entered"
    clk = FakeClock()
    try:
        with hold(sd, **kw(0), max_wait_secs=2, poll_secs=1, **clk.args()):
            raise AssertionError("entered while the first held the line")
    except LineTimeout:
        pass
    assert len(clk.sleeps) >= 1


# -- T10 -------------------------------------------------------------------------------------------

def _git(args: List[str], cwd: Path) -> None:
    subprocess.run(["git"] + args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


@case("T10 state_dir_for: same for main and linked worktree, independent of cwd, error outside git")
def _t10() -> None:
    base = tmp()
    repo = base / "repo"
    repo.mkdir()
    _git(["init", "-q", "-b", "main"], repo)
    _git(["config", "user.name", "t"], repo)
    _git(["config", "user.email", "t@example.invalid"], repo)
    (repo / "f.txt").write_text("x\n")
    _git(["add", "-A"], repo)
    _git(["commit", "-q", "-m", "init"], repo)
    linked = base / "linked"
    _git(["worktree", "add", "-q", "-b", "feat", str(linked)], repo)
    a, b = state_dir_for(repo), state_dir_for(linked)
    assert a.resolve() == b.resolve(), (a, b)
    assert a.resolve() == (repo / ".git").resolve() / "merge-queue", a
    old = os.getcwd()
    try:
        os.chdir(str(tmp()))
        elsewhere = state_dir_for(repo)
        os.chdir(str(linked))
        from_linked = state_dir_for(repo)
    finally:
        os.chdir(old)
    assert elsewhere.resolve() == a.resolve() == from_linked.resolve()
    notgit = tmp()
    try:
        state_dir_for(notgit)
    except RuntimeError:
        pass
    else:
        raise AssertionError("no RuntimeError for a directory outside a git repo")


# -- T11 -------------------------------------------------------------------------------------------

@case("T11 lock fds are not inherited by a child spawned inside hold")
def _t11() -> None:
    sd = tmp()
    child: Optional[subprocess.Popen] = None
    try:
        with hold(sd, **kw(1)):
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], close_fds=False)
        assert child.poll() is None
        with hold(sd, **kw(2), max_wait_secs=5, poll_secs=0.05):
            assert child.poll() is None, "child exited early"
        assert child.poll() is None
    finally:
        if child is not None:
            child.kill()
            child.wait()


# -- T12 -------------------------------------------------------------------------------------------

@case("T12 record_base_verified writes base-verified/<sha>, is idempotent, rejects non-40-hex")
def _t12() -> None:
    sd = tmp()
    sha = "a1" * 20
    record_base_verified(sd, sha, {"verified_by": "test"})
    assert (sd / "base-verified" / sha).is_file()
    record_base_verified(sd, sha, {"verified_by": "test"})
    assert (sd / "base-verified" / sha).is_file()
    for bad in ("", "abc", "a" * 39, "a" * 41, "z" * 40, "../" + "a" * 37):
        try:
            record_base_verified(sd, bad, {})
        except ValueError:
            continue
        raise AssertionError("no ValueError for %r" % bad)
    assert sorted(p.name for p in (sd / "base-verified").iterdir()) == [sha]


h.summarize_and_exit()
