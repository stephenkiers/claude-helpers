"""
The shutdown record: the flows parked by a graceful shutdown, so they can be resumed afterwards.

One versioned JSON file, $FLOW3_HOME/_shutdown.json, written atomically under an flock on _shutdown.lock. The
phase is 'draining' while flows are parking and 'starting' while they are being resumed. Reading never creates
anything.
"""

import fcntl
import json
import logging
import os
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence, Tuple, Union

from scripts.flow3 import paths
from scripts.workflow.fsutil import atomic_write_text, read_json_object

VERSION = 1
PHASES: Tuple[str, ...] = ("draining", "starting")
STATUSES: Tuple[str, ...] = ("pending", "sent", "resumed", "skipped")

_FILE = "_shutdown.json"
_LOCK_FILE = "_shutdown.lock"
_WAITING_STATUSES = ("pending", "sent")

log = logging.getLogger("flow3")

# A moment in time: a datetime (naive is read as UTC) or epoch seconds.
When = Union[datetime, float]


class ShutdownError(Exception):
    """The shutdown record exists but cannot be read."""


@dataclass(frozen=True)
class Entry:
    repo: str
    issue: int
    flow: str
    status: str = "pending"
    reason: str = ""
    sent_at: Optional[str] = None  # ISO 8601, UTC


@dataclass(frozen=True)
class Record:
    id: str
    phase: str
    created: str
    paused_repos: Tuple[str, ...] = ()
    entries: Tuple[Entry, ...] = ()


def _file() -> Path:
    return paths.flow_home() / _FILE


@contextmanager
def _locked() -> Iterator[None]:
    """Hold the record's lock, waiting for it. Every change reads and writes inside this."""
    fd = os.open(str(paths.flow_home() / _LOCK_FILE), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _iso(now: Optional[When] = None) -> str:
    if now is None:
        now = datetime.now(timezone.utc)
    elif not isinstance(now, datetime):
        now = datetime.fromtimestamp(now, timezone.utc)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.isoformat()


def _epoch(now: Optional[When]) -> float:
    if now is None:
        return time.time()
    if isinstance(now, datetime):
        return (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).timestamp()
    return float(now)


def _entry_from(doc: Any) -> Entry:
    entry = Entry(**doc)
    if (not isinstance(entry.repo, str) or not isinstance(entry.flow, str) or not isinstance(entry.reason, str)
            or not isinstance(entry.issue, int) or isinstance(entry.issue, bool)
            or entry.status not in STATUSES
            or not (entry.sent_at is None or isinstance(entry.sent_at, str))):
        raise ValueError("bad entry: %r" % (doc,))
    return entry


def _record_from(doc: Any) -> Record:
    if not isinstance(doc, dict) or doc.get("version") != VERSION:
        raise ValueError("not a version %d shutdown record" % VERSION)
    if not isinstance(doc["id"], str) or not isinstance(doc["created"], str) or doc["phase"] not in PHASES:
        raise ValueError("bad id, created or phase")
    paused, entries = doc["paused_repos"], doc["entries"]
    if not isinstance(paused, list) or not all(isinstance(r, str) for r in paused) or not isinstance(entries, list):
        raise ValueError("bad paused_repos or entries")
    return Record(id=doc["id"], phase=doc["phase"], created=doc["created"], paused_repos=tuple(paused),
                  entries=tuple(_entry_from(e) for e in entries))


def load() -> Optional[Record]:
    """The record, or None when there is no file. ShutdownError when the file cannot be read."""
    path = _file()
    try:
        return _record_from(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ShutdownError("unreadable shutdown record %s: %s" % (path, exc)) from exc


def _save(record: Record) -> None:
    doc = dict(asdict(record), version=VERSION)
    atomic_write_text(_file(), json.dumps(doc, indent=2, sort_keys=True) + "\n", fsync=True)


def _remove() -> None:
    try:
        _file().unlink()
    except FileNotFoundError:
        pass


def _resumable(entry: Entry) -> bool:
    """True when a skipped entry's flow can still be resumed: a held stop, or marked running with no live driver.
    A flow that cannot be read counts as resumable, so it is not lost."""
    # Imported here: reading the record must not depend on the flow store.
    from scripts.flow3.state import FlowDir

    try:
        flow = FlowDir.find(entry.repo, entry.issue)
        if flow is None:
            return False
        state = flow.flow_state()
        if state.status == "stopped":
            return state.stop is not None and state.stop.cls == "held"
        return state.status == "running" and not driver_live(flow.path)
    except Exception as exc:
        log.warning("flow3: could not check the parked flow %s #%d: %s", entry.repo, entry.issue, exc)
        return True


def begin(paused_repos: Sequence[str]) -> Record:
    """Start draining. A draining record is returned unchanged. A starting one goes back to draining, keeping its
    pending and sent entries, and its skipped ones whose flow can still be resumed, all as pending."""
    with _locked():
        record = load()
        if record is None:
            record = Record(id=uuid.uuid4().hex[:12], phase="draining", created=_iso(),
                            paused_repos=tuple(paused_repos))
        elif record.phase == "draining":
            return record
        else:
            kept = tuple(replace(e, status="pending", reason="", sent_at=None)
                         for e in record.entries
                         if e.status in _WAITING_STATUSES or (e.status == "skipped" and _resumable(e)))
            record = replace(record, phase="draining", paused_repos=tuple(paused_repos), entries=kept)
        _save(record)
        return record


def add_pending(repo: str, issue: int, flow: str) -> None:
    """Record a flow parked by this shutdown, as pending. Does nothing unless the phase is draining."""
    with _locked():
        record = load()
        if record is None or record.phase != "draining":
            return
        added = Entry(repo=repo, issue=issue, flow=flow)
        entries = list(record.entries)
        for index, entry in enumerate(entries):
            if (entry.repo, entry.issue) == (repo, issue):
                entries[index] = added
                break
        else:
            entries.append(added)
        _save(replace(record, entries=tuple(entries)))


def mark(repo: str, issue: int, status: str, reason: str = "", now: Optional[When] = None) -> None:
    """Set the status of an entry; no entry, no change. 'sent' stamps sent_at, 'pending' clears it and the
    reason. A resumed entry never goes back to 'sent': a detached driver can get there before its sender records
    the send. The record is removed once it is starting and every entry is resumed."""
    if status not in STATUSES:
        raise ValueError("unknown shutdown status: %r" % (status,))
    with _locked():
        record = load()
        if record is None:
            return
        entries = list(record.entries)
        for index, entry in enumerate(entries):
            if (entry.repo, entry.issue) != (repo, issue):
                continue
            if status == "sent" and entry.status == "resumed":
                return
            if status == "pending":
                entries[index] = replace(entry, status=status, reason="", sent_at=None)
            else:
                sent_at = _iso(now) if status == "sent" else entry.sent_at
                entries[index] = replace(entry, status=status, reason=reason, sent_at=sent_at)
            break
        else:
            return
        if record.phase == "starting" and all(e.status == "resumed" for e in entries):
            _remove()
            return
        _save(replace(record, entries=tuple(entries)))


def set_phase(phase: str) -> None:
    """Move the record to `phase`. Does nothing when there is no record."""
    if phase not in PHASES:
        raise ValueError("unknown shutdown phase: %r" % (phase,))
    with _locked():
        record = load()
        if record is not None:
            _save(replace(record, phase=phase))


def clear() -> None:
    """Remove the record, readable or not."""
    with _locked():
        _remove()


def finish() -> Optional[Record]:
    """End the drain in one locked step: remove the record when no entry is pending or sent, else move it to
    starting. Returns the record acted on, or None when there was none."""
    with _locked():
        record = load()
        if record is None:
            return None
        if any(e.status in _WAITING_STATUSES for e in record.entries):
            record = replace(record, phase="starting")
            _save(record)
        else:
            _remove()
        return record


def forget(repo: str, issue: int) -> None:
    """Drop the entry of one issue: its flow is gone, closed or replaced. A starting record with nothing left to
    resume is removed."""
    with _locked():
        record = load()
        if record is None:
            return
        entries = tuple(e for e in record.entries if (e.repo, e.issue) != (repo, issue))
        if len(entries) == len(record.entries):
            return
        if record.phase == "starting" and all(e.status == "resumed" for e in entries):
            _remove()
            return
        _save(replace(record, entries=entries))


def _find(repo: str, issue: int) -> Tuple[Optional[Record], Optional[Entry]]:
    """The record and its entry for one flow. An unreadable record has neither: hold.holds_for reports that."""
    try:
        record = load()
    except ShutdownError as exc:
        log.warning("flow3: %s", exc)
        return None, None
    if record is None:
        return None, None
    return record, next((e for e in record.entries if (e.repo, e.issue) == (repo, issue)), None)


def waiting_entry(repo: str, issue: int) -> Optional[dict]:
    """A hold-shaped dict for a flow that is waiting to be resumed (pending or sent, phase starting), else None."""
    record, entry = _find(repo, issue)
    if record is None or entry is None or record.phase != "starting" or entry.status not in _WAITING_STATUSES:
        return None
    return {
        "id": record.id,
        "repo": repo,
        "scope": "shutdown",
        "target": issue,
        "reason": "parked for a shutdown, waiting for Tower to resume it",
        "placed_at": record.created,
        "placed_by": "shutdown",
    }


def skip_reason(repo: str, issue: int) -> Optional[str]:
    """Why a flow was not resumed, when its entry is skipped, else None."""
    entry = _find(repo, issue)[1]
    return entry.reason if entry is not None and entry.status == "skipped" else None


def _lock_held(path: Path) -> bool:
    """True when another open file holds the flock on `path`. Opens read-only and never creates it."""
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_CLOEXEC)
    except FileNotFoundError:
        return False
    except OSError as exc:
        log.warning("flow3: could not check the lock %s, counting it as held: %s", path, exc)
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(fd)
    return False


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True  # the process exists but belongs to another user
    except (OSError, OverflowError):
        return False
    return True


def driver_live(flow_path: Path, now: Optional[When] = None) -> bool:
    """True when the flow's run lock is held, or its launch marker is fresh and the marker's pid is alive.

    The state status never counts.
    """
    # Imported here: watch imports the inbox, whose imports lead back to this module.
    from scripts.flow3 import watch

    flow_path = Path(flow_path)
    if _lock_held(flow_path / ".run.lock"):
        return True
    doc = read_json_object(flow_path / watch.LAUNCH_FILE) or {}
    pid, ts = doc.get("pid"), doc.get("ts")
    # A JSON true is an int in Python, and pid 1 is alive, so bools are rejected explicitly.
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or not isinstance(ts, (int, float)):
        return False
    return 0 <= _epoch(now) - ts <= watch.LAUNCH_GRACE_SECS and _pid_alive(pid)
