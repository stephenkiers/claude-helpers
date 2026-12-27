"""Tower timeline: record each change of a flow's (stage, status), time in state, staleness.

Rows are appended to ``events.jsonl`` in the repo's Tower directory; the last-seen state per flow
is kept in ``timeline-seen.json``. Only rows with a "flow" key belong to the timeline.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from .util import parse_iso
from .paths import repo_dir
from .store import append_jsonl, atomic_write_json, locked, read_json, read_jsonl

DEFAULT_WAITING_HOURS = 12.0


def _state(flow: dict[str, Any]) -> str:
    return "%s/%s" % (flow.get("stage"), flow.get("status"))


_parse = parse_iso


def observe(repo: str, flows: list[dict[str, Any]], now: datetime) -> list[dict[str, Any]]:
    """Append a row for every flow whose state changed since last seen; return the new rows.

    ``from`` is None on a flow's first observation. Nothing is written when nothing changed.
    """
    d = repo_dir(repo)
    seen_path = d / "timeline-seen.json"
    events = d / "events.jsonl"
    with locked(d / "timeline.lock"):
        raw = read_json(seen_path, {})
        seen: dict[str, str] = raw if isinstance(raw, dict) else {}
        out: list[dict[str, Any]] = []
        for f in flows:
            name = str(f.get("name"))
            cur = _state(f)
            prev = seen.get(name)
            if prev == cur:
                continue
            row = {"ts": now.isoformat(), "flow": name, "issue": f.get("issue"),
                   "from": prev, "to": cur}
            append_jsonl(events, row)
            seen[name] = cur
            out.append(row)
        if out:
            atomic_write_json(seen_path, seen)
    return out


def history(repo: str, flow: str) -> list[dict[str, Any]]:
    """Return the timeline rows of one flow (by name), oldest first."""
    rows, _bad = read_jsonl(repo_dir(repo) / "events.jsonl")
    return [r for r in rows if isinstance(r, dict) and r.get("flow") == flow]


def in_state_secs(repo: str, flow: dict[str, Any], now: datetime) -> float:
    """Seconds since the flow's last timeline row, else since last_activity, else 0.0."""
    rows = history(repo, str(flow.get("name")))
    start = _parse(rows[-1].get("ts")) if rows else None
    if start is None:
        start = _parse(flow.get("last_activity"))
    if start is None:
        return 0.0
    return max(0.0, (now - start).total_seconds())


def wait_label(row: dict[str, Any]) -> Optional[str]:
    """'waiting on you' for a flow parked on its human steps (open steps on its row), else None."""
    if row.get("status") == "waiting_human" and int(row.get("steps_open") or 0) > 0:
        return "waiting on you"
    return None


def dependant_label(issue: int) -> str:
    """The wait shown on a ticket that needs a ticket parked on its human steps."""
    return "waiting on #%d: your steps" % issue


def is_stale(row: dict[str, Any], now: datetime, cfg: Optional[dict[str, Any]]) -> bool:
    """Waiting on the human past stale.waiting_hours (default 12), or running with no live process."""
    status = row.get("status")
    if status == "waiting_human":
        stale = (cfg or {}).get("stale")
        hours = DEFAULT_WAITING_HOURS
        if isinstance(stale, dict) and stale.get("waiting_hours") is not None:
            hours = float(stale["waiting_hours"])
        return float(row.get("in_state_secs") or 0.0) > hours * 3600
    if status == "running":
        return not row.get("alive")
    return False
