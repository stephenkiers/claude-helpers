#!/usr/bin/env python3
"""
Tests for the flow3 merge stage on the shared per-repo merge line (scripts/workflow/merge_line.py):
flow3 and the local merge queue take turns on one line keyed by the repo, a killed holder is reaped,
a flow3 merge leaves main verified, and the full check is requested at gate priority under the line.

Local provider with a temp bare origin. No network. Run with: python3 tests/test_flow3_merge_line.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import atexit
import contextlib
import fcntl
import os
import select
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-mlinetest-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "check-queue")
os.environ.pop("CLAUDE_MERGE_LINE_HELD", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, gitops, heal, mergegate, runner, suite_scan  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402
from scripts.workflow import check_queue, merge_line, merge_queue  # noqa: E402

h = Harness("flow3 merge line")
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
mergegate._sleep = lambda s: None  # type: ignore[assignment]
START_CWD = os.getcwd()
_procs: List[subprocess.Popen] = []


def _kill_all() -> None:
    for p in _procs:
        if p.poll() is None:
            p.kill()
            p.wait()


atexit.register(_kill_all)


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


CHECK_PY = '''
import sys
d, mode = sys.argv[1], sys.argv[2]
open(d + "/runs", "a").write(mode + "\\n")
'''


class Box:
    """A flow on the local provider with a pushed branch and an open PR (number 1)."""

    def __init__(self, name: str, merge_yaml: Optional[List[str]] = None) -> None:
        self.name = name
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        yml = ["provider: local", "check:",
               "  fast: 'python3 %s/check.py %s fast'" % (self.ctl, self.ctl),
               "  full: 'python3 %s/check.py %s full'" % (self.ctl, self.ctl)]
        if merge_yaml:
            yml += ["merge:"] + ["  " + ln for ln in merge_yaml]
        self.origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        sh(["git", "init", "--bare", "-q", "-b", "main", str(self.origin)], TMP)
        sh(["git", "clone", "-q", str(self.origin), str(self.clone)], TMP)
        for k, v in (("user.name", "t"), ("user.email", "t@example.invalid")):
            sh(["git", "config", k, v], self.clone)
        (self.clone / ".claude").mkdir()
        (self.clone / ".claude" / "flow.yaml").write_text("\n".join(yml) + "\n")
        (self.clone / "README.md").write_text("hi\n")
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "init"], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        sh(["git", "remote", "set-head", "origin", "main"], self.clone)
        # The merge gate reads the issue again for its checklist, so the issue has to exist.
        (self.origin / "flow3" / "issues").mkdir(parents=True, exist_ok=True)
        (self.origin / "flow3" / "issues" / "1.md").write_text("# Add feature X\n\nbody\n")
        self.flow = FlowDir.create(name, 1, "Add feature X", self.clone)
        self.branch = "flow3/1-add-feature-x"
        self.wt = TMP / (name + "-wt")
        gitops.create_worktree(self.clone, self.wt, self.branch, "origin/main")
        self.flow.set("worktree", str(self.wt))
        self.flow.set("branch", self.branch)
        self.flow.set("base", "main")
        (self.wt / "x.txt").write_text("x\n")
        gitops.commit_all(self.wt, "Issue #1: Add feature X")
        gitops.push(self.wt, self.branch)
        self.ctx = context.build(self.flow)
        pr = self.ctx.provider.open_pr(self.branch, "main", "Add feature X", "body\n\nCloses #1")
        self.flow.set("pr", pr.number)
        self.flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Add feature X",
                                    "head": gitops.head_sha(self.wt)})
        self.state_dir = merge_line.state_dir_for(self.clone)

    def runs(self, mode: str) -> int:
        p = self.ctl / "runs"
        return p.read_text().split().count(mode) if p.exists() else 0

    def main_files(self) -> List[str]:
        return sh(["git", "ls-tree", "-r", "--name-only", "main"], self.origin).split()

    def journal(self) -> str:
        p = self.flow.path / "journal.md"
        return p.read_text() if p.exists() else ""

    def verified(self) -> List[str]:
        d = self.state_dir / "base-verified"
        return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def stops(fn: Callable[[], Any]) -> Optional[FlowStop]:
    try:
        fn()
    except FlowStop as exc:
        return exc
    return None


@contextlib.contextmanager
def in_dir(path: Path) -> Iterator[None]:
    old = os.getcwd()
    os.chdir(str(path))
    try:
        yield
    finally:
        os.chdir(old)


def queue_take(b: Box, pr: int, wait: bool = True) -> Tuple[int, int, int]:
    """Take a merge-queue ticket (and, with wait, the turn) with cwd inside the repo."""
    with in_dir(b.clone):
        ticket, tfd = merge_queue.acquire_ticket(pr, "q-branch", "/tmp/q")
        mfd = merge_queue.wait_turn(ticket) if wait else -1
    return ticket, mfd, tfd


def queue_release(b: Box, held: Tuple[int, int, int]) -> None:
    with in_dir(b.clone):
        merge_queue.release_ticket(held[0], held[1], held[2])


def release_on_first_sleep(release: Callable[[], None], log: List[float]) -> Callable[[float], None]:
    def _sleep(secs: float) -> None:
        log.append(secs)
        if len(log) == 1:
            release()
    return _sleep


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


def tickets(sd: Path) -> List[Path]:
    d = sd / "tickets"
    return sorted(p for p in d.iterdir() if p.is_file()) if d.is_dir() else []


def lock_is_held(path: Path) -> bool:
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


HOLDER = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from scripts.workflow import merge_line
with merge_line.hold(Path(sys.argv[2]), pr=int(sys.argv[3]), branch="x", worktree="/tmp/x",
                     kind="flow3", flow=sys.argv[4], poll_secs=0.05, max_wait_secs=120):
    print("entered", flush=True)
    time.sleep(120)
'''

QUEUE_WAITER = r'''
import sys
sys.path.insert(0, sys.argv[1])
from scripts.workflow import merge_queue
n, tfd = merge_queue.acquire_ticket(901, "qb", "/tmp/qb")
mfd = merge_queue.wait_turn(n)
print("entered", flush=True)
sys.stdin.readline()
merge_queue.release_ticket(n, mfd, tfd)
'''


def spawn_holder(b: Box, pr: int, flow: str) -> subprocess.Popen:
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_MERGE_LINE_HELD"}
    p = subprocess.Popen([sys.executable, "-c", HOLDER, str(ROOT), str(b.state_dir), str(pr), flow],
                         stdout=subprocess.PIPE, universal_newlines=True, env=env, cwd=str(ROOT))
    _procs.append(p)
    return p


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
        finally:
            os.chdir(START_CWD)
            mergegate._sleep = lambda s: None  # type: ignore[assignment]
        return fn
    return deco


# -- T13 -------------------------------------------------------------------------------------------

@case("T13 flow3 waits for a merge-queue holder, journals the wait, merges after the release")
def _t13a() -> None:
    b = Box("m13a")
    held = queue_take(b, 900)
    log: List[float] = []
    seen: Dict[str, Any] = {}

    def release() -> None:
        seen["merged_early"] = "x.txt" in b.main_files()
        queue_release(b, held)

    mergegate._sleep = release_on_first_sleep(release, log)  # type: ignore[assignment]
    with in_dir(b.clone):
        res = mergegate.run(b.ctx)
    assert log, "flow3 never waited"
    assert seen.get("merged_early") is False
    assert res.kind == "done"
    assert "Waiting for the merge line" in b.journal(), b.journal()
    assert "x.txt" in b.main_files()


@case("T13 a queue ticket taken after the flow3 ticket enters only after mergegate.run returns")
def _t13b() -> None:
    b = Box("m13b")
    real_moved = mergegate._base_moved
    seen: Dict[str, Any] = {}

    def moved_once(ctx: Any) -> bool:
        if "child" not in seen:
            env = {k: v for k, v in os.environ.items() if k != "CLAUDE_MERGE_LINE_HELD"}
            child = subprocess.Popen([sys.executable, "-c", QUEUE_WAITER, str(ROOT)], cwd=str(b.clone),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     universal_newlines=True, env=env)
            _procs.append(child)
            seen["child"] = child
            seen["queued"] = wait_until(lambda: len(tickets(b.state_dir)) >= 2)
            seen["early"] = read_line(child, timeout=1.5)
        return real_moved(ctx)

    mergegate._base_moved = moved_once  # type: ignore[assignment]
    try:
        res = mergegate.run(b.ctx)
    finally:
        mergegate._base_moved = real_moved  # type: ignore[assignment]
    child = seen["child"]
    assert seen["queued"], "the queue ticket never appeared"
    assert seen["early"] == "", "the queue entered while flow3 held the line"
    assert res.kind == "done"
    assert read_line(child, timeout=20) == "entered", "the queue never entered after flow3 returned"
    child.stdin.write("\n")
    child.stdin.flush()
    assert child.wait(timeout=20) == 0


# -- T14 -------------------------------------------------------------------------------------------

@case("T14 the flow3 line is keyed by the repo, not the cwd")
def _t14() -> None:
    b = Box("m14")
    held = queue_take(b, 900)
    log: List[float] = []
    seen: Dict[str, Any] = {}

    def release() -> None:
        seen["merged_early"] = "x.txt" in b.main_files()
        queue_release(b, held)

    mergegate._sleep = release_on_first_sleep(release, log)  # type: ignore[assignment]
    with in_dir(Path(temp_dir(prefix="unrelated-")).resolve()):
        res = mergegate.run(b.ctx)
    assert log, "flow3 did not wait for the queue holder from an unrelated cwd"
    assert seen.get("merged_early") is False
    assert res.kind == "done" and "x.txt" in b.main_files()


# -- T15 -------------------------------------------------------------------------------------------

@case("T15 a killed flow3 holder is reaped and the takeover is journaled with its pid")
def _t15() -> None:
    b = Box("m15")
    child = spawn_holder(b, 555, "old-flow")
    assert read_line(child) == "entered"
    child.send_signal(signal.SIGKILL)
    child.wait()
    res = mergegate.run(b.ctx)
    assert res.kind == "done" and "x.txt" in b.main_files()
    journal = b.journal()
    assert "Took over the merge line from a dead process" in journal, journal
    assert str(child.pid) in journal, journal


# -- T16 -------------------------------------------------------------------------------------------

@case("T16 a flow3 merge (provider method) leaves main verified")
def _t16a() -> None:
    b = Box("m16a")
    mergegate.run(b.ctx)
    sha = b.flow.data("merge").get("merged_sha")
    assert sha and len(sha) == 40, sha
    assert (b.state_dir / "base-verified" / sha).is_file(), b.verified()


@case("T16 a command-method merge the provider confirms leaves main verified")
def _t16b() -> None:
    b = Box("m16b", ["method: command", "command: \"true\""])
    real = mergegate._run_command

    def merging_command(ctx: Any, command: str, cwd: Path, mode: str, env: Optional[Dict[str, str]] = None) -> Any:
        res = real(ctx, command, cwd, mode, env=env)
        if mode == "merge":
            ctx.provider.merge_pr(1, gitops.head_sha(b.wt), "t")
        return res

    mergegate._run_command = merging_command  # type: ignore[assignment]
    try:
        mergegate.run(b.ctx)
    finally:
        mergegate._run_command = real  # type: ignore[assignment]
    sha = b.flow.data("merge").get("merged_sha")
    assert sha and len(sha) == 40, sha
    assert (b.state_dir / "base-verified" / sha).is_file(), b.verified()


@case("T16 the resume path (PR already merged) does not mark main verified")
def _t16c() -> None:
    b = Box("m16c")
    b.ctx.provider.merge_pr(1, gitops.head_sha(b.wt), "t")
    res = mergegate.run(b.ctx)
    assert res.kind == "done"
    assert b.verified() == [], b.verified()


@case("T16 nothing is written when merged_sha is empty")
def _t16d() -> None:
    b = Box("m16d")
    real_git = gitops.git

    def no_base_sha(args: List[str], cwd: Path, check: bool = True) -> str:
        if list(args) == ["rev-parse", "origin/main"]:
            raise gitops.GitError("simulated: base sha unavailable")
        return real_git(args, cwd, check)

    gitops.git = no_base_sha  # type: ignore[assignment]
    try:
        res = mergegate.run(b.ctx)
    finally:
        gitops.git = real_git  # type: ignore[assignment]
    assert res.kind == "done"
    assert b.flow.data("merge").get("merged_sha") == ""
    assert b.verified() == [], b.verified()


# -- T17 -------------------------------------------------------------------------------------------

@case("T17 a PR that already has a live queue ticket stops merge-contended and merges nothing")
def _t17a() -> None:
    b = Box("m17a")
    held = queue_take(b, 1, wait=False)  # the flow's own PR is number 1
    try:
        stop = stops(lambda: mergegate.run(b.ctx))
    finally:
        queue_release(b, held)
    assert stop is not None and stop.cls == "merge-contended", stop
    import re
    assert re.search(r"(#|PR )1\b", str(stop)), str(stop)
    assert "x.txt" not in b.main_files()
    assert b.ctx.provider.pr_state(1) == "open"


@case("T17 a LineTimeout stop names the ticket ahead")
def _t17b() -> None:
    b = Box("m17b")
    child = spawn_holder(b, 555, "other-flow")
    assert read_line(child) == "entered"
    old = (mergegate.LOCK_POLL_SECS, mergegate.LOCK_WAIT_SECS)
    mergegate.LOCK_POLL_SECS, mergegate.LOCK_WAIT_SECS = 0.05, 0.3
    mergegate._sleep = time.sleep  # type: ignore[assignment]
    try:
        stop = stops(lambda: mergegate.run(b.ctx))
    finally:
        mergegate.LOCK_POLL_SECS, mergegate.LOCK_WAIT_SECS = old
    assert stop is not None and stop.cls == "merge-contended", stop
    assert "other-flow" in str(stop) or "555" in str(stop), str(stop)
    assert "x.txt" not in b.main_files()


# -- T18 -------------------------------------------------------------------------------------------

@case("T18 the full check is requested at gate priority while the line is held")
def _t18() -> None:
    b = Box("m18")
    requests: List[Dict[str, Any]] = []

    @contextlib.contextmanager
    def spy_slot(cwd: Any, label: str = "", **kwargs: Any) -> Iterator[Dict[str, str]]:
        requests.append({"label": label, "priority": kwargs.get("priority"),
                         "line_held": lock_is_held(b.state_dir / "merge.lock")})
        yield {}

    real = check_queue.slot
    check_queue.slot = spy_slot  # type: ignore[assignment]
    try:
        mergegate.run(b.ctx)
    finally:
        check_queue.slot = real  # type: ignore[assignment]
    full = [r for r in requests if r["label"] == "full"]
    assert full, requests
    assert all(r["priority"] == check_queue.PRIORITY_GATE for r in full), full
    assert all(r["line_held"] for r in full), "the check slot was requested before the line was taken: %s" % full


# -- #1166: the one full run of a merge attempt, and the ticket's test files in its output -----------

def scan_box(name: str, says: str) -> Box:
    """A flow whose commits add tests/test_new.py and tests/test_lost.py; the full check prints `says`."""
    b = Box(name)
    (b.wt / "tests").mkdir()
    for f in ("test_new.py", "test_lost.py"):
        (b.wt / "tests" / f).write_text("def test_x():\n    pass\n")
    gitops.commit_all(b.wt, "Add tests")
    gitops.push(b.wt, b.branch)
    b.flow.set_data("ship", {**b.flow.data("ship"), "head": gitops.head_sha(b.wt)})
    (b.ctl / "says").write_text(says)
    (b.ctl / "check.py").write_text(CHECK_PY + "sys.stdout.write(open(d + '/says').read())\n")
    return b


def merged_scan(b: Box) -> Tuple[Dict[str, Any], str]:
    """Merge and return the merge data and the merge step's record text."""
    assert mergegate.run(b.ctx).kind == "done"
    merge = b.flow.data("merge")
    assert merge.get("merged") is True and "tests/test_new.py" in b.main_files(), merge
    return merge, "\n".join(p.read_text() for p in sorted(b.flow.path.glob("steps/*merge*")))


@case("#1166 a ticket test file the full run never mentions is a warning, and the merge goes on after one full run")
def _scan_missing() -> None:
    b = scan_box("scan-missing", "tests/test_new.py ....  [100%]\n")
    merge, step = merged_scan(b)
    assert b.runs("full") == 1, (b.ctl / "runs").read_text()
    assert len(merge["warnings"]) == 1 and "1 of the ticket's 2 test files" in merge["warnings"][0], merge
    assert "tests/test_lost.py" in merge["warnings"][0] and "test_new.py" not in merge["warnings"][0], merge
    assert "Warning: The full suite passed" in b.journal() and "tests/test_lost.py" in b.journal(), b.journal()
    assert "- Warning: The full suite passed" in step and "tests/test_lost.py" in step, step


@case("#1166 no warning when the full run mentions every ticket test file")
def _scan_all() -> None:
    b = scan_box("scan-all", "tests/test_new.py .\ntests/test_lost.py .\n")
    merge, step = merged_scan(b)
    assert merge["warnings"] == [] and "mentions every one of the ticket's 2 test files" in step, (merge, step)


@case("#1166 output that lists no files, or none at all, could not be checked and warns about no file")
def _scan_unlisted() -> None:
    for name, says in (("scan-dots", "....\n4 passed\n"), ("scan-empty", "")):
        b = scan_box(name, says)
        merge, step = merged_scan(b)
        assert merge["warnings"] == [] and merge["suite_scan"]["checked"] is False, merge
        assert "Could not be checked" in step and "Could not be checked" in b.journal(), step
        assert "test_lost" not in step, step


@case("#1166 a recorded green full run is reused without a new run, and its own output is scanned")
def _scan_reused() -> None:
    b = scan_box("scan-reused", "tests/test_new.py .\n")
    assert heal.check(b.ctx, "full").ok
    merge, _ = merged_scan(b)
    assert b.runs("full") == 1 and "tests/test_lost.py" in merge["warnings"][0], merge

    b = scan_box("scan-gone", "tests/test_new.py .\n")
    Path(heal.check(b.ctx, "full").output_path).unlink()
    merge, step = merged_scan(b)
    assert b.runs("full") == 1 and merge["warnings"] == [] and "Could not be checked" in step, merge


@case("#1166 output too long to read whole could not be checked")
def _scan_truncated() -> None:
    b = scan_box("scan-long", "tests/test_new.py .\n" * 50)
    real, suite_scan.READ_CAP = suite_scan.READ_CAP, 100
    try:
        merge, step = merged_scan(b)
    finally:
        suite_scan.READ_CAP = real
    assert merge["warnings"] == [] and "too long to read whole" in step, (merge, step)


@case("#1166 a scan that breaks does not stop the merge")
def _scan_raises() -> None:
    b = scan_box("scan-raises", "tests/test_new.py .\n")
    real = suite_scan.scan_run

    def broken(*_a: Any) -> Any:
        raise RuntimeError("boom")
    suite_scan.scan_run = broken  # type: ignore[assignment]
    try:
        merge, step = merged_scan(b)
    finally:
        suite_scan.scan_run = real  # type: ignore[assignment]
    assert merge["warnings"] == [] and "Could not be checked" in step, (merge, step)


@case("#1166 when base moves during the check, each attempt runs the full suite once")
def _scan_attempts() -> None:
    b = scan_box("scan-attempts", "tests/test_new.py .\ntests/test_lost.py .\n")
    real = mergegate._base_moved
    seen: List[int] = []

    def moves_once(ctx: Any) -> bool:
        if not seen:
            seen.append(b.runs("full"))
            other = TMP / "scan-attempts-other"
            sh(["git", "clone", "-q", str(b.origin), str(other)], TMP)
            (other / "other.txt").write_text("o\n")
            sh(["git", "add", "-A"], other)
            sh(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "other"], other)
            sh(["git", "push", "-q", "origin", "main"], other)
        return real(ctx)
    mergegate._base_moved = moves_once  # type: ignore[assignment]
    try:
        merge, _ = merged_scan(b)
    finally:
        mergegate._base_moved = real  # type: ignore[assignment]
    assert seen == [1] and merge["attempts"] == 2 and b.runs("full") == 2, (seen, merge, b.runs("full"))


@case("#1166 how a file counts as mentioned, and which output lists files")
def _scan_forms() -> None:
    f = "web/tests/test_a.py"
    listed = "x/test_z.py .\n"
    table = [("web/tests/test_a.py ....", True), ("/abs/repo/web/tests/test_a.py ok", True),
             ("tests/test_a.py ok", True), ("[1/9] test_a.py finished", True), ("./web/tests/test_a.py::test_q PASSED", True),
             ("\x1b[32mweb/tests/test_a.py\x1b[0m", True), ("api/tests/test_a.py ok", False),
             ("web/tests/test_a.pyc", False), ("web/tests/my_test_a.py ok", False),
             ("$ pytest web/tests/test_a.py", False)]
    for line, want in table:
        got = suite_scan.scan([f], listed + line)
        assert got.checked and (got.missing == ()) == want, (line, got)
    brackets = suite_scan.scan(["app/[id]/page.test.ts"], listed + "app/[id]/page.test.ts ok")
    assert brackets.checked and not brackets.missing, brackets
    for text in ("....\n", "x/test_z.py:12: DeprecationWarning\n", "$ pytest x/test_z.py\n....\n",
                 "....\n=== warnings summary ===\nx/test_z.py::test_q\n"):
        got = suite_scan.scan([f], text)
        assert not got.checked and not got.missing, (text, got)


h.summarize_and_exit()
