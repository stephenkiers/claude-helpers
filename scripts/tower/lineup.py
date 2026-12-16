"""The test lineup: which checks run and wait in the per-repo check queue, and which flow owns each.

Read-only. The queue itself (reading, liveness, ordering) is ``scripts.workflow.check_queue.status``, the
single source of truth; this module only reshapes its answer and joins each ticket to a flow by worktree.
``status`` also prunes tickets of dead processes, which is the queue's own housekeeping. Nothing else is
written. The pid and start time of a ticket are never passed on.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from scripts.workflow import check_queue

from . import reader
from .util import exc_line

log = logging.getLogger("tower")

CACHE_SECS = 2.0


def _real(path: Any) -> Optional[str]:
    if not isinstance(path, str) or not path:
        return None
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return None


def _num(value: Any) -> Optional[float]:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _flows_by_worktree(repos: List[str]) -> Dict[str, Dict[str, Any]]:
    """Readable flows by the realpath of their recorded worktree."""
    out: Dict[str, Dict[str, Any]] = {}
    for repo in repos:
        try:
            rows = reader.snapshot(repo).get("flows") or []
        except Exception as exc:
            log.warning("tower: lineup could not read flows of %s: %s", repo, exc_line(exc))
            continue
        for row in rows:
            if not isinstance(row, dict) or row.get("status") == "unreadable":
                continue
            wt = _real(reader.worktree_path(row))
            if wt is None:
                continue
            out[wt] = {"repo": row.get("repo") or repo, "name": row.get("name"),
                       "issue": row.get("issue"), "title": row.get("title")}
    return out


def _match(cwd: Optional[str], flows: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The flow whose worktree is the ticket's cwd (or the nearest one containing it)."""
    if cwd is None:
        return None
    if cwd in flows:
        return flows[cwd]
    best: Optional[str] = None
    for wt in flows:
        if cwd.startswith(wt.rstrip(os.sep) + os.sep) and (best is None or len(wt) > len(best)):
            best = wt
    return flows[best] if best is not None else None


def build(repos: List[str], now: Optional[float] = None,
          status: Callable[..., Any] = check_queue.status,
          repo_for_key: Optional[Callable[[str], Optional[str]]] = None) -> List[Dict[str, Any]]:
    """Every live ticket, per queue running first and then waiting in grant order; never raises.

    Each row also carries what an edit needs: the queue ``key`` and its ``lane`` (main or short), the ticket file name (``ticket``), its
    ``enqueued`` time, its effective ``band``, whether it was ``moved`` (or pinned by a move), its queue ``score``
    at ``now`` and whether a ticket's score record is behind it (``scored``), whether it is ``movable``, the Tower
    repo a command for it goes to (``tower_repo``, from ``repo_for_key``) and the queue's typical run time and
    wait ceiling. Still no pid or start time.
    """
    now = time.time() if now is None else now
    try:
        queues = status(None)
    except Exception as exc:
        log.warning("tower: check queue status failed: %s", exc_line(exc))
        return []
    if not isinstance(queues, dict) or not any(queues.values()):
        return []
    flows = _flows_by_worktree(repos)
    out: List[Dict[str, Any]] = []
    for key in sorted(queues):
        entry = queues[key]
        if not isinstance(entry, dict):
            continue
        running = [t for t in (entry.get("running") or []) if isinstance(t, dict)]
        waiting = [t for t in (entry.get("waiting") or []) if isinstance(t, dict)]
        rows: List[Dict[str, Any]] = []
        tower_repo = repo_for_key(key) if repo_for_key is not None else None
        typical = check_queue.typical_run_secs(key)
        ceiling = check_queue.max_wait_ceiling()
        for state, t in [("running", t) for t in running] + [("waiting", t) for t in waiting]:
            cwd = t.get("cwd") if isinstance(t.get("cwd"), str) else None
            enq, granted = _num(t.get("enqueued")), _num(t.get("granted"))
            since = granted if granted is not None else enq
            limit = t.get("limit")
            rows.append({
                "repo": t.get("repo") or "-",
                "label": str(t.get("label") or ""),
                "worktree": cwd,
                "state": state,
                "position": None,
                "priority": "gate" if t.get("priority") == check_queue.PRIORITY_GATE else "normal",
                "limit": limit if isinstance(limit, int) and not isinstance(limit, bool) else None,
                "waiting_secs": round(max(0.0, now - enq), 1) if state == "waiting" and enq is not None else None,
                "running_secs": (round(max(0.0, now - since), 1)
                                 if state == "running" and since is not None else None),
                "flow": _match(_real(cwd), flows),
                "behind": None,
                "key": key,
                "lane": check_queue.lane_of_key(key),
                "ticket": str(t.get("_file") or ""),
                "enqueued": enq,
                "band": check_queue.band_of(t),
                "moved": check_queue.is_moved(t),
                "score": check_queue.ticket_total(t, now),
                "scored": check_queue.ticket_scored(t),
                "movable": state == "waiting" and "priority" in t and enq is not None,
                "tower_repo": tower_repo,
                "typical_secs": round(typical, 1) if typical is not None else None,
                "ceiling_secs": ceiling,
            })
        position = 0
        for i, row in enumerate(rows):
            if row["state"] != "waiting":
                continue
            position += 1
            row["position"] = position
            ahead = rows[i - 1] if i > 0 else None  # the last running ticket, or the waiter before this one
            if ahead is not None:
                row["behind"] = {"label": ahead["label"], "worktree": ahead["worktree"],
                                 "issue": (ahead["flow"] or {}).get("issue")}
        out.extend(rows)
    return out


class Lineup:
    """``build`` behind a short cache, so several browser tabs share one ``status`` call."""

    def __init__(self, ttl: float = CACHE_SECS) -> None:
        self._ttl = ttl
        self._lock = threading.Lock()
        self._at = 0.0
        self._value: List[Dict[str, Any]] = []
        self._built = False

    def get(self, repos: List[str],
            repo_for_key: Optional[Callable[[str], Optional[str]]] = None) -> List[Dict[str, Any]]:
        with self._lock:  # one slow status call makes later callers wait for it, not repeat it
            if self._built and time.monotonic() - self._at < self._ttl:
                return self._value
            self._value = build(repos, repo_for_key=repo_for_key)
            self._at = time.monotonic()
            self._built = True
            return self._value


__all__ = ["build", "Lineup", "CACHE_SECS"]
