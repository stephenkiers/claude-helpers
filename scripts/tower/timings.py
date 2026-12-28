"""Per-repo timing log for orchestrator ticks and snapshots.

Each record is one JSON line in ``$TOWER_HOME/<repo>/timings.jsonl``:
  {"v": 1, "time": ISO-8601 UTC, "kind": "tick" | "snapshot", "repo": str,
   "ms": float, "flows": int | None, "read_ms": float | None (tick only)}

Field meanings:
  ms       wall time of the whole tick or snapshot build, in milliseconds.
  flows    tick: the readable flows (status not "unreadable") seen by the tick's first read.
           snapshot: the same rule as tick (flows that are not 'unreadable'); null
           when the repo's read failed. Such records stay in the log but are left
           out of summaries.
  read_ms  tick only: total time spent reading flows in one tick. tick() reads
           twice (before and after consuming commands), so this is the sum of
           both reads. The slow-read rule compares it to a poll-interval budget.
           Null when the tick did not complete both reads.

Only ``tick`` and ``snapshot`` are stored kinds. ``read`` is a derived group
(see GROUP_READ), never written as a record.

Writes never raise: an unwritable log is logged once and otherwise ignored.
"""
from __future__ import annotations

import logging
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Optional, TypeGuard

from . import store
from .paths import repo_dir

log = logging.getLogger("tower")

VERSION = 1
# KEEP: how many lines survive a trim of the log.
KEEP = 2000
# HIGH_WATER > KEEP so the file is rewritten only about once per 500 appends, not on every append.
HIGH_WATER = 2500
# RECENT: the window `tower timings` summarises (last N records per repo and kind).
RECENT = 100
# SLOW_FRACTION: the share of a poll interval that a tick's flow reads may use before Tower shows the slow-read badge.
SLOW_FRACTION = 0.10
Kind = Literal["tick", "snapshot"]
KIND_TICK: Kind = "tick"
KIND_SNAPSHOT: Kind = "snapshot"
# Derived group, not a record kind: read_recent builds it from tick rows' read_ms and never stores it.
GROUP_READ = "read"
GROUPS = (KIND_TICK, GROUP_READ, KIND_SNAPSHOT)

# Repos whose unwritable log has already been logged once; later failures log at debug level.
_warned: set[str] = set()

# Callers must call timings.clock() through the module so tests can patch it.
clock: Callable[[], float] = time.perf_counter


def log_path(repo: str) -> Path:
    return repo_dir(repo) / "timings.jsonl"


def elapsed_ms(start: float, end: float) -> float:
    return round(max(0.0, (end - start) * 1000), 1)


def record(
    repo: str,
    kind: Kind,
    ms: float,
    flows: Optional[int],
    read_ms: Optional[float] = None,
    now: Optional[datetime] = None,
) -> None:
    """Append one timing record. Never raises."""
    try:
        when = now if now is not None else datetime.now(timezone.utc)
        row: dict[str, Any] = {
            "v": VERSION,
            "time": when.isoformat(),
            "kind": kind,
            "repo": repo,
            "ms": ms,
            "flows": flows,
        }
        if kind == KIND_TICK:
            row["read_ms"] = read_ms
        store.append_jsonl_bounded(log_path(repo), row, KEEP, HIGH_WATER)
    except Exception as exc:
        if repo in _warned:
            log.debug("tower: could not record timing for %s: %s", repo, exc)
        else:
            _warned.add(repo)
            log.warning("tower: could not record timing for %s: %s", repo, exc)


def _is_number(value: Any) -> TypeGuard[float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def threshold_ms(poll_secs: Optional[float]) -> Optional[float]:
    if not _is_number(poll_secs) or poll_secs <= 0:
        return None
    return round(SLOW_FRACTION * poll_secs * 1000, 1)


def slow(ms: Optional[float], poll_secs: Optional[float]) -> bool:
    if ms is None:
        return False
    limit = threshold_ms(poll_secs)
    if limit is None:
        return False
    return ms > limit


def read_recent(repo: str, limit: int = RECENT) -> dict[str, list[dict[str, Any]]]:
    """Return the last ``limit`` valid rows per group: 'tick', 'read' and 'snapshot'.

    Returns {} when there is no log, or when it cannot be read (a warning is logged). Never raises OSError.
    """
    groups, err = read_recent_checked(repo, limit)
    if err is not None:
        log.warning("tower: could not read timings for %s: %s", repo, err)
    return groups


def read_recent_checked(repo: str, limit: int = RECENT) -> tuple[dict[str, list[dict[str, Any]]], Optional[str]]:
    """Like read_recent, but reports a read failure instead of logging it.

    Returns (groups, None) on success, and ({}, str(exc)) when the log cannot be read. Never raises OSError.
    """
    try:
        rows, _bad = store.read_jsonl(log_path(repo))
    except OSError as exc:
        return {}, str(exc)
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind = row.get("kind")
        ms = row.get("ms")
        if kind not in (KIND_TICK, KIND_SNAPSHOT):
            continue
        if not _is_number(ms) or ms < 0:
            continue
        if kind == KIND_SNAPSHOT and row.get("flows") is None:
            continue
        groups.setdefault(kind, []).append({"ms": ms, "time": row.get("time")})
        if kind == KIND_TICK:
            read_ms = row.get("read_ms")
            if _is_number(read_ms) and read_ms >= 0:
                groups.setdefault(GROUP_READ, []).append({"ms": read_ms, "time": row.get("time")})
    return {name: items[-limit:] for name, items in groups.items()}, None


def summarise(rows: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not rows:
        return None
    values = [float(r["ms"]) for r in rows]
    return {
        "n": len(values),
        "median_ms": statistics.median(values),
        "max_ms": max(values),
    }


def latest_tick(repo: str) -> dict[str, Optional[float]]:
    """Timing fields from ``<repo>/orchestrator.json``; each is a number or None."""
    try:
        data = store.read_json(repo_dir(repo) / "orchestrator.json")
    except OSError:
        data = None
    if not isinstance(data, dict):
        data = {}

    def pick(key: str) -> Optional[float]:
        value = data.get(key)
        return value if _is_number(value) else None

    return {
        "tick_ms": pick("last_tick_ms"),
        "read_ms": pick("last_read_ms"),
        "poll_secs": pick("poll_secs"),
    }
