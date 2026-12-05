"""Small helpers shared by the Tower modules (one ISO parser, one one-line formatter)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional


def parse_iso(ts: Any) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp; a trailing ``Z`` means UTC and a naive time is taken as UTC.

    Returns None for anything that is not a non-empty string in ISO form.
    """
    if not isinstance(ts, str) or not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def one_line(text: Any, limit: int = 300) -> str:
    """Collapse whitespace to single spaces and cap the length; never returns an empty string."""
    return " ".join(str(text).split())[:limit] or "error"


def exc_line(exc: BaseException, limit: int = 300) -> str:
    """``Type: message`` on one line, for an exception."""
    return one_line("%s: %s" % (type(exc).__name__, exc), limit)


def iso_from_ns(ns: Any) -> Optional[str]:
    """An ISO-8601 UTC string for a nanosecond epoch timestamp, or None."""
    if not isinstance(ns, int) or isinstance(ns, bool):
        return None
    return datetime.fromtimestamp(ns / 1e9, tz=timezone.utc).isoformat()
