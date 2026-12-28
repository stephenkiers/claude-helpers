"""Out-of-band alert for a needs-you item, so a ticket that needs a person is noticed with no Tower tab open.

``StopAlerter.poll(entries)`` takes the needs entries (``needs.entries`` from the snapshot) and calls
``notify(title, body)`` for each needs-you item it has not announced yet. Every kind of needs-you item
counts: a question, a merge gate, a stop, a failed launch, a ready-to-close epic and human steps (a not_fit
stop is the one exception). The first poll
announces one summary for every item already waiting (a restart must not fire a burst); later polls
announce each new item once, except that more than 3 new items (BURST_LIMIT) in one poll get one summary. An item that clears and returns (a new ``since``) is announced again. No
re-alert while it waits. A ``held`` stop that a hold still covers is not announced; a question, merge gate
or other stop on a held ticket still is.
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


GRACE_POLLS = 3  # polls in a row a repo may show no entries before its remembered items are dropped
BURST_LIMIT = 3  # more fresh items than this in one poll are announced as one summary


def _item_title(e: dict[str, Any]) -> str:
    """The notification title for one new needs-you item, by its status."""
    issue = e.get("issue")
    status = e.get("status")
    if status == "waiting_human":
        return "Tower: #%s has a question" % issue
    if status == "merge_gate":
        return "Tower: #%s is ready to merge" % issue
    if status == "stopped":
        return "Tower: #%s stopped at %s" % (issue, e.get("stage") or "?")
    if status == "launch_failed":
        return "Tower: #%s failed to launch" % issue
    if status == "ready_to_close":
        return "Tower: #%s is ready to close" % issue
    if status == "human_steps":
        return "Tower: #%s has steps for you" % issue
    return "Tower: #%s needs you" % issue


class StopAlerter:
    def __init__(self, notify: Notify = macos_notify) -> None:
        self._notify = notify
        # key -> consecutive polls its repo has shown no entries at all (0 while it is present)
        self._seen: dict[tuple[Any, ...], int] = {}
        self._primed = False

    def poll(self, entries: Iterable[dict[str, Any]], repo_errors: Iterable[str] = (),
             unreadable: Iterable[tuple[str, str]] = ()) -> int:
        """Announce unseen needs-you items; return how many items were announced.

        A remembered item is kept while its repo is in ``repo_errors`` or its ``(repo, flow)`` is in
        ``unreadable``: a failed read says nothing about whether it cleared. A repo that shows no
        entries at all may also be a failed read, so its items are kept until that has happened
        GRACE_POLLS polls in a row. An item missing while its repo shows other entries has cleared.
        """
        entries = list(entries)
        failed_repos = set(repo_errors)
        failed_flows = set(unreadable)
        # Only a flow's `held` stop is parked on purpose: it is silent while a hold still covers it (a
        # non-empty `held_by`). Questions, gates, other stops, failed launches, ready epics and human steps
        # on a held ticket still alert, as they still wait on a person. A `held` stop that no hold covers
        # any more (an empty `held_by`) is stranded, and alerts like any other item.
        # A not_fit stop waits for a person in Needs You; it is not a failure and never alerts.
        items = [e for e in entries
                 if e.get("cls") != "not_fit" and not (e.get("cls") == "held" and e.get("held_by") != [])]
        keys = {(e.get("repo"), e.get("issue"), e.get("flow"), e.get("since"), e.get("kind")): e
                for e in items}
        fresh = [e for k, e in keys.items() if k not in self._seen]
        remembered: dict[tuple[Any, ...], int] = {}
        repos_with_entries = {e.get("repo") for e in entries}
        for k, missed in self._seen.items():
            if k in keys:
                continue
            if k[0] in failed_repos or (k[0], k[2]) in failed_flows:
                remembered[k] = missed
            elif k[0] not in repos_with_entries and missed + 1 < GRACE_POLLS:
                remembered[k] = missed + 1
        for k in keys:
            remembered[k] = 0
        self._seen = remembered
        if not fresh:
            self._primed = True
            return 0
        if not self._primed or len(fresh) > BURST_LIMIT:
            # The first poll, or a burst (e.g. a hidden repo shown again), gets one summary, not one alert each.
            self._primed = True
            count = len(fresh)
            self._notify("Tower: %d ticket%s %s" % (count, "" if count == 1 else "s",
                                                    "needs you" if count == 1 else "need you"),
                         "Open Tower to see them.")
            return count
        for e in fresh:
            title = _item_title(e)
            body = ("%s: %s" % (e.get("repo"), e.get("reason") or e.get("title") or "Open Tower to see it."))[:140]
            self._notify(title, body)
        return len(fresh)
