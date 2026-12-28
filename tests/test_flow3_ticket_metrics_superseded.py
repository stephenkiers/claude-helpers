#!/usr/bin/env python3
"""Behaviour tests for how scripts/flow3/ticket_metrics.py treats a superseded flow."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_HOME = Path(temp_dir(prefix="flow3-metrics-superseded-"))
os.environ["FLOW3_HOME"] = str(_HOME)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import ticket_metrics as tm  # noqa: E402
from scripts.flow3 import types as flow3_types  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402

h = Harness("flow3 ticket metrics: superseded")
T0 = datetime(2026, 1, 10, tzinfo=timezone.utc)
DAY2 = 172800


def check(name: str, got: Any, want: Any) -> None:
    h.test_result(name, got == want, "got %r, want %r" % (got, want))


def at(secs: float) -> str:
    return (T0 + timedelta(seconds=secs)).isoformat()


def ev(secs: float, kind: str, **fields: Any) -> Dict[str, Any]:
    return {"ts": at(secs), "kind": kind, **fields}


def running(secs: float) -> Dict[str, Any]:
    return ev(secs, "transition", event="x", stage="", to_stage="implement", status="running")


def closing(secs: float, kind: str) -> Dict[str, Any]:
    return ev(secs, kind, previous_status="running", previous_stage="implement")


def summary(events: List[Dict[str, Any]]) -> Any:
    t = tm.flow_times(events)
    return (t.active_secs, t.person_wait_secs, t.idle_secs, getattr(t, "terminal_kind", None))


DEAD = [running(0), ev(60, "call", role="r", cost_usd=0.1)]

# T5
check("T5 superseded dead running flow: the gap is idle", summary(DEAD + [closing(DAY2, "superseded")]),
      (60, 0, DAY2 - 60, "superseded"))

# T6
stopped = DEAD + [closing(100, "superseded")]
after = stopped + [running(200), ev(300, "finish", stage="done")]
check("T6 events after superseded change nothing", tm.flow_times(after), tm.flow_times(stopped))
check("T6 times and finished_ts come from the superseded event",
      (summary(after), tm.flow_times(after).finished_ts), ((60, 0, 40, "superseded"), at(100)))

# T7
WANT = {
    "finish": (DAY2, 0, 0, "finish"),
    "merged_elsewhere": (60, 0, DAY2 - 60, "merged_elsewhere"),
    "superseded": (60, 0, DAY2 - 60, "superseded"),
}
check("T7 the terminal kinds", set(getattr(flow3_types, "TERMINAL_EVENT_KINDS", ())), set(WANT))
for kind, want in WANT.items():
    events = DEAD + [closing(DAY2, kind), running(DAY2 + 100)]
    check("T7 flow_times ends at %s" % kind, (summary(events), tm.flow_times(events).finished_ts), (want, at(DAY2)))

# T8
for issue, kinds in ((1, ("superseded",)), (2, ("merged_elsewhere",)), (3, ("superseded", "merged_elsewhere"))):
    flow = FlowDir.create("proj", issue, "ticket %d" % issue, _HOME / "root")
    flow.set_flow_state(FlowState(stage="done", status="done"))
    log = [running(0)] + [closing(10 + i, kind) for i, kind in enumerate(kinds)]
    (flow.path / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in log))

check("T8 superseded and merged_elsewhere flags",
      {r.issue: (getattr(r, "superseded", None), r.merged_elsewhere) for r in tm.ticket_rows(_HOME)},
      {1: (True, False), 2: (False, True), 3: (True, False)})


def row(issue: int, title: str, **over: Any) -> Any:
    fields: Dict[str, Any] = dict(
        repo="proj", issue=issue, title=title, finished=None, attempts=1, lines=None, lines_at=None,
        review_lines=None, light=None, cost_usd=None, plan_cost_usd=None, unpriced_calls=0, active_secs=None,
        person_wait_secs=None, idle_secs=None, check_secs=None, queue_wait_secs=None, check_unmeasured=0,
        merged_elsewhere=False, code_head=None, unreadable=None)
    fields.update(over)
    return tm.TicketRow(**fields)


def line_with(text: str, needle: str) -> str:
    return next((ln for ln in text.splitlines() if needle in ln), "")


# T9
LONG = "abcdefghij" * 3 + "klmnopqrstuvwxyzABCDEFGHIJKLMN"
text = tm.render([row(1, LONG, superseded=True)])
titled = line_with(text, "proj#1")
h.test_result("T9 superseded title is cut to 40 and marked",
              titled.endswith(" " + LONG[:40] + " (superseded)") and " (elsewhere)" not in text, titled)
titled = line_with(tm.render([row(2, LONG, merged_elsewhere=True)]), "proj#2")
h.test_result("T9 merged elsewhere title is cut to 40 and marked",
              titled.endswith(" " + LONG[:40] + " (elsewhere)"), titled)

# T10
normal = [
    row(1, "one", cost_usd=1.0, plan_cost_usd=0.5, active_secs=3600, person_wait_secs=7200, idle_secs=10800,
        check_secs=240, queue_wait_secs=300, light=True),
    row(2, "two", cost_usd=3.0, plan_cost_usd=1.5, active_secs=10800, person_wait_secs=14400, idle_secs=18000,
        check_secs=360, queue_wait_secs=420, light=False),
]
SUPERSEDED_MEDIANS = dict(cost_usd=100.0, plan_cost_usd=100.0, active_secs=360000, person_wait_secs=360000,
                          idle_secs=360000, check_secs=360000, queue_wait_secs=360000)
for light in (True, False):
    text = tm.render(normal + [row(3, "three", light=light, superseded=True, **SUPERSEDED_MEDIANS)])
    overall = line_with(text, "medians: spend$")
    h.test_result("T10 overall median leaves the superseded row out (light=%s)" % light,
                  overall == "medians: spend$ 2.00  plan$ 1.00  active_h 2.0  you_h 3.0  idle_h 4.0  "
                             "check_min 5.0  queue_min 6.0  (1 superseded left out)", overall)
    lines = text.splitlines()
    check("T10 group medians leave the superseded row out (light=%s)" % light,
          [ln.split(":")[0] for ln in lines if " medians (n=" in ln],
          ["light medians (n=1)", "non-light medians (n=1)"])
    check("T10 the count includes the superseded row (light=%s)" % light, lines[-1], "3 finished ticket(s)")
h.test_result("T10 no superseded rows, no 'left out' text", "left out" not in tm.render(normal))

h.summarize_and_exit()
