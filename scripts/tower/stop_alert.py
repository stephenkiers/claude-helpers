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


GRACE_POLLS = 3  # polls in a row a repo may show no stops before its remembered stops are dropped


class StopAlerter:
    def __init__(self, notify: Notify = macos_notify) -> None:
        self._notify = notify
        # key -> consecutive polls its repo has shown no stops at all (0 while it is present)
        self._seen: dict[tuple[Any, ...], int] = {}
        self._primed = False

    def poll(self, entries: Iterable[dict[str, Any]], repo_errors: Iterable[str] = (),
             unreadable: Iterable[tuple[str, str]] = ()) -> int:
        """Announce unseen stops; return how many stops were announced.

        A remembered stop is kept while its repo is in ``repo_errors`` or its ``(repo, flow)`` is in
        ``unreadable``: a failed read says nothing about whether it cleared. A repo that shows no
        stops at all may also be a failed read, so its stops are kept until that has happened
        GRACE_POLLS polls in a row. A stop missing while its repo shows other stops has cleared.
        """
        failed_repos = set(repo_errors)
        failed_flows = set(unreadable)
        # A held flow is parked on purpose: it is not a failure and never alerts. A held stop that no hold covers any
        # more (an empty `held_by`) is stranded, and alerts like any other stop.
        # A not_fit stop waits for a person in Needs You; it is not a failure and never alerts.
        stops = [e for e in entries
                 if e.get("kind") == "stop" and e.get("cls") != "not_fit"
                 and (e.get("cls") != "held" or e.get("held_by") == [])]
        keys = {(e.get("repo"), e.get("issue"), e.get("flow"), e.get("since")): e for e in stops}
        fresh = [e for k, e in keys.items() if k not in self._seen]
        remembered: dict[tuple[Any, ...], int] = {}
        repos_with_stops = {k[0] for k in keys}
        for k, missed in self._seen.items():
            if k in keys:
                continue
            if k[0] in failed_repos or (k[0], k[2]) in failed_flows:
                remembered[k] = missed
            elif k[0] not in repos_with_stops and missed + 1 < GRACE_POLLS:
                remembered[k] = missed + 1
        for k in keys:
            remembered[k] = 0
        self._seen = remembered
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
