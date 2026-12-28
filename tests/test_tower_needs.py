#!/usr/bin/env python3
"""Tower needs-you ordering (T08): fake snapshots only.

Assumed interface for scripts/tower/needs.py (the implementer must conform; this file is fixed):

  queue(snapshots, tickets, view, now, top=3) -> {"top": [entry, ...], "rest": {repo: {kind: int}}}

  snapshots  {repo: snapshot} where snapshot is the dict scripts.tower.reader.snapshot(repo) returns:
             {"repo", "flows", "questions", "merge_gates", "stops"}. Each item in questions / merge_gates /
             stops carries "flow", "repo", "issue", "title", "stage", "since" (ISO-8601 string, may end in Z);
             a question item also has "cards" (list of card dicts; only the ones whose "status" is "open" are
             open cards, but the reader already filters to open ones, so every card listed counts).
  tickets    {repo: [ticket dict as scripts.tower.tickets.load(repo) returns]}. The priority of an entry is
             the "priority" of the ticket with the same (repo, issue); no such ticket (or repo missing from
             the mapping) means 30. Ticket state is not consulted.
  view       {"repos": {"alpha": {"shown": False}}}. A repo is hidden only when its entry has "shown" False;
             a repo absent from view["repos"] (or an empty view {}) is shown. A hidden repo's items are left
             out of the result entirely (not even counted in "rest"), whatever their priority or kind
             (#1130, D4).
  now        a timezone-aware datetime. waiting_secs of an entry = now - the entry's "since", in seconds.
  top        how many entries are returned in full.

  One entry per (repo, issue), kind in "decision" | "merge" | "problem" (plus "information"):
      {"repo": str, "issue": int, "kind": str, "priority": str, "cards": list, "waiting_secs": float, ...}
  "cards" holds all of the ticket's open cards for a decision (the card dicts, in snapshot order) and is []
  for a merge or a problem. Extra keys (title, flow, stage, since, reason, ...) are allowed and untested.

  Order of "top" (then "rest" is whatever does not fit): score, highest first (#1130, scripts/flow3/score.py:
  priority + age 5*(2^days-1) + quick return + merge gate 10 + broken merge 100), then merge gates before
  other kinds, then questions before stops, then fewer open cards first, then longer waiting first.

  "rest" counts the entries not in "top" as {repo: {kind: count}}; repos and kinds with a zero count are
  absent. Entries are counted per ticket (not per card).
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-needs-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import needs  # noqa: E402

h = Harness("Tower needs-you ordering")

NOW = datetime(2026, 1, 2, 12, 0, 0, tzinfo=timezone.utc)


def ago(hours):
    return (NOW - timedelta(hours=hours)).isoformat()


def base(repo, issue, since):
    return {"flow": "%d-x-abc" % issue, "repo": repo, "issue": issue, "title": "T%d" % issue,
            "stage": "implement", "since": since}


def question(repo, issue, ncards, hours=1.0):
    item = base(repo, issue, ago(hours))
    item.update(cards=[{"id": "q%d" % i, "status": "open", "question": "Q%d?" % i} for i in range(ncards)],
                markdown="", note="")
    return item


def gate(repo, issue, hours=1.0):
    item = base(repo, issue, ago(hours))
    item.update(see="flow3 gate %d" % issue)
    return item


def stop(repo, issue, hours=1.0):
    item = base(repo, issue, ago(hours))
    item.update(cls="check", reason="failed", evidence=None, resume_command="")
    return item


def snap(repo, questions=(), gates=(), stops=()):
    return {"repo": repo, "flows": [], "questions": list(questions), "merge_gates": list(gates),
            "stops": list(stops)}


def tk(issue, priority="normal"):
    return {"issue": issue, "title": "T%d" % issue, "priority": priority, "requires": [], "epic": None,
            "added": "2026-01-01T00:00:00+00:00", "state": "launched"}


def order(res):
    return [(e["repo"], e["issue"]) for e in res["top"]]


def run(snaps, tickets=None, view=None, top=3):
    return needs.queue(snaps, tickets or {}, view or {}, NOW, top=top)


# --- acceptance ------------------------------------------------------------------------------------------
res = run({"alpha": snap("alpha", questions=[question("alpha", 1, 1)]),
           "beta": snap("beta", questions=[question("beta", 7, 2)])},
          {"beta": [tk(7, "urgent")]}, {"repos": {"beta": {"shown": False}}})
h.test_result("an urgent ticket in a hidden repo is not returned (#1130, D4)",
              order(res) == [("alpha", 1)] and res["rest"] == {}, str(res))
h.test_result("the hidden urgent ticket is in no entry either",
              [e["issue"] for e in res.get("entries", res["top"])] == [1], str(res))

res = run({"alpha": snap("alpha", questions=[question("alpha", 1, 1, hours=20)], gates=[gate("alpha", 2, hours=0.1)])})
h.test_result("a merge gate outranks a question at the same priority waiting under a day longer (kind +10)",
              order(res) == [("alpha", 2), ("alpha", 1)] and res["top"][0]["kind"] == "merge", str(res))

res = run({"alpha": snap("alpha", questions=[question("alpha", 1, 4, hours=3), question("alpha", 2, 1, hours=1)])})
h.test_result("a ticket with one open card outranks one with four at the same priority and kind",
              order(res) == [("alpha", 2), ("alpha", 1)], str(res))

# --- scope -----------------------------------------------------------------------------------------------
res = run({"alpha": snap("alpha", questions=[question("alpha", 1, 1)]),
           "beta": snap("beta", questions=[question("beta", 2, 1)])},
          {}, {"repos": {"beta": {"shown": False}}})
h.test_result("a hidden repo's non-urgent ticket is excluded entirely (not in top, not in rest)",
              order(res) == [("alpha", 1)] and res["rest"] == {}, str(res))

res = run({"alpha": snap("alpha", stops=[stop("alpha", 5)])}, {}, {"repos": {"alpha": {"shown": False}}})
h.test_result("a stop in a hidden repo is not returned (#1130, D4: a hidden repo is never shown)",
              order(res) == [] and res["rest"] == {}, str(res))

res = run({"alpha": snap("alpha", questions=[question("alpha", 1, 1)])}, {"alpha": [tk(1, "high")]},
          {"repos": {"alpha": {"shown": True}}})
h.test_result("a repo marked shown is included; an empty view shows everything",
              order(res) == [("alpha", 1)] and order(run({"alpha": snap("alpha", questions=[question("alpha", 1, 1)])}))
              == [("alpha", 1)], str(res))

res = run({"alpha": snap("alpha", questions=[question("alpha", 1, 2, hours=1), question("alpha", 2, 2, hours=9),
                                              question("alpha", 3, 2, hours=5)])})
h.test_result("longest waiting breaks ties", order(res) == [("alpha", 2), ("alpha", 3), ("alpha", 1)], str(res))
h.test_result("waiting_secs is now minus since, in seconds",
              abs(res["top"][0]["waiting_secs"] - 9 * 3600) < 1, str(res["top"][0]))

res = run({"alpha": snap("alpha", questions=[question("alpha", 1, 1), question("alpha", 2, 1), question("alpha", 3, 1)],
                         gates=[gate("alpha", 4)])},
          {"alpha": [tk(1, "low"), tk(2, "normal"), tk(3, "high"), tk(4, "low")]})
h.test_result("at equal age the score follows priority (high, normal, then the low gate, then the low question)",
              [e["issue"] for e in res["top"]] == [3, 2, 4], str(res))
h.test_result("priority beats merge gate and card count: a high 4-card question outranks a normal gate",
              order(run({"alpha": snap("alpha", questions=[question("alpha", 1, 4)], gates=[gate("alpha", 2)])},
                        {"alpha": [tk(1, "high")]})) == [("alpha", 1), ("alpha", 2)])

res = run({"alpha": snap("alpha", questions=[question("alpha", 1, 1, hours=96), question("alpha", 2, 1, hours=0.1)])},
          {"alpha": [tk(1, "normal"), tk(2, "urgent")]})
h.test_result("age beats priority: a normal question 4 days old (30+75) outranks a fresh urgent one (100)",
              order(res) == [("alpha", 1), ("alpha", 2)]
              and [e["score"] for e in res["top"]] == [105, 100], str(res))

res = run({"alpha": snap("alpha", questions=[question("alpha", 1, 1)]),
           "beta": snap("beta", questions=[question("beta", 1, 1)])}, {"alpha": [tk(1, "low")]})
h.test_result("priority is looked up per (repo, issue); the same issue number elsewhere defaults to 30",
              order(res) == [("beta", 1), ("alpha", 1)] and [e["priority"] for e in res["top"]] == [30, 10],
              str(res))

res = run({"alpha": snap("alpha", questions=[question("alpha", 1, 1)])}, {"alpha": [tk(99, "urgent")]})
h.test_result("a ticket the tower never recorded is priority 30", res["top"][0]["priority"] == 30, str(res))

res = run({"alpha": snap("alpha", questions=[question("alpha", 1, 3)])})
e = res["top"][0]
h.test_result("one entry per ticket holds all of its open cards",
              len(res["top"]) == 1 and e["kind"] == "decision" and e["issue"] == 1 and e["repo"] == "alpha"
              and [c["id"] for c in e["cards"]] == ["q0", "q1", "q2"], str(res))

res = run({"alpha": snap("alpha", gates=[gate("alpha", 1)], stops=[stop("alpha", 2)])})
kinds = {e["issue"]: e["kind"] for e in res["top"]}
h.test_result("merge gates and stops are entries of kind merge and problem with no cards",
              kinds == {1: "merge", 2: "problem"} and all(e["cards"] == [] for e in res["top"]), str(res))

# top N and rest counts
snaps = {
    "alpha": snap("alpha", questions=[question("alpha", i, 1, hours=i) for i in range(1, 5)],
                  gates=[gate("alpha", 10)]),
    "beta": snap("beta", questions=[question("beta", 20, 1)], stops=[stop("beta", 21)]),
}
res = run(snaps, top=2)
h.test_result("top N returns exactly N entries in full", len(res["top"]) == 2 and res["top"][0]["issue"] == 10,
              str(res))
rest = res["rest"]
total = sum(n for kinds_ in rest.values() for n in kinds_.values())
h.test_result("the rest is counted per repo and kind and adds up to the remaining tickets",
              total == 5 and set(rest) <= {"alpha", "beta"}, str(rest))
h.test_result("rest counts name only kinds with a nonzero count",
              all(n > 0 for kinds_ in rest.values() for n in kinds_.values())
              and set(k for v in rest.values() for k in v) <= {"decision", "merge", "problem"}, str(rest))
h.test_result("beta's stop and question are counted under beta when they fall outside the top",
              sum(rest.get("beta", {}).values()) == 2, str(rest))

res = run(snaps, top=100)
h.test_result("when everything fits, rest is empty and every ticket is returned",
              res["rest"] == {} and len(res["top"]) == 7, str(res))
h.test_result("the default top is 3", len(needs.queue(snaps, {}, {}, NOW)["top"]) == 3)

res = run({"alpha": snap("alpha", questions=[question("alpha", 1, 1)])}, top=0)
h.test_result("top=0 puts everything in rest", res["top"] == [] and res["rest"] == {"alpha": {"decision": 1}}, str(res))

h.test_result("nothing to do gives an empty result",
              run({"alpha": snap("alpha")}) == {"top": [], "rest": {}} and run({}) == {"top": [], "rest": {}})

# a Z-suffixed since parses
item = question("alpha", 1, 1)
item["since"] = (NOW - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
res = run({"alpha": snap("alpha", questions=[item])})
h.test_result("a since ending in Z is understood", abs(res["top"][0]["waiting_secs"] - 7200) < 1, str(res))

# purity
snaps = {"alpha": snap("alpha", questions=[question("alpha", 1, 2), question("alpha", 2, 1)])}
tickets_in = {"alpha": [tk(1, "high")]}
import json  # noqa: E402

before = json.dumps([snaps, tickets_in], sort_keys=True)
run(snaps, tickets_in)
h.test_result("queue does not mutate its inputs", json.dumps([snaps, tickets_in], sort_keys=True) == before)

# entries and epic (enriched is set by server.snapshot, covered in test_tower_server_extra.py)
def run_entries(snaps, tickets=None, top=3):
    return needs.queue(snaps, tickets or {}, {}, NOW, top=top, with_entries=True)


res = run_entries({"alpha": snap("alpha", questions=[question("alpha", i, 1) for i in range(1, 6)])})
h.test_result("entries list in result contains all waiting tickets",
              "entries" in res and len(res["entries"]) == 5, str(res))
h.test_result("entries list is in _sort_key order",
              [e["issue"] for e in res.get("entries", [])] == [1, 2, 3, 4, 5], str(res))
h.test_result("top list has 3 items and entries has 5 items", len(res["top"]) == 3 and len(res.get("entries", [])) == 5)
h.test_result("top entries are the first entries items",
              res["top"] == res.get("entries", [])[:3]
              and all(a is b for a, b in zip(res["top"], res.get("entries", []))))
h.test_result("without with_entries the result keeps only top and rest", set(run(
    {"alpha": snap("alpha", questions=[question("alpha", 1, 1)])})) == {"top", "rest"})

# a stop past the top cut is never dropped: entries keeps every stop with its class, reason and evidence
stop_item = dict(stop("alpha", 9), cls="check", reason="check failed twice", evidence="tail of the log")
res = run_entries({"alpha": snap("alpha", questions=[question("alpha", i, 1) for i in range(1, 6)],
                                 stops=[stop_item, stop("alpha", 10), stop("alpha", 11)])})
stops_out = [e for e in res["entries"] if e["kind"] == "problem"]
h.test_result("every stop is in entries although top is capped at 3",
              len(res["top"]) == 3 and all(e["kind"] == "decision" for e in res["top"])
              and sorted(e["issue"] for e in stops_out) == [9, 10, 11], str(res))
h.test_result("a stop entry past the cut keeps its flow, class, reason and evidence",
              any(e["issue"] == 9 and e["flow"] == "9-x-abc" and e["cls"] == "check"
                  and e["reason"] == "check failed twice" and e["evidence"] == "tail of the log"
                  for e in stops_out), str(stops_out))

# hidden repos stay filtered out of entries
res = needs.queue({"alpha": snap("alpha", questions=[question("alpha", 1, 1)]),
                   "beta": snap("beta", questions=[question("beta", 2, 1)])},
                  {}, {"repos": {"beta": {"shown": False}}}, NOW, with_entries=True)
h.test_result("a hidden repo's entries are filtered out", [e["repo"] for e in res["entries"]] == ["alpha"], str(res))

# epic field
res = run_entries({"alpha": snap("alpha", questions=[question("alpha", i, 1) for i in range(1, 3)])},
                  {"alpha": [tk(1, "normal"), dict(tk(900, "normal"), title="E7", kind="epic", requires=[1])]})
by_issue = {e["issue"]: e for e in res["entries"]}
h.test_result("an entry carries its ticket row's epic", by_issue[1]["epic"] == "#900 E7", str(by_issue))
h.test_result("an entry without a ticket row has epic None", by_issue[2]["epic"] is None, str(by_issue))

# 770: a stop's git_in_progress and last_refusal reach the entry (Tower hides Commit and Resume on them)
_gip_stop = dict(stop("alpha", 3), git_in_progress="a merge is in progress", last_refusal="resume refused: no")
res = run_entries({"alpha": snap("alpha", stops=[_gip_stop, stop("alpha", 4)])})
_gip_by_issue = {e["issue"]: e for e in res["entries"]}
h.test_result("770 a stop entry forwards git_in_progress and last_refusal",
              _gip_by_issue[3]["git_in_progress"] == "a merge is in progress"
              and _gip_by_issue[3]["last_refusal"] == "resume refused: no", str(_gip_by_issue))
h.test_result("770 a stop with neither field has empty git_in_progress and last_refusal",
              _gip_by_issue[4]["git_in_progress"] == "" and _gip_by_issue[4]["last_refusal"] == "", str(_gip_by_issue))

# #1420: a stop's own card reaches the entry, and a stop without one has None
_card = {"source": "code", "why_blocked": "w", "why_matters": "m", "decision": "d?", "recommended_why": "r"}
res = run_entries({"alpha": snap("alpha", stops=[dict(stop("alpha", 5), card=_card), stop("alpha", 6)])})
_cards = {e["issue"]: e["card"] for e in res["entries"]}
h.test_result("1420 a stop entry forwards the stop's card", _cards == {5: _card, 6: None}, str(_cards))

h.summarize_and_exit()
