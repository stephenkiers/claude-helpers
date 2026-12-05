"""The per-repo ticket registry that flow3 owns: priority, dependencies, epic label, state, source.

Persisted at ``$FLOW3_HOME/<repo>/tickets.json`` (a JSON list, written atomically under
``$FLOW3_HOME/<repo>/tickets.lock``). The registry is an index and intent record; the flow dir's
``state.json`` is the status truth.

``state`` is authoritative only for ``source == "tower"`` queue handling, and every other reader takes
status from the flow dir.

``depends_on`` is stored with Tower's ``--after`` meaning, and fleet ordering from it belongs to #637.

A ``backfill``-sourced ``done`` row carries no merge evidence (for #663).

``next_to_launch`` is pure: the orchestrator feeds it ``load()`` and the flow rows.
"""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import json
import logging
import os
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

from scripts.workflow.fsutil import atomic_write_text

log = logging.getLogger("flow3")

PRIORITIES = ("urgent", "high", "normal", "low")
STATES = ("queued", "launched", "launch_failed", "done", "removed")
SOURCES = ("tower", "flow3", "backfill")
MAX_LAUNCH_ATTEMPTS = 3
BACKOFF_BASE_SECS = 30
BACKOFF_MAX_SECS = 600
CREATE_LOCK_RETRIES = 5
CREATE_LOCK_RETRY_SECS = 0.05

Ticket = dict[str, Any]


class RegistryBusy(Exception):
    """The ticket registry is busy (lock held by another process)."""

    def __init__(self, lock_path: Path) -> None:
        super().__init__(f"ticket registry is busy: {lock_path}")


class RegistryCorrupt(ValueError):
    """The ticket registry file is unreadable and refusing to overwrite it."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"ticket registry {path} is unreadable; refusing to overwrite it")


def home_dir() -> Path:
    """The registry home: $FLOW3_HOME when non-empty, else ~/.claude/flow3. Never created."""
    raw = os.environ.get("FLOW3_HOME")
    return Path(raw) if raw else Path.home() / ".claude" / "flow3"


def _path(repo: str) -> Path:
    """The tickets.json path for the repo. Never creates directories."""
    if not repo or "/" in repo or repo in (".", ".."):
        raise ValueError(f"bad repo name: {repo!r}")
    return home_dir() / repo / "tickets.json"


def _lock_path(repo: str) -> Path:
    """The tickets.lock path for the repo. Never creates directories."""
    if not repo or "/" in repo or repo in (".", ".."):
        raise ValueError(f"bad repo name: {repo!r}")
    return home_dir() / repo / "tickets.lock"


@contextlib.contextmanager
def _locked(repo: str, retries: Optional[int]) -> Iterator[None]:
    """Hold an exclusive flock on the repo's tickets.lock.

    With retries=None, block indefinitely. With an int, retry that many times with
    CREATE_LOCK_RETRY_SECS sleeps between attempts, then raise RegistryBusy.
    Creates the lock file and repo directory if needed.
    """
    lock_path = _lock_path(repo)
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    if retries is None:
        # Blocking acquire
        fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)
    else:
        # Non-blocking acquire with retries. The fd is closed on every failed attempt, and the
        # body runs outside the retry loop's exception handlers, so an error raised by the caller
        # is never mistaken for a lock failure and retried.
        import time
        acquired_fd: Optional[int] = None
        for attempt in range(retries + 1):
            try:
                fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
            except OSError:
                fd = None
            if fd is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired_fd = fd
                except OSError:
                    os.close(fd)
            if acquired_fd is not None:
                break
            if attempt < retries:
                time.sleep(CREATE_LOCK_RETRY_SECS)

        if acquired_fd is not None:
            try:
                yield
            finally:
                os.close(acquired_fd)
            return

        raise RegistryBusy(lock_path)


def load(repo: str) -> list[Ticket]:
    """Every ticket recorded for ``repo`` (including removed), in the order added.

    A missing or corrupt file, or a non-list, gives ``[]``, with one logging warning for a corrupt file.
    Never creates a directory.
    """
    path = _path(repo)
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
        if isinstance(data, list):
            return list(data)
        else:
            log.warning("flow3: ticket registry %s is not a JSON list", path)
            return []
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        log.warning("flow3: ticket registry %s is unreadable: %s", path, " ".join(str(exc).split())[:200])
        return []


def _load_strict(repo: str) -> list[Ticket]:
    """Load and validate strictly for use by mutators. Missing file gives []. Corrupt raises RegistryCorrupt."""
    path = _path(repo)
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
        if not isinstance(data, list):
            raise RegistryCorrupt(path)
        return list(data)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        raise RegistryCorrupt(path) from exc


def _save(repo: str, rows: list[Ticket]) -> None:
    """Write rows as JSON to tickets.json atomically."""
    path = _path(repo)
    text = json.dumps(rows)
    atomic_write_text(path, text)


def source_of(row: Ticket) -> str:
    """The row's source, defaulting to 'tower' for legacy rows."""
    return row.get("source") or "tower"


def _check_priority(priority: str) -> None:
    if priority not in PRIORITIES:
        raise ValueError("invalid priority %r (use one of: %s)" % (priority, ", ".join(PRIORITIES)))


def _find(rows: list[Ticket], issue: int) -> Ticket:
    for row in rows:
        if row["issue"] == issue:
            return row
    raise KeyError(issue)


def _has_cycle(rows: list[Ticket], issue: int, deps: list[int]) -> bool:
    """True if adding ``issue`` with ``deps`` would let ``issue`` reach itself."""
    graph = {r["issue"]: list(r.get("depends_on", [])) for r in rows
             if r["issue"] != issue and r.get("state") != "removed"}
    stack = list(deps)
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if node == issue:
            return True
        if node in seen:
            continue
        seen.add(node)
        stack.extend(graph.get(node, []))
    return False


def _parse_iso(ts: Any) -> Optional[datetime.datetime]:
    """Parse an ISO-8601 timestamp; a trailing ``Z`` means UTC and a naive time is taken as UTC.

    Returns None for anything that is not a non-empty string in ISO form.
    """
    if not isinstance(ts, str) or not ts:
        return None
    try:
        dt = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)


def _iso(now: datetime.datetime) -> str:
    """Format a datetime as ISO-8601 UTC."""
    return now.astimezone(datetime.timezone.utc).isoformat()


def _ensure_locked(
    rows: list[Ticket],
    issue: int,
    title: str,
    *,
    state: str,
    source: str,
    priority: Optional[str] = None,
    epic: Optional[str] = None,
    depends_on: Optional[list[int]] = None,
    stamp: str,
) -> tuple[Ticket, bool]:
    """Lock-free upsert logic. Mutates rows in place. Returns (row, changed)."""
    if not depends_on:
        depends_on = []

    # Validation
    if state not in STATES:
        raise ValueError("invalid state %r (use one of: %s)" % (state, ", ".join(STATES)))
    if source not in SOURCES:
        raise ValueError("invalid source %r (use one of: %s)" % (source, ", ".join(SOURCES)))
    if priority is not None:
        _check_priority(priority)
    if _has_cycle(rows, issue, depends_on):
        raise ValueError("dependency cycle: issue %s cannot depend on %s" % (issue, depends_on))

    # Find existing row
    existing_idx = None
    existing_row = None
    for idx, row in enumerate(rows):
        if row["issue"] == issue:
            existing_idx = idx
            existing_row = row
            break

    # No row: append new one
    if existing_row is None:
        new_row: Ticket = {
            "issue": issue,
            "title": title,
            "priority": priority or "normal",
            "depends_on": depends_on,
            "epic": epic,
            "added": stamp,
            "state": state,
            "source": source,
        }
        rows.append(new_row)
        return new_row, True

    # Existing row: apply rules
    # Rule 1a: Tower add on a row flow3 (or backfill) recorded -> adopt it. Tower's priority, epic and
    # dependencies are recorded; state, source, title and added are kept, so it never enters the queue.
    if (source == "tower" and state == "queued" and existing_row.get("state") != "removed"
            and source_of(existing_row) != "tower"):
        existing_row.update(priority=priority or "normal", epic=epic, depends_on=depends_on)
        if not existing_row.get("title") and title:
            existing_row["title"] = title
        return existing_row, True

    # Rule 1: Caller is tower/queued and existing Tower row is not removed -> error
    if source == "tower" and state == "queued" and existing_row.get("state") != "removed":
        raise ValueError(f"issue {issue} is already recorded")

    # Rule 2: Caller is tower/queued and existing is removed -> replace
    if source == "tower" and state == "queued" and existing_row.get("state") == "removed":
        new_row = {
            "issue": issue,
            "title": title,
            "priority": priority or "normal",
            "depends_on": depends_on,
            "epic": epic,
            "added": stamp,
            "state": state,
            "source": source,
        }
        assert existing_idx is not None
        rows[existing_idx] = new_row
        return new_row, True

    # Rule 3: Caller state=launched and existing state=launched -> no change
    if state == "launched" and existing_row.get("state") == "launched":
        return existing_row, False

    # Rule 4: Caller state=launched and existing state != launched -> reactivate
    if state == "launched" and existing_row.get("state") != "launched":
        existing_row.update(
            state="launched",
            attempts=0,
            last_error=None,
            next_attempt_at=None,
            launched_at=None,
        )
        return existing_row, True

    # Fallback: just update
    existing_row.update(state=state, source=source)
    return existing_row, True


def ensure(
    repo: str,
    issue: int,
    title: str,
    *,
    state: str,
    source: str,
    priority: Optional[str] = None,
    epic: Optional[str] = None,
    depends_on: Optional[Iterable[int]] = None,
    now: Optional[str] = None,
    lock_retries: Optional[int] = None,
) -> Ticket:
    """Public upsert: ensure a row exists or update it."""
    if depends_on is None:
        depends_on_list: list[int] = []
    else:
        depends_on_list = [int(d) for d in depends_on]

    stamp = now if now is not None else datetime.datetime.now(datetime.timezone.utc).isoformat()

    with _locked(repo, lock_retries):
        rows = _load_strict(repo)
        row, changed = _ensure_locked(
            rows,
            issue,
            title,
            state=state,
            source=source,
            priority=priority,
            epic=epic,
            depends_on=depends_on_list,
            stamp=stamp,
        )
        if changed:
            _save(repo, rows)

    return row


def add(
    repo: str,
    issue: int,
    title: str = "",
    priority: str = "normal",
    depends_on: Iterable[int] = (),
    epic: Optional[str] = None,
    now: Optional[str] = None,
) -> Ticket:
    """Record a new queued ticket and return it.

    Raises ValueError (one line) for a bad priority, a dependency cycle (including self-dependency)
    or an issue already recorded by Tower and not removed. Re-adding a removed issue replaces it.
    A live row that flow3 or backfill recorded is adopted instead: Tower's priority, epic and
    depends_on are written onto it, its state and source are kept, and it is returned.
    """
    return ensure(
        repo,
        issue,
        title,
        state="queued",
        source="tower",
        priority=priority,
        depends_on=depends_on,
        epic=epic,
        now=now,
    )


def set_priority(repo: str, issue: int, priority: str) -> Ticket:
    """Change a ticket's priority. ValueError for a bad priority, KeyError for an unknown issue."""
    _check_priority(priority)

    with _locked(repo, None):
        rows = _load_strict(repo)
        try:
            existing = _find(rows, issue)
        except KeyError:
            # Try to get flow status and backfill
            status_info = _flow_status(repo, issue)
            if status_info is None:
                raise KeyError(issue)

            status, title = status_info
            # Create a backfill row
            stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
            row, changed = _ensure_locked(
                rows,
                issue,
                title,
                state="done" if status == "done" else "launched",
                source="backfill",
                priority=priority,
                stamp=stamp,
            )
            if changed:
                _save(repo, rows)
            return row

        # Update existing row
        existing["priority"] = priority
        _save(repo, rows)
        return existing


def set_epic(repo: str, issue: int, epic: Optional[str]) -> Ticket:
    """Set or clear (None) a ticket's epic label. KeyError for an unknown issue."""
    with _locked(repo, None):
        rows = _load_strict(repo)
        try:
            existing = _find(rows, issue)
        except KeyError:
            # Try to get flow status and backfill
            status_info = _flow_status(repo, issue)
            if status_info is None:
                raise KeyError(issue)

            status, title = status_info
            # Create a backfill row
            stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
            row, changed = _ensure_locked(
                rows,
                issue,
                title,
                state="done" if status == "done" else "launched",
                source="backfill",
                epic=epic,
                stamp=stamp,
            )
            if changed:
                _save(repo, rows)
            return row

        # Update existing row
        existing["epic"] = epic
        _save(repo, rows)
        return existing


def _flow_status(repo: str, issue: int) -> Optional[tuple[str, str]]:
    """Scan for flow status (non-creating). Returns (status, title) or None."""
    # Import here to avoid circular dependency
    from scripts.flow3.state import FlowDir

    repo_path = home_dir() / repo
    if not repo_path.is_dir():
        return None

    try:
        dirs = sorted(repo_path.iterdir())
    except OSError:
        return None

    for child in dirs:
        if not child.is_dir() or child.name.startswith("_"):
            continue

        try:
            fd = FlowDir(child)
            doc = fd.load()
            if int(doc.get("issue") or 0) == issue:
                st = fd.flow_state()
                return (st.status, str(doc.get("title") or ""))
        except Exception:
            continue

    return None


def set_state(repo: str, issue: int, state: str, **extra: Any) -> Ticket:
    """Set a ticket's state (queued, launched, launch_failed, done or removed), for the orchestrator.

    ``extra`` fields are stored on the ticket too. ValueError for an unknown state, KeyError for an
    unknown issue.
    """
    if state not in STATES:
        raise ValueError("invalid state %r (use one of: %s)" % (state, ", ".join(STATES)))

    with _locked(repo, None):
        rows = _load_strict(repo)
        row = _find(rows, issue)
        row.update(state=state, **extra)
        _save(repo, rows)

    return row


def mark_launched(repo: str, issue: int, now: datetime.datetime) -> Ticket:
    """Record a real (not dry-run) launch: state launched, with ``launched_at``."""
    return set_state(repo, issue, "launched", launched_at=_iso(now), next_attempt_at=None)


def launch_failed(repo: str, issue: int, error: str, now: datetime.datetime) -> Ticket:
    """Count one failed launch attempt.

    The ticket stays queued with ``next_attempt_at`` pushed out by an exponential backoff
    (30 s, 60 s, 120 s ... capped at 600 s) until ``MAX_LAUNCH_ATTEMPTS`` attempts have failed; then
    it becomes ``launch_failed`` and is not tried again until ``requeue``. ``attempts`` and
    ``last_error`` are kept either way. KeyError for an unknown issue.
    """
    with _locked(repo, None):
        rows = _load_strict(repo)
        row = _find(rows, issue)
        attempts = int(row.get("attempts") or 0) + 1
        delay = min(BACKOFF_BASE_SECS * 2 ** (attempts - 1), BACKOFF_MAX_SECS)
        row.update(
            attempts=attempts,
            last_error=str(error),
            launched_at=None,
            next_attempt_at=_iso(now + datetime.timedelta(seconds=delay)),
            state="launch_failed" if attempts >= MAX_LAUNCH_ATTEMPTS else "queued",
        )
        _save(repo, rows)

    return row


def requeue(repo: str, issue: int) -> Ticket:
    """Put a launch_failed (or stuck launched) ticket back in the queue with a fresh attempt count.

    ValueError when the ticket is done or removed, or was not queued by Tower.
    KeyError for an unknown issue.
    """
    with _locked(repo, None):
        rows = _load_strict(repo)
        row = _find(rows, issue)

        # Check if it's a tower row
        if source_of(row) != "tower":
            raise ValueError(f"issue {issue} was not queued by Tower and cannot be requeued")

        if row.get("state") in ("done", "removed"):
            raise ValueError("issue %s is %s and cannot be requeued" % (issue, row.get("state")))

        row.update(state="queued", attempts=0, last_error=None, next_attempt_at=None, launched_at=None)
        _save(repo, rows)

    return row


def remove(repo: str, issue: int) -> Ticket:
    """Mark a ticket removed (it stays in load()). KeyError for an unknown issue."""
    return set_state(repo, issue, "removed")


def priority_of(repo: str, issue: int) -> str:
    """The ticket's priority; ``normal`` for an issue the tower never added."""
    for row in load(repo):
        if row["issue"] == issue:
            return str(row.get("priority", "normal"))
    return "normal"


def next_to_launch(
    tickets: list[Ticket],
    flows: list[dict[str, Any]],
    max_running: int,
    now: Optional[datetime.datetime] = None,
) -> dict[str, list[Any]]:
    """Pick the queued Tower tickets to launch now, and report those blocked by a stopped dependency.

    Pure. Ready means every dependency has a flow row with status ``done``. A queued ticket with a
    dependency whose flow is ``stopped`` is blocked (``{"issue", "blocker"}``, first stopped
    dependency in declared order) and never launched. A queued ticket that already has a flow which
    is not done is never launched again (flow3 already owns it). With ``now``, a ticket whose
    ``next_attempt_at`` is still in the future (launch backoff) is skipped. Launch order is
    priority, then ``added``, then input position, capped at ``max_running`` minus the flows that
    are ``running``. Only Tower-sourced rows (source == "tower") are considered.
    """
    status = {f["issue"]: f.get("status") for f in flows}
    has_flow = {f["issue"] for f in flows if f.get("status") not in ("done", "unreadable")}
    running = sum(1 for f in flows if f.get("status") == "running")
    slots = max(0, max_running - running)
    rank = {p: i for i, p in enumerate(PRIORITIES)}
    ready: list[tuple[int, str, int, Ticket]] = []
    blocked: list[dict[str, int]] = []

    for pos, tk in enumerate(tickets):
        # Only consider Tower rows
        if source_of(tk) != "tower":
            continue

        if tk.get("state") != "queued" or tk["issue"] in has_flow:
            continue

        retry_at = _parse_iso(tk.get("next_attempt_at"))
        if now is not None and retry_at is not None and retry_at > now:
            continue

        deps = list(tk.get("depends_on", []))
        stopped = next((d for d in deps if status.get(d) == "stopped"), None)
        if stopped is not None:
            blocked.append({"issue": tk["issue"], "blocker": stopped})
        elif all(status.get(d) == "done" for d in deps):
            ready.append(
                (
                    rank.get(tk.get("priority", "normal"), rank["normal"]),
                    str(tk.get("added", "")),
                    pos,
                    tk,
                )
            )

    ready.sort(key=lambda r: r[:3])
    return {"launch": [r[3] for r in ready[:slots]], "blocked": blocked}


def backfill(repo: str, legacy_rows: Iterable[Ticket] = ()) -> dict[str, list[int]]:
    """One-time import of legacy rows and auto-discovered flows. Returns mapping of action -> issues.

    One lock hold for the whole operation. Never calls the public ensure (no second lock).
    """
    result: dict[str, list[int]] = {"imported": [], "skipped": [], "backfilled": []}

    with _locked(repo, None):
        rows = _load_strict(repo)
        any_changed = False

        # Phase 1: Import legacy rows whose issue has no row
        for legacy in legacy_rows:
            legacy_issue = legacy.get("issue")
            if legacy_issue is None:
                continue

            if any(r["issue"] == legacy_issue for r in rows):
                result["skipped"].append(int(legacy_issue))
            else:
                # Copy legacy row with source set
                new_row = dict(legacy)
                if "source" not in new_row:
                    new_row["source"] = "tower"
                rows.append(new_row)
                result["imported"].append(int(legacy_issue))
                any_changed = True

        # Phase 2: Scan for unrecorded flow dirs
        repo_path = home_dir() / repo
        if repo_path.is_dir():
            from scripts.flow3.state import FlowDir

            try:
                flow_dirs = sorted(repo_path.iterdir())
            except OSError:
                flow_dirs = []

            for flow_dir in flow_dirs:
                if not flow_dir.is_dir() or flow_dir.name.startswith("_"):
                    continue

                try:
                    fd = FlowDir(flow_dir)
                    doc = fd.load()
                    flow_issue = int(doc.get("issue") or 0)

                    if flow_issue and not any(r["issue"] == flow_issue for r in rows):
                        # This flow has no row; create one
                        st = fd.flow_state()
                        stamp = doc.get("created") or datetime.datetime.now(datetime.timezone.utc).isoformat()

                        _ensure_locked(
                            rows,
                            flow_issue,
                            str(doc.get("title") or ""),
                            state="done" if st.status == "done" else "launched",
                            source="backfill",
                            stamp=str(stamp),
                        )
                        result["backfilled"].append(flow_issue)
                        any_changed = True
                except Exception:
                    # Skip flows with errors
                    continue

        if any_changed:
            _save(repo, rows)

    return result


__all__ = [
    "PRIORITIES",
    "STATES",
    "SOURCES",
    "MAX_LAUNCH_ATTEMPTS",
    "BACKOFF_BASE_SECS",
    "BACKOFF_MAX_SECS",
    "CREATE_LOCK_RETRIES",
    "CREATE_LOCK_RETRY_SECS",
    "Ticket",
    "RegistryBusy",
    "RegistryCorrupt",
    "home_dir",
    "load",
    "ensure",
    "add",
    "set_priority",
    "set_epic",
    "set_state",
    "mark_launched",
    "launch_failed",
    "requeue",
    "remove",
    "priority_of",
    "next_to_launch",
    "backfill",
    "source_of",
]
