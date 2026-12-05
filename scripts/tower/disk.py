"""Tower disk report: worktree sizes beside ticket state. Report only; nothing is ever deleted.

``report(repo, flows, now)`` returns one row per flow that has a worktree. Sizes come from
``du -sk`` (argv list, with a timeout) and are cached for ten minutes in
``<repo dir>/disk-cache.json``. A du failure or timeout never raises: the size is None and
``du_error`` says why.
"""
from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .paths import repo_dir
from .reader import worktree_path
from .store import atomic_write_json, read_json
from .timeline import in_state_secs

BUILD_DIRS = ("target", "node_modules", "dist", ".venv")
CACHE_SECS = 600
DU_TIMEOUT_SECS = 60
WAITING_DROP_SECS = 86400


def _du_kb(path: Path) -> tuple[Optional[int], str]:
    """Return (kilobytes, "") from ``du -sk``, or (None, reason) on any failure."""
    try:
        proc = subprocess.run(
            ["du", "-sk", str(path)], capture_output=True, text=True, timeout=DU_TIMEOUT_SECS, check=False
        )
    except subprocess.TimeoutExpired:
        return None, "du timed out after %ds on %s" % (DU_TIMEOUT_SECS, path)
    except OSError as exc:
        return None, "du could not run: %s" % exc
    # du exits non-zero on any unreadable entry yet still prints a total; use it when present.
    out = proc.stdout.split()
    if out:
        try:
            return int(out[0]), ""
        except ValueError:
            pass
    return None, "du failed (exit %d): %s" % (proc.returncode, proc.stderr.strip()[:200])


def _measure(wt: Path) -> dict[str, Any]:
    size, err = _du_kb(wt)
    build: dict[str, Optional[int]] = {}
    errors = [err] if err else []
    for name in BUILD_DIRS:
        sub = wt / name
        if sub.is_dir():
            kb, e = _du_kb(sub)
            build[name] = kb
            if e:
                errors.append(e)
    entry: dict[str, Any] = {"size_kb": size, "build_dirs": build}
    if errors:
        entry["du_error"] = "; ".join(errors)
    return entry


def _parse(ts: Any) -> Optional[datetime]:
    if not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _suggest(status: Any, secs: float, gone: bool) -> str:
    if gone:
        return "gone"
    if status == "done":
        return "remove"
    if status == "waiting_human" and secs > WAITING_DROP_SECS:
        return "drop build output"
    return "keep"


def report(repo: str, flows: list[dict[str, Any]], now: Optional[datetime] = None) -> list[dict[str, Any]]:
    """Return one disk row per flow that has a worktree, in input order."""
    if now is None:
        now = datetime.now(timezone.utc)
    cache_path = repo_dir(repo) / "disk-cache.json"
    loaded = read_json(cache_path, {})
    cache: dict[str, Any] = loaded if isinstance(loaded, dict) else {}
    dirty = False
    rows: list[dict[str, Any]] = []
    for flow in flows:
        wt_raw = flow.get("worktree")
        if not (isinstance(wt_raw, str) and wt_raw):
            wt_raw = worktree_path(flow)
        if not wt_raw:
            continue
        wt = Path(wt_raw)
        gone = not wt.exists()
        entry: dict[str, Any] = {"size_kb": 0, "build_dirs": {}}
        if not gone:
            cached = cache.get(wt_raw)
            at = _parse(cached.get("measured")) if isinstance(cached, dict) else None
            if isinstance(cached, dict) and at is not None and 0 <= (now - at).total_seconds() < CACHE_SECS:
                entry = cached
            else:
                entry = _measure(wt)
                cache[wt_raw] = dict(entry, measured=now.isoformat())
                dirty = True
        secs = in_state_secs(repo, flow, now)
        row: dict[str, Any] = {
            "flow": flow.get("name"),
            "issue": flow.get("issue"),
            "worktree": wt_raw,
            "gone": gone,
            "size_kb": entry.get("size_kb"),
            "build_dirs": entry.get("build_dirs", {}),
            "status": flow.get("status"),
            "stage": flow.get("stage"),
            "in_state_secs": secs,
            "suggestion": _suggest(flow.get("status"), secs, gone),
        }
        if entry.get("du_error"):
            row["du_error"] = entry["du_error"]
        rows.append(row)
    if dirty:
        atomic_write_json(cache_path, cache)
    return rows
