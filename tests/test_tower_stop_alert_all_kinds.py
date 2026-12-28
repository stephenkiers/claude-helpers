#!/usr/bin/env python3
"""#1369: StopAlerter announces every kind of needs entry, not only stops."""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.tower import stop_alert  # noqa: E402
from scripts.tower.stop_alert import StopAlerter  # noqa: E402

h = Harness("Tower stop alert, all kinds")

KINDS = {"waiting_human": "decision", "merge_gate": "merge", "stopped": "problem",
         "launch_failed": "problem", "ready_to_close": "information", "human_steps": "your_steps"}


def entry(status, issue, since="2026-01-02T10:00:00+00:00", **extra):
    base = {"repo": "alpha", "issue": issue, "kind": KINDS[status], "status": status, "title": "T%d" % issue,
            "flow": "%d-x-abc" % issue, "stage": "implement", "since": since, "reason": None, "cls": None,
            "cards": [], "held_by": [], "priority": 30, "waiting_secs": 0.0}
    if status == "stopped":
        base.update(cls="check", reason="check failed")
    if status == "launch_failed":
        base.update(flow=None, stage=None, cls="launch_failed", reason="boom")
    if status == "ready_to_close":
        base.update(flow=None, stage=None, since=None, reason="every requirement is met")
    return {**base, **extra}


def alerter():
    sent = []
    return StopAlerter(lambda title, body: sent.append(title)), sent


def run(name, a, sent, polled, expected):
    """Poll once; the notifications this poll sent must be exactly ``expected``."""
    before = len(sent)
    a.poll(polled)
    h.test_result(name, sent[before:] == expected, "sent %s, expected %s" % (sent[before:], expected))


# T9: one summary first, then one notification per newly added item, none on a repeat.
a, sent = alerter()
board = [entry(status, issue) for issue, status in enumerate(KINDS, start=1)]
run("T9 the first poll sends one summary for all kinds", a, sent, board, ["Tower: 6 tickets need you"])
run("T9 repeating the first poll sends none", a, sent, board, [])
for status, issue, title in (
        ("waiting_human", 11, "Tower: #11 has a question"),
        ("merge_gate", 12, "Tower: #12 is ready to merge"),
        ("stopped", 13, "Tower: #13 stopped at implement"),
        ("launch_failed", 14, "Tower: #14 failed to launch"),
        ("ready_to_close", 15, "Tower: #15 is ready to close"),
        ("human_steps", 16, "Tower: #16 has steps for you")):
    board = board + [entry(status, issue)]
    run("T9 a new %s is announced once" % status, a, sent, board, [title])
    run("T9 repeating the poll with the new %s sends none" % status, a, sent, board, [])

# T10: a question that leaves and returns with a new since.
a, sent = alerter()
gate = entry("merge_gate", 2)
run("T10 a single waiting ticket plus a gate are summarised", a, sent,
    [entry("waiting_human", 1), gate], ["Tower: 2 tickets need you"])
run("T10 a question leaving sends nothing", a, sent, [gate], [])
run("T10 a question back with a new since is announced", a, sent,
    [entry("waiting_human", 1, since="2026-01-02T11:00:00+00:00"), gate], ["Tower: #1 has a question"])

# T10: a repo briefly showing nothing.
a, sent = alerter()
board = [entry(status, issue) for issue, status in enumerate(KINDS, start=1)]
run("T10 the board is summarised once", a, sent, board, ["Tower: 6 tickets need you"])
for n in range(1, stop_alert.GRACE_POLLS):
    run("T10 empty poll %d sends nothing" % n, a, sent, [], [])
run("T10 the same items after a short gap are not announced", a, sent, board, [])

# T10: question to merge gate.
a, sent = alerter()
run("T10 a lone question is summarised", a, sent, [entry("waiting_human", 1)], ["Tower: 1 ticket needs you"])
run("T10 a ticket moving from question to merge gate is announced", a, sent,
    [entry("merge_gate", 1, since="2026-01-02T11:00:00+00:00")], ["Tower: #1 is ready to merge"])

# T10: a covered held stop, next to a question so the alerter has something it must announce.
a, sent = alerter()
held = [entry("stopped", issue, cls="held", held_by=[{"scope": "ticket", "target": issue}])
        for issue in (3, 4)]
run("T10 a covered held stop is left out of the summary", a, sent,
    [entry("waiting_human", 1), held[0]], ["Tower: 1 ticket needs you"])
run("T10 a newly added covered held stop is not announced", a, sent,
    [entry("waiting_human", 1)] + held, [])

# r0-1: a question with no reason has its ticket title in the body, not the notification title.
bodies = []
a = StopAlerter(lambda title, body: bodies.append(body))
a.poll([entry("merge_gate", 20)])
bodies.clear()
a.poll([entry("merge_gate", 20), entry("waiting_human", 21)])
h.test_result("T11 a question with no reason shows the ticket title in its body",
              bodies == ["alpha: T21"], str(bodies))

h.summarize_and_exit()
