"""A per-repo first-in-first-out queue for check runs on one machine.

Many agent sessions run a repo's check command in different worktrees of the same repo at once.
Each check is itself parallel, so several together thrash the machine and cause timing-test
failures. This module lets at most N checks of one repo run at a time; the rest wait their turn.
Time spent waiting happens before the caller starts its own timeout clock, so it never counts
against a check's timeout.

State lives in one directory per repo. A ticket is a small JSON file named by a zero-padded
sequence number. Tickets are created, pruned and inspected only while holding an exclusive flock
on a `lock` file in that directory, and the lock is never held while sleeping or while the check
runs. A ticket whose process is gone is pruned, so a crashed waiter or runner never blocks the
queue. There is no maximum wait: the liveness check is the only staleness rule.

The queue fails open. Any fault in its own bookkeeping means the check runs without queueing.
"""

import fcntl
import hashlib
import json
import os
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional

HELD_ENV = "CLAUDE_CHECK_QUEUE_HELD"
LIMIT_ENV = "CLAUDE_CHECK_MAX_CONCURRENT"
ROOT_ENV = "CLAUDE_CHECK_QUEUE_DIR"

POLL_SECONDS = 1.0


def queue_root() -> Path:
    """The directory holding every repo's queue: $CLAUDE_CHECK_QUEUE_DIR, else beside the flow3 config home."""
    raw = os.environ.get(ROOT_ENV)
    if raw:
        return Path(raw)
    config = os.environ.get("FLOW3_CONFIG_HOME")
    if config:
        return Path(config) / "check-queue"
    return Path.home() / ".claude" / "claude-helpers" / "check-queue"


def limit_for(cwd: Path) -> Optional[int]:
    """
    The repo's concurrent-check limit, or None for no queueing. Never raises.

    The environment override wins: a positive integer is the limit, while "0", an empty string or
    anything unparseable means no limit. Otherwise the repo's flow3 config supplies
    `check_max_concurrent`.
    """
    try:
        if LIMIT_ENV in os.environ:
            raw = os.environ[LIMIT_ENV].strip()
            try:
                value = int(raw)
            except ValueError:
                return None
            return value if value > 0 else None
        from scripts.flow3 import repoconfig  # lazy: this module must stand alone at import time

        configured = getattr(repoconfig.load(Path(cwd)), "check_max_concurrent", None)
        if isinstance(configured, int) and not isinstance(configured, bool) and configured > 0:
            return configured
        return None
    except Exception:
        return None


def queue_key(cwd: Path) -> Optional[str]:
    """
    A stable key shared by every worktree of the repo at `cwd`, or None when it cannot be found.

    It is a safe slug of the repo name plus a short hash of the shared git directory.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    common = proc.stdout.strip()
    if proc.returncode != 0 or not common:
        return None
    path = Path(common)
    name = path.parent.name if path.name == ".git" else path.name
    if name.endswith(".git"):
        name = name[: -len(".git")]
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.") or "repo"
    return "%s-%s" % (slug[:40], hashlib.sha256(common.encode("utf-8")).hexdigest()[:10])


def _pid_alive(pid: int) -> bool:
    """Whether a process with this pid exists."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _start_time(pid: int) -> str:
    """The process start time as `ps` prints it, or an empty string when unavailable."""
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, universal_newlines=True, timeout=5).stdout
        return out.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _ticket_alive(data: Dict[str, object]) -> bool:
    """
    Whether the ticket's owner still runs. A recycled pid is caught by comparing the recorded start
    time when one was recorded and `ps` can still answer.
    """
    pid = data.get("pid")
    if not isinstance(pid, int) or not _pid_alive(pid):
        return False
    recorded = data.get("started")
    if isinstance(recorded, str) and recorded:
        now = _start_time(pid)
        if now and now != recorded:
            return False
    return True


@contextmanager
def _locked(state_dir: Path) -> Iterator[None]:
    """Hold the exclusive flock on the state directory's lock file."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with open(str(state_dir / "lock"), "a") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _read_tickets(state_dir: Path) -> List[Dict[str, object]]:
    """Every readable ticket in order, each with its `_file` name added. Caller holds the lock."""
    out: List[Dict[str, object]] = []
    for path in sorted(state_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            try:
                path.unlink()
            except OSError:
                pass
            continue
        data["_file"] = path.name
        out.append(data)
    return out


def _prune(state_dir: Path) -> List[Dict[str, object]]:
    """Delete tickets whose owner is gone and return the live ones in order. Caller holds the lock."""
    live: List[Dict[str, object]] = []
    for data in _read_tickets(state_dir):
        if _ticket_alive(data):
            live.append(data)
        else:
            try:
                (state_dir / str(data["_file"])).unlink()
            except OSError:
                pass
    return live


def _enqueue(state_dir: Path, label: str, cwd: Path) -> str:
    """Write this process's ticket under the lock and return its file name."""
    with _locked(state_dir):
        highest = 0
        for path in state_dir.glob("*.json"):
            try:
                highest = max(highest, int(path.stem))
            except ValueError:
                continue
        name = "%010d.json" % (highest + 1)
        pid = os.getpid()
        body = {"pid": pid, "started": _start_time(pid), "cwd": str(cwd), "label": label,
                "enqueued": time.time()}
        tmp = state_dir / (name + ".tmp")
        tmp.write_text(json.dumps(body))
        os.replace(str(tmp), str(state_dir / name))
        return name


def _remove(state_dir: Path, name: str) -> None:
    """Remove a ticket; a missing one is fine."""
    try:
        (state_dir / name).unlink()
    except OSError:
        pass


def _wait_turn(state_dir: Path, name: str, limit: int, on_wait: Optional[Callable[[int, int], None]]) -> None:
    """Block until the ticket is among the first `limit` live tickets, reporting position changes."""
    last_position = 0
    while True:
        with _locked(state_dir):
            live = _prune(state_dir)
        files = [str(t["_file"]) for t in live]
        if name not in files:
            return  # our ticket vanished (cleaned by hand); do not block on it
        index = files.index(name) + 1
        if index <= limit:
            return
        position = index - limit
        if position != last_position:
            last_position = position
            if on_wait is not None:
                try:
                    on_wait(position, limit)
                except Exception:
                    pass
        time.sleep(POLL_SECONDS)


@contextmanager
def slot(cwd: Optional[Path], label: str = "", limit: Optional[int] = None,
         on_wait: Optional[Callable[[int, int], None]] = None) -> Iterator[Dict[str, str]]:
    """
    Wait for a turn, then yield the environment additions for the child.

    The yield is `{}` when the check is not queued and `{HELD_ENV: key}` while a slot is held. The
    slot is released on exit. A fault in the queue itself never raises; the body runs unqueued.
    Exceptions raised by the caller's body propagate untouched.
    """
    state_dir: Optional[Path] = None
    name = ""
    key: Optional[str] = None
    try:
        where = Path(cwd) if cwd is not None else Path.cwd()
        resolved = limit if limit is not None else limit_for(where)
        if resolved is not None and resolved > 0:
            key = queue_key(where)
            if key is not None and os.environ.get(HELD_ENV) != key:
                state_dir = queue_root() / key
                name = _enqueue(state_dir, label, where)
                _wait_turn(state_dir, name, resolved, on_wait)
            else:
                key = None
    except BaseException as exc:
        if state_dir is not None and name:
            _remove(state_dir, name)
        if not isinstance(exc, Exception):
            raise  # Ctrl-C and exit requests still stop the caller
        state_dir, name, key = None, "", None
    try:
        yield ({HELD_ENV: key} if (key is not None and state_dir is not None) else {})
    finally:
        if state_dir is not None and name:
            _remove(state_dir, name)


def status(cwd: Optional[Path] = None) -> Dict[str, Dict[str, List[Dict[str, object]]]]:
    """
    The live tickets per repo key as `{key: {"running": [...], "waiting": [...]}}`.

    With a `cwd` only that repo's key is reported; with None every key is. Running versus waiting
    is decided by order alone, using the limit from `limit_for` (a limit of None counts everything
    as running). Never raises.
    """
    result: Dict[str, Dict[str, List[Dict[str, object]]]] = {}
    try:
        root = queue_root()
        if cwd is not None:
            key = queue_key(Path(cwd))
            keys = [key] if key else []
            limit = limit_for(Path(cwd))
        else:
            keys = sorted(p.name for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
            limit = None
        for key in keys:
            state_dir = root / key
            if not state_dir.is_dir():
                continue
            with _locked(state_dir):
                live = _prune(state_dir)
            if not live:
                continue
            for t in live:
                t["key"] = key
            cut = limit if limit is not None else len(live)
            result[key] = {"running": live[:cut], "waiting": live[cut:]}
    except Exception:
        pass
    return result
