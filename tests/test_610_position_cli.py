#!/usr/bin/env python3
"""
Tests for `merge-queue position --pr N` (#610). Real temp git repos and real flocks on hand-built
ticket files, no network.

Run with: python3 tests/test_610_position_cli.py
"""
import contextlib
import fcntl
import io
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Callable, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

from scripts.workflow import merge_line, merge_queue  # noqa: E402

h = Harness("merge-queue position CLI")

SCRIPT = ROOT / "scripts" / "merge-queue"
OUR_PR = 42
UNAVAILABLE = "merge line: queue position unavailable ("

_held: List[int] = []  # fds whose flock keeps a ticket live
_dirs: List[Path] = []


def clean_env() -> dict:
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def new_dir() -> Path:
    d = Path(temp_dir(prefix="mqpos-")).resolve()
    _dirs.append(d)
    return d


def new_repo() -> Path:
    repo = new_dir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, env=clean_env())
    return repo


def live_ticket(repo: Path, num: int, pr: int) -> None:
    tickets = repo / ".git" / "merge-queue" / "tickets"
    tickets.mkdir(parents=True, exist_ok=True)
    path = tickets / f"{num:012d}"
    path.write_text(json.dumps({"pr": pr, "branch": f"b{num}", "worktree": f"/tmp/w{num}",
                                "enqueued_at": time.time(), "kind": "queue"}))
    fd = os.open(str(path), os.O_RDONLY | os.O_CLOEXEC)
    fcntl.flock(fd, fcntl.LOCK_EX)
    _held.append(fd)


def run(cwd: Path, *args: str) -> "subprocess.CompletedProcess[str]":
    env = clean_env()
    env["GIT_CEILING_DIRECTORIES"] = str(cwd.parent)
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=str(cwd), env=env,
                          capture_output=True, text=True, timeout=60)


def one_line(stdout: str) -> str:
    lines = stdout.splitlines()
    assert len(lines) == 1, f"expected one line, got {stdout!r}"
    assert lines[0].startswith("merge line:"), lines[0]
    return lines[0]


def position_line(repo: Path) -> str:
    proc = run(repo, "position", "--pr", str(OUR_PR))
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    return one_line(proc.stdout)


def t6_waiting() -> None:
    repo = new_repo()
    live_ticket(repo, 1, 7)
    live_ticket(repo, 2, 8)
    live_ticket(repo, 3, OUR_PR)
    line = position_line(repo)
    assert line == "merge line: waiting, 2 ahead (next: PR #7)", line


def t6_first_in_line() -> None:
    repo = new_repo()
    live_ticket(repo, 1, OUR_PR)
    line = position_line(repo)
    assert line == "merge line: first in line", line


def t6_not_in_line_without_state_dir() -> None:
    repo = new_repo()
    line = position_line(repo)
    assert line == "merge line: not in line yet", line
    assert not (repo / ".git" / "merge-queue").exists(), "position created the state dir"


def t6_line_position_raising_is_reported_and_exits_zero() -> None:
    repo = new_repo()
    original = getattr(merge_line, "line_position", None)
    old_cwd = os.getcwd()

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom-610")

    out = io.StringIO()
    merge_line.line_position = boom
    try:
        os.chdir(repo)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = merge_queue.main(["position", "--pr", str(OUR_PR)])
    finally:
        os.chdir(old_cwd)
        if original is None:
            del merge_line.line_position
        else:
            merge_line.line_position = original
    assert code == 0, (code, out.getvalue())
    line = one_line(out.getvalue())
    assert line.startswith(UNAVAILABLE) and line.endswith(")"), line
    assert "boom-610" in line, line


def t6_outside_a_repo_is_unavailable_and_exits_zero() -> None:
    line = position_line(new_dir())
    assert line.startswith(UNAVAILABLE), line


def t6_missing_pr_is_a_usage_error() -> None:
    proc = run(new_repo(), "position")
    assert proc.returncode != 0, (proc.returncode, proc.stdout)
    # An unknown subcommand also exits non-zero, so require the usage error for --pr.
    assert "usage" in proc.stderr and "--pr" in proc.stderr, proc.stderr


def t6_status_output_unchanged() -> None:
    repo = new_repo()
    live_ticket(repo, 1, 7)
    proc = run(repo, "status")
    assert proc.returncode == 0, (proc.returncode, proc.stderr)
    expected = (
        "Queue depth: 1\n"
        "  Ticket 1: PR #7\n"
        "Gate reuse (last 0): reused 0/0; misses: none\n"
        "Opportunity: 0/0 runs had a full record for the tested tree (unknown: 0)\n"
        "Of those 0: reused 0; refused by guard: none; unexpected: none\n"
    )
    assert proc.stdout == expected, proc.stdout


TESTS: List[Callable[[], None]] = [
    t6_waiting,
    t6_first_in_line,
    t6_not_in_line_without_state_dir,
    t6_line_position_raising_is_reported_and_exits_zero,
    t6_outside_a_repo_is_unavailable_and_exits_zero,
    t6_missing_pr_is_a_usage_error,
    t6_status_output_unchanged,
]

for test in TESTS:
    try:
        test()
    except Exception:
        h.test_result(test.__name__, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
    else:
        h.test_result(test.__name__, True)
    finally:
        while _held:
            os.close(_held.pop())

for d in _dirs:
    shutil.rmtree(d, ignore_errors=True)

h.summarize_and_exit()
