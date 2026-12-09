"""Out-of-band alert for a stopped ticket, so a quietly failed flow is noticed with no Tower tab open.

``StopAlerter.poll(entries)`` takes the needs entries (``needs.entries`` from the snapshot) and calls
``notify(title, body)`` for each stop it has not announced yet. The first poll announces one summary
for every stop already waiting (a restart must not fire a burst); later polls announce each new stop
once. A stop that clears and returns (a new ``since``) is announced again. No re-alert while it waits.
"""
from __future__ import annotations

import subprocess
from typing import Any, Callable, Iterable

Notify = Callable[[str, str], None]


def macos_notify(title: str, body: str) -> None:
    """Show a macOS notification. Values travel as argv, never inside the AppleScript source."""
    script = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
    try:
        subprocess.run(["osascript", "-e", script, title, body], check=False, timeout=10,
                       capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass  # an alert that cannot be shown must never take the Tower down


class StopAlerter:
    def __init__(self, notify: Notify = macos_notify) -> None:
        self._notify = notify
        self._seen: set[tuple[Any, ...]] = set()
        self._primed = False

    def poll(self, entries: Iterable[dict[str, Any]]) -> int:
        """Announce unseen stops; return how many stops were announced."""
        stops = [e for e in entries if e.get("kind") == "stop"]
        keys = {(e.get("repo"), e.get("issue"), e.get("flow"), e.get("since")): e for e in stops}
        fresh = [e for k, e in keys.items() if k not in self._seen]
        self._seen = set(keys)  # a stop that cleared is forgotten, so a repeat is announced again
        if not fresh:
            self._primed = True
            return 0
        if not self._primed:
            self._primed = True
            self._notify("Tower: %d ticket%s need action" % (len(fresh), "" if len(fresh) == 1 else "s"),
                         "Open Tower to see why they stopped.")
            return len(fresh)
        for e in fresh:
            self._notify("Tower: #%s stopped at %s" % (e.get("issue"), e.get("stage") or "?"),
                         "%s: %s" % (e.get("repo"), (e.get("reason") or "stopped")[:140]))
        return len(fresh)
