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
import inspect
import json
import os
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Literal, Mapping, NamedTuple, Optional, Sequence, Tuple, Union

from . import fsutil
from . import repo_identity

HELD_ENV = "CLAUDE_CHECK_QUEUE_HELD"
LIMIT_ENV = "CLAUDE_CHECK_MAX_CONCURRENT"
SHORT_LIMIT_ENV = "CLAUDE_CHECK_MAX_CONCURRENT_SHORT"
ROOT_ENV = "CLAUDE_CHECK_QUEUE_DIR"
MAX_WAIT_ENV = "CLAUDE_CHECK_QUEUE_MAX_WAIT"

POLL_SECONDS = 1.0
DEFAULT_LIMIT = 1
DEFAULT_SHORT_LIMIT = 2

# Lanes: each is its own queue for the repo (its own state directory and limit), so a short check (a static
# check, a ticket's own spec tests) never waits behind a suite run, and the reverse. "main" is the queue every
# caller used before lanes existed; its state directory is the repo's key, unchanged.
LANE_MAIN = "main"
LANE_SHORT = "short"
LANES = (LANE_MAIN, LANE_SHORT)
_LANE_SUFFIX = ".short"


def lane_key(key: str, lane: str) -> str:
    """The queue key (state directory name) of `lane` for the repo key `key`. An unknown lane is the main lane."""
    return key + _LANE_SUFFIX if lane == LANE_SHORT else key


def lane_of_key(key: str) -> str:
    """The lane a queue key belongs to: 'short' for a short-lane key, else 'main'."""
    return LANE_SHORT if key.endswith(_LANE_SUFFIX) else LANE_MAIN

# Ticket priorities: a higher priority is granted before an older waiter of lower priority. PRIORITY_LOW is for
# background work (the periodic mutation run), which waits behind every normal and gate waiter.
PRIORITY_LOW: int = -1
PRIORITY_NORMAL: int = 0
PRIORITY_GATE: int = 1
PRIORITY_NAMES: Dict[str, int] = {'low': PRIORITY_LOW, 'normal': PRIORITY_NORMAL, 'gate': PRIORITY_GATE}
_PRIORITIES = (PRIORITY_LOW, PRIORITY_NORMAL, PRIORITY_GATE)


def priority_from_name(name: str) -> int:
    """The priority number for a name ('low', 'normal' or 'gate'); ValueError on any other name."""
    if name not in PRIORITY_NAMES:
        raise ValueError("unknown priority %r; expected one of: %s"
                         % (name, ", ".join(sorted(PRIORITY_NAMES))))
    return PRIORITY_NAMES[name]


LimitSource = Literal["env", "flow.yaml", "repo-file", "default", "override"]


class ResolvedLimit(NamedTuple):
    value: int
    # 'env' | 'flow.yaml' | 'repo-file' | 'default' | 'override' (an explicit caller or --max limit)
    source: LimitSource


class Ahead(NamedTuple):
    """A ticket queued ahead of a waiter, for the wait message: its label and worktree."""
    label: str
    cwd: str


# The wait-state key: (position, tickets ahead). A waiter passes the last key it reported back in.
WaitKey = Tuple[int, Tuple[Ahead, ...]]
# on_wait takes (position, limit), or (position, limit, ahead) when it wants the Ahead list.
OnWait = Union[Callable[[int, int], None], Callable[[int, int, Sequence[Ahead]], None]]


def queue_root() -> Path:
    """The directory holding every repo's queue: $CLAUDE_CHECK_QUEUE_DIR, else under the config home."""
    raw = os.environ.get(ROOT_ENV)
    if raw:
        return Path(raw)
    return repo_identity.config_home() / "check-queue"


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
    True when `env` already holds a turn for the repo at `cwd` in either lane (its key is in HELD_ENV).

    A caller that runs a check with an explicit env uses this to skip a second slot for a turn it
    already holds, since slot() reads HELD_ENV from os.environ. Never raises; False on any fault.
    """
    try:
        held_keys = _held_keys(env)
        if not held_keys:
            return False
        key = queue_key(Path(cwd) if cwd is not None else Path.cwd())
        return key is not None and any(lane_key(key, lane) in held_keys for lane in LANES)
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
        # Append the event, with the lane of the queue it belongs to
        with open(str(events_file), "a") as f:
            f.write(json.dumps({**event, "lane": lane_of_key(state_dir.name)}) + "\n")
    except OSError:
        pass


def _repo_root(cwd: Path) -> Path:
    """The git toplevel of `cwd`, or `cwd` itself when git cannot say."""
    try:
        proc = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True,
                              timeout=30)
        top = proc.stdout.strip()
        if proc.returncode == 0 and top:
            return Path(top)
    except (OSError, subprocess.SubprocessError):
        pass
    return Path(cwd)


def repo_limit_file(cwd: Path) -> Optional[Path]:
    """
    The per-repo limit file `<config_home>/<owner>.<name>.repo.json` for the repo at `cwd`, or None
    when the repo has no origin remote (or anything fails). Never creates anything.
    """
    try:
        key = repo_identity.repo_key(_repo_root(Path(cwd)), strict=True)
        if key is None:
            return None
        return repo_identity.config_home() / ("%s.repo.json" % key)
    except Exception:
        return None


def read_repo_limit(cwd: Path) -> Optional[int]:
    """
    The per-repo `check.max_concurrent` (0 allowed), or None when there is no file, no key, or a
    faulty file. A faulty file warns on each read of it and is skipped. Never raises.
    """
    try:
        path = repo_limit_file(cwd)
        if path is None or not path.is_file():
            return None
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError) as e:
            _warn("ignoring %s: unreadable (%s); using the next source" % (path, str(e)[:200]))
            return None
        if not isinstance(data, dict):
            _warn("ignoring %s: not a JSON object; using the next source" % path)
            return None
        check = data.get("check")
        if check is None:
            return None
        if not isinstance(check, dict):
            _warn("ignoring %s: 'check' is not an object; using the next source" % path)
            return None
        if "max_concurrent" not in check:
            return None
        value = check["max_concurrent"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            _warn("ignoring %s: check.max_concurrent=%r is not an integer >= 0; using the next source"
                  % (path, value))
            return None
        return value
    except Exception:
        return None


def write_repo_limit(cwd: Path, value: int) -> Path:
    """
    Write `check.max_concurrent` into the repo's per-repo file, keeping other keys, and return its path.
    Raises ValueError for a bad value, a repo with no origin remote, an existing file that cannot be
    read or is not a JSON object (that file is left untouched), or a write that fails with an OSError.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("limit must be an integer")
    if value < 0:
        raise ValueError("limit must be >= 0")
    path = repo_limit_file(cwd)
    if path is None:
        raise ValueError("no origin remote: cannot name a per-repo limit file; add an origin remote, or set "
                         "check.max_concurrent in .claude/flow.yaml or CLAUDE_CHECK_MAX_CONCURRENT")

    data: Dict[str, Any] = {}
    if path.exists():
        try:
            text = path.read_text()
        except (OSError, UnicodeDecodeError) as e:
            raise ValueError("cannot read %s (%s); left untouched" % (path, e))
        try:
            loaded = json.loads(text)
        except ValueError as e:
            raise ValueError("%s is not valid JSON (%s); left untouched" % (path, e))
        if not isinstance(loaded, dict):
            raise ValueError("%s is not a JSON object; left untouched" % path)
        data = loaded
    if "check" not in data:
        data["check"] = {}
    if not isinstance(data["check"], dict):
        raise ValueError("%s: 'check' is not an object; left untouched" % path)
    data["check"]["max_concurrent"] = value

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fsutil.atomic_write_text(path, json.dumps(data, indent=2) + "\n")
    except OSError as e:
        raise ValueError("cannot write %s (%s)" % (path, e))
    return path


def _limit_from_env() -> Optional[int]:
    """CLAUDE_CHECK_MAX_CONCURRENT as an integer >= 0, or None when unset or faulty (faulty warns)."""
    if LIMIT_ENV not in os.environ:
        return None
    raw = os.environ[LIMIT_ENV]
    try:
        value = int(raw.strip())
    except ValueError:
        value = -1
    if value < 0:
        _warn("ignoring %s=%r: not an integer >= 0; using the next source" % (LIMIT_ENV, raw))
        return None
    return value


def _limit_from_flow_yaml(root: Path, field: str = "check_max_concurrent") -> Optional[int]:
    """flow.yaml's `field` (check.max_concurrent) at the repo root `root` when it is a positive int, else None (a load fault warns)."""
    try:
        repoconfig = _import_repoconfig()
        if not repoconfig.config_file(root).is_file():
            return None
        configured = getattr(repoconfig.load(root), field, None)
    except Exception as e:
        _warn("could not read flow.yaml %s (%s: %s); using the next source"
              % (field.replace("check_", "check.", 1), type(e).__name__, str(e)[:200]))
        return None
    if isinstance(configured, int) and not isinstance(configured, bool) and configured > 0:
        return configured
    return None


def _limit_from_repo_file(root: Path) -> Optional[int]:
    """The per-repo file's check.max_concurrent for the repo at `root`, or None."""
    return read_repo_limit(root)


def resolve_limit(cwd: Path) -> ResolvedLimit:
    """
    The concurrent-check limit for the repo at `cwd` and where it came from. Sources in order: env,
    flow.yaml, per-repo file; the first valid value wins, else DEFAULT_LIMIT. Both file sources are
    looked up at the git toplevel of `cwd`, so a subdirectory resolves the same as the repo root. Never raises.
    """
    try:
        value = _limit_from_env()
        if value is not None:
            return ResolvedLimit(value, "env")
        root = _repo_root(Path(cwd))
        value = _limit_from_flow_yaml(root)
        if value is not None:
            return ResolvedLimit(value, "flow.yaml")
        value = _limit_from_repo_file(root)
        if value is not None:
            return ResolvedLimit(value, "repo-file")
        return ResolvedLimit(DEFAULT_LIMIT, "default")
    except Exception as e:
        _warn("could not resolve check limit (%s: %s); using default %d"
              % (type(e).__name__, str(e)[:200], DEFAULT_LIMIT))
        return ResolvedLimit(DEFAULT_LIMIT, "default")


def _short_limit_from_env() -> Optional[int]:
    """CLAUDE_CHECK_MAX_CONCURRENT_SHORT as an integer >= 1, or None when unset or faulty (faulty warns)."""
    raw = os.environ.get(SHORT_LIMIT_ENV)
    if raw is None:
        return None
    try:
        value = int(raw.strip())
    except ValueError:
        value = 0
    if value < 1:
        _warn("ignoring %s=%r: not an integer >= 1; using the next source" % (SHORT_LIMIT_ENV, raw))
        return None
    return value


def resolve_lane_limit(cwd: Path, lane: str = LANE_MAIN) -> ResolvedLimit:
    """
    The concurrent-check limit of `lane` for the repo at `cwd`. The main lane is resolve_limit. The short
    lane is unqueued (0) when the main limit is 0 (the repo opted out of queueing); otherwise its sources in
    order are CLAUDE_CHECK_MAX_CONCURRENT_SHORT, flow.yaml's check.max_concurrent_short, then
    DEFAULT_SHORT_LIMIT. Never raises.
    """
    main = resolve_limit(cwd)
    if lane != LANE_SHORT or main.value <= 0:
        return main
    try:
        value = _short_limit_from_env()
        if value is not None:
            return ResolvedLimit(value, "env")
        value = _limit_from_flow_yaml(_repo_root(Path(cwd)), "check_max_concurrent_short")
        if value is not None:
            return ResolvedLimit(value, "flow.yaml")
    except Exception as e:
        _warn("could not resolve short-lane limit (%s: %s); using default %d"
              % (type(e).__name__, str(e)[:200], DEFAULT_SHORT_LIMIT))
    return ResolvedLimit(DEFAULT_SHORT_LIMIT, "default")


def limit_for(cwd: Path) -> Optional[int]:
    """
    Compatibility/test helper equal to `resolve_limit(cwd).value`, or None when that value is 0 (no
    queueing). New callers should use resolve_limit, which also reports the source. Never raises.
    """
    v = resolve_limit(cwd).value
    return v if v > 0 else None


class Held(dict):
    """A dict subclass that tracks queue state and allows attaching child processes."""

    def __init__(self, values: Dict[str, str], state_dir: Optional[Path] = None, name: Optional[str] = None,
                 enqueued: Optional[float] = None) -> None:
        super().__init__(values)
        self.state_dir = state_dir
        self.name = name
        self.enqueued = enqueued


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


def _ticket_priority(t: Dict[str, object]) -> int:
    """The ticket's priority; a missing or invalid value on disk reads as PRIORITY_NORMAL."""
    value = t.get("priority")
    if isinstance(value, int) and not isinstance(value, bool) and value in _PRIORITIES:
        return value
    return PRIORITY_NORMAL


def _num_field(t: Dict[str, object], name: str) -> Optional[float]:
    """A finite int or float field of the ticket (never a bool), else None."""
    value = t.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value == value and abs(value) != float("inf") else None


def _ticket_band(t: Dict[str, object]) -> int:
    """The band a ticket is ordered by: its `band` field when it is an int, else its priority."""
    value = t.get("band")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return _ticket_priority(t)


def band_of(t: Dict[str, object]) -> int:
    """The band a ticket is ordered by (public form of the grant-order band): `band`, else its priority."""
    return _ticket_band(t)


def _ticket_order(t: Dict[str, object]) -> float:
    """The ticket's `order` field when it has one, else the sequence number in its file name (0 when it has none)."""
    explicit = _num_field(t, "order")
    if explicit is not None:
        return explicit
    try:
        return float(int(Path(str(t.get("_file", ""))).stem))
    except ValueError:
        return 0.0


def _order_key(t: Dict[str, object]) -> Tuple[int, float, str]:
    """The grant-order sort key: band (high first), order, then file name to break a tie."""
    return (-_ticket_band(t), _ticket_order(t), str(t.get("_file", "")))


def is_running(tickets: List[Dict[str, object]], index: int, fallback_limit: int = DEFAULT_LIMIT) -> bool:
    """
    Whether the ticket at 0-based `index` in the file-ordered `tickets` holds a slot.

    A granted ticket ('granted' set) always runs. A ticket with no 'priority' is a legacy ticket
    written before grants: it runs when it is among the first N by file name, N being its recorded
    limit (a missing or non-int limit means `fallback_limit`: the limit the waiter was given (its --max
    override, or else the repo's resolved limit); status() uses the repo's resolved limit, so a waiter
    with an override may size legacy no-limit tickets differently; a limit <= 0 means unqueued, so it runs).
    LEGACY FALLBACK, temporary: remove it once old tickets are gone. Accepted: this legacy first-N
    fallback is temporary, see https://github.com/stephenkiers/claude-helpers/issues/626. It is removed
    once no ticket without a 'granted' or 'priority' field can exist, because tickets written before
    grants have drained.
    Any other ticket is waiting until it is granted.
    """
    t = tickets[index]
    if "granted" in t:
        return True
    if "priority" in t:
        return False
    recorded = t.get("limit")
    limit = recorded if isinstance(recorded, int) and not isinstance(recorded, bool) else fallback_limit
    return limit <= 0 or index < limit


def grant_order(tickets: List[Dict[str, object]], fallback_limit: int = DEFAULT_LIMIT) -> List[Dict[str, object]]:
    """The ungranted, non-running tickets, in the order they will be granted: by band (high first), then order.

    A ticket's band is its `band` field when it has one, else its priority; its order is its `order` field
    when it has one, else its file's sequence number. A ticket with neither field sorts by priority, then
    file name, exactly as before `move` existed.

    `fallback_limit` is passed to is_running for legacy tickets with no recorded limit."""
    waiting = [t for i, t in enumerate(tickets)
               if "granted" not in t and not is_running(tickets, i, fallback_limit)]
    return sorted(waiting, key=_order_key)


def next_to_grant(tickets: List[Dict[str, object]], limit: int,
                  fallback_limit: int = DEFAULT_LIMIT) -> Optional[str]:
    """The file name of the ticket to grant next, or None when the running count has reached `limit` or nobody waits.

    `fallback_limit` sizes legacy tickets with no recorded limit, as in is_running and grant_order."""
    running = sum(1 for i in range(len(tickets)) if is_running(tickets, i, fallback_limit))
    order = grant_order(tickets, fallback_limit)
    if not order:
        return None
    head = order[0]
    recorded = head.get("limit")
    bound = recorded if isinstance(recorded, int) and not isinstance(recorded, bool) and recorded > 0 else limit
    if running >= bound:
        return None
    return str(head["_file"])


class MoveResult(NamedTuple):
    """The outcome of `move`: ok with the new 1-based waiting position, or a refusal `reason`."""
    ok: bool
    position: Optional[int] = None
    from_position: Optional[int] = None
    crossed_band: bool = False
    # 'gone' | 'running' | 'legacy' when not ok
    reason: str = ""


MOVE_TARGETS = ("front", "up", "down")
MOVE_REASONS = {"gone": "no longer waiting (the check finished or was replaced)",
                "running": "already running",
                "legacy": "an old-format ticket cannot be moved"}


def move(key: str, ticket: str, enqueued: object, to: str,
         fallback_limit: int = DEFAULT_LIMIT) -> MoveResult:
    """
    Move the waiting ticket file `ticket` of queue `key` to the front, or one place up or down the grant order.

    Everything runs under the queue lock, on a fresh read. The ticket must still exist with the same
    `enqueued` time (a file name can still be reused, see _enqueue_ticket), must not be granted ('running'), and must
    have a 'priority' field (a legacy ticket is refused). A move crosses bands freely: the ticket takes the
    `band` of the neighbour it passes and an `order` between its new neighbours. Only `band` and `order`
    are written (atomically); `granted`, `pid`, `limit` and `priority` are never touched and no ticket is
    removed. A move that changes nothing (already first or last) succeeds without a write or an event.
    A `moved` event records the from and to positions. Raises ValueError for a bad `to` or ticket name.
    """
    if to not in MOVE_TARGETS:
        raise ValueError("to must be one of: %s" % ", ".join(MOVE_TARGETS))
    if not re.fullmatch(r"[0-9]{1,20}\.json", str(ticket)):
        raise ValueError("bad ticket name: %r" % (ticket,))
    state_dir = queue_root() / key
    if not re.fullmatch(r"[A-Za-z0-9._-]+", str(key)) or str(key).startswith("."):
        raise ValueError("bad queue key: %r" % (key,))
    with _locked(state_dir):
        tickets = _read_tickets(state_dir)
        target = next((t for t in tickets if t["_file"] == ticket), None)
        if target is None or target.get("enqueued") != enqueued:
            return MoveResult(False, reason="gone")
        if "granted" in target:
            return MoveResult(False, reason="running")
        if "priority" not in target:
            return MoveResult(False, reason="legacy")
        line = grant_order(tickets, fallback_limit)
        names = [str(t["_file"]) for t in line]
        if ticket not in names:
            return MoveResult(False, reason="running")
        old = names.index(ticket)
        new = {"front": 0, "up": max(0, old - 1), "down": min(len(line) - 1, old + 1)}[to]
        if new == old:
            return MoveResult(True, position=old + 1, from_position=old + 1)
        rest = [t for t in line if t["_file"] != ticket]
        prev = rest[new - 1] if new > 0 else None
        nxt = rest[new] if new < len(rest) else None
        passed = rest[new] if new < old else rest[new - 1]  # the neighbour it moved past
        band = _ticket_band(passed)
        in_band_prev = prev is not None and _ticket_band(prev) == band
        in_band_next = nxt is not None and _ticket_band(nxt) == band
        if in_band_prev and in_band_next:
            assert prev is not None and nxt is not None
            order = (_ticket_order(prev) + _ticket_order(nxt)) / 2.0
        elif in_band_next:
            assert nxt is not None
            order = _ticket_order(nxt) - 1.0
        else:
            assert prev is not None
            order = _ticket_order(prev) + 1.0
        crossed = band != _ticket_band(target)
        path = state_dir / ticket
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            return MoveResult(False, reason="gone")
        if not isinstance(data, dict) or "granted" in data:
            return MoveResult(False, reason="gone" if not isinstance(data, dict) else "running")
        data["band"] = band
        data["order"] = order
        tmp = state_dir / (ticket + ".tmp")
        tmp.write_text(json.dumps(data))
        os.replace(str(tmp), str(path))
        _log_event(state_dir, {"event": "moved", "ticket": ticket, "label": str(data.get("label") or ""),
                               "to": to, "from_position": old + 1, "position": new + 1,
                               "crossed_band": crossed, "at": time.time()})
        return MoveResult(True, position=new + 1, from_position=old + 1, crossed_band=crossed)


class LimitState(NamedTuple):
    """The concurrency limit of a repo and whether `write_repo_limit` could change it."""
    value: int
    source: LimitSource
    editable: bool
    # why it is read-only, '' when editable
    reason: str


def limit_state(cwd: Path) -> LimitState:
    """The repo's resolved limit, and whether setting the per-repo file would take effect. Never raises."""
    resolved = resolve_limit(cwd)
    if resolved.source == "env":
        return LimitState(resolved.value, resolved.source, False,
                          "set by the %s environment variable" % LIMIT_ENV)
    if resolved.source == "flow.yaml":
        return LimitState(resolved.value, resolved.source, False, "set by check.max_concurrent in flow.yaml")
    if repo_limit_file(cwd) is None:
        return LimitState(resolved.value, resolved.source, False,
                          "this repo has no origin remote, so it has no per-repo limit file")
    return LimitState(resolved.value, resolved.source, True, "")


def max_wait_ceiling() -> Optional[float]:
    """The wait ceiling in seconds from the environment (default 3600), or None when it is disabled."""
    try:
        value = float(os.environ.get(MAX_WAIT_ENV, "3600"))
    except ValueError:
        value = 3600.0
    return value if value > 0 else None


def typical_run_secs(key: str, sample: int = 20) -> Optional[float]:
    """The median run time of the last `sample` finished checks of queue `key` (from its `done` events), or None."""
    try:
        lines = (queue_root() / key / "events.jsonl").read_text().splitlines()[-400:]
    except (OSError, UnicodeDecodeError):
        return None
    secs: List[float] = []
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("event") == "done":
            value = ev.get("ran_secs")
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                secs.append(float(value))
    secs = secs[-sample:]
    if not secs:
        return None
    secs.sort()
    mid = len(secs) // 2
    return secs[mid] if len(secs) % 2 else (secs[mid - 1] + secs[mid]) / 2.0


def _ahead_of(t: Dict[str, object]) -> Ahead:
    return Ahead(str(t.get("label") or ""), str(t.get("cwd") or ""))


def tickets_ahead(tickets: List[Dict[str, object]], name: str,
                  fallback_limit: int = DEFAULT_LIMIT) -> List[Ahead]:
    """
    The tickets queued ahead of `name`: every running ticket (file order), then the waiters that
    come before it in grant order. A name that is not waiting has no waiters ahead of it.

    The order is running tickets first, then waiters, so the LAST element is the ticket directly
    ahead of `name`; use nearest_ahead rather than indexing. `fallback_limit` sizes legacy tickets
    with no recorded limit, as in is_running.
    """
    out: List[Ahead] = []
    for i, t in enumerate(tickets):
        if str(t.get("_file")) != name and is_running(tickets, i, fallback_limit):
            out.append(_ahead_of(t))
    order = grant_order(tickets, fallback_limit)
    names = [str(t.get("_file")) for t in order]
    if name in names:
        out.extend(_ahead_of(t) for t in order[:names.index(name)])
    return out


def nearest_ahead(ahead: Sequence[Ahead]) -> Optional[Ahead]:
    """The ticket directly ahead of a waiter (the last element of tickets_ahead), or None when nothing is ahead."""
    return ahead[-1] if ahead else None


def behind_text(ahead: Sequence[Ahead]) -> str:
    """', behind <label> in <worktree>' naming the ticket directly ahead, or '' when nothing is ahead."""
    nearest = nearest_ahead(ahead)
    if nearest is None:
        return ""
    return ", behind %s in %s" % (nearest.label, Path(nearest.cwd).name)


def _prune(state_dir: Path) -> List[Dict[str, object]]:
    """
    Delete tickets whose owner is gone and return the live ones in order.

    Takes the lock itself, in two short sections, so the `ps` liveness probes run with the lock
    released (callers must not hold it): (1) under the lock, read tickets and sweep stray
    `.json.tmp` files; (2) without the lock, probe each ticket's owner and child; (3) under the
    lock again, unlink each dead ticket only if its file still holds the same pid and enqueue time.
    """
    with _locked(state_dir):
        first_read = _read_tickets(state_dir)
        try:
            for path in state_dir.glob("*.json.tmp"):
                try:
                    path.unlink()
                except OSError:
                    pass
        except OSError:
            pass

    live: List[Dict[str, object]] = []
    dead: List[Dict[str, object]] = []
    for data in first_read:
        (live if _ticket_alive(data) else dead).append(data)

    if dead:
        with _locked(state_dir):
            for data in dead:
                current_path = state_dir / str(data["_file"])
                try:
                    current = json.loads(current_path.read_text())
                except (OSError, ValueError):
                    continue
                if isinstance(current, dict) and current.get("pid") == data.get("pid") and \
                   current.get("enqueued") == data.get("enqueued"):
                    try:
                        current_path.unlink()
                    except OSError:
                        pass
    return live


def _enqueue(state_dir: Path, label: str, cwd: Path, limit: int, limit_source: LimitSource,
             holder: Optional[List[str]] = None, priority: int = PRIORITY_NORMAL) -> str:
    """Write this process's ticket and return its file name (see _enqueue_ticket)."""
    return _enqueue_ticket(state_dir, label, cwd, limit, limit_source, holder, priority)[0]


def _enqueue_ticket(state_dir: Path, label: str, cwd: Path, limit: int, limit_source: LimitSource,
                    holder: Optional[List[str]] = None, priority: int = PRIORITY_NORMAL) -> Tuple[str, float]:
    """
    Write this process's ticket under the lock and return its file name and the 'enqueued' value written.

    The ticket records the limit this waiter resolved ('limit'), where it came from
    ('limit_source'), its 'priority' and its 'lane' (read from the state directory's name). A waiter keeps that snapshot for its whole wait.
    The ticket gets a 'granted' timestamp later, when it is granted a slot.

    Earlier moves can leave a waiter of the same band with an `order` above the new sequence number;
    the new ticket then takes an order just above the last one, so there is no tie.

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
        # Monotonic: do not reissue a number, even after the queue drains. The last issued number is
        # kept in the 'seq' file (no .json suffix, so tickets are not read from it). A name can still
        # be reused if that file is lost or an older copy of this module enqueues, so callers keep
        # checking ownership.
        seq_path = state_dir / "seq"
        try:
            last_issued = int(seq_path.read_text().strip())
        except (OSError, ValueError):
            last_issued = 0
        number = max(highest, last_issued) + 1
        name = "%010d.json" % number
        body = {"pid": pid, "started": start_time, "cwd": str(cwd), "label": label,
                "enqueued": enqueue_time, "limit": limit, "limit_source": limit_source,
                "priority": priority, "lane": lane_of_key(state_dir.name)}
        last = max((_ticket_order(t) for t in _read_tickets(state_dir)
                    if "granted" not in t and _ticket_band(t) == priority), default=0.0)
        if last >= highest + 1:
            body["order"] = last + 1.0
        tmp = state_dir / (name + ".tmp")
        tmp.write_text(json.dumps(body))

        # Append to holder list before the replace, so caller knows the name
        if holder is not None:
            holder.append(name)

        seq_tmp = state_dir / "seq.tmp"
        seq_tmp.write_text(str(number))
        os.replace(str(seq_tmp), str(seq_path))
        os.replace(str(tmp), str(state_dir / name))
        return name, enqueue_time


def _owns(state_dir: Path, name: str, enqueued: Optional[float]) -> bool:
    """
    Whether the ticket file `name` is this process's ticket: its pid is ours and, when `enqueued` is
    given, its enqueue time matches. False when it is missing or unreadable. Does not take the lock.
    """
    try:
        data = json.loads((state_dir / name).read_text())
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or data.get("pid") != os.getpid():
        return False
    return enqueued is None or data.get("enqueued") == enqueued


def _remove_own(state_dir: Path, name: str, enqueued: Optional[float]) -> bool:
    """
    Remove the ticket `name` under the lock only when it is still ours (see _owns); True when removed.

    Best-effort and never raises: a queue fault (lock, unlink) returns False. A leftover ticket is
    pruned once its owner exits, so a failed removal does not need to be reported to the caller.
    """
    try:
        with _locked(state_dir):
            if not _owns(state_dir, name, enqueued):
                return False
            try:
                (state_dir / name).unlink()
            except OSError:
                return False
            return True
    except OSError:
        return False


def _log_done(state_dir: Path, name: str) -> None:
    """Log a `done` event with how long the check ran (granted to now), for typical_run_secs. Never raises."""
    try:
        data = json.loads((state_dir / name).read_text())
        granted = data.get("granted") if isinstance(data, dict) else None
        if isinstance(granted, (int, float)) and not isinstance(granted, bool):
            _log_event(state_dir, {"event": "done", "ticket": name, "ran_secs": round(time.time() - granted, 1)})
    except Exception:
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
            # A vanished ticket's name may have been reused by another process's ticket: write only our own.
            if not _owns(held.state_dir, held.name, held.enqueued):
                return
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


def _wants_ahead(fn: Callable[..., None]) -> bool:
    """
    Whether on_wait takes the Ahead list as a third argument: True when it has *args or at least
    three positional parameters; False when inspect.signature cannot read it. Called once per wait.
    """
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return False
    positional = 0
    for p in params:
        if p.kind == p.VAR_POSITIONAL:
            return True
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD):
            positional += 1
    return positional >= 3


def _grant_self(state_dir: Path, name: str, limit: int, deadline_passed: bool,
                enqueued: Optional[float] = None) -> str:
    """
    Decide this ticket's fate under one locked section, from a fresh re-read of the tickets.

    Returns 'vanished' when the ticket is gone, or when the file under `name` is not ours (its pid
    or enqueue time differ: the name was reused); 'granted' when it is running (already granted, or
    legacy first-N) or when next_to_grant picks it, in which case 'granted' is written to the ticket;
    'timeout' when it is not granted and the deadline has passed (the ticket is removed); else 'wait'.
    Only the waiter grants its own ticket, and a granted ticket is never removed as timed out.
    """
    with _locked(state_dir):
        tickets = _read_tickets(state_dir)
        index = next((i for i, t in enumerate(tickets) if t["_file"] == name), None)
        if index is None:
            return "vanished"
        # Check ownership inline (not _owns: it takes the lock again). A reused name is not ours.
        owner = tickets[index]
        if owner.get("pid") != os.getpid() or (enqueued is not None and owner.get("enqueued") != enqueued):
            return "vanished"
        if is_running(tickets, index, limit):
            return "granted"
        if next_to_grant(tickets, limit, fallback_limit=limit) == name:
            ticket_path = state_dir / name
            try:
                data = json.loads(ticket_path.read_text())
            except (OSError, ValueError):
                return "vanished"
            if not isinstance(data, dict):
                return "vanished"
            data["granted"] = time.time()
            tmp = state_dir / (name + ".tmp")
            tmp.write_text(json.dumps(data))
            os.replace(str(tmp), str(ticket_path))
            return "granted"
        if deadline_passed:
            # Still under the lock and ownership is confirmed above: unlink our own ticket only.
            try:
                (state_dir / name).unlink()
            except OSError:
                pass
            return "timeout"
        return "wait"


def _report_wait(state_dir: Path, name: str, limit: int, on_wait: Optional[OnWait],
                 wants_ahead: bool, last_key: Optional[WaitKey],
                 enqueued: Optional[float] = None) -> WaitKey:
    """
    Report this waiter's position and who is ahead, when either changed since `last_key`.

    Reads the position under the lock, calls on_wait (with the Ahead list when wants_ahead) and logs
    a 'wait' event whose 'ahead' is the ticket directly ahead. When the file under `name` is not this
    process's ticket (a reused name), nothing is reported. Returns the key reported now, to be
    passed back as `last_key` on the next pass.
    """
    with _locked(state_dir):
        tickets = _read_tickets(state_dir)
        owned = any(t.get("_file") == name and t.get("pid") == os.getpid() and
                    (enqueued is None or t.get("enqueued") == enqueued) for t in tickets)
        if not owned:
            return (0, ())
        ahead = tickets_ahead(tickets, name, limit)
        names = [str(t.get("_file")) for t in grant_order(tickets, limit)]
        position = 1 + names.index(name) if name in names else 1
    key = (position, tuple(ahead))
    if key == last_key:
        return key
    if on_wait is not None:
        # Typed Any: mypy cannot tie the wants_ahead flag to which OnWait signature is in use.
        callback: Any = on_wait
        try:
            if wants_ahead:
                callback(position, limit, ahead)
            else:
                callback(position, limit)
        except Exception as exc:
            try:
                _log_event(state_dir, {"event": "on-wait-error", "ticket": name, "error": repr(exc)})
            except Exception:
                pass
    nearest = nearest_ahead(ahead)
    _log_event(state_dir, {
        "event": "wait",
        "ticket": name,
        "position": position,
        "limit": limit,
        "ahead": {"label": nearest.label, "cwd": nearest.cwd} if nearest is not None else None,
        "pid": os.getpid(),
        "at": time.time(),
    })
    return key


def _wait_turn(state_dir: Path, name: str, limit: int, on_wait: Optional[OnWait],
               deadline: Optional[float] = None, wants_ahead: bool = False,
               enqueued: Optional[float] = None) -> bool:
    """
    Block until this ticket is granted a slot, reporting position changes.

    Each pass prunes dead tickets (unlocked, for liveness), then calls _grant_self, which grants
    this ticket only when it is first in line and a slot is free. If the deadline (monotonic) has
    passed and the ticket is still not granted, it is removed, a max-wait event is logged, a warning
    is printed, and False is returned. A vanished ticket logs a 'vanished' event and returns True
    (fail open). Returns True once the ticket is granted.
    on_wait is called as (position, limit) or, when wants_ahead, (position, limit, ahead).
    """
    last_key: Optional[WaitKey] = None
    started = time.monotonic()
    while True:
        deadline_passed = deadline is not None and time.monotonic() >= deadline
        _prune(state_dir)
        outcome = _grant_self(state_dir, name, limit, deadline_passed, enqueued)

        if outcome == "granted":
            return True

        if outcome == "vanished":
            # Our ticket was cleaned by hand; do not block on it. Its name may be reused by another
            # process's ticket, which is why every later write to it checks ownership (_owns).
            _log_event(state_dir, {
                "event": "vanished",
                "ticket": name,
                "limit": limit,
                "pid": os.getpid(),
                "at": time.time(),
            })
            return True

        if outcome == "timeout":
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

        # Still waiting: report position and who is ahead when either changed
        last_key = _report_wait(state_dir, name, limit, on_wait, wants_ahead, last_key, enqueued)
        time.sleep(POLL_SECONDS)


@contextmanager
def slot(cwd: Optional[Path], label: str = "", limit: Optional[int] = None,
         on_wait: Optional[OnWait] = None,
         max_wait: Optional[float] = None,
         env: Optional[Mapping[str, str]] = None,
         priority: int = PRIORITY_NORMAL,
         lane: str = LANE_MAIN) -> Iterator[Held]:
    """
    Wait for a turn, then yield the environment additions for the child.

    The yield is an empty Held when the check is not queued, or a Held with HELD_ENV set to a
    comma-separated list of held keys while a slot is held. The slot is released on exit.
    When the repo's key is already in the held keys (the caller holds its turn), the yield is
    Held({HELD_ENV: <joined held keys>}) with no state, so the caller passes HELD to the child
    and a nested slot runs at once.
    The limit is resolved once: `limit` if given ('override'), else resolve_limit(cwd). A value
    <= 0 means unqueued. The ticket records the limit and its source, and the waiter keeps that
    snapshot for its whole wait.
    A fault in the queue itself never raises; the body runs unqueued.
    Exceptions raised by the caller's body propagate untouched.

    Parameters:
    - cwd: working directory to find the repo
    - label: a label for the ticket (for status display)
    - limit: override the repo's configured limit
    - on_wait: callback(position, limit) or callback(position, limit, ahead) when the wait state
      changes, where ahead is a list of Ahead (default: print 'check queue: waiting, position N (limit
      M)' plus ', behind <label> in <worktree>' when something is ahead). Two-argument callbacks are
      still supported; the arity is detected once.
    - max_wait: maximum seconds to wait; None uses CLAUDE_CHECK_QUEUE_MAX_WAIT env (default 3600)
    - env: environment to read HELD_ENV from (default: os.environ)
    - priority: PRIORITY_LOW (-1), PRIORITY_NORMAL (0) or PRIORITY_GATE (1); a gate waiter is granted before
      older normal waiters, and a low waiter after every normal and gate waiter. An invalid value is coerced to
      PRIORITY_NORMAL.
    - lane: LANE_MAIN (default, the queue every caller used before lanes) or LANE_SHORT, a separate queue
      of the same repo with its own limit (resolve_lane_limit). An unknown lane is the main lane. A caller
      that already holds a turn of the repo in either lane runs at once, so a nested check in the other
      lane cannot deadlock.
    """
    state_dir: Optional[Path] = None
    name = ""
    enqueued: Optional[float] = None
    result: Held = Held({}, None, None)
    holder: List[str] = []

    try:
        if isinstance(priority, bool) or not isinstance(priority, int) or priority not in _PRIORITIES:
            priority = PRIORITY_NORMAL
        where = Path(cwd) if cwd is not None else Path.cwd()
        if lane not in LANES:
            lane = LANE_MAIN
        if limit is not None:
            resolved_limit = ResolvedLimit(limit, "override")
        else:
            resolved_limit = resolve_lane_limit(where, lane)
        resolved = resolved_limit.value

        # Use provided env or os.environ
        check_env = env if env is not None else os.environ
        held_keys = _held_keys(check_env)

        # Determine max_wait deadline
        deadline: Optional[float] = None
        if resolved > 0:
            if max_wait is None:
                max_wait_str = check_env.get(MAX_WAIT_ENV, "3600")
                try:
                    max_wait = float(max_wait_str)
                except ValueError:
                    max_wait = 3600.0

            if max_wait is not None and max_wait > 0:
                deadline = time.monotonic() + max_wait

        # Check if we should queue
        if resolved > 0:
            repo_key = queue_key(where)
            key = lane_key(repo_key, lane) if repo_key is not None else None
            if repo_key is not None and any(lane_key(repo_key, ln) in held_keys for ln in LANES):
                # The caller already holds a turn of this repo (in either lane): pass HELD on, hold nothing
                result = Held({HELD_ENV: ",".join(held_keys)}, None, None)
            elif key is not None:
                try:
                    state_dir = queue_root() / key
                    name, enqueued = _enqueue_ticket(state_dir, label, where, resolved,
                                                     resolved_limit.source, holder, priority=priority)

                    # Set default on_wait if not provided
                    on_wait_fn = on_wait
                    if on_wait_fn is None:
                        def default_on_wait(position: int, lim: int, ahead: Any = None) -> None:
                            line = "check queue: waiting, position %d (limit %d)" % (position, lim)
                            line += behind_text(ahead or [])
                            print(line, file=sys.stderr, flush=True)
                        on_wait_fn = default_on_wait
                    # Arity is detected once, before waiting
                    wants_ahead = _wants_ahead(on_wait_fn)

                    # Wait for our turn
                    got_turn = _wait_turn(state_dir, name, resolved, on_wait_fn, deadline,
                                          wants_ahead=wants_ahead, enqueued=enqueued)
                    if got_turn:
                        # We got a turn; build the new HELD list
                        new_held_keys = held_keys + [key]
                        held_env_value = ",".join(new_held_keys)
                        result = Held({HELD_ENV: held_env_value}, state_dir, name, enqueued=enqueued)
                    else:
                        # Timed out; run unqueued
                        state_dir = None
                        name = ""
                        enqueued = None
                        result = Held({}, None, None)
                except Exception:
                    # Queue operation failed (but not system interruptions); drop our ticket, fail open
                    if state_dir is not None and (name or holder):
                        _remove_own(state_dir, name or holder[0], enqueued)
                    state_dir = None
                    name = ""
                    result = Held({}, None, None)
    except BaseException as exc:
        # Setup failed or was interrupted: drop our ticket. Ctrl-C and exit requests still stop the
        # caller; any other fault fails open and the body runs unqueued.
        if state_dir is not None and (name or holder):
            _remove_own(state_dir, name or holder[0], enqueued)
        if not isinstance(exc, Exception):
            raise
        state_dir = None
        name = ""
        result = Held({}, None, None)

    try:
        yield result
    finally:
        # Final cleanup: remove our ticket if still there
        if state_dir is not None and name and _owns(state_dir, name, enqueued):
            _log_done(state_dir, name)
            _remove_own(state_dir, name, enqueued)


def status(cwd: Optional[Path] = None) -> Dict[str, Dict[str, List[Dict[str, object]]]]:
    """
    The live tickets per repo key as `{key: {"running": [...], "waiting": [...]}}`.

    With a `cwd` only that repo's keys are reported, one per lane (the short lane's key ends in '.short').
    With None (--all) every key is.
    Each ticket is classified with is_running, the same rule the waiter uses: a granted ticket runs,
    and a legacy ticket (no 'priority', no 'granted') runs when it is among the first N by file name
    (its recorded limit, or the repo's resolved limit when it has none). Waiting tickets are listed in grant order (grant_order). Each ticket carries
    'key' and 'repo' (the strict repo_key of its recorded cwd, or '-'). Never raises.
    """
    result: Dict[str, Dict[str, List[Dict[str, object]]]] = {}
    try:
        root = queue_root()
        if cwd is not None:
            key = queue_key(Path(cwd))
            keys = [lane_key(key, lane) for lane in LANES] if key else []
        else:
            keys = sorted(p.name for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
        for key in keys:
            try:
                state_dir = root / key
                if not state_dir.is_dir():
                    continue
                live = _prune(state_dir)
                if not live:
                    continue

                first_cwd = live[0].get("cwd")
                first_path = Path(first_cwd) if isinstance(first_cwd, str) and first_cwd else None

                # A legacy ticket with no recorded limit is sized by the repo's resolved limit, as before
                # grants (LEGACY FALLBACK, removed with the rest of it in #626).
                fallback = DEFAULT_LIMIT
                try:
                    if cwd is not None:
                        fallback = resolve_limit(Path(cwd)).value
                    elif first_path is not None and first_path.is_dir():
                        fallback = resolve_limit(first_path).value
                except Exception:
                    fallback = DEFAULT_LIMIT

                repo = "-"
                if first_path is not None and first_path.is_dir():
                    repo = repo_identity.repo_key(first_path, strict=True) or "-"

                for t in live:
                    t["key"] = key
                    t["repo"] = repo
                running = [t for i, t in enumerate(live) if is_running(live, i, fallback)]
                waiting = grant_order(live, fallback)
                result[key] = {"running": running, "waiting": waiting}
            except Exception:
                continue
    except Exception:
        pass
    return result
