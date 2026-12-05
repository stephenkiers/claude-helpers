"""Tower disk report: worktree sizes beside ticket state. Report only; nothing is ever deleted.

``report(repo, flows, now)`` returns one row per flow that has a worktree. Sizes come from one
``du -k -d 1`` walk per worktree (argv list, with a timeout) that yields both the total and the build
directories, and are cached for ten minutes in ``<repo dir>/disk-cache.json``. Reports are serialised by
a process-wide lock and the cache is re-read under it, so concurrent requests share one measurement
instead of starting duplicate walks. A du failure or timeout never raises: the size is None and
``du_error`` says why.
"""
from __future__ import annotations

import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .util import parse_iso
from .paths import repo_dir
from .reader import worktree_path
from .store import atomic_write_json, read_json
from .timeline import in_state_secs

BUILD_DIRS = ("target", "node_modules", "dist", ".venv")
CACHE_SECS = 600
DU_TIMEOUT_SECS = 60
WAITING_DROP_SECS = 86400
_MEASURE_LOCK = threading.Lock()


def _du_depth1(path: Path) -> tuple[Optional[int], dict[str, int], str]:
    """One ``du -k -d 1`` walk: (total kB, {child name: kB}, "") or (None, {}, reason) on failure."""
    root = str(path)
    try:
        proc = subprocess.run(
            ["du", "-k", "-d", "1", root], capture_output=True, text=True, timeout=DU_TIMEOUT_SECS, check=False
        )
    except subprocess.TimeoutExpired:
        return None, {}, "du timed out after %ds on %s" % (DU_TIMEOUT_SECS, path)
    except OSError as exc:
        return None, {}, "du could not run: %s" % exc
    # du exits non-zero on any unreadable entry yet still prints its lines; use them when present.
    total: Optional[int] = None
    children: dict[str, int] = {}
    for line in proc.stdout.splitlines():
        kb_text, sep, name = line.partition("\t")
        if not sep:
            continue
        try:
            kb = int(kb_text.strip())
        except ValueError:
            continue
        if name == root:
            total = kb
        elif Path(name).parent == path:
            children[Path(name).name] = kb
    if total is None:
        return None, {}, "du failed (exit %d): %s" % (proc.returncode, proc.stderr.strip()[:200])
    return total, children, ""


def _measure(wt: Path) -> dict[str, Any]:
    size, children, err = _du_depth1(wt)
    build: dict[str, Optional[int]] = {}
    for name in BUILD_DIRS:
        if (wt / name).is_dir():
            build[name] = children.get(name) if size is not None else None
    entry: dict[str, Any] = {"size_kb": size, "build_dirs": build}
    if err:
        entry["du_error"] = err
    return entry


_parse = parse_iso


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
    with _MEASURE_LOCK:
        return _report_locked(repo, flows, now)


def _report_locked(repo: str, flows: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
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
