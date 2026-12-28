"""Whether Tower is running for real for a repo: shared by the CLI and the cards that queue an issue."""
import sys
from datetime import datetime, timezone
from typing import Any, Optional

TOWER_TICK_STALE_SECS = 600.0  # a Tower that has not ticked for this long is not taken as live


def tower_live(repo: str) -> bool:
    """True when a Tower that really sends commands (not a dry run) runs for the repo and has ticked lately: its
    status file can outlive it, and its pid can be reused."""
    try:
        from scripts.tower import orchestrator  # lazy: flow3 needs Tower only to ask this
        found = orchestrator.liveness(repo)
    except Exception as exc:
        print("warning: could not tell whether Tower is running for %s: %s" % (repo, exc), file=sys.stderr)
        return False
    if not found.get("alive") or found.get("dry_run"):
        return False
    age = age_secs(found.get("last_tick"))
    return age is not None and age <= TOWER_TICK_STALE_SECS


def age_secs(stamp: Any) -> Optional[float]:
    """Seconds since an ISO 8601 timestamp (naive is UTC), or None when it is not one."""
    try:
        when = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - when).total_seconds()
