"""
Why a reply on file did not release a parked flow (#984).

A reply is saved verbatim (`human/<stamp>-reply.md`) before it is read, and its reading is saved
beside it (`<stamp>-reply.interpretation.json`). `unreleased_reason` looks at those files for the
open batch and says, in one line, why the flow is still waiting: the reply was never read, or it
was read and left questions open. It is pure; `replies_on_file` is the read-only file reader.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from scripts.flow3.record import parse_ts

_REPLY_SUFFIX = "-reply.md"
_INTERP_SUFFIX = "-reply.interpretation.json"
_UNPLACED_CAP = 120


def _stamp_time(stamp: str) -> Optional[datetime]:
    """The time of a `record._stamp()` value (20261210T120000123456Z), or None when it does not parse."""
    try:
        return datetime.strptime(stamp, "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _quotes(unplaced: Sequence[Any]) -> str:
    """The unplaced items, quoted, at most about _UNPLACED_CAP characters in total."""
    out: List[str] = []
    used = 0
    for item in unplaced:
        text = " ".join(str(item).split())
        if not text:
            continue
        room = _UNPLACED_CAP - used
        if room <= 3:
            out.append("...")
            break
        if len(text) > room - 2:
            text = text[:max(1, room - 5)] + "..."
        out.append('"%s"' % text)
        used += len(text) + 2
    return ", ".join(out)


def unreleased_reason(batch_created: str, open_ids: Sequence[str],
                      replies: Sequence[Tuple[str, Optional[Mapping[str, Any]]]]) -> Optional[str]:
    """
    One line saying why the newest reply to this batch did not release the flow, or None.

    `replies` is (stamp, interpretation or None) per reply file, oldest first. Only replies made after
    `batch_created` count (an older one answered an earlier batch). A stamp or batch time that does not
    parse is skipped, never an error.
    """
    created = parse_ts(batch_created)
    if created is None:
        return None
    newest: Optional[Tuple[datetime, Optional[Mapping[str, Any]]]] = None
    for stamp, interp in replies:
        when = _stamp_time(stamp)
        if when is None or when <= created:
            continue
        if newest is None or when >= newest[0]:
            newest = (when, interp)
    if newest is None:
        return None
    when, interp = newest
    hhmm = when.strftime("%H:%M UTC")
    if interp is None:
        return ("your reply of %s was saved but has not been read (the reading call is still running, or did "
                "not finish, for example a usage limit); if this note stays, send it again" % hhmm)
    if not open_ids:
        return None
    note = "your reply of %s left %d question(s) open: %s" % (hhmm, len(open_ids), ", ".join(open_ids))
    unplaced = interp.get("unplaced")
    if isinstance(unplaced, list):
        quoted = _quotes(unplaced)
        if quoted:
            note += "; could not place: " + quoted
    return note


def replies_on_file(flow_path: Path) -> List[Tuple[str, Optional[Dict[str, Any]]]]:
    """(stamp, interpretation or None) for every `human/*-reply.md`, oldest first. Read-only."""
    human = flow_path / "human"
    try:
        names = sorted(p.name for p in human.iterdir() if p.is_file() and p.name.endswith(_REPLY_SUFFIX))
    except OSError:
        return []
    out: List[Tuple[str, Optional[Dict[str, Any]]]] = []
    for name in names:
        stamp = name[:-len(_REPLY_SUFFIX)]
        interp: Optional[Dict[str, Any]] = None
        try:
            doc = json.loads((human / (stamp + _INTERP_SUFFIX)).read_text(encoding="utf-8"))
            interp = doc if isinstance(doc, dict) else None
        except (OSError, ValueError):
            interp = None
        out.append((stamp, interp))
    return out
