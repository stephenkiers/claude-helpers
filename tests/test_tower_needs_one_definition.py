#!/usr/bin/env python3
"""#1369: one definition of "needs you" in scripts.tower.needs, over flow items and ticket rows."""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import inbox  # noqa: E402
from scripts.tower import needs  # noqa: E402

h = Harness("Tower one definition of needs-you")

NOW = datetime(2026, 1, 2, 12, 0, 0, tzinfo=timezone.utc)


def ago(hours):
    return (NOW - timedelta(hours=hours)).isoformat()


def item(issue, hours=1.0, **extra):
    return {"flow": "%d-x-abc" % issue, "repo": "alpha", "issue": issue, "title": "T%d" % issue,
            "stage": "implement", "since": ago(hours), **extra}


def question(issue, hours=1.0):
    return item(issue, hours, cards=[{"id": "q1", "status": "open", "question": "Q?"}])


def stop(issue, hours=1.0, cls="check"):
    return item(issue, hours, cls=cls, reason="failed")


def flow(issue, status="stopped", held_by=()):
    return {"name": "%d-x-abc" % issue, "issue": issue, "status": status, "held_by": list(held_by)}


def snap(flows=(), questions=(), gates=(), stops=()):
    return {"repo": "alpha", "flows": list(flows), "questions": list(questions), "merge_gates": list(gates),
            "stops": list(stops)}


def row(issue, state="queued", kind=None, **extra):
    return {"issue": issue, "title": "T%d" % issue, "state": state, "kind": kind, "priority": 30,
            "requires": [], "held_by": [], "last_error": None, "next_attempt_at": None, **extra}


def failed(issue, hours=1.0, **extra):
    return row(issue, "launch_failed", **{"last_error": "boom", "next_attempt_at": ago(hours), **extra})


def ready(issue, **extra):
    return row(issue, "ready_to_close", kind="epic", **extra)


def entries(given, rows=(), view=None):
    return needs.queue({"alpha": given}, {"alpha": list(rows)}, view or {}, NOW,
                       with_entries=True)["entries"]


def brief(found):
    return [(e["issue"], e["kind"], e.get("status")) for e in found]


# T1: flow items keep today's issues and order, under the new kind and status names.
got = brief(entries(snap(
    flows=[flow(1, "waiting_human"), flow(2, "merge_gate"), flow(3),
           flow(4, held_by=[{"scope": "ticket", "target": 4}]), flow(5, "merge_gate")],
    questions=[question(1), question(5)],
    gates=[item(2, 1.0), item(5, 2.0)],
    stops=[stop(3), stop(4, cls="held"), stop(5)])))
h.test_result("T1 one entry per issue, in order, with new kinds and statuses",
              got == [(5, "merge", "merge_gate"), (2, "merge", "merge_gate"),
                      (1, "decision", "waiting_human"), (3, "problem", "stopped")], str(got))

# T2: a failed launch needs the human unless a flow is live or finished.
unreadable = inbox.unreadable_row("7-x-abc", "alpha", ValueError("bad"), source="state.json")
for name, flows in (("no flow", []), ("only an unreadable flow", [unreadable])):
    found = entries(snap(flows=flows), [failed(7)])
    keys = ("issue", "kind", "status", "flow", "stage", "since", "reason")
    got = [tuple(e.get(k, "missing") for k in keys) for e in found]
    h.test_result("T2 failed launch with %s is listed" % name,
                  got == [(7, "problem", "launch_failed", None, None, ago(1.0), "boom")], str(got))
for status in ("running", "done"):
    found = entries(snap(flows=[flow(7, status)]), [failed(7)])
    h.test_result("T2 failed launch with a %s flow is not listed" % status, found == [], str(found))

# T3: only a ready epic of a shown repo is information.
got = brief(entries(snap(), [ready(8)]))
h.test_result("T3 a ready epic is information", got == [(8, "information", "ready_to_close")], str(got))
for name, rows, view in (
        ("a queued epic", [row(8, "queued", kind="epic")], None),
        ("a done epic", [row(8, "done", kind="epic")], None),
        ("a hidden repo's ready epic", [ready(8)], {"repos": {"alpha": {"shown": False}}})):
    found = entries(snap(), rows, view)
    h.test_result("T3 %s is not listed" % name, found == [], str(found))

# T5: equal scores (every wait is short enough to add no age; the gate's +10 is offset by its priority).
for name, stop_hours, failed_hours, tail in (
        ("the failed launch waited longer", 1.0, 2.0, [3, 4]),
        ("the stop waited longer", 2.0, 1.0, [4, 3])):
    found = entries(snap(flows=[flow(1, "merge_gate"), flow(2, "waiting_human"), flow(4)],
                         questions=[question(2, 0.1)], gates=[item(1, 0.1)], stops=[stop(4, stop_hours)]),
                    [row(1, "launched", priority=20), failed(3, failed_hours), ready(5)])
    got = [(e["issue"], e["score"]) for e in found]
    h.test_result("T5 gate, question, then the longest wait: %s" % name,
                  got == [(i, 30) for i in [1, 2] + tail + [5]], str(got))

# T4: the ticket rows' mapping and the queue agree over all five statuses.
mixed = snap(flows=[flow(1, "merge_gate"), flow(2, "waiting_human"), flow(3)],
             questions=[question(2)], gates=[item(1)], stops=[stop(3)])
mixed_rows = [failed(4), ready(5)]
expected = {1: "merge", 2: "decision", 3: "problem", 4: "problem", 5: "information"}
listed = {e["issue"]: e["kind"] for e in entries(mixed, mixed_rows)}
mapped = needs.waiting_issues(mixed, mixed_rows)
h.test_result("T4 waiting_issues matches the queue", mapped == listed == expected,
              "%s / %s" % (mapped, listed))
rest = needs.queue({"alpha": mixed}, {"alpha": mixed_rows}, {}, NOW, top=0)["rest"]
h.test_result("T4 rest counts use the new kind names",
              rest == {"alpha": {"merge": 1, "decision": 1, "problem": 2, "information": 1}}, str(rest))

h.summarize_and_exit()
