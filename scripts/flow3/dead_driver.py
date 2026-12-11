"""
A flow whose driver exited without recording a stop (#984): its state.json still says `running`, but no live
process holds its run lock.

`died` is the rule, `describe` the one-line reason, and `log_tail` reads the end of `driver.log`. All three are
read-only; the inbox shows such a flow under stops, and the engine records it as a `driver_died` event when
the flow is next resumed.

The grace period covers the one normal window in which a flow is `running` with no lock held: a new flow is
created as `running` before its driver takes the lock, and a detached driver may take up to
`watch.LAUNCH_GRACE_SECS` (300s) to start. Inside the engine the state is only written under the run lock.
"""

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, List, Mapping, Sequence

from scripts.flow3 import record

__all__ = ["GRACE_SECS", "LOG_NAME", "died", "describe", "log_tail"]

GRACE_SECS = 300  # matches watch.LAUNCH_GRACE_SECS; not imported, because watch imports the inbox
LOG_NAME = "driver.log"


def died(status: str, alive: bool, last_event_ts: str, now: datetime, grace_secs: int = GRACE_SECS) -> bool:
    """True only for a `running` flow with no live driver whose last event is older than the grace period.

    An empty or unparseable timestamp counts as old.
    """
    if status != "running" or alive:
        return False
    last = record.parse_ts(last_event_ts) if last_event_ts else None
    if last is None:
        return True
    moment = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    return (moment - last).total_seconds() > grace_secs


def describe(last_event: Mapping[str, Any], log_tail: Sequence[str]) -> str:
    """The reason line for a dead driver, naming its last event (and saying whether driver.log has output)."""
    kind = str(last_event.get("kind") or "")
    stage = str(last_event.get("stage") or "")
    ts = str(last_event.get("ts") or "")
    reason = "the driver exited without recording a stop"
    if kind:
        reason += "; last event: %s%s%s" % (kind, " (%s)" % stage if stage else "", " at %s" % ts[:19] if ts else "")
    else:
        reason += "; no event was recorded"
    if not log_tail:
        reason += "; driver.log has no output"
    return reason


def log_tail(flow_path: Path, lines: int = 15, max_chars: int = 2000) -> List[str]:
    """The last `lines` non-empty lines of the flow's driver.log, at most `max_chars` in total.

    [] when the file is missing or unreadable. Never raises.
    """
    try:
        path = Path(flow_path) / LOG_NAME
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - max(max_chars, 0) * 4))
            text = fh.read().decode("utf-8", errors="replace")
    except Exception:
        return []
    rows = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    if size > max(max_chars, 0) * 4 and rows:
        rows = rows[1:]  # the first line read may be cut
    rows = rows[-lines:] if lines > 0 else []
    out: List[str] = []
    total = 0
    for row in reversed(rows):
        if total + len(row) > max_chars:
            break
        out.append(row)
        total += len(row)
    return list(reversed(out))
