"""
The only module that launches `claude` (PLAN.md sections 3 and 10).

`run` makes ONE launch and never retries or raises for a failed call: it returns a `CallResult`
describing what happened. Healing lives in heal.py. Concurrent calls across every flow on the machine
share a fixed number of slots (file locks) and a shared back-off file written when a usage limit shows.
"""

import fcntl
import json
import math
import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import IO, Any, Dict, List, Mapping, Optional, Protocol, Tuple

from scripts.flow3 import account, awake, agents, config, queue_score, schemas, score, tickets
from scripts.flow3.paths import flow_home
from scripts.flow3.types import CallResult, CallSpec, epoch_or_none

# Replaced in tests so waits do not take real time.
_sleep = time.sleep

_KILL_GRACE_SECS = 3.0
_SLOT_POLL_SECS = 0.05
# A waiter refreshes its record's mtime on every poll; a record untouched this long is ignored and removed,
# whatever its pid (guards against a dead waiter's pid being reused by a long-lived process).
_WAITER_STALE_SECS = 30.0
_OK_LIMIT_STATUSES = ("allowed", "allowed_warning")


class CallSink(Protocol):
    """What `run` needs from a flow directory (state.FlowDir satisfies it)."""

    def next_call_dir(self, role: str) -> Path: ...

    def event(self, kind: str, **fields: Any) -> None: ...


# ---------------------------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------------------------

def _load_json(stdout: str) -> Any:
    if not stdout or not stdout.strip():
        return None
    try:
        return json.loads(stdout)
    except ValueError:
        return None


def _events(stdout: str) -> List[Dict[str, Any]]:
    data = _load_json(stdout)
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [e for e in data if isinstance(e, dict)]
    return []


def parse_events(stdout: str) -> Optional[Dict[str, Any]]:
    """The last "result" event in stdout, or None (empty, non-JSON, or no result event)."""
    found: Optional[Dict[str, Any]] = None
    for event in _events(stdout):
        if event.get("type") == "result":
            found = event
    return found


def rate_limit_info(stdout: str) -> Optional[Dict[str, Any]]:
    """The `rate_limit_info` of the last rate_limit_event, or None."""
    found: Optional[Dict[str, Any]] = None
    for event in _events(stdout):
        info = event.get("rate_limit_info")
        if event.get("type") == "rate_limit_event" and isinstance(info, dict):
            found = info
    return found


# ---------------------------------------------------------------------------------------------
# Shared back-off
# ---------------------------------------------------------------------------------------------

def _limit_path(cwd: Optional[Path] = None) -> Path:
    """One back-off file per login (#1537): a limit on one account must not pause another."""
    return flow_home() / ("limit%s.json" % account.limit_key(cwd))


def note_limit(until_epoch: float, cwd: Optional[Path] = None) -> None:
    """Record that no call should start before `until_epoch`. Keeps the later of old and new.
    `cwd`, here and below, is where the call runs; it picks the login. None means the default one."""
    path = _limit_path(cwd)
    lock_path = path.with_name("limit.lock")
    with open(lock_path, "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            current = _read_limit(path)
            until = max(current, float(until_epoch))
            tmp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
            tmp.write_text(json.dumps({"until": until}))
            os.replace(str(tmp), str(path))
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _read_limit(path: Path) -> float:
    try:
        data = json.loads(path.read_text())
        return float(data.get("until", 0.0))
    except (OSError, ValueError, AttributeError, TypeError):
        return 0.0


def limit_until(cwd: Optional[Path] = None) -> float:
    """When the shared back-off ends (epoch seconds); 0.0 when none was ever recorded."""
    return _read_limit(_limit_path(cwd))


def limit_wait_remaining(cwd: Optional[Path] = None) -> float:
    """Seconds until the shared back-off ends; 0.0 when there is none."""
    return max(0.0, limit_until(cwd) - time.time())


def limit_resets_at(rate_limit: Optional[Mapping[str, Any]], shared_until: Any, now: float) -> Optional[float]:
    """When a limit resets (epoch seconds), or None when unknown: the call's own `resetsAt` when it is a number
    after `now`, else the shared back-off's end (`shared_until`) when that is after `now`, else None."""
    for value in ((rate_limit or {}).get("resetsAt"), shared_until):
        at = epoch_or_none(value)
        if at is not None and at > now:
            return at
    return None


# ---------------------------------------------------------------------------------------------
# Slots
# ---------------------------------------------------------------------------------------------

def _slot_count() -> int:
    try:
        n = int(os.environ.get("FLOW3_SLOTS", ""))
    except ValueError:
        n = config.DEFAULT_SLOTS
    return n if n > 0 else config.DEFAULT_SLOTS


# The slot bands, most to least urgent. FLOW3_PRIORITY holds a number 0-100 (or a pre-#1129 word) and is
# banded where it is read (#1129 D2: 100 urgent, 65-99 high, 30-64 normal, 0-29 low); unset, empty or
# unknown means 30, so "normal". Waiter files keep holding a band name, so a runner from before #1131 can
# still order by band; this code orders by the `score` record beside it (#1131).
_PRIORITIES = ("urgent", "high", "normal", "low")
_DEFAULT_PRIORITY = "normal"

# Waiting raises a waiter's total by score.QUEUE_WAIT_POINTS for every _AGING_SECS it has waited, without a
# cap (score.queue_wait_bonus), so a steady stream of higher-scored calls cannot hold a waiter back without
# bound: it passes a newer call D points above it after about D * _AGING_SECS / QUEUE_WAIT_POINTS seconds.
_AGING_SECS = score.QUEUE_WAIT_INTERVAL_SECS

# How often a waiting call re-reads its ticket's priority from the registry (#1131).
_SCORE_REFRESH_SECS = 5.0

# A slot reserved for an outranking waiter that stays free this long (seen free on every poll) is taken
# anyway, marked forced: waiters that disagree on the order (old and new code) can never stall a free slot.
_FREE_SLOT_GRACE_SECS = 2.0

# A waiter record with no "slots" field (written by an older runner) may use any slot.
_ANY_SLOT = 1 << 30

# This process's own waiting threads: token -> (arrival, slot count, score record). Threads of one process
# share one waiter file (<pid>.json) holding the earliest arrival among them, the largest slot count any of
# them may use, and the score record with the highest base (ties to the earliest arrival) with its band word.
_waiting_lock = threading.Lock()
_waiting: Dict[int, Tuple[float, int, score.QueueScore]] = {}
_next_token = [0]


def current_priority() -> str:
    """FLOW3_PRIORITY read now, as its band: one of urgent, high, normal, low. The value is a number
    0-100 or an old word (``tickets.read_priority``); anything unreadable means 30, so normal."""
    return tickets.band(tickets.read_priority(os.environ.get("FLOW3_PRIORITY")))


def _waiters_dir() -> Path:
    return flow_home() / "slots" / "waiters"


def _pid_alive(pid: int) -> bool:
    """Signal 0 succeeds, or is refused with a permission error: the process exists."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _waiter_total(data: Mapping[str, Any], now: float) -> int:
    """A waiter record's total at `now`: its `score` record's base, or (a record of an older runner, or an
    unreadable `score`) its band word mapped by tickets.PRIORITY_WORDS (urgent 100, high 65, normal 30,
    low 10; unknown 30), plus the wait bonus since its arrival. Raises ValueError, KeyError or TypeError for
    a record with no usable arrival."""
    arrival = float(data["arrival"])
    if not math.isfinite(arrival):
        raise ValueError("arrival is not finite")
    word = data.get("priority")
    fallback = tickets.PRIORITY_WORDS.get(word, score.UNSCORED_PRIORITY) if isinstance(word, str) \
        else score.UNSCORED_PRIORITY
    return score.queue_total(score.parse_queue_score(data.get("score")), now - arrival,
                             fallback_priority=fallback)


def _waiter_key(data: Mapping[str, Any], pid: int, now: float) -> Tuple[int, float, int]:
    """(-total, arrival, pid): the order waiters take free slots in, smallest first. A total order: equal
    totals go to the earlier arrival, then the lower pid. Raises as _waiter_total does."""
    return (-_waiter_total(data, now), float(data["arrival"]), pid)


def _outranking_reach(mine: Mapping[str, Any], pid: int, now: Optional[float] = None,
                      seen: Optional[Dict[str, Any]] = None) -> int:
    """
    How many of the lowest-numbered slots are reserved for live waiters that outrank `mine` (a waiter
    record: `arrival`, band word `priority`, optional `score`; see _waiter_key, all compared at one `now`):
    the largest slot count among them, 0 when none outranks. A waiter only tries slots it cannot be beaten
    to, so a waiter limited to slot-0 (FLOW3_SLOTS=1) does not hold back others from slots 1 and up. A
    record with no slot count reserves every slot. The record for `pid` itself never counts. Dead or stale
    waiters' files are removed; unreadable records are ignored. A directory that cannot be listed reserves
    nothing (ordering is best effort, never a reason to stop). `seen`, when given, receives `waiters` (live,
    readable other waiters) and `runner_up` ({"pid", "total"} of the best of them, or None) for the grant log.
    """
    now = time.time() if now is None else now
    if seen is not None:
        seen["waiters"] = 0
        seen["runner_up"] = None
    try:
        my_key = _waiter_key(mine, pid, now)
    except (ValueError, KeyError, TypeError):
        return 0
    try:
        paths = list(_waiters_dir().glob("*.json"))
    except OSError:
        return 0
    reach = 0
    best: Optional[Tuple[int, float, int]] = None
    for path in paths:
        try:
            other = int(path.stem)
        except ValueError:
            continue
        if other == pid:
            continue
        try:
            stale = now - path.stat().st_mtime > _WAITER_STALE_SECS
        except OSError:
            continue
        if stale or not _pid_alive(other):
            try:
                path.unlink()
            except OSError:
                pass
            continue
        try:
            data = json.loads(path.read_text())
            theirs = _waiter_key(data, other, now)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        if seen is not None:
            seen["waiters"] += 1
            if best is None or theirs < best:
                best = theirs
                seen["runner_up"] = {"pid": other, "total": -theirs[0]}
        if theirs < my_key:
            slots = data.get("slots")
            reach = max(reach, slots if isinstance(slots, int) and slots > 0 else _ANY_SLOT)
    return reach


def may_take_slot(priority: str, arrival: float, pid: int) -> bool:
    """
    False only when another live waiter outranks a waiter of band word `priority` (mapped as an older
    runner's record is: urgent 100, high 65, normal 30, low 10) that arrived at `arrival`: a higher total
    after the wait bonus, or as high and earlier. The record for `pid` itself never blocks. Dead waiters'
    files are removed; unreadable records are ignored. `_take_slot` uses the finer `_outranking_reach`,
    which also lets a waiter take a slot that no outranking waiter could use.
    """
    return _outranking_reach({"priority": priority, "arrival": arrival}, pid) == 0


def _own_waiter_record() -> Dict[str, Any]:
    """This process's waiter record from `_waiting` (not empty). Caller holds `_waiting_lock`."""
    arrival = min(a for a, _, _ in _waiting.values())
    slots = max(c for _, c, _ in _waiting.values())
    _, _, best = min(_waiting.values(), key=lambda e: (-e[2].base(), e[0]))
    return {"priority": tickets.band(best.priority), "arrival": arrival, "slots": slots,
            "score": best.as_record()}


def _write_own_waiter() -> None:
    """Rewrite (or remove) this process's waiter file from `_waiting`. Caller holds `_waiting_lock`."""
    directory = _waiters_dir()
    path = directory / ("%d.json" % os.getpid())
    if not _waiting:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    record = _own_waiter_record()
    directory.mkdir(parents=True, exist_ok=True)
    tmp = directory / (".%d.tmp" % os.getpid())
    tmp.write_text(json.dumps(record))
    os.replace(str(tmp), str(path))


def _heartbeat_waiter() -> None:
    """Refresh this process's waiter record mtime; rewrite it if someone removed it as stale."""
    path = _waiters_dir() / ("%d.json" % os.getpid())
    try:
        os.utime(str(path))
        return
    except FileNotFoundError:
        pass
    except OSError:
        return
    with _waiting_lock:
        try:
            _write_own_waiter()
        except OSError:
            pass


def _as_queue_score(record: Any) -> score.QueueScore:
    """A QueueScore as given, or (a band word or a number, as callers before #1131 passed) an unscored
    record of that priority."""
    if isinstance(record, score.QueueScore):
        return record
    if isinstance(record, str):
        priority = tickets.PRIORITY_WORDS.get(record, score.UNSCORED_PRIORITY)
    elif isinstance(record, int) and not isinstance(record, bool):
        priority = max(0, min(100, record))
    else:
        priority = score.UNSCORED_PRIORITY
    return score.QueueScore(None, None, priority, 0, 0, 0, 0)


def _register_waiter(record: Any, arrival: float, count: int) -> Optional[int]:
    """
    List this thread as waiting with its score `record` (a QueueScore; a band word is accepted as an
    unscored record of that priority); return its token, or None when the record cannot be written (full
    disk, unwritable waiters directory). None means "wait unordered": every other waiter-file operation
    already fails open, and `run` must never raise for a failed call.
    """
    entry = (arrival, count, _as_queue_score(record))
    with _waiting_lock:
        _next_token[0] += 1
        token = _next_token[0]
        _waiting[token] = entry
        try:
            _write_own_waiter()
        except OSError:
            del _waiting[token]
            return None
        except BaseException:
            del _waiting[token]
            raise
    return token


def _update_waiter(token: int, record: score.QueueScore) -> None:
    """Replace this thread's score record and rewrite the waiter file. Never raises an OSError."""
    with _waiting_lock:
        entry = _waiting.get(token)
        if entry is None:
            return
        _waiting[token] = (entry[0], entry[1], record)
        try:
            _write_own_waiter()
        except OSError:
            pass


def _unregister_waiter(token: int) -> None:
    """Never raises an OSError: it runs on the way out of `_take_slot`, possibly holding a slot."""
    with _waiting_lock:
        _waiting.pop(token, None)
        try:
            _write_own_waiter()
        except OSError:
            pass


def _log_slot_event(event: Dict[str, Any]) -> None:
    """Append one JSON line to <flow home>/slots/events.jsonl, rotating it to events.jsonl.1 above 256 KB.
    The size check, the rotation and the append run under slots/events.lock, so two processes cannot both
    rotate and overwrite events.jsonl.1. Never raises."""
    try:
        directory = flow_home() / "slots"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "events.jsonl"
        with open(str(directory / "events.lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)  # released when the file closes
            try:
                if path.stat().st_size > 256 * 1024:
                    os.replace(str(path), str(directory / "events.jsonl.1"))
            except OSError:
                pass
            with open(str(path), "a") as fh:
                fh.write(json.dumps(event) + "\n")
    except Exception:
        pass


def _granted_event(record: score.QueueScore, arrival: float, slot: int, seen: Optional[Dict[str, Any]],
                   forced: bool) -> Dict[str, Any]:
    """The `granted` line for a slot taken now. `seen` None (the unordered path) logs `waiters` null."""
    at = time.time()
    waited = max(0.0, at - arrival)
    queue_wait = score.queue_wait_bonus(waited)
    parts = record.parts().as_dict()
    return {"event": "granted", "at": at, "pid": os.getpid(), "arrival": arrival,
            "waited_secs": round(at - arrival, 1), "slot": slot, "repo": record.repo, "issue": record.issue,
            "scored": record.scored, "priority": record.priority,
            "score": {"priority": parts["priority"], "age": parts["age"],
                      "quick_return": parts["quick_return"], "kind": parts["kind"],
                      "broken_merge": parts["broken_merge"], "queue_wait": queue_wait,
                      "total": record.base() + queue_wait},
            "waiters": seen.get("waiters") if seen is not None else None,
            "runner_up": seen.get("runner_up") if seen is not None else None,
            "forced": forced}


def _take_slot(flow: Optional[object] = None, max_wait_secs: Optional[float] = None) -> Optional[IO[str]]:
    """
    Block until one of the shared slots is free; return the open, locked file. With `max_wait_secs`, give up
    after that long and return None; without it this never returns None.

    While waiting, this process is listed in slots/waiters/<pid>.json with its arrival time, FLOW3_SLOTS
    count, its ticket's score record (`queue_score.inputs_for(flow)`: the ticket's fresh effective priority
    plus the boosts its last answered card carried) and that priority's band word, kept for runners from
    before #1131. It tries only the slots that no live waiter outranking it could use (`_outranking_reach`),
    so the next free slot goes to the highest total (base plus `score.queue_wait_bonus` for the time waited,
    35 points per 120 s, uncapped), then the earliest arrival. A record of an older runner (no `score`) maps
    its band word: urgent 100, high 65, normal 30, low 10. The priority is re-read every
    `_SCORE_REFRESH_SECS`. A reserved slot seen free on every poll for `_FREE_SLOT_GRACE_SECS` is taken
    anyway (forced), so old and new waiters that disagree on the order cannot stall. A held slot is never
    touched; the slot cap is enforced by the locks alone. Watching a reserved slot means taking its lock and
    releasing it at once, so the waiter it is reserved for can find it locked for that instant and try again
    on its next poll.

    Ordering is between processes, which is per ticket: a ticket's parallel calls share its score. Threads
    of one process share one waiter record (and skip their own pid), so they are not ordered among
    themselves; they still respect the slot cap. If the waiter record cannot be written, this waits
    unordered (plain polling, the pre-priority behaviour) rather than raise. Each grant is logged to
    slots/events.jsonl (`_log_slot_event`).

    Why not the check queue (scripts/workflow/check_queue.py)? That queue guards a different resource (a
    repo's check runs), admits by ticket files with its own crash recovery, and is configured per repo.
    Model slots are machine-wide file locks held for one model call; the waiter files only order who tries
    a free lock next and never hold or break one, so the two lines stay separate.
    """
    slots = flow_home() / "slots"
    slots.mkdir(parents=True, exist_ok=True)
    count = _slot_count()
    record = queue_score.inputs_for(flow)
    arrival = time.time()
    pid = os.getpid()
    deadline = None if max_wait_secs is None else time.monotonic() + max_wait_secs
    token = _register_waiter(record, arrival, count)
    free_since: Dict[int, float] = {}
    refreshed = time.monotonic()
    try:
        while True:
            seen: Optional[Dict[str, Any]] = None
            if token is None:
                first = 0
            else:
                if time.monotonic() - refreshed >= _SCORE_REFRESH_SECS:
                    refreshed = time.monotonic()
                    try:
                        fresh = queue_score.fresh_priority(record.repo, record.issue)
                        if fresh != record.priority:
                            record = record.with_priority(fresh)
                            _update_waiter(token, record)
                    except Exception:
                        pass
                _heartbeat_waiter()
                seen = {}
                mine = {"priority": tickets.band(record.priority), "arrival": arrival,
                        "score": record.as_record()}
                first = min(count, _outranking_reach(mine, pid, time.time(), seen))
            # A slot that is no longer reserved drops its grace window: reserved again, it starts over.
            for i in [k for k in free_since if k >= first]:
                del free_since[i]
            for i in range(first, count):
                fh = open(slots / ("slot-%d.lock" % i), "a+")
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    fh.close()
                    continue
                _log_slot_event(_granted_event(record, arrival, i, seen, False))
                return fh
            now = time.monotonic()  # a wall-clock step or a suspend must not skip the grace
            for i in range(first):
                fh = open(slots / ("slot-%d.lock" % i), "a+")
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    fh.close()
                    free_since.pop(i, None)
                    continue
                since = free_since.get(i)
                if since is not None and now - since >= _FREE_SLOT_GRACE_SECS:
                    _log_slot_event(_granted_event(record, arrival, i, seen, True))
                    return fh
                _release_slot(fh)
                if since is None:
                    free_since[i] = now
            if deadline is None:
                _sleep(_SLOT_POLL_SECS)
                continue
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            _sleep(min(_SLOT_POLL_SECS, left))
    finally:
        if token is not None:
            _unregister_waiter(token)


def _release_slot(fh: IO[str]) -> None:
    try:
        fcntl.flock(fh, fcntl.LOCK_UN)
    finally:
        fh.close()


# ---------------------------------------------------------------------------------------------
# Launching
# ---------------------------------------------------------------------------------------------

def _binary() -> str:
    return os.environ.get("FLOW3_CLAUDE_BIN") or "claude"


def build_argv(spec: CallSpec, model: str) -> List[str]:
    """The full argument vector, prompt last."""
    max_turns = spec.max_turns if spec.max_turns is not None else config.limits_for(spec.role)[0]
    argv = [_binary(), "-p", "--model", model, "--output-format", "json", "--safe-mode",
            "--strict-mcp-config", "--disable-slash-commands", "--permission-mode", "dontAsk",
            "--max-turns", str(max_turns)]
    if spec.schema:
        argv += ["--json-schema", json.dumps(spec.schema, separators=(",", ":"))]
    argv += ["--tools", ",".join(spec.tools)]
    for entry in spec.allowed_tools:
        argv += ["--allowedTools", entry]
    if spec.resume_session:
        argv += ["--resume", spec.resume_session]
    # "--" ends the options: without it a variadic option such as --tools swallows the prompt.
    argv += ["--", spec.prompt]
    return argv


def _kill_group(proc: "subprocess.Popen[str]") -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.time() + _KILL_GRACE_SECS
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(0.05)
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _launch(argv: List[str], spec: CallSpec, timeout: int,
            agents_dir: Optional[Path] = None) -> Dict[str, Any]:
    try:
        env = account.child_env(os.environ, spec.cwd)
    except account.AccountError as exc:
        return {"stdout": "", "stderr": str(exc), "code": 127, "timed_out": False, "wall_ms": 0, "slept_ms": 0,
                "config_dir": ""}
    env["FLOW3_ROLE"] = spec.role
    env["FLOW3_LABEL"] = spec.label
    started = time.time()
    started_awake = time.monotonic()  # stops while the machine sleeps, unlike time.time()
    try:
        proc = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(spec.cwd), env=env, text=True, start_new_session=True)
    except OSError as exc:
        return {"stdout": "", "stderr": "could not launch %s: %s" % (argv[0], exc), "code": 127,
                "timed_out": False, "wall_ms": 0, "slept_ms": 0, "config_dir": env.get(account.ENV_VAR, "")}
    timed_out = False
    try:
        if agents_dir is not None:
            agents.record(agents_dir, proc.pid, spec.role, spec.label)
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_group(proc)
            out, err = proc.communicate()
    finally:
        # Interrupted (KeyboardInterrupt or any other exception) while the agent is alive: kill its group
        # (it runs in its own session, so the terminal's SIGINT never reaches it), then wait briefly.
        if proc.poll() is None:
            _kill_group(proc)
            try:
                proc.wait(timeout=_KILL_GRACE_SECS)
            except subprocess.TimeoutExpired:
                pass
        # Forget the record only once the process has exited; a live agent keeps its record so that
        # agents.stop_all can still find it.
        if agents_dir is not None and proc.poll() is not None:
            agents.forget(agents_dir, proc.pid)
    wall = time.time() - started
    slept_ms = awake.slept_ms(wall, time.monotonic() - started_awake)
    return {"stdout": out or "", "stderr": err or "", "code": proc.returncode,
            "timed_out": timed_out, "wall_ms": int(wall * 1000),
            "slept_ms": slept_ms, "config_dir": env.get(account.ENV_VAR, "")}


def _to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def run(spec: CallSpec, flow: Optional[CallSink] = None,
        overrides: Optional[Mapping[str, str]] = None, max_wait_secs: Optional[float] = None) -> CallResult:
    """
    One launch of `claude`. Never retries; never raises for a failed call.

    Without `max_wait_secs` this sleeps out a usage limit and waits for a slot as long as it takes. With it, the
    call gives up instead: during a usage-limit back-off, or when no slot is free in that time, it launches and
    records nothing and returns `ok=False` with `subtype="no_slot"`. The value bounds the wait, not the call.
    """
    model = spec.model or config.model_for(spec.role, overrides or {})
    default_turns, default_timeout = config.limits_for(spec.role)
    timeout = spec.timeout_secs if spec.timeout_secs is not None else default_timeout
    argv = build_argv(spec, model)

    not_launched = CallResult(ok=False, role=spec.role, model=model, subtype="no_slot")
    wait = limit_wait_remaining(spec.cwd)
    if wait > 0 and max_wait_secs is not None:
        return not_launched
    if wait > 0:
        # Recorded where the wait happens, so the time split counts it as idle, not active (ticket_metrics).
        # Metrics only: a failed write must never stop the call, so it is swallowed and the wait still happens.
        if flow is not None:
            try:
                flow.event("limit_wait", secs=wait, role=spec.role)
            except Exception:
                pass
        _sleep(wait)
    flow_path = getattr(flow, "path", None) if flow is not None else None
    agents_dir = Path(flow_path) / "agents" if flow_path is not None else None
    asked = time.time()
    slot = _take_slot(flow, max_wait_secs)
    if slot is None:
        return not_launched
    slot_wait_ms = int((time.time() - asked) * 1000)
    try:
        launched = _launch(argv, spec, timeout, agents_dir)
    finally:
        _release_slot(slot)

    stdout: str = launched["stdout"]
    event = parse_events(stdout)
    info = rate_limit_info(stdout)
    if info is not None:
        resets = info.get("resetsAt")
        if info.get("status") not in _OK_LIMIT_STATUSES and isinstance(resets, (int, float)):
            note_limit(float(resets), spec.cwd)

    errors: List[str] = []
    output: Optional[Dict[str, Any]] = None
    structured: Any = None
    if event is not None:
        structured = event.get("structured_output")
        if spec.schema:
            if isinstance(structured, dict):
                errors = schemas.validate(structured, spec.schema)
                output = structured
            else:
                errors = ["no structured output returned"]
    is_error = bool(event.get("is_error")) if event else False
    ok = (launched["code"] == 0 and event is not None and not is_error and not launched["timed_out"]
          and (not spec.schema or (isinstance(structured, dict) and not errors)))
    denials = event.get("permission_denials") if event else None
    api_status = event.get("api_error_status") if event else None
    duration = _to_int(event.get("duration_ms")) if event else launched["wall_ms"]
    result_text = event.get("result") if event else ""

    result = CallResult(
        ok=ok, role=spec.role, model=model, output=output,
        session_id=(event.get("session_id") if event else None) or None,
        exit_code=launched["code"] if launched["code"] is not None else -1,
        subtype=str(event.get("subtype") or "") if event else "",
        is_error=is_error, terminal_reason=str(event.get("terminal_reason") or "") if event else "",
        api_error_status=_to_int(api_status) if api_status is not None else None,
        num_turns=_to_int(event.get("num_turns")) if event else 0,
        cost_usd=_to_float(event.get("total_cost_usd")) if event else 0.0,
        duration_ms=duration,
        permission_denials=tuple(d for d in denials if isinstance(d, dict)) if isinstance(denials, list) else (),
        rate_limit=info, result_text=result_text if isinstance(result_text, str) else "",
        stderr=launched["stderr"], timed_out=launched["timed_out"], parsed=event is not None,
        schema_errors=tuple(errors),
        wall_ms=launched["wall_ms"], slept_ms=launched["slept_ms"], slot_wait_ms=slot_wait_ms,
        api_retries=sum(1 for e in _events(stdout)
                        if e.get("type") == "system" and e.get("subtype") == "api_retry"))

    if flow is not None:
        result = _record(flow, spec, argv, stdout, structured, result, launched["config_dir"])
    return result


def _record(flow: CallSink, spec: CallSpec, argv: List[str], stdout: str, structured: Any,
            result: CallResult, config_dir: str) -> CallResult:
    call_dir = flow.next_call_dir(spec.role)
    shown = list(argv)
    shown[-1] = "<prompt.md>"
    (call_dir / "prompt.md").write_text(spec.prompt)
    (call_dir / "argv.json").write_text(json.dumps(shown, indent=2))
    if _load_json(stdout) is not None:
        (call_dir / "raw.json").write_text(stdout)
    else:
        (call_dir / "raw.txt").write_text(stdout)
    (call_dir / "output.json").write_text(json.dumps(structured if isinstance(structured, dict) else None, indent=2))
    (call_dir / "stderr.txt").write_text(result.stderr)
    meta: Dict[str, Any] = {"label": spec.label, "config_dir": config_dir}
    for name in ("ok", "role", "model", "session_id", "exit_code", "subtype", "is_error",
                 "terminal_reason", "api_error_status", "num_turns", "cost_usd", "duration_ms",
                 "timed_out", "parsed", "wall_ms", "slept_ms", "slot_wait_ms", "api_retries"):
        meta[name] = getattr(result, name)
    meta["schema_errors"] = list(result.schema_errors)
    (call_dir / "meta.json").write_text(json.dumps(meta, indent=2))
    flow.event("call", role=spec.role, label=spec.label, model=result.model, cost_usd=result.cost_usd,
               duration_ms=result.duration_ms, num_turns=result.num_turns, ok=result.ok,
               subtype=result.subtype, session_id=result.session_id, call_dir=call_dir.name,
               parsed=result.parsed, timed_out=result.timed_out, wall_ms=result.wall_ms,
               slept_ms=result.slept_ms, slot_wait_ms=result.slot_wait_ms, api_retries=result.api_retries)
    return CallResult(**{**result.__dict__, "call_dir": call_dir.name})
