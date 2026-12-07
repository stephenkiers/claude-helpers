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
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterator, List, Literal, Mapping, NamedTuple, Optional, Tuple, TypedDict, cast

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
    if live and result is None:
        return Verdict("running", "live")
    if not worktree_clean:
        return Verdict("no-record", "dirty")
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


def group_still_ours(pgid: int, pid_start: str) -> bool:
    """
    True when the recorded group is still ours: its leader start time equals pid_start, or the start time is
    empty, the leader pid no longer exists, and group members remain. An empty start time for a live leader pid
    is never treated as ours, because it may be a failed or timed-out ps. A zombie leader still reports a start
    time through ps, so the match path covers it.
    """
    if pgid <= 1 or not pid_start or not _group_exists(pgid):
        return False
    current = check_queue._start_time(pgid)
    if current:
        return current == pid_start
    try:
        os.kill(pgid, 0)
    except ProcessLookupError:
        # The leader pid is free while members remain, so the group id cannot be reused by another group.
        return _group_exists(pgid)
    except PermissionError:
        return False
    return False


def kill_and_confirm(pgid: int, pid_start: str, term_wait: float = 5.0, kill_wait: float = 5.0) -> bool:
    """
    SIGTERM the group, wait, then SIGKILL it and wait. True only when the group is gone.
    Signals only when the leader's start time matches, or the leader pid no longer exists and group members
    remain; an unreadable start time for a live pid is never signalled.
    """
    if pgid <= 1 or not pid_start:
        return False
    if not _group_exists(pgid):
        return True
    current = check_queue._start_time(pgid)
    if current and current != pid_start:
        # A recycled pid is a different process, so the recorded group is gone.
        return True
    if not group_still_ours(pgid, pid_start):
        return False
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
def _locked(state_dir: Path, create: bool = False) -> Iterator[None]:
    """Hold the exclusive flock on <state_dir>/lock for the whole body. Only start may create the directory."""
    if create:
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
    """Print {"state": ...} and return 0. Read-only: a missing state directory is 'none' and is not created."""
    if not state_dir.is_dir():
        print(json.dumps({"state": "none"}))
        return 0
    with _locked(state_dir):
        state = _read_state(state_dir)
        payload: Dict[str, object]
        if state is None:
            payload = {"state": "none"}
        else:
            # Liveness is read before result.json: a runner that writes its result and exits in between is then
            # reported as finished, never as dead-without-result.
            live = group_still_ours(state["pgid"], state["pid_start"])
            result = _read_result(state_dir)
            if state["status"] == "killed":
                payload = {"state": "killed"}
            elif result is not None:
                payload = {"state": _finished_state(result), "install_secs": result["install_secs"],
                           "check_secs": result["check_secs"]}
            elif live:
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


def run_digest(worktree: Path, plan: checks.CheckRunPlan) -> Optional[str]:
    """
    The digest an optimistic run is bound to: tree, resolved command and source, timeout and toolchain.
    Unlike plan.digest it does not need a resolvable base (origin default branch), which a changed-file
    hash requires; the tree already pins the content. None when the tree or the toolchain is unavailable.
    """
    toolchain = checks.toolchain_digest(worktree)
    if not plan.tree or toolchain is None:
        return None
    canonical = json.dumps([plan.tree, plan.command, plan.source, plan.timeout_secs, toolchain])
    return hashlib.sha256(canonical.encode()).hexdigest()


def _verdict_for(state_dir: Path, state: Optional[OptimisticState]) -> Verdict:
    if state is None:
        return decide_accept(None, None, False, None, None, False)
    if state["status"] == "killed":
        # An unconfirmed cancel keeps the record because a survivor may still run. A passing result.json it
        # writes later must never be accepted.
        return Verdict("no-record", "no-result")
    ticket = Path(state["ticket_worktree"])
    pinned = Path(state["pinned_worktree"])
    # Order matters: liveness, then result.json, then the tree, digest and cleanliness, so the snapshot is
    # taken last and cannot describe an earlier moment than the result it is paired with. A runner that writes
    # its result and exits during the checks below is seen as finished. An orphaned group (leader gone, members
    # left) is not live here, so with no result the verdict is no-result, which fails closed.
    live = is_alive(state["pgid"], state["pid_start"])
    result = _read_result(state_dir)
    current_tree = checks.worktree_tree(ticket)
    plan = checks.plan_check_run(ticket, "minimum", Path(state["main_worktree"]))
    current_digest = run_digest(ticket, plan) if isinstance(plan, checks.CheckRunPlan) else None
    clean = _is_clean(ticket) and _is_clean(pinned)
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
    if not state_dir.is_dir():
        verdict = Verdict("no-record", "no-state")
        result: Optional[OptimisticResult] = None
    else:
        with _locked(state_dir):
            state = _read_state(state_dir)
            try:
                verdict = _verdict_for(state_dir, state)
                if verdict.verdict == "accepted" and state is not None:
                    _write_accepted(state_dir.parent, state)
            except Exception as exc:  # any failure fails closed
                verdict = Verdict("no-record", "error: %s" % type(exc).__name__)
            result = _read_result(state_dir)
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


def _cancel_body(state_dir: Path) -> Tuple[bool, bool, str]:
    """Kill, remove and forget the run. Caller holds the lock. Returns (cancelled, confirmed, reason).
    When the kill is not confirmed, the record and the pinned worktree are kept (status killed), so a retry
    still knows the group and nothing is started beside a survivor."""
    state = _read_state(state_dir)
    cancelled = False
    confirmed = True
    reason = "no-state"
    if state is not None:
        running = group_still_ours(state["pgid"], state["pid_start"])
        confirmed = kill_and_confirm(state["pgid"], state["pid_start"])
        cancelled = running
        if not confirmed:
            state["status"] = "killed"
            write_atomic(state_dir / STATE_FILE, json.dumps(state, indent=2) + "\n")
            return cancelled, False, "kill-unconfirmed"
        reason = "killed" if running else "not-running"
    _remove_pinned(state_dir, state)
    for name in (STATE_FILE, RESULT_FILE):
        try:
            (state_dir / name).unlink(missing_ok=True)
        except OSError as exc:
            print("optimistic-check: could not remove %s: %s" % (name, exc), file=sys.stderr)
    return cancelled, confirmed, reason


def cancel(state_dir: Path) -> int:
    """Kill the recorded group, remove the pinned worktree and state, and print the outcome.
    A missing state directory is a no-op that creates nothing."""
    if not state_dir.is_dir():
        cancelled, confirmed, reason = False, True, "no-state"
    else:
        with _locked(state_dir):
            cancelled, confirmed, reason = _cancel_body(state_dir)
    print(json.dumps({"cancelled": cancelled, "confirmed": confirmed, "reason": reason}))
    return 0 if confirmed else 1


# ---- start ----

def _git(repo: Path, args: List[str]) -> Optional[str]:
    """Stripped stdout of a git command run in repo, or None when git fails."""
    try:
        proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
    except OSError:
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def _start_refusal(ticket: Path, main_worktree: Path) -> Tuple[Optional[str], Optional[checks.CheckRunPlan]]:
    """(reason, None) when the run must not start, or (None, plan) when it may. Checks run in the spec order."""
    if not _is_clean(ticket):
        return "dirty", None
    plan = checks.plan_check_run(ticket, "minimum", main_worktree)
    if not isinstance(plan, checks.CheckRunPlan) or not plan.command or plan.source == checks.OPT_OUT_SOURCE:
        return "no-command", None
    if run_digest(ticket, plan) is None:
        return "no-key", None
    head_tree = _git(ticket, ["rev-parse", "HEAD^{tree}"])
    if head_tree is None or checks.worktree_tree(ticket) != head_tree:
        return "tree-mismatch", None
    return None, plan


def _discard_pinned(ticket: Path, pinned: Path) -> None:
    """Remove a pinned worktree that failed to start, from git and from disk."""
    if pinned.exists():
        _run_git(ticket, ["worktree", "remove", "--force", str(pinned)])
    _run_git(ticket, ["worktree", "prune"])
    if pinned.is_dir() and not pinned.is_symlink():
        shutil.rmtree(pinned, ignore_errors=True)


def _kill_new_group(proc: subprocess.Popen) -> None:
    """SIGKILL the group of a runner we just spawned (its pgid is its pid), then reap it."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait()


def start(scratch: Path, ticket: Path, main_worktree: Path) -> int:
    """Start the detached runner for the clean ticket. Prints 'started' or 'not-started: <reason>'."""
    state_dir = scratch / OPTIMISTIC_DIR
    with _locked(state_dir, create=True):
        _cancelled, confirmed, _reason = _cancel_body(state_dir)
        if not confirmed:
            # A run that cannot be killed would share the scratch dir with a new one, so refuse.
            print("not-started: spawn-failed")
            return 3
        reason, plan = _start_refusal(ticket, main_worktree)
        if reason is not None or plan is None:
            print("not-started: %s" % reason)
            return 3
        head = _git(ticket, ["rev-parse", "HEAD"])
        pinned = state_dir / PINNED_DIR
        if head is None or _git(ticket, ["worktree", "add", "--detach", str(pinned), head]) is None:
            _discard_pinned(ticket, pinned)
            print("not-started: spawn-failed")
            return 3
        proc: Optional[subprocess.Popen] = None
        try:
            with open(str(state_dir / RUN_LOG), "a+b") as log:
                proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "_run",
                                         "--state-dir", str(state_dir)],
                                        stdin=log, stdout=log, stderr=log, start_new_session=True)
            pid_start = check_queue._start_time(proc.pid)
            if not pid_start:
                # Without a start time the run could never be killed or confirmed, so it must not be recorded.
                _kill_new_group(proc)
                _discard_pinned(ticket, pinned)
                print("not-started: spawn-failed")
                return 3
            state: OptimisticState = {
                "version": STATE_VERSION, "status": "running", "ticket_worktree": str(ticket),
                "main_worktree": str(main_worktree), "pinned_worktree": str(pinned), "head": head,
                "tree": checks.worktree_tree(ticket) or "", "digest": run_digest(ticket, plan) or "",
                "command": plan.command, "timeout_secs": plan.timeout_secs, "pgid": proc.pid,
                "pid_start": pid_start, "started_at": time.time(),
            }
            write_atomic(state_dir / STATE_FILE, json.dumps(state, indent=2) + "\n")
        except Exception:
            if proc is not None:
                _kill_new_group(proc)
            _discard_pinned(ticket, pinned)
            print("not-started: spawn-failed")
            return 3
    print("started")
    return 0


# ---- runner ----

RUN_LOG = "run.log"
RUNNER_STATE_WAIT = 30.0
GROUP_TERM_WAIT = 5.0


def _ignore_term(signum: int, frame: Any) -> None:
    """The runner stays alive on SIGTERM so it can write its result; its children still get the signal."""
    return None


def _wait_state(state_dir: Path, pgid: int) -> Optional[OptimisticState]:
    """The state record written for this runner (its pgid is our pid), waiting briefly for start to write it."""
    deadline = time.monotonic() + RUNNER_STATE_WAIT
    while True:
        state = _read_state(state_dir)
        if state is not None and state["pgid"] == pgid:
            return state
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.1)


def _child_env(held: Mapping[str, str]) -> Dict[str, str]:
    env = dict(os.environ)
    env.update(held)
    return env


def _write_result(state_dir: Path, result: OptimisticResult) -> None:
    write_atomic(state_dir / RESULT_FILE, json.dumps(result, indent=2) + "\n")


def _stop_check(proc: subprocess.Popen) -> None:
    """Timed out: SIGTERM the group (the runner ignores it), then SIGKILL it if the check will not stop."""
    pgid = os.getpgid(0)
    try:
        os.killpg(pgid, signal.SIGTERM)
        proc.wait(timeout=GROUP_TERM_WAIT)
    except subprocess.TimeoutExpired:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass


def _run(state_dir: Path) -> int:
    """The detached runner: install under a check-queue slot, then the minimum command. Writes result.json."""
    state = _wait_state(state_dir, os.getpid())
    if state is None:
        return 3
    pinned = Path(state["pinned_worktree"])
    main_worktree = Path(state["main_worktree"])
    signal.signal(signal.SIGTERM, _ignore_term)
    install_exit = 1
    install_secs = 0.0
    check_secs = 0.0
    exit_code: Optional[int] = None
    timed_out = False
    changed_file: Optional[str] = None
    try:
        with check_queue.slot(pinned, label="optimistic-check") as held:
            started = time.monotonic()
            install = subprocess.Popen([sys.executable, "-m", "scripts.workflow.cli", "deps", "ensure",
                                        "--worktree", str(pinned), "--main-worktree", str(main_worktree)],
                                       cwd=str(REPO_ROOT), env=_child_env(held))
            check_queue.attach_child(held, install.pid)
            install_exit = install.wait()
            install_secs = time.monotonic() - started
            if install_exit not in INSTALL_OK_CODES:
                return 0
            plan = checks.plan_check_run(pinned, "minimum", main_worktree)
            # The pinned worktree has its own deps stamp, so the toolchain part of the digest is not
            # compared here; accept compares the full digest against the ticket worktree.
            if (not isinstance(plan, checks.CheckRunPlan) or plan.tree != state["tree"]
                    or plan.command != state["command"]):
                return 0
            env = checks.check_env(plan.base, plan.changed, _child_env(held))
            changed_file = env.get("CHECK_CHANGED_FILES")
            started = time.monotonic()
            check = subprocess.Popen(state["command"], shell=True, cwd=str(pinned), env=env)
            check_queue.attach_child(held, check.pid)
            try:
                exit_code = check.wait(timeout=state["timeout_secs"])
            except subprocess.TimeoutExpired:
                timed_out = True
                exit_code = None
                check_secs = time.monotonic() - started
                _write_result(state_dir, _result(exit_code, install_exit, install_secs, check_secs, timed_out))
                # _stop_check may SIGKILL this runner's own group, which skips the finally block below.
                if changed_file:
                    Path(changed_file).unlink(missing_ok=True)
                _stop_check(check)
                return 0
            check_secs = time.monotonic() - started
    finally:
        _write_result(state_dir, _result(exit_code, install_exit, install_secs, check_secs, timed_out))
        if changed_file:
            try:
                os.remove(changed_file)
            except OSError:
                pass
    return 0


def _result(exit_code: Optional[int], install_exit: int, install_secs: float, check_secs: float,
            timed_out: bool) -> OptimisticResult:
    return {"exit_code": exit_code, "install_exit": install_exit, "install_secs": install_secs,
            "check_secs": check_secs, "timed_out": timed_out}


# ---- contend ----

def contend(scratch: Path, ticket: Path, paths: List[str]) -> int:
    """Cancel a live run when a Round 4 path is a serial-only suite; print 'cancelled' or 'ok'."""
    state_dir = scratch / OPTIMISTIC_DIR
    names = {Path(path).name for path in paths}
    if not state_dir.is_dir():
        print("ok")
        return 0
    with _locked(state_dir):
        state = _read_state(state_dir)
        # A killed record with a group still alive counts as live, so the survivor is cancelled again.
        live = (state is not None and group_still_ours(state["pgid"], state["pid_start"])
                and _read_result(state_dir) is None)
        if live and names & read_serial_only(ticket):
            _cancelled, confirmed, _reason = _cancel_body(state_dir)
            print("cancelled")
            return 0 if confirmed else 1
    print("ok")
    return 0


# ---- CLI ----

def _dispatch(args: argparse.Namespace) -> int:
    if args.command == "_run":
        return _run(Path(args.state_dir))
    scratch = Path(args.scratch)
    state_dir = scratch / OPTIMISTIC_DIR
    if args.command == "start":
        return start(scratch, Path(args.worktree), Path(args.main_worktree))
    if args.command == "status":
        return status(state_dir)
    if args.command == "accept":
        return accept(state_dir)
    if args.command == "cancel":
        return cancel(state_dir)
    if args.command == "contend":
        return contend(scratch, Path(args.worktree), list(args.paths))
    return 3


def _fail_safe(command: str) -> int:
    """What a subcommand prints and returns when it hits an unexpected error: nothing is trusted or killed silently."""
    if command == "start":
        print("not-started: spawn-failed")
        return 3
    if command == "status":
        print(json.dumps({"state": "none"}))
        return 0
    if command == "accept":
        print(json.dumps({"verdict": "no-record", "reason": "error", "install_secs": None, "check_secs": None}))
        return 0
    if command == "cancel":
        print(json.dumps({"cancelled": False, "confirmed": False, "reason": "error"}))
        return 1
    if command == "contend":
        print("cancelled")
        return 1
    return 3


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="optimistic-check.py", description="Optimistic minimum check state.")
    sub = parser.add_subparsers(dest="command", required=True)
    start_parser = sub.add_parser("start")
    start_parser.add_argument("--scratch", required=True, type=Path, help="the scratch directory")
    start_parser.add_argument("--worktree", required=True, type=Path, help="the ticket worktree")
    start_parser.add_argument("--main-worktree", required=True, type=Path, help="the main worktree")
    for name in ("status", "accept", "cancel"):
        command = sub.add_parser(name)
        command.add_argument("--scratch", required=True, type=Path, help="the scratch directory")
    contend_parser = sub.add_parser("contend")
    contend_parser.add_argument("--scratch", required=True, type=Path, help="the scratch directory")
    contend_parser.add_argument("--worktree", required=True, type=Path, help="the ticket worktree")
    contend_parser.add_argument("paths", nargs="*", help="the Round 4 test paths")
    run_parser = sub.add_parser("_run")
    run_parser.add_argument("--state-dir", required=True, type=Path, help="the optimistic state directory")
    args = parser.parse_args(argv)
    scratch_arg = getattr(args, "scratch", None)
    if scratch_arg is not None:
        raw = str(scratch_arg)
        # A placeholder such as <SCRATCH_PATH> or a relative path must not create directories anywhere.
        if not Path(raw).is_absolute() or "<" in raw or ">" in raw:
            print("optimistic-check: --scratch must be an absolute path without '<' or '>': %s" % raw,
                  file=sys.stderr)
            # accept always prints its JSON verdict and exits 0, so a rejected path still gets a no-record verdict.
            return _fail_safe("accept") if args.command == "accept" else 2
    try:
        return _dispatch(args)
    except Exception as exc:  # every subcommand ends fail-safe
        print("optimistic-check: %s: %s" % (args.command, type(exc).__name__), file=sys.stderr)
        return _fail_safe(args.command)


if __name__ == "__main__":
    sys.exit(main())
