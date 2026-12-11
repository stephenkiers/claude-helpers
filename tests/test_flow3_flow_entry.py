#!/usr/bin/env python3
"""The one read-only per-flow source: flow_entry, flow_row, cost_of and flow_state_of."""
import fcntl
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-entry-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import inbox, record, state  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, StopInfo  # noqa: E402

REPO = "proj"
STOP = StopInfo(cls="runner", reason="it broke", stage="plan", evidence=None, tried=("once",),
                resume_command="python3 -m scripts.flow3 resume proj 1")

h = Harness("Flow v3 flow entry")


def check(name, fn):
    """Run one check; an exception fails that check only."""
    try:
        ok, detail = fn()
    except Exception as exc:
        ok, detail = False, "%s: %s" % (type(exc).__name__, exc)
    h.test_result(name, ok, detail)


def make_flow(issue, status, stop=None):
    flow = FlowDir.create(REPO, issue, "Ticket %d" % issue, TMP)
    flow.set_flow_state(FlowState(stage="plan", status=status, stop=stop))
    if stop is not None:
        record.write_stop(flow, stop)
    return flow


# -- T5: flow_entry ---------------------------------------------------------------------------

CASES = [(1, "waiting_human", "questions", None), (2, "merge_gate", "merge_gates", None),
         (3, "stopped", "stops", STOP), (4, "done", None, None), (5, "running", None, None)]


def entry_case(issue, status, kind, stop):
    flow = make_flow(issue, status, stop)
    calls = []

    def probe(probed, probed_status):
        calls.append((probed.path, probed_status))
        return True

    row, item = inbox.flow_entry(flow, flow.events(), probe)
    got_kind = None if item is None else item[0]
    ok = (calls == [(flow.path, status)] and row["alive"] is True and row["status"] == status
          and got_kind == kind and (item is None or item[1]["flow"] == flow.name)
          and not (flow.path / ".run.lock").exists())
    return ok, "calls=%r row=%r item=%r" % (calls, row, item)


for case in CASES:
    check("flow_entry on a %s flow probes once, takes no lock, and returns item kind %s" % (case[1], case[2]),
          lambda case=case: entry_case(*case))


def broken_state():
    flow = make_flow(6, "running")
    (flow.path / "state.json").write_text("{not json")
    entry = inbox.flow_entry  # looked up first, so a missing function is not mistaken for a raise
    try:
        result = entry(flow, [], lambda f, s: False)
    except ValueError:
        return True, ""
    return False, "returned %r" % (result,)


check("flow_entry raises on a state.json that is not valid JSON", broken_state)
# Remove the broken flow so it cannot disturb anything that lists the repo's flows.
for broken in (Path(os.environ["FLOW3_HOME"]) / REPO).glob("6-*"):
    (broken / "state.json").unlink()


# -- T6: flow_row with one argument -----------------------------------------------------------

def one_argument_row():
    flow = make_flow(7, "running")
    flow.event("call", role="planner", cost_usd=1.5)
    fd = os.open(str(flow.path / ".run.lock"), os.O_WRONLY | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        row = inbox.flow_row(flow)
    finally:
        os.close(fd)
    ok = (row["alive"] is True and row["cost_usd"] == 1.5
          and row["last_activity"] == flow.events()[-1]["ts"])
    return ok, repr(row)


check("flow_row(flow) reads the events itself and sees a held run lock", one_argument_row)


# -- T7: cost_of and flow_state_of ------------------------------------------------------------

def cost_matches():
    flow = make_flow(8, "running")
    flow.event("call", cost_usd=1.25)
    flow.event("call", cost_usd="0.5")
    flow.event("call", cost_usd="lots")  # ValueError
    flow.event("call", cost_usd=[3])  # TypeError
    flow.event("call", cost_usd=None)
    flow.event("call")
    flow.event("budget_soft", cost_usd=100.0)  # not a call
    got = state.cost_of(flow.events())
    return got == 1.75 and got == flow.total_cost(), "cost_of=%r total_cost=%r" % (got, flow.total_cost())


check("cost_of skips non-call events and bad values, and matches total_cost", cost_matches)


def state_matches():
    flow = make_flow(9, "running")
    flow.set_flow_state(FlowState(stage="plan", status="stopped", review_round=2, sendbacks=1, stop=STOP))
    got = state.flow_state_of(flow.load())
    expected = FlowState(stage="plan", status="stopped", review_round=2, sendbacks=1, stop=STOP)
    return got == expected and flow.flow_state() == got, "flow_state_of=%r flow_state=%r" % (got, flow.flow_state())


check("flow_state_of(load()) equals flow_state()", state_matches)

h.summarize_and_exit()
