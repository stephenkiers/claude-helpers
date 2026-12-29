#!/usr/bin/env python3
"""#1394: finished work leaves the Needs you list.

An entry whose issue is closed in the saved issue states, or a merge stop saying the PR is already merged, goes
to a separate ``finished`` group: not a waiting item, not in top/rest/entries, not counted. An unknown state
stays listed. The orchestrator looks up the issue of every waiting flow, and Put away runs ``flow3 abandon``.
"""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-needs-finished-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for _d in ("flow3", "tower", "userhome", "root"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import commands, needs, orchestrator  # noqa: E402
from scripts.tower.flow3cli import Gateway  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

h = Harness("Tower Needs you: finished work (#1394)")
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def item(issue, **extra):
    return {"flow": "%d-x-abc" % issue, "repo": "alpha", "issue": issue, "title": "T%d" % issue,
            "stage": "implement", "since": "2026-12-01T11:00:00+00:00", **extra}


def snap(stops=(), questions=(), gates=(), states=None):
    flows = [{"name": "%d-x-abc" % i["issue"], "issue": i["issue"], "held_by": []}
             for i in list(stops) + list(questions) + list(gates)]
    out = {"repo": "alpha", "flows": flows, "questions": list(questions), "merge_gates": list(gates),
           "stops": list(stops)}
    if states is not None:
        out["issue_states"] = states
    return out


def run(s):
    return needs.queue({"alpha": s}, {}, {}, NOW, top=3, with_entries=True)


# A put-away summary as flow3 reports it (put_away.summary): what putting the flow away drops.
INFO = {"status": "waiting_human", "questions": [], "pr": None, "steps": [], "panel_waiting": False,
        "agents": [], "unknown": [], "merged_hint": False, "token": "0a1b2c3d4e5f"}

closed_stop = item(1, cls="check", reason="the check failed")
open_stop = item(2, cls="check", reason="the check failed")
merged_stop = item(3, cls="merge", reason="the pull request #9 for 3-x is already merged")
unknown_stop = item(4, cls="check", reason="the check failed")
question = item(5, cards=[{"id": "q1", "status": "open"}], put_away_info=INFO)
gate = item(6, put_away_info=INFO)
dead = item(7, cls="driver-died", reason="the driver died", put_away_info=INFO)

s = snap(stops=[closed_stop, open_stop, merged_stop, unknown_stop, dead], questions=[question], gates=[gate],
         states={1: "closed", 2: "open", 5: "closed", 6: "closed", 7: "closed"})
res = run(s)
listed = sorted(e["issue"] for e in res["entries"])
finished = {e["issue"]: e for e in res["finished"]}

h.test_result("closed issues and an already-merged PR leave the list; open and unknown stay",
              listed == [2, 4], str(listed))
h.test_result("they land in the finished group", sorted(finished) == [1, 3, 5, 6, 7], str(sorted(finished)))
h.test_result("finished entries are not counted in top or rest",
              len(res["top"]) == 2 and res["rest"] == {}, str(res["top"]) + str(res["rest"]))
h.test_result("waiting_issues (the ticket read model's rule) leaves finished work out",
              needs.waiting_issues(s) == {2: "problem", 4: "problem"}, str(needs.waiting_issues(s)))
h.test_result("a closed issue says why",
              finished[1]["group"] == "finished" and finished[1]["group_why"] == "Its issue is closed.",
              str(finished[1]))
h.test_result("an already-merged merge stop says why",
              finished[3]["group_why"] == "Its pull request is already merged.", str(finished[3]))
h.test_result("a waiting entry carries group needs", all(e["group"] == "needs" for e in res["entries"]))
h.test_result("a finished stop can be put away with flow3 abandon",
              finished[1]["put_away"] == {"can": True, "why": "",
                                          "command": "python3 -m scripts.flow3 abandon 1 --repo alpha",
                                          "drops": None, "merged_command": ""},
              str(finished[1]["put_away"]))
for issue, word in ((5, "question"), (6, "merge gate"), (7, "driver died")):
    pa = finished[issue]["put_away"]
    h.test_result("a finished %s can be put away with flow3 abandon, and says what it drops" % word,
                  pa["can"] is True and pa["command"] == "python3 -m scripts.flow3 abandon %d --repo alpha" % issue
                  and pa["drops"] is not None and pa["drops"]["token"] == INFO["token"], str(pa))
h.test_result("a merge stop that is not about an already-merged PR stays listed",
              [e["issue"] for e in run(snap(stops=[item(8, cls="merge", reason="the merge was refused")]))
               ["entries"]] == [8])
h.test_result("no saved states: nothing is finished",
              run(snap(stops=[open_stop]))["finished"] == [])
h.test_result("without entries the result keeps only top and rest",
              set(needs.queue({"alpha": s}, {}, {}, NOW)) == {"top", "rest"})
h.test_result("a hidden repo's finished work is left out too",
              needs.queue({"alpha": s}, {}, {"repos": {"alpha": {"shown": False}}}, NOW,
                          with_entries=True)["finished"] == [])

# ---- the orchestrator looks up every waiting flow's issue -------------------------------------------------
asked: list[list[int]] = []


class FakeGateway:
    dry_run = False

    def __init__(self):
        self.calls = []

    def abandon(self, repo, issue, *, yes=False, expect="", drop_steps=False):
        self.calls.append(("abandon", repo, issue))
        return {"argv": ["abandon", str(issue), "--repo", repo], "exit": 0, "stdout": "Abandoned.", "stderr": "",
                "dry_run": False, "timed_out": False}


gw = FakeGateway()
o = Orchestrator("alpha", TMP / "root", gw,
                 issue_states=lambda numbers: (asked.append(list(numbers)) or {n: "closed" for n in numbers}),
                 close_issue=lambda _n: None)
flows = [{"issue": 10, "status": "stopped"}, {"issue": 11, "status": "waiting_human"},
         {"issue": 12, "status": "merge_gate"}, {"issue": 13, "status": "running"}, {"issue": 14, "status": "done"}]
o._lookup_states([], flows, NOW)
h.test_result("the lookup asks for every waiting flow's issue and no other",
              asked == [[10, 11, 12]], str(asked))
h.test_result("the states are saved for the server",
              orchestrator.saved_issue_states("alpha") == {10: "closed", 11: "closed", 12: "closed"},
              str(orchestrator.saved_issue_states("alpha")))
asked.clear()
o._lookup_states([], [{"issue": 13, "status": "running"}], NOW)
h.test_result("no waiting flow and no ticket: no lookup", asked == [], str(asked))
asked.clear()
o._lookup_states([{"issue": 30, "state": "launch_failed", "kind": None, "requires": []}], [], NOW)
h.test_result("the lookup asks for a failed launch's own issue, so a closed one can be set aside",
              asked == [[30]], str(asked))

# ---- Put away: the abandon command -------------------------------------------------------------------------
commands.validate("abandon", {"issue": 10})
try:
    commands.validate("abandon", {"issue": "10"})
    bad = False
except ValueError:
    bad = True
h.test_result("abandon takes an integer issue", bad)
out = o._handle({"kind": "abandon", "payload": {"issue": 10}, "id": "ab01"})
h.test_result("the orchestrator runs abandon through the gateway",
              gw.calls == [("abandon", "alpha", 10)] and out["ok"] is True, str(gw.calls) + str(out))
h.test_result("abandon writes a receipt", (o.dir / "receipts" / "ab01.json").is_file())
dry = Gateway(dry_run=True).abandon("alpha", 10)
h.test_result("Gateway.abandon builds flow3 abandon ISSUE --repo REPO and runs nothing in dry-run",
              dry["argv"][-4:] == ["abandon", "10", "--repo", "alpha"] and dry["dry_run"] is True, str(dry))

# --- a failed launch whose issue is closed is finished work, not a launch to requeue --------------------
failed_row = {"issue": 30, "title": "T30", "state": "launch_failed", "kind": None, "priority": 50,
              "requires": [], "held_by": [], "last_error": "boom", "next_attempt_at": "2026-12-01T11:00:00+00:00"}
open_failed = needs.waiting_items(snap(), [failed_row])
h.test_result("an open failed launch is a waiting item with a launch_failed entry",
              [s for s, _i, _r in open_failed] == ["launch_failed"])
closed_failed = needs.waiting_items(snap(states={30: "closed"}), [failed_row])
closed_entries = needs.queue({"alpha": snap(states={30: "closed"})}, {"alpha": [failed_row]}, {}, NOW,
                                        top=3, with_entries=True)
h.test_result("a closed failed launch gives no waiting item", closed_failed == [])
h.test_result("a closed failed launch gives no needs entry, count or top row",
              closed_entries["entries"] == [] and closed_entries["top"] == [] and closed_entries["rest"] == {})
h.test_result("a closed failed launch is not a needs_you ticket row",
              needs.waiting_issues(snap(states={30: "closed"}), [failed_row]) == {})

h.summarize_and_exit()
