#!/usr/bin/env python3
"""StopAlerter: first poll sends one summary, later polls announce each new stop once."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _test_harness import Harness  # noqa: E402
from scripts.tower.stop_alert import StopAlerter  # noqa: E402

h = Harness("Tower stop alert")


def stop(issue, since="t1", kind="stop"):
    return {"kind": kind, "repo": "alpha", "issue": issue, "flow": "f%d" % issue, "since": since,
            "stage": "implement", "reason": "check failed"}


sent = []
a = StopAlerter(lambda t, b: sent.append((t, b)))
h.test_result("no stops sends nothing", a.poll([stop(1, kind="question")]) == 0 and sent == [], str(sent))
a = StopAlerter(lambda t, b: sent.append((t, b)))
n = a.poll([stop(1), stop(2)])
h.test_result("the first poll sends one summary for existing stops", n == 2 and len(sent) == 1, str(sent))
sent.clear()
h.test_result("an unchanged stop is not announced again", a.poll([stop(1), stop(2)]) == 0 and not sent, str(sent))
h.test_result("a new stop is announced once", a.poll([stop(1), stop(2), stop(3)]) == 1 and len(sent) == 1
              and "#3" in sent[0][0], str(sent))
a.poll([stop(1)])
sent.clear()
h.test_result("a stop that cleared and returned is announced again", a.poll([stop(1), stop(2)]) == 1, str(sent))
h.summarize_and_exit()
