"""The orchestrator's own record of tickets: priority, dependencies, epic label, state.

Persisted at ``<repo>/tickets.json`` (a JSON list, written atomically under ``tickets.lock``).
``next_to_launch`` is pure: the orchestrator feeds it ``load()`` and the flow rows.
"""
from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any, ContextManager, Iterable, Optional

from .paths import repo_dir
from .store import atomic_write_json, locked, read_json
from .util import parse_iso

PRIORITIES = ("urgent", "high", "normal", "low")
STATES = ("queued", "launched", "launch_failed", "done", "removed")
MAX_LAUNCH_ATTEMPTS = 3
BACKOFF_BASE_SECS = 30
BACKOFF_MAX_SECS = 600

Ticket = dict[str, Any]


def _path(repo: str) -> Path:
    return repo_dir(repo) / "tickets.json"


def _lock(repo: str) -> ContextManager[None]:
    return locked(repo_dir(repo) / "tickets.lock")


def load(repo: str) -> list[Ticket]:
    """Every ticket recorded for ``repo`` (including removed), in the order added."""
    data = read_json(_path(repo), [])
    return list(data) if isinstance(data, list) else []


def _save(repo: str, rows: list[Ticket]) -> None:
    atomic_write_json(_path(repo), rows)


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
    or an issue that is already recorded and not removed. Re-adding a removed issue replaces it.
    """
    _check_priority(priority)
    deps = [int(d) for d in depends_on]
    stamp = now if now is not None else datetime.datetime.now(datetime.timezone.utc).isoformat()
    with _lock(repo):
        rows = load(repo)
        existing = next((r for r in rows if r["issue"] == issue), None)
        if existing is not None and existing.get("state") != "removed":
            raise ValueError("issue %s is already recorded" % (issue,))
        if _has_cycle(rows, issue, deps):
            raise ValueError("dependency cycle: issue %s cannot depend on %s" % (issue, deps))
        rec: Ticket = {"issue": issue, "title": title, "priority": priority, "depends_on": deps,
                       "epic": epic, "added": stamp, "state": "queued"}
        if existing is not None:
            rows[rows.index(existing)] = rec
        else:
            rows.append(rec)
        _save(repo, rows)
    return rec


def _update(repo: str, issue: int, **changes: Any) -> Ticket:
    with _lock(repo):
        rows = load(repo)
        row = _find(rows, issue)
        row.update(changes)
        _save(repo, rows)
    return row


def set_priority(repo: str, issue: int, priority: str) -> Ticket:
    """Change a ticket's priority. ValueError for a bad priority, KeyError for an unknown issue."""
    _check_priority(priority)
    return _update(repo, issue, priority=priority)


def set_epic(repo: str, issue: int, epic: Optional[str]) -> Ticket:
    """Set or clear (None) a ticket's epic label. KeyError for an unknown issue."""
    return _update(repo, issue, epic=epic)


def set_state(repo: str, issue: int, state: str, **extra: Any) -> Ticket:
    """Set a ticket's state (queued, launched, launch_failed, done or removed), for the orchestrator.

    ``extra`` fields are stored on the ticket too. ValueError for an unknown state, KeyError for an
    unknown issue.
    """
    if state not in STATES:
        raise ValueError("invalid state %r (use one of: %s)" % (state, ", ".join(STATES)))
    return _update(repo, issue, state=state, **extra)


def _iso(now: datetime.datetime) -> str:
    return now.astimezone(datetime.timezone.utc).isoformat()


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
    with _lock(repo):
        rows = load(repo)
        row = _find(rows, issue)
        attempts = int(row.get("attempts") or 0) + 1
        delay = min(BACKOFF_BASE_SECS * 2 ** (attempts - 1), BACKOFF_MAX_SECS)
        row.update(attempts=attempts, last_error=str(error), launched_at=None,
                   next_attempt_at=_iso(now + datetime.timedelta(seconds=delay)),
                   state="launch_failed" if attempts >= MAX_LAUNCH_ATTEMPTS else "queued")
        _save(repo, rows)
    return row


def requeue(repo: str, issue: int) -> Ticket:
    """Put a launch_failed (or stuck launched) ticket back in the queue with a fresh attempt count.

    ValueError when the ticket is done or removed, KeyError for an unknown issue.
    """
    with _lock(repo):
        rows = load(repo)
        row = _find(rows, issue)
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
    tickets: list[Ticket], flows: list[dict[str, Any]], max_running: int,
    now: Optional[datetime.datetime] = None,
) -> dict[str, list[Any]]:
    """Pick the queued tickets to launch now, and report those blocked by a stopped dependency.

    Pure. Ready means every dependency has a flow row with status ``done``. A queued ticket with a
    dependency whose flow is ``stopped`` is blocked (``{"issue", "blocker"}``, first stopped
    dependency in declared order) and never launched. A queued ticket that already has a flow which
    is not done is never launched again (flow3 already owns it). With ``now``, a ticket whose
    ``next_attempt_at`` is still in the future (launch backoff) is skipped. Launch order is
    priority, then ``added``, then input position, capped at ``max_running`` minus the flows that
    are ``running``.
    """
    status = {f["issue"]: f.get("status") for f in flows}
    has_flow = {f["issue"] for f in flows if f.get("status") not in ("done", "unreadable")}
    running = sum(1 for f in flows if f.get("status") == "running")
    slots = max(0, max_running - running)
    rank = {p: i for i, p in enumerate(PRIORITIES)}
    ready: list[tuple[int, str, int, Ticket]] = []
    blocked: list[dict[str, int]] = []
    for pos, tk in enumerate(tickets):
        if tk.get("state") != "queued" or tk["issue"] in has_flow:
            continue
        retry_at = parse_iso(tk.get("next_attempt_at"))
        if now is not None and retry_at is not None and retry_at > now:
            continue
        deps = list(tk.get("depends_on", []))
        stopped = next((d for d in deps if status.get(d) == "stopped"), None)
        if stopped is not None:
            blocked.append({"issue": tk["issue"], "blocker": stopped})
        elif all(status.get(d) == "done" for d in deps):
            ready.append((rank.get(tk.get("priority", "normal"), rank["normal"]),
                          str(tk.get("added", "")), pos, tk))
    ready.sort(key=lambda r: r[:3])
    return {"launch": [r[3] for r in ready[:slots]], "blocked": blocked}
