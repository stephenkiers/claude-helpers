#!/usr/bin/env python3
"""scripts/flow3/tickets.py: a requirement that was split is unmet, but does not block as stopped."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-split-requirement-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402

h = Harness("flow3 split requirement")

SPLIT = {"issue": 1, "status": "stopped", "split_into": [21, 22]}
DONE = {"issue": 1, "status": "done", "split_into": []}
STOPPED = {"issue": 1, "status": "stopped", "split_into": []}
WAITING = {"issue": 2, "title": "t", "priority": "normal", "epic": None, "state": "queued", "source": "tower",
           "added": "2026-12-01T00:00:00+00:00", "requires": [1], "related": []}
MESSAGES = {
    "split": "#1 was split into parts; this ticket starts once its work is merged",
    "merged": "#1 is merged",
    "stopped": "#1's flow stopped; resume or fix it",
    "closed-unmerged": "#1 is closed without merged work; reopen it, link the merged PR, "
                       "or set `deps.strict_closed: false`",
}


def blocked_by(why):
    return [{"issue": 2, "blocker": 1, "why": why, "message": MESSAGES[why]}]


BLOCKED = blocked_by("stopped")

# name, flow rows, issue #1 state (None: unknown; "merged": closed with a merge), (met, why), issues launched, blocked
for name, flows, state, want, launch, blocked in (
    ("split, issue open", [SPLIT], "open", (False, "split"), [], []),
    ("split, issue state unknown", [SPLIT], None, (False, "split"), [], []),
    ("split, issue closed and merged", [SPLIT], "merged", (True, "merged"), [2], []),
    ("split, issue closed without a merge", [SPLIT], "closed", (False, "closed-unmerged"), [],
     blocked_by("closed-unmerged")),
    ("done flow after the split one", [SPLIT, DONE], "open", (True, "merged"), [2], []),
    ("done flow before the split one", [DONE, SPLIT], "open", (True, "merged"), [2], []),
    ("stopped with an empty split_into", [STOPPED], "open", (False, "stopped"), [], BLOCKED),
):
    merged = {1} if state == "merged" else set()
    states = {1: "closed" if merged else state} if state else {}
    got = tickets.requirement_status([1], flows, states, merged=merged)
    h.test_result("requirement_status: " + name,
                  got == [{"issue": 1, "met": want[0], "why": want[1], "message": MESSAGES[want[1]]}], str(got))

    closed = frozenset({1}) if states.get(1) == "closed" else frozenset()
    pick = tickets.next_to_launch([WAITING], flows, 5, closed=closed, merged=merged)
    h.test_result("next_to_launch: " + name,
                  [t["issue"] for t in pick["launch"]] == launch and pick["blocked"] == blocked, str(pick))

# An older stopped flow and a finished split of the same issue: the stopped one wins in either list order.
OLD_STOPPED = {"issue": 1, "status": "stopped", "split_into": []}
for name, flows in (("stopped flow first", [OLD_STOPPED, SPLIT]), ("split flow first", [SPLIT, OLD_STOPPED])):
    got = tickets.requirement_status([1], flows, {1: "open"})
    h.test_result("requirement_status, stopped beats a finished split, " + name,
                  got == [{"issue": 1, "met": False, "why": "stopped", "message": MESSAGES["stopped"]}], str(got))
    pick = tickets.next_to_launch([WAITING], flows, 5)
    h.test_result("next_to_launch, stopped beats a finished split, " + name,
                  pick["blocked"] == BLOCKED and pick["launch"] == [], str(pick))

h.summarize_and_exit()
