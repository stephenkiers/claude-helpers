#!/usr/bin/env python3
"""#1510: the inbox text for a check stop says what happened and names the failing tests."""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import dataclasses
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-check-stop-inbox-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import inbox, record, stop_card  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import make_stop  # noqa: E402

h = Harness("flow3 check stop inbox text (#1510)")

WHAT = "    The check still fails after 1 automatic fix round."
CARD = {
    "headline": "The date test fails outside UTC",
    "why_blocked": "The new test compares local time with UTC, so it fails on this machine.",
    "why_matters": "The ticket cannot go to review while its own test is red.",
    "decision": "Should the test pin its time zone, or should the code convert the date?",
    "options": [{"kind": "resume_note", "effect": "The next step pins the zone in the test."},
                {"kind": "claude_prompt", "effect": "You look at the date code by hand first."}],
    "recommended_kind": "resume_note", "recommended_why": "The code is right; only the test assumes a zone.",
    "suggestion": "Pin the zone in the test to UTC.",
}


def names(count):
    return ["tests/test_a.py::test_%d" % i for i in range(count)]


def shown_line(tail):
    return "    failing tests: %s %s" % ("; ".join(names(5)), tail)


def rendered(issue, cls, failing, card=None):
    """Record a stopped flow with this stop, and return its inbox item and the inbox text for it alone."""
    flow = FlowDir.create("acme.widgets", issue, "Fix the date test", TMP)
    stop = make_stop(cls, "the check failed", "fix", "resume", tried=["fixer round 1"], failing_tests=failing)
    record.write_stop(flow, stop)
    if card:
        record.attach_stop_card(flow, stop, stop_card._from_reply(card))
    flow.set_flow_state(dataclasses.replace(flow.flow_state(), status="stopped", stage="fix"))
    data = inbox.collect("acme.widgets")
    item = next(s for s in data["stops"] if s["issue"] == issue)
    return item, inbox.render(dict(data, stops=[item], questions=[], merge_gates=[]))


def test_no_card():
    _, text = rendered(1, "check", names(7))
    lines = text.splitlines()
    heading = [i for i, line in enumerate(lines) if line.startswith("    The check still fails. ")]
    h.test_result("with no card, what happened follows the headline line",
                  len(heading) == 1 and lines[heading[0] + 1] == WHAT, text)
    h.test_result("with no card, the failing tests line gives the names and the count",
                  shown_line("and 2 more") in lines, text)


def test_with_card():
    item, text = rendered(2, "check", names(10), card=CARD)
    lines = text.splitlines()
    h.test_result("a stop with a valid card shows the card",
                  item["card"] is not None and "    %s" % CARD["headline"] in lines
                  and "    Decide: %s" % CARD["decision"] in lines, text)
    h.test_result("a stop with a card still shows the failing tests line",
                  shown_line("and at least 5 more") in lines, text)


def test_other_class():
    item, text = rendered(3, "runner", names(7))
    h.test_result("a stop of another class prints neither new line",
                  "failing tests:" not in text and "    %s" % item["copy"]["what_happened"] not in text.splitlines(),
                  text)


if __name__ == "__main__":
    for test in (test_no_card, test_with_card, test_other_class):
        try:
            test()
        except Exception as exc:  # report each case on its own
            h.test_result(test.__name__, False, repr(exc))
    h.summarize_and_exit()
