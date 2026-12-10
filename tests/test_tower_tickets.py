#!/usr/bin/env python3
"""Tower tickets (T04): priority, dependencies, epic label, launch order (fake data only).

Assumed interface for scripts/tower/tickets.py (the implementer must conform; this file is fixed):

  PRIORITIES = ("urgent", "high", "normal", "low")   # launch order, first is first

  load(repo: str) -> list[dict]
      Every ticket recorded for `repo` (including state "removed"), in the order added.
      Persisted at $FLOW3_HOME/<repo>/tickets.json (written atomically; a missing file loads as []).
  add(repo, issue: int, title: str = "", priority: str = "normal", depends_on=(), epic: str | None = None,
      now: str | None = None) -> dict
      Appends and persists a ticket and returns it. `now` is an ISO-8601 timestamp string (default: the
      current UTC time). A ticket dict has exactly the scope keys: issue (int), title (str), priority (str),
      depends_on (list[int]), epic (str | None), added (the ISO string), state ("queued" on add).
      A bad priority raises ValueError (one line, names the bad value). A dependency cycle, including a
      ticket depending on itself, raises ValueError whose message is a single line (no newline) and
      mentions "cycle"; nothing is written when it is refused. Dependencies on issues the tower never
      added are allowed (they are flows run elsewhere).
  set_priority(repo, issue, priority) -> dict     updated ticket; bad priority -> ValueError;
                                                  unknown issue -> KeyError
  set_epic(repo, issue, epic: str | None) -> dict updated ticket; unknown issue -> KeyError
  remove(repo, issue) -> dict                     marks the ticket state "removed" (it stays in load())
  priority_of(repo, issue) -> str                 the ticket's priority, "normal" for an issue the
                                                  tower never added

  next_to_launch(tickets, flows, max_running) -> {"launch": [ticket, ...], "blocked": [{"issue", "blocker"}, ...]}
      Pure function. `tickets` is a list of ticket dicts as load() returns; `flows` is a list of flow rows
      shaped like scripts/flow3/inbox.py flow_row(): dicts with at least "issue" (int), "stage" (str) and
      "status" (str). Status values: "running" (counts against max_running), "waiting_human" (parked on a
      question; holds no place), "merge_gate" (waiting on the human; holds no place), "stopped" (a stop;
      holds no place and blocks its dependants), "done" (the dependency is satisfied).
      Only tickets in state "queued" are considered (launched, done and removed are ignored).
      Ready means every dependency issue has a flow row with status "done". A queued ticket whose
      dependency has no flow row, or whose flow is running / waiting / at a merge gate, is simply not
      ready: it appears in neither list. A queued ticket with a dependency whose flow is "stopped" is
      reported in "blocked" as {"issue": <ticket issue>, "blocker": <the stopped dependency's issue>} and is
      never launched. "launch" holds ready tickets ordered by priority (urgent, high, normal, low), then by
      `added` (earliest first), then by position in `tickets`; its length is at most
      max(0, max_running - number of flow rows with status "running"). Inputs are not mutated.
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-tickets-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import tickets  # noqa: E402

h = Harness("Tower tickets")


def t(n):
    """A fixed, increasing timestamp: n minutes into a fake day."""
    return "2026-01-01T%02d:%02d:00+00:00" % (n // 60, n % 60)


def flow(issue, status, stage="implement"):
    return {"issue": issue, "stage": stage, "status": status}


def raises(fn, exc):
    try:
        fn()
    except exc as e:
        return e
    except Exception as e:  # noqa: BLE001
        return AssertionError("wrong exception %r" % (e,))
    return None


def ids(ts):
    return [x["issue"] for x in ts]


# --- add / load -----------------------------------------------------------------------------------------
rec = tickets.add("alpha", 1, title="First", now=t(1))
h.test_result("add returns a queued ticket with the scope fields",
              rec["issue"] == 1 and rec["title"] == "First" and rec["priority"] == "normal"
              and list(rec["depends_on"]) == [] and rec["epic"] is None and rec["state"] == "queued"
              and rec["added"] == t(1), str(rec))
h.test_result("load returns what was added", ids(tickets.load("alpha")) == [1])
h.test_result("a repo with nothing recorded loads empty", tickets.load("beta") == [])
raw_path = Path(os.environ["FLOW3_HOME"]) / "alpha" / "tickets.json"
h.test_result("tickets are persisted at <repo>/tickets.json as JSON",
              raw_path.is_file() and json.loads(raw_path.read_text()) is not None)

tickets.add("alpha", 2, priority="high", depends_on=[1], epic="e1", now=t(2))
two = [x for x in tickets.load("alpha") if x["issue"] == 2][0]
h.test_result("add keeps priority, depends_on and epic",
              two["priority"] == "high" and list(two["depends_on"]) == [1] and two["epic"] == "e1", str(two))
h.test_result("repos never share tickets", tickets.load("beta") == [])

# --- priority -------------------------------------------------------------------------------------------
err = raises(lambda: tickets.add("alpha", 9, priority="whenever", now=t(9)), ValueError)
h.test_result("a bad priority on add is refused with a one-line ValueError",
              isinstance(err, ValueError) and "\n" not in str(err) and str(err) != "", repr(err))
h.test_result("a refused add writes nothing", 9 not in ids(tickets.load("alpha")))
err = raises(lambda: tickets.set_priority("alpha", 1, "asap"), ValueError)
h.test_result("a bad priority on set_priority is refused",
              isinstance(err, ValueError) and "\n" not in str(err), repr(err))
h.test_result("a refused set_priority leaves the priority alone", tickets.priority_of("alpha", 1) == "normal")
h.test_result("priority_of defaults to normal for a flow the tower never added",
              tickets.priority_of("alpha", 4242) == "normal")
h.test_result("priority_of defaults to normal for an unknown repo", tickets.priority_of("nowhere", 1) == "normal")
upd = tickets.set_priority("alpha", 1, "urgent")
h.test_result("set_priority returns the updated ticket and priority_of sees it",
              upd["priority"] == "urgent" and tickets.priority_of("alpha", 1) == "urgent")
h.test_result("set_priority persists across load",
              [x for x in tickets.load("alpha") if x["issue"] == 1][0]["priority"] == "urgent")
h.test_result("set_priority on an unknown issue is a KeyError",
              isinstance(raises(lambda: tickets.set_priority("alpha", 777, "low"), KeyError), KeyError))
for p in ("urgent", "high", "normal", "low"):
    tickets.add("beta", {"urgent": 10, "high": 11, "normal": 12, "low": 13}[p], priority=p, now=t(10))
h.test_result("all four priorities are accepted",
              [tickets.priority_of("beta", n) for n in (10, 11, 12, 13)] == ["urgent", "high", "normal", "low"])

# --- epic -----------------------------------------------------------------------------------------------
got = tickets.set_epic("alpha", 1, "launch-week")
h.test_result("set_epic labels a ticket",
              got["epic"] == "launch-week"
              and [x for x in tickets.load("alpha") if x["issue"] == 1][0]["epic"] == "launch-week")
tickets.set_epic("alpha", 1, None)
h.test_result("set_epic None clears the label",
              [x for x in tickets.load("alpha") if x["issue"] == 1][0]["epic"] is None)
h.test_result("set_epic on an unknown issue is a KeyError",
              isinstance(raises(lambda: tickets.set_epic("alpha", 777, "x"), KeyError), KeyError))

# --- remove ---------------------------------------------------------------------------------------------
tickets.add("alpha", 3, now=t(3))
gone = tickets.remove("alpha", 3)
h.test_result("remove marks the ticket removed and keeps it in load",
              gone["state"] == "removed"
              and [x for x in tickets.load("alpha") if x["issue"] == 3][0]["state"] == "removed")

# --- cycles (acceptance: refused with a one-line error) -------------------------------------------------
tickets.add("cyc", 1, depends_on=[2], now=t(1))
tickets.add("cyc", 2, depends_on=[3], now=t(2))
before = json.dumps(tickets.load("cyc"), sort_keys=True)
err = raises(lambda: tickets.add("cyc", 3, depends_on=[1], now=t(3)), ValueError)
h.test_result("a dependency cycle is refused with a one-line ValueError",
              isinstance(err, ValueError) and "\n" not in str(err) and "cycle" in str(err).lower(), repr(err))
h.test_result("a refused cycle writes nothing", json.dumps(tickets.load("cyc"), sort_keys=True) == before
              and 3 not in ids(tickets.load("cyc")))
err = raises(lambda: tickets.add("cyc", 5, depends_on=[5], now=t(5)), ValueError)
h.test_result("a ticket depending on itself is a cycle",
              isinstance(err, ValueError) and "\n" not in str(err) and "cycle" in str(err).lower(), repr(err))
tickets.add("cyc", 6, depends_on=[1, 2], now=t(6))
h.test_result("a diamond without a loop is accepted", 6 in ids(tickets.load("cyc")))

# --- next_to_launch -------------------------------------------------------------------------------------
def q(issue, priority="normal", added=0, depends_on=(), state="queued"):
    return {"issue": issue, "title": "", "priority": priority, "depends_on": list(depends_on), "epic": None,
            "added": t(added), "state": state}


res = tickets.next_to_launch([q(1, "normal", 1), q(2, "normal", 2), q(3, "urgent", 3)], [], 3)
h.test_result("an urgent ticket added last launches first", ids(res["launch"])[0] == 3
              and ids(res["launch"]) == [3, 1, 2], str(res))
res = tickets.next_to_launch([q(1, "normal", 1), q(2, "normal", 2), q(3, "urgent", 3)], [], 1)
h.test_result("with one free slot only the urgent ticket launches", ids(res["launch"]) == [3], str(res))
res = tickets.next_to_launch([q(1, "low", 1), q(2, "normal", 2), q(3, "high", 3), q(4, "urgent", 4)], [], 10)
h.test_result("order is urgent, high, normal, low", ids(res["launch"]) == [4, 3, 2, 1], str(res))
res = tickets.next_to_launch([q(1, "high", 5), q(2, "high", 2), q(3, "high", 9)], [], 10)
h.test_result("same priority goes by added, earliest first", ids(res["launch"]) == [2, 1, 3], str(res))
res = tickets.next_to_launch([q(7, "normal", 4), q(5, "normal", 4)], [], 10)
h.test_result("equal priority and added keep the given order", ids(res["launch"]) == [7, 5], str(res))
res = tickets.next_to_launch([q(1)], [], 3)
h.test_result("the result has launch and blocked lists", res["blocked"] == [] and ids(res["launch"]) == [1])

# dependencies
res = tickets.next_to_launch([q(2, depends_on=[1])], [flow(1, "done", "done")], 3)
h.test_result("a ticket whose dependency is done is ready", ids(res["launch"]) == [2] and res["blocked"] == [], str(res))
for status in ("running", "waiting_human", "merge_gate"):
    res = tickets.next_to_launch([q(2, depends_on=[1])], [flow(1, status)], 3)
    h.test_result("a dependency that is %s is not ready and not blocked" % status,
                  res == {"launch": [], "blocked": []}, str(res))
res = tickets.next_to_launch([q(2, depends_on=[1])], [], 3)
h.test_result("a dependency with no flow yet is not ready and not blocked",
              res == {"launch": [], "blocked": []}, str(res))
res = tickets.next_to_launch([q(2, depends_on=[1])], [flow(1, "stopped")], 3)
h.test_result("a ticket whose dependency is stopped is reported blocked, with the blocker named",
              res["launch"] == [] and res["blocked"] == [{"issue": 2, "blocker": 1}], str(res))
res = tickets.next_to_launch([q(3, depends_on=[1, 2])], [flow(1, "done", "done"), flow(2, "stopped")], 3)
h.test_result("blocker is the stopped dependency, not the done one",
              res["blocked"] == [{"issue": 3, "blocker": 2}] and res["launch"] == [], str(res))
res = tickets.next_to_launch([q(3, depends_on=[1, 2])], [flow(1, "done", "done"), flow(2, "running")], 3)
h.test_result("every dependency must be done", res == {"launch": [], "blocked": []}, str(res))
res = tickets.next_to_launch([q(2, depends_on=[1]), q(4)], [flow(1, "stopped")], 3)
h.test_result("a blocked ticket does not stop an independent one", ids(res["launch"]) == [4]
              and res["blocked"] == [{"issue": 2, "blocker": 1}], str(res))

# max_running
running = [flow(10, "running"), flow(11, "running")]
res = tickets.next_to_launch([q(1), q(2), q(3)], running, 3)
h.test_result("running flows use up max_running", ids(res["launch"]) == [1], str(res))
res = tickets.next_to_launch([q(1)], running, 2)
h.test_result("no slot left launches nothing", res["launch"] == [], str(res))
res = tickets.next_to_launch([q(1)], running + [flow(12, "running")], 2)
h.test_result("more running than the limit never goes negative", res["launch"] == [], str(res))
res = tickets.next_to_launch([q(1)], [], 0)
h.test_result("max_running 0 launches nothing", res["launch"] == [], str(res))
waiting = [flow(10, "waiting_human", "plan"), flow(11, "waiting_human", "plan"), flow(12, "merge_gate", "merge"),
           flow(13, "stopped", "verify")]
res = tickets.next_to_launch([q(1), q(2)], waiting, 2)
h.test_result("flows waiting on the human do not count against max_running", ids(res["launch"]) == [1, 2], str(res))
res = tickets.next_to_launch([q(1), q(2), q(3)], waiting + [flow(20, "running")], 2)
h.test_result("only the running flow counts when others are waiting", ids(res["launch"]) == [1], str(res))
res = tickets.next_to_launch([q(1), q(2)], [flow(10, "done", "done")], 2)
h.test_result("done flows do not count against max_running", ids(res["launch"]) == [1, 2], str(res))

# state filter
res = tickets.next_to_launch([q(1, state="launched"), q(2, state="done"), q(3, state="removed"), q(4)], [], 10)
h.test_result("only queued tickets launch", ids(res["launch"]) == [4], str(res))
res = tickets.next_to_launch([q(2, depends_on=[1], state="removed")], [flow(1, "stopped")], 3)
h.test_result("a removed ticket is never reported blocked", res == {"launch": [], "blocked": []}, str(res))

# purity
tk = [q(2, "low", 2), q(1, "urgent", 1)]
fl = [flow(9, "running")]
snap = json.dumps([tk, fl], sort_keys=True)
tickets.next_to_launch(tk, fl, 3)
h.test_result("next_to_launch does not mutate its inputs", json.dumps([tk, fl], sort_keys=True) == snap)

# end to end through the store
tickets.add("e2e", 1, now=t(1))
tickets.add("e2e", 2, depends_on=[1], now=t(2))
tickets.add("e2e", 3, now=t(3))
tickets.set_priority("e2e", 3, "urgent")
res = tickets.next_to_launch(tickets.load("e2e"), [], 3)
h.test_result("stored tickets feed next_to_launch (urgent first, dependant waits)",
              ids(res["launch"]) == [3, 1], str(res))

# --- launch failures, backoff, requeue (F1) ----------------------------------------------------------
import datetime as _dt  # noqa: E402

N0 = _dt.datetime(2026, 12, 4, 12, 0, tzinfo=_dt.timezone.utc)
tickets.add("lf", 1, title="One", now=t(1))
r1 = tickets.launch_failed("lf", 1, "boom", N0)
h.test_result("a first failed launch keeps the ticket queued, with attempts, error and a 30 s backoff",
              r1["state"] == "queued" and r1["attempts"] == 1 and r1["last_error"] == "boom"
              and r1["next_attempt_at"] == (N0 + _dt.timedelta(seconds=30)).isoformat(), repr(r1))
rows = tickets.load("lf")
h.test_result("next_to_launch skips a ticket still in backoff",
              ids(tickets.next_to_launch(rows, [], 5, now=N0 + _dt.timedelta(seconds=10))["launch"]) == [])
h.test_result("next_to_launch offers it again once the backoff has passed",
              ids(tickets.next_to_launch(rows, [], 5, now=N0 + _dt.timedelta(seconds=31))["launch"]) == [1])
r2 = tickets.launch_failed("lf", 1, "boom2", N0)
h.test_result("the backoff doubles", r2["next_attempt_at"] == (N0 + _dt.timedelta(seconds=60)).isoformat(),
              repr(r2))
r3 = tickets.launch_failed("lf", 1, "boom3", N0)
h.test_result("after MAX_LAUNCH_ATTEMPTS failures the ticket is launch_failed",
              r3["state"] == "launch_failed" and r3["attempts"] == tickets.MAX_LAUNCH_ATTEMPTS, repr(r3))
h.test_result("a launch_failed ticket is never picked",
              ids(tickets.next_to_launch(tickets.load("lf"), [], 5, now=N0 + _dt.timedelta(days=1))["launch"]) == [])
rq = tickets.requeue("lf", 1)
h.test_result("requeue resets attempts, error and backoff",
              rq["state"] == "queued" and rq["attempts"] == 0 and rq["last_error"] is None
              and rq["next_attempt_at"] is None, repr(rq))
ml = tickets.mark_launched("lf", 1, N0)
h.test_result("mark_launched records launched_at", ml["state"] == "launched" and ml["launched_at"] == N0.isoformat(),
              repr(ml))
tickets.set_state("lf", 1, "done")
h.test_result("requeue refuses a done ticket", isinstance(raises(lambda: tickets.requeue("lf", 1), ValueError),
                                                          ValueError))
h.test_result("requeue of an unknown issue is a KeyError",
              isinstance(raises(lambda: tickets.requeue("lf", 404), KeyError), KeyError))
h.test_result("backoff is capped at BACKOFF_MAX_SECS",
              min(tickets.BACKOFF_BASE_SECS * 2 ** 10, tickets.BACKOFF_MAX_SECS) == 600)

# --- F24: a queued ticket that already has a live flow is never launched again ------------------------
tickets.add("hf", 1, title="One", now=t(1))
tickets.add("hf", 2, title="Two", now=t(2))
picked = tickets.next_to_launch(tickets.load("hf"), [flow(1, "waiting_human")], 5)
h.test_result("a queued ticket whose issue already has a flow is not launched again",
              ids(picked["launch"]) == [2], repr(picked))
picked = tickets.next_to_launch(tickets.load("hf"), [flow(1, "done", stage="done")], 5)
h.test_result("a done flow does not block a new launch of a queued ticket",
              1 in ids(picked["launch"]), repr(picked))

h.summarize_and_exit()
