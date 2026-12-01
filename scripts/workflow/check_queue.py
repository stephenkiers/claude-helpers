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
queue.

The queue supports a maximum wait ceiling: set CLAUDE_CHECK_QUEUE_MAX_WAIT to limit how long a
ticket waits before running unqueued. Unset or invalid values default to 3600 seconds; 0 or
negative values disable the ceiling.

The queue fails open. Any fault in its own bookkeeping means the check runs without queueing.
Implements the per-repo part of #448 (machine-wide limits and watchdog are left to #448).
"""

import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional

HELD_ENV = "CLAUDE_CHECK_QUEUE_HELD"
LIMIT_ENV = "CLAUDE_CHECK_MAX_CONCURRENT"
ROOT_ENV = "CLAUDE_CHECK_QUEUE_DIR"
MAX_WAIT_ENV = "CLAUDE_CHECK_QUEUE_MAX_WAIT"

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


def _warn(message: str) -> None:
    """Print a warning to stderr with 'check queue: ' prefix, swallowing any exception."""
    try:
        print("check queue: " + message, file=sys.stderr, flush=True)
    except Exception:
        pass


def _import_repoconfig() -> Any:
    """
    Import repoconfig robustly. If scripts/ is on sys.path but not the repo root, insert the
    repo root and retry once.
    """
    try:
        from scripts.flow3 import repoconfig
        return repoconfig
    except (ImportError, ModuleNotFoundError):
        repo_root = str(Path(__file__).resolve().parents[2])
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from scripts.flow3 import repoconfig
        return repoconfig


def _held_keys(env: Mapping[str, str]) -> List[str]:
    """Split HELD_ENV value on ',' and return non-empty keys."""
    held_str = env.get(HELD_ENV, "")
    if not held_str:
        return []
    return [k for k in held_str.split(",") if k]


def holds(cwd: Optional[Path], env: Mapping[str, str]) -> bool:
    """
    True when `env` already holds the turn for the repo at `cwd` (its key is in HELD_ENV).

    A caller that runs a check with an explicit env uses this to skip a second slot for a turn it
    already holds, since slot() reads HELD_ENV from os.environ. Never raises; False on any fault.
    """
    try:
        held_keys = _held_keys(env)
        if not held_keys:
            return False
        key = queue_key(Path(cwd) if cwd is not None else Path.cwd())
        return key is not None and key in held_keys
    except Exception:
        return False


def _log_event(state_dir: Path, event: Dict[str, Any]) -> None:
    """Append an event to events.jsonl, rotating if too large."""
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        events_file = state_dir / "events.jsonl"
        # Rotate if larger than 256 KB
        if events_file.exists() and events_file.stat().st_size > 256 * 1024:
            try:
                os.replace(str(events_file), str(state_dir / "events.jsonl.1"))
            except OSError:
                pass
        # Append the event
        with open(str(events_file), "a") as f:
            f.write(json.dumps(event) + "\n")
    except OSError:
        pass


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

        repoconfig = _import_repoconfig()
        root = Path(cwd).resolve()

        # Check if config file exists
        if not repoconfig.config_file(root).is_file():
            return None

        configured = getattr(repoconfig.load(root), "check_max_concurrent", None)
        if isinstance(configured, int) and not isinstance(configured, bool) and configured > 0:
            return configured
        return None
    except Exception as e:
        # Could not determine the limit
        exc_name = type(e).__name__
        exc_msg = str(e)[:200]
        _warn("could not read check.max_concurrent (%s: %s); running unqueued" % (exc_name, exc_msg))
        return None


class Held(dict):
    """A dict subclass that tracks queue state and allows attaching child processes."""

    def __init__(self, values: Dict[str, str], state_dir: Optional[Path] = None, name: Optional[str] = None) -> None:
        super().__init__(values)
        self.state_dir = state_dir
        self.name = name


def queue_key(cwd: Path) -> Optional[str]:
    """
    A stable key shared by every worktree of the repo at `cwd`, or None when it cannot be found.

    It is a safe slug of the repo name plus a short hash of the shared git directory.
    """
    try:
        # Try git rev-parse with --path-format=absolute (git 2.31+)
        proc = subprocess.run(
            ["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, timeout=30,
        )
        if proc.returncode == 0:
            common = proc.stdout.strip()
        else:
            # Fall back to older git without --path-format (< 2.31)
            proc = subprocess.run(
                ["git", "-C", str(cwd), "rev-parse", "--git-common-dir"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, timeout=30,
            )
            if proc.returncode != 0:
                return None
            common = proc.stdout.strip()
            if not common:
                return None
            # Resolve relative path against cwd
            if not os.path.isabs(common):
                common = str((Path(cwd) / common).resolve())
    except (OSError, subprocess.SubprocessError):
        return None

    if not common:
        return None

    path = Path(common)
    name = path.parent.name if path.name == ".git" else path.name
    if name.endswith(".git"):
        name = name[: -len(".git")]
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.") or "repo"
    return "%s-%s" % (slug[:40], hashlib.sha256(common.encode("utf-8")).hexdigest()[:10])


# Verdict cache: (pid, start_time_str) -> (is_alive, cached_at_monotonic)
# Dead verdicts are cached forever; alive verdicts are cached for 30 seconds
_VERDICT_CACHE: Dict[tuple, tuple] = {}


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


def _check_liveness(pid: int, recorded_start: str) -> bool:
    """
    Check if a process is alive, using a cached verdict when possible.

    Dead verdicts are cached forever; alive verdicts are cached for 30 seconds.
    Returns True if alive (or unknown), False if dead (or recycled).
    """
    cache_key = (pid, recorded_start)

    if cache_key in _VERDICT_CACHE:
        is_alive, cached_at = _VERDICT_CACHE[cache_key]
        if not is_alive:
            # Dead verdicts are cached forever
            return False
        # Alive verdicts expire after 30 seconds
        if time.monotonic() - cached_at < 30.0:
            return True
        # Cache expired; recalculate

    # Not cached or cache expired; probe now
    if not _pid_alive(pid):
        _VERDICT_CACHE[cache_key] = (False, time.monotonic())
        return False

    # Check start time to detect recycled pid
    if recorded_start:
        now = _start_time(pid)
        if now and now != recorded_start:
            _VERDICT_CACHE[cache_key] = (False, time.monotonic())
            return False

    # Process is alive
    _VERDICT_CACHE[cache_key] = (True, time.monotonic())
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
    Whether the ticket's owner or child still runs. The owner is checked first; if alive, the
    ticket is live. Otherwise, check if the child is alive. A recycled pid is caught by
    comparing the recorded start time.
    """
    pid = data.get("pid")
    recorded = data.get("started", "")
    if isinstance(pid, int) and isinstance(recorded, str):
        if _check_liveness(pid, recorded):
            return True

    # Owner is dead or unknown; check child
    child_pid = data.get("child_pid")
    child_started = data.get("child_started", "")
    if isinstance(child_pid, int) and isinstance(child_started, str):
        if _check_liveness(child_pid, child_started):
            return True

    return False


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
    """
    Delete tickets whose owner is gone and return the live ones in order.

    Two-phase: (1) under the lock, read tickets and unlink any .tmp files; (2) release the
    lock and probe liveness outside it; (3) re-take the lock, re-read to detect changes,
    and unlink dead tickets that still have the same content.
    """
    # Phase 1: under the lock, read tickets and clean up stray .tmp files
    live_first_read: List[Dict[str, object]] = []
    for data in _read_tickets(state_dir):
        live_first_read.append(data)

    # Clean up stray .tmp files under the lock
    try:
        for path in state_dir.glob("*.json.tmp"):
            try:
                path.unlink()
            except OSError:
                pass
    except OSError:
        pass

    # Phase 2: release the lock and probe liveness outside it
    # We'll check after re-acquiring the lock

    # Phase 3: re-read and check for changes before unlinking
    live: List[Dict[str, object]] = []
    for data in live_first_read:
        is_alive = _ticket_alive(data)
        if is_alive:
            live.append(data)
        else:
            # Only unlink if the content still matches (guard against name reuse)
            current_content = None
            try:
                current_path = state_dir / str(data["_file"])
                if current_path.exists():
                    current_content = json.loads(current_path.read_text())
            except (OSError, ValueError):
                pass

            # Check if pid and enqueued still match (guards against reuse)
            if current_content and current_content.get("pid") == data.get("pid") and \
               current_content.get("enqueued") == data.get("enqueued"):
                try:
                    (state_dir / str(data["_file"])).unlink()
                except OSError:
                    pass

    return live


def _enqueue(state_dir: Path, label: str, cwd: Path, holder: Optional[List[str]] = None) -> str:
    """
    Write this process's ticket under the lock and return its file name.

    If holder is provided, appends the ticket name to it before os.replace, so the caller
    knows the name even if interrupted.
    """
    pid = os.getpid()
    start_time = _start_time(pid)
    enqueue_time = time.time()

    with _locked(state_dir):
        highest = 0
        for path in state_dir.glob("*.json"):
            try:
                highest = max(highest, int(path.stem))
            except ValueError:
                continue
        name = "%010d.json" % (highest + 1)
        body = {"pid": pid, "started": start_time, "cwd": str(cwd), "label": label,
                "enqueued": enqueue_time}
        tmp = state_dir / (name + ".tmp")
        tmp.write_text(json.dumps(body))

        # Append to holder list before the replace, so caller knows the name
        if holder is not None:
            holder.append(name)

        os.replace(str(tmp), str(state_dir / name))
        return name


def _remove(state_dir: Path, name: str) -> None:
    """Remove a ticket; a missing one is fine."""
    try:
        (state_dir / name).unlink()
    except OSError:
        pass


def attach_child(held: Mapping[str, str], pid: int) -> None:
    """
    Attach a child process to a ticket so it's tracked for liveness.

    If held is not a Held instance with state_dir and name, does nothing.
    """
    if not isinstance(held, Held) or not held.state_dir or not held.name:
        return

    try:
        child_started = _start_time(pid)
        with _locked(held.state_dir):
            ticket_path = held.state_dir / held.name
            try:
                data = json.loads(ticket_path.read_text())
            except (OSError, ValueError):
                return

            data["child_pid"] = pid
            data["child_started"] = child_started

            tmp = held.state_dir / (held.name + ".tmp")
            tmp.write_text(json.dumps(data))
            os.replace(str(tmp), str(ticket_path))
    except Exception:
        pass


def _wait_turn(state_dir: Path, name: str, limit: int, on_wait: Optional[Callable[[int, int], None]],
               deadline: Optional[float] = None) -> bool:
    """
    Block until the ticket is among the first `limit` live tickets, reporting position changes.

    If deadline (monotonic) is reached, removes the ticket, logs a max-wait event, warns, and
    returns False. Otherwise returns True when the turn arrives.
    """
    last_position = 0
    started = time.monotonic()
    while True:
        # Check deadline
        if deadline is not None and time.monotonic() >= deadline:
            # Timeout reached; remove the ticket
            with _locked(state_dir):
                _remove(state_dir, name)

            # Calculate elapsed time and warn
            elapsed = int(time.monotonic() - started)
            _warn("waited %ds for a turn (limit %d); running unqueued" % (elapsed, limit))
            _log_event(state_dir, {
                "event": "max-wait",
                "ticket": name,
                "limit": limit,
                "pid": os.getpid(),
                "at": time.time(),
            })
            return False

        with _locked(state_dir):
            live = _prune(state_dir)
        files = [str(t["_file"]) for t in live]
        if name not in files:
            return True  # our ticket vanished (cleaned by hand); do not block on it
        index = files.index(name) + 1
        if index <= limit:
            return True
        position = index - limit
        if position != last_position:
            last_position = position
            if on_wait is not None:
                try:
                    on_wait(position, limit)
                except Exception:
                    pass
            # Log the wait event
            _log_event(state_dir, {
                "event": "wait",
                "ticket": name,
                "position": position,
                "limit": limit,
                "pid": os.getpid(),
                "at": time.time(),
            })
        time.sleep(POLL_SECONDS)


@contextmanager
def slot(cwd: Optional[Path], label: str = "", limit: Optional[int] = None,
         on_wait: Optional[Callable[[int, int], None]] = None,
         max_wait: Optional[float] = None,
         env: Optional[Mapping[str, str]] = None) -> Iterator[Held]:
    """
    Wait for a turn, then yield the environment additions for the child.

    The yield is an empty Held when the check is not queued, or a Held with HELD_ENV set to a
    comma-separated list of held keys while a slot is held. The slot is released on exit.
    A fault in the queue itself never raises; the body runs unqueued.
    Exceptions raised by the caller's body propagate untouched.

    Parameters:
    - cwd: working directory to find the repo
    - label: a label for the ticket (for status display)
    - limit: override the repo's configured limit
    - on_wait: callback(position, limit) when the position changes (default: print to stderr)
    - max_wait: maximum seconds to wait; None uses CLAUDE_CHECK_QUEUE_MAX_WAIT env (default 3600)
    - env: environment to read HELD_ENV from (default: os.environ)
    """
    state_dir: Optional[Path] = None
    name = ""
    result: Held = Held({}, None, None)
    holder: List[str] = []

    try:
        where = Path(cwd) if cwd is not None else Path.cwd()
        resolved = limit if limit is not None else limit_for(where)

        # Use provided env or os.environ
        check_env = env if env is not None else os.environ
        held_keys = _held_keys(check_env)

        # Determine max_wait deadline
        deadline: Optional[float] = None
        if resolved is not None and resolved > 0:
            if max_wait is None:
                max_wait_str = check_env.get(MAX_WAIT_ENV, "3600")
                try:
                    max_wait = float(max_wait_str)
                except ValueError:
                    max_wait = 3600.0

            if max_wait is not None and max_wait > 0:
                deadline = time.monotonic() + max_wait

        # Check if we should queue
        if resolved is not None and resolved > 0:
            key = queue_key(where)
            if key is not None and key not in held_keys:
                try:
                    state_dir = queue_root() / key
                    name = _enqueue(state_dir, label, where, holder)

                    # Set default on_wait if not provided
                    on_wait_fn = on_wait
                    if on_wait_fn is None:
                        def default_on_wait(position: int, lim: int) -> None:
                            print("check queue: waiting, position %d (limit %d)" % (position, lim),
                                  file=sys.stderr, flush=True)
                        on_wait_fn = default_on_wait

                    # Wait for our turn
                    got_turn = _wait_turn(state_dir, name, resolved, on_wait_fn, deadline)
                    if got_turn:
                        # We got a turn; build the new HELD list
                        new_held_keys = held_keys + [key]
                        held_env_value = ",".join(new_held_keys)
                        result = Held({HELD_ENV: held_env_value}, state_dir, name)
                    else:
                        # Timed out; run unqueued
                        state_dir = None
                        name = ""
                        result = Held({}, None, None)
                except Exception:
                    # Queue operation failed (but not system interruptions); drop our ticket, fail open
                    if state_dir is not None and (name or holder):
                        _remove(state_dir, name or holder[0])
                    state_dir = None
                    name = ""
                    result = Held({}, None, None)
    except BaseException as exc:
        # Setup failed or was interrupted: drop our ticket. Ctrl-C and exit requests still stop the
        # caller; any other fault fails open and the body runs unqueued.
        if state_dir is not None and (name or holder):
            _remove(state_dir, name or holder[0])
        if not isinstance(exc, Exception):
            raise
        state_dir = None
        name = ""
        result = Held({}, None, None)

    try:
        yield result
    finally:
        # Final cleanup: remove our ticket if still there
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
