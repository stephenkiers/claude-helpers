#!/usr/bin/env python3
"""
optimistic-check.py: an optimistic minimum check that runs while the ticket is still being built.

State lives in <scratch>/optimistic/: state.json (written on start), result.json (written by the runner
when it ends), lock (an fcntl.flock held by every subcommand for its whole body) and wt/ (the pinned
worktree, at a fixed path so cancel can reap it). This module holds the pure accept decision, the
process-group seam, and the status, accept and cancel subcommands.

accept returns "accepted" only when the tree, the digest, the cleanliness and the run result all hold
(#596 D2, W3). cancel kills the whole process group and confirms it is gone before returning (#596 W6).
Nothing here writes a record under .claude/check-records (#596 W5).
"""
import argparse
import ast
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterator, List, Literal, NamedTuple, Optional, TypedDict, cast

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from scripts.workflow import check_queue, checks  # noqa: E402

OPTIMISTIC_DIR = "optimistic"
STATE_FILE = "state.json"
RESULT_FILE = "result.json"
LOCK_FILE = "lock"
PINNED_DIR = "wt"
STATE_VERSION = 1
INSTALL_OK_CODES = (0, 5)


class OptimisticState(TypedDict):
    version: int
    status: str
    ticket_worktree: str
    main_worktree: str
    pinned_worktree: str
    head: str
    tree: str
    digest: str
    command: str
    timeout_secs: int
    pgid: int
    pid_start: str
    started_at: float


class OptimisticResult(TypedDict):
    exit_code: Optional[int]
    install_exit: int
    install_secs: float
    check_secs: float
    timed_out: bool


class Verdict(NamedTuple):
    verdict: Literal["accepted", "running", "no-record"]
    reason: str


STATE_KEYS = tuple(OptimisticState.__annotations__.keys())
RESULT_KEYS = tuple(OptimisticResult.__annotations__.keys())


def decide_accept(
    state: Optional[OptimisticState],
    result: Optional[OptimisticResult],
    live: bool,
    current_tree: Optional[str],
    current_digest: Optional[str],
    worktree_clean: bool,
) -> Verdict:
    """The accept decision as a pure function of its inputs. Checks run in order; the first failure wins."""
    if state is None:
        return Verdict("no-record", "no-state")
    if current_tree is None or current_tree != state["tree"]:
        return Verdict("no-record", "tree-differs")
    if current_digest is None or current_digest != state["digest"]:
        return Verdict("no-record", "digest-differs")
    if not worktree_clean:
        return Verdict("no-record", "dirty")
    if live and result is None:
        return Verdict("running", "live")
    if result is None:
        return Verdict("no-record", "no-result")
    if result["install_exit"] not in INSTALL_OK_CODES:
        return Verdict("no-record", "install-failed")
    if result["timed_out"]:
        return Verdict("no-record", "timed-out")
    if result["exit_code"] != 0:
        return Verdict("no-record", "failed")
    return Verdict("accepted", "passed")


def read_serial_only(worktree: Path) -> FrozenSet[str]:
    """The SERIAL_ONLY literal from <worktree>/tests/run_all.py; empty when absent or not a literal."""
    try:
        module = ast.parse((worktree / "tests" / "run_all.py").read_text())
    except (OSError, ValueError, SyntaxError):
        return frozenset()
    for node in module.body:
        if isinstance(node, ast.Assign):
            targets: List[ast.expr] = list(node.targets)
            value: Optional[ast.expr] = node.value
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
            value = node.value
        else:
            continue
        if not any(isinstance(t, ast.Name) and t.id == "SERIAL_ONLY" for t in targets):
            continue
        return _string_literal_set(value)
    return frozenset()


def _string_literal_set(value: Optional[ast.expr]) -> FrozenSet[str]:
    """A set, list or tuple of string literals, optionally wrapped in frozenset(...); empty otherwise."""
    if value is None:
        return frozenset()
    if (isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "frozenset"
            and len(value.args) == 1 and not value.keywords):
        value = value.args[0]
    try:
        literal = ast.literal_eval(value)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return frozenset()
    if isinstance(literal, (set, frozenset, list, tuple)) and all(isinstance(item, str) for item in literal):
        return frozenset(str(item) for item in literal)
    return frozenset()


# ---- process-group seam ----

def _group_exists(pgid: int) -> bool:
    """Whether any process is still in the group. A group we may not signal still counts as existing."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_gone(pgid: int, secs: float) -> bool:
    deadline = time.monotonic() + secs
    while True:
        if not _group_exists(pgid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


def is_alive(pgid: int, pid_start: str) -> bool:
    """True when the group exists and its leader still has the recorded start time (false on pid reuse)."""
    if not pid_start or not _group_exists(pgid):
        return False
    return check_queue._start_time(pgid) == pid_start


def kill_and_confirm(pgid: int, pid_start: str, term_wait: float = 5.0, kill_wait: float = 5.0) -> bool:
    """
    SIGTERM the group, wait, then SIGKILL it and wait. True only when the group is gone.
    Never signals a group whose leader start time does not match the recorded one.
    """
    if pgid <= 1 or not pid_start:
        return False
    if not _group_exists(pgid):
        return True
    current = check_queue._start_time(pgid)
    if current != pid_start:
        # A recycled pid is a different process, so the recorded group is gone. An unknown start is not.
        return bool(current)
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    if _wait_gone(pgid, term_wait):
        return True
    # The group id cannot be reused while the group still has members, so SIGKILL needs no start check.
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return _wait_gone(pgid, kill_wait)


# ---- state files ----

def write_atomic(path: Path, text: str) -> None:
    """Write text to path through a temp file and os.replace, so readers see the old or the new file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
    tmp.write_text(text)
    os.replace(tmp, path)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _read_state(state_dir: Path) -> Optional[OptimisticState]:
    """The state record, or None when it is missing, corrupt or missing a field."""
    data = _read_json(state_dir / STATE_FILE)
    if not isinstance(data, dict) or any(key not in data for key in STATE_KEYS):
        return None
    if not isinstance(data["pgid"], int) or not isinstance(data["pid_start"], str):
        return None
    return cast(OptimisticState, data)


def _read_result(state_dir: Path) -> Optional[OptimisticResult]:
    """The result record, or None when it is missing, corrupt or missing a field."""
    data = _read_json(state_dir / RESULT_FILE)
    if not isinstance(data, dict) or any(key not in data for key in RESULT_KEYS):
        return None
    return cast(OptimisticResult, data)


@contextmanager
def _locked(state_dir: Path) -> Iterator[None]:
    """Hold the exclusive flock on <state_dir>/lock for the whole body."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with open(str(state_dir / LOCK_FILE), "a") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


# ---- status ----

def _finished_state(result: OptimisticResult) -> str:
    if result["timed_out"] or result["install_exit"] not in INSTALL_OK_CODES:
        return "failed"
    return "passed" if result["exit_code"] == 0 else "failed"


def status(state_dir: Path) -> int:
    """Print {"state": ...} and return 0."""
    with _locked(state_dir):
        state = _read_state(state_dir)
        payload: Dict[str, object]
        if state is None:
            payload = {"state": "none"}
        else:
            result = _read_result(state_dir)
            if state["status"] == "killed":
                payload = {"state": "killed"}
            elif result is not None:
                payload = {"state": _finished_state(result), "install_secs": result["install_secs"],
                           "check_secs": result["check_secs"]}
            elif is_alive(state["pgid"], state["pid_start"]):
                payload = {"state": "running"}
            else:
                payload = {"state": "dead-without-result"}
    print(json.dumps(payload))
    return 0


# ---- accept ----

def _is_clean(worktree: Path) -> bool:
    """True only when git reports no changes at all, untracked files included."""
    try:
        proc = subprocess.run(["git", "-C", str(worktree), "status", "--porcelain", "--untracked-files=all"],
                              capture_output=True, text=True, check=False)
    except OSError:
        return False
    return proc.returncode == 0 and proc.stdout == ""


def _verdict_for(state: Optional[OptimisticState], result: Optional[OptimisticResult]) -> Verdict:
    if state is None:
        return decide_accept(None, result, False, None, None, False)
    ticket = Path(state["ticket_worktree"])
    pinned = Path(state["pinned_worktree"])
    current_tree = checks.worktree_tree(ticket)
    plan = checks.plan_check_run(ticket, "minimum", Path(state["main_worktree"]))
    current_digest = plan.digest if isinstance(plan, checks.CheckRunPlan) else None
    clean = _is_clean(ticket) and _is_clean(pinned)
    live = is_alive(state["pgid"], state["pid_start"])
    return decide_accept(state, result, live, current_tree, current_digest, clean)


def _write_accepted(scratch: Path, state: OptimisticState) -> None:
    write_atomic(scratch / "check-exit", "0\n")
    write_atomic(scratch / "check-sha.txt", state["head"] + "\n")
    full = {
        "schema_version": 1,
        "status": "passed",
        "all_passed": True,
        "mode_requested": "minimum",
        "cache": "optimistic",
        "command": state["command"],
        "timeout_secs": state["timeout_secs"],
        "tree": state["tree"],
        "digest": state["digest"],
        "results": {"check": {"success": True, "returncode": 0, "command": state["command"]}},
    }
    write_atomic(scratch / "full-check.json", json.dumps(full, indent=2) + "\n")


def accept(state_dir: Path) -> int:
    """Print {"verdict", "reason", "install_secs", "check_secs"} and return 0. Any error is a no-record."""
    with _locked(state_dir):
        state = _read_state(state_dir)
        result = _read_result(state_dir)
        try:
            verdict = _verdict_for(state, result)
            if verdict.verdict == "accepted" and state is not None:
                _write_accepted(state_dir.parent, state)
        except Exception as exc:  # any failure fails closed
            verdict = Verdict("no-record", "error: %s" % type(exc).__name__)
    payload = {
        "verdict": verdict.verdict,
        "reason": verdict.reason,
        "install_secs": result["install_secs"] if result is not None else None,
        "check_secs": result["check_secs"] if result is not None else None,
    }
    print(json.dumps(payload))
    return 0


# ---- cancel ----

def _first_dir(*candidates: str) -> Optional[Path]:
    for candidate in candidates:
        path = Path(candidate)
        if path.is_dir():
            return path
    return None


def _run_git(repo: Path, args: List[str]) -> None:
    try:
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
    except OSError as exc:
        print("optimistic-check: git %s: %s" % (" ".join(args), exc), file=sys.stderr)
        return
    if proc.returncode != 0:
        print("optimistic-check: git %s: %s" % (" ".join(args), proc.stderr.strip()), file=sys.stderr)


def _remove_pinned(state_dir: Path, state: Optional[OptimisticState]) -> None:
    """Remove the pinned worktree from git and from disk. Failures go to stderr; the rest still runs."""
    targets: List[Path] = [state_dir / PINNED_DIR]
    repo: Optional[Path] = None
    if state is not None:
        targets.insert(0, Path(state["pinned_worktree"]))
        repo = _first_dir(state["main_worktree"], state["ticket_worktree"])
    if repo is not None:
        for target in targets:
            if target.exists():
                _run_git(repo, ["worktree", "remove", "--force", str(target)])
        _run_git(repo, ["worktree", "prune"])
    for target in dict.fromkeys(targets):
        try:
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            elif target.exists() or target.is_symlink():
                target.unlink()
        except OSError as exc:
            print("optimistic-check: could not remove %s: %s" % (target, exc), file=sys.stderr)


def cancel(state_dir: Path) -> int:
    """Kill the recorded group, remove the pinned worktree and state, and print the outcome."""
    with _locked(state_dir):
        state = _read_state(state_dir)
        cancelled = False
        confirmed = True
        reason = "no-state"
        if state is not None:
            was_alive = is_alive(state["pgid"], state["pid_start"])
            confirmed = kill_and_confirm(state["pgid"], state["pid_start"])
            cancelled = was_alive
            reason = ("killed" if was_alive else "not-running") if confirmed else "kill-unconfirmed"
        _remove_pinned(state_dir, state)
        for name in (STATE_FILE, RESULT_FILE):
            try:
                (state_dir / name).unlink(missing_ok=True)
            except OSError as exc:
                print("optimistic-check: could not remove %s: %s" % (name, exc), file=sys.stderr)
    print(json.dumps({"cancelled": cancelled, "confirmed": confirmed, "reason": reason}))
    return 0 if confirmed else 1


# ---- CLI ----

def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="optimistic-check.py", description="Optimistic minimum check state.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "accept", "cancel"):
        command = sub.add_parser(name)
        command.add_argument("--scratch", required=True, type=Path, help="the scratch directory")
    args = parser.parse_args(argv)
    state_dir = Path(args.scratch) / OPTIMISTIC_DIR
    if args.command == "status":
        return status(state_dir)
    if args.command == "accept":
        return accept(state_dir)
    return cancel(state_dir)


if __name__ == "__main__":
    sys.exit(main())
