"""
Tower precedents: a repo's flow3 decisions, a retire overlay, and similar past decisions.

`<FLOW3_HOME>/<repo>/decisions.jsonl` is read directly and strictly read-only (flow3's `repo_dir` creates
the directory, so it is never called). The retire overlay lives under TOWER_HOME only. No model call.
Unknown row fields pass through unchanged.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from scripts.tower import paths, store
from scripts.tower.reader import _home
from scripts.tower.util import parse_iso

NEVER_SUGGESTED = ("risk", "purpose")
HALF_LIFE_DAYS = 30.0


def _decisions_path(repo: str) -> Path:
    paths.repo_dir(repo)  # validates the name, creates nothing
    return _home() / repo / "decisions.jsonl"


def _overlay_path(repo: str) -> Path:
    return paths.repo_dir(repo) / "precedents-retired.json"


def _retired_keys(repo: str) -> List[str]:
    """Lenient read of the retired keys, for reading only. Never use this to decide what to write back."""
    try:
        data = store.read_json(_overlay_path(repo), [])
    except (OSError, ValueError):
        return []
    return [k for k in data if isinstance(k, str)] if isinstance(data, list) else []


_parse_ts = parse_iso

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _read_rows(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return rows
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def load(repo: str) -> List[Dict[str, Any]]:
    """Every decision of `repo`, most recent first, each with a stable `key` and a `retired` flag."""
    rows = _read_rows(_decisions_path(repo))
    retired = set(_retired_keys(repo))
    out: List[Dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["key"] = "%s:%s:%s" % (r.get("issue"), r.get("id"), r.get("ts"))
        item["retired"] = item["key"] in retired
        rec = r.get("recommended")
        item["recommended"] = rec if isinstance(rec, str) and rec else None
        pick = r.get("principle_pick")
        item["principle_pick"] = pick if isinstance(pick, str) and pick else None
        item["took_recommendation"] = (item["recommended"] == r.get("answer")) if item["recommended"] else None
        out.append(item)
    out.sort(key=lambda r: _parse_ts(r.get("ts")) or _EPOCH, reverse=True)
    return out


def set_retired(repo: str, key: str, retired: bool) -> None:
    """Retire (True) or restore (False) one decision for suggestion. Writes only under TOWER_HOME.

    Raises store.UnreadableJson, before writing anything, when precedents-retired.json cannot be read,
    is not valid JSON, or is not a list. The file is left unchanged in that case.
    """
    path = _overlay_path(repo)
    with store.locked(path.parent / "precedents-retired.lock"):
        keys = [k for k in store.read_json_strict(path, [], list) if isinstance(k, str)]
        if retired:
            if key in keys:
                return
            keys.append(key)
        else:
            if key not in keys:
                return
            keys = [k for k in keys if k != key]
        store.atomic_write_json(path, keys)


def similar(repo: str, card: Dict[str, Any], limit: int = 3, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Up to `limit` non-retired same-kind decisions sharing a theme with `card`, best first."""
    kind = card.get("kind")
    if kind in NEVER_SUGGESTED:
        return []
    card_themes = {t for t in (card.get("themes") or []) if isinstance(t, str)}
    if not card_themes:
        return []
    current = now if now is not None else datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    scored = []
    for r in load(repo):  # already most recent first, so a stable sort keeps recent first on ties
        if r["retired"] or r.get("kind") != kind:
            continue
        themes = r.get("themes")
        shared = len(card_themes & {t for t in themes if isinstance(t, str)}) if isinstance(themes, list) else 0
        if not shared:
            continue
        when = _parse_ts(r.get("ts")) or _EPOCH
        age_days = max(0.0, (current - when).total_seconds() / 86400.0)
        scored.append((shared * 0.5 ** (age_days / HALF_LIFE_DAYS), r))
    scored.sort(key=lambda s: s[0], reverse=True)
    return [r for _, r in scored[:max(0, limit)]]


__all__ = ["load", "set_retired", "similar"]
