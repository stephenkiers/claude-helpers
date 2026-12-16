#!/usr/bin/env python3
"""Tower Needs You score (#1130): score fields and order, inherited priority, hidden repos, broken merges,
the heal overlay's handling of merge stops and stalled answered cards, and Tower's heal resume marked --auto.

Temporary TOWER_HOME, FLOW3_HOME and HOME; fake snapshots and a fake gateway; no network and no model call.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import ast
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-needs-score-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ.pop("FLOW3_CONFIG_HOME", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.tower import flow3cli, heals, needs, reader  # noqa: E402

h = Harness("Tower Needs You score (#1130)")

NOW = datetime(2026, 3, 10, 12, 0, 0, tzinfo=timezone.utc)
PARTS = {"priority", "age", "quick_return", "kind", "broken_merge"}


def check(name, ok, detail=""):
    h.test_result(name, bool(ok), str(detail))


def ago(**kw):
    return (NOW - timedelta(**kw)).isoformat()


def base(repo, issue, since, stage="implement"):
    return {"flow": "%d-x-abc" % issue, "repo": repo, "issue": issue, "title": "T%d" % issue,
            "stage": stage, "since": since}


def question(repo, issue, since):
    item = base(repo, issue, since)
    item.update(cards=[{"id": "q1", "status": "open", "question": "Q?"}], markdown="", note="", last_answer="")
    return item


def gate(repo, issue, since):
    item = base(repo, issue, since, stage="merge_gate")
    item.update(see="flow3 gate %d" % issue, last_answer="")
    return item


def stop(repo, issue, since, cls="check", stage="implement"):
    item = base(repo, issue, since, stage=stage)
    item.update(cls=cls, reason="failed", evidence=None, resume_command="", last_answer="")
    return item


def snap(repo, questions=(), gates=(), stops=()):
    return {"repo": repo, "flows": [], "questions": list(questions), "merge_gates": list(gates),
            "stops": list(stops)}


def tk(issue, priority, requires=(), state="launched"):
    return {"issue": issue, "title": "T%d" % issue, "priority": priority, "requires": list(requires),
            "epic": None, "added": "2026-03-01T00:00:00+00:00", "state": state}


def by_issue(res):
    return {e["issue"]: e for e in res["entries"]}


def run(snaps, tickets=None, view=None, top=3):
    return needs.queue(snaps, tickets or {}, view or {}, NOW, top=top, with_entries=True)


# ---- 17: --auto on Tower's own resume ------------------------------------------------------------------

def gateway_auto_flag():
    g = flow3cli.Gateway(dry_run=True)
    argv = g.resume("alpha", 5, auto=True)["argv"]
    check("gateway: resume(auto=True) argv contains --auto", "--auto" in argv, argv)
    argv = g.resume("alpha", 5, auto=False)["argv"]
    check("gateway: resume(auto=False) argv has no --auto", "--auto" not in argv, argv)
    argv = g.resume("alpha", 5)["argv"]
    check("gateway: resume() by default has no --auto", "--auto" not in argv, argv)


class RecordingGateway:
    def __init__(self):
        self.calls = []

    def _res(self):
        return {"argv": [], "exit": 0, "stdout": "", "stderr": "", "dry_run": False}

    def resume(self, repo, issue, priority=None, *, auto=False):
        self.calls.append(("resume", repo, issue, priority, auto))
        return self._res()

    def drive_answered(self, repo, issue, priority=None):
        self.calls.append(("drive_answered", repo, issue, priority))
        return self._res()

    def epic_sweep(self, repo, epic):
        self.calls.append(("epic_sweep", repo, epic))
        return self._res()


def real_stop(repo, issue, cls, age_secs):
    from scripts.flow3.types import FlowState
    flow = FlowDir.create(repo, issue, "Ticket %d" % issue, TMP / "root")
    flow.set_flow_state(FlowState(stage="plan", status="stopped"))
    path = flow.path / "stop.json"
    then = datetime.now(timezone.utc).timestamp() - age_secs
    path.write_text(json.dumps({"cls": cls, "reason": "fake %s stop" % cls, "evidence": "",
                                "resume_command": "resume"}))
    flow.event("stop", cls=cls, reason="fake", stage="plan",
               ts=(datetime.now(timezone.utc) - timedelta(seconds=age_secs)).isoformat())
    os.utime(str(path), (then, then))
    return flow


def heal_pass_resumes_with_auto():
    repo = "heal-auto"
    real_stop(repo, 1, "limit", heals.COOLOFF_SECS["limit"] + 1)
    gw = RecordingGateway()
    now = datetime.now(timezone.utc)
    heals.run(repo, reader.snapshot(repo), [{"issue": 1, "state": "launched", "priority": 30}], gw, now, False, 3)
    resumes = [c for c in gw.calls if c[0] == "resume"]
    check("heal pass: a stop past its cool-off is resumed once, with auto=True",
          len(resumes) == 1 and resumes[0][2] == 1 and resumes[0][4] is True, gw.calls)


def heals_source_only_auto_resumes():
    tree = ast.parse((ROOT / "scripts" / "tower" / "heals.py").read_text())
    resume_calls, bad = [], []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else None
        owner = fn.value.id if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) else None
        if owner == "gateway" and name == "resume":
            auto = [k for k in node.keywords if k.arg == "auto"]
            resume_calls.append(len(auto) == 1 and isinstance(auto[0].value, ast.Constant)
                                and auto[0].value.value is True)
        if (owner == "gateway" and name == "reply") or name in ("answer_option", "merge"):
            bad.append((name, node.lineno))
    check("heals.py: there is at least one gateway.resume( call", len(resume_calls) >= 1, resume_calls)
    check("heals.py: every gateway.resume( call passes auto=True", all(resume_calls), resume_calls)
    check("heals.py: no gateway.reply(, answer_option( or merge( call", bad == [], bad)


# ---- 22, 23: score fields and order --------------------------------------------------------------------

def score_fields_and_order():
    res = run({"alpha": snap("alpha",
                             questions=[question("alpha", 2, ago(minutes=1))],
                             gates=[gate("alpha", 3, ago(hours=2))],
                             stops=[stop("alpha", 1, ago(days=4))])},
              {"alpha": [tk(1, 30), tk(2, 60), tk(3, 45)]}, top=10)
    entries = res["entries"]
    check("score: every entry has an int score",
          len(entries) == 3 and all(type(e["score"]) is int for e in entries), entries)
    check("score: every entry's score_parts has exactly the five keys",
          all(set(e["score_parts"]) == PARTS for e in entries), [e["score_parts"] for e in entries])
    check("score: score equals the sum of its parts",
          all(e["score"] == sum(e["score_parts"].values()) for e in entries),
          [(e["score"], e["score_parts"]) for e in entries])
    one = by_issue(res)[1]
    check("score: a priority-30 stop 4 days old scores 30 + 75 = 105",
          one["score"] == 105 and one["score_parts"] == {"priority": 30, "age": 75, "quick_return": 0,
                                                          "kind": 0, "broken_merge": 0}, one)
    two = by_issue(res)[2]
    check("score: a fresh priority-60 question scores 60", two["score"] == 60, two)
    three = by_issue(res)[3]
    check("score: a 2-hour-old priority-45 merge gate gets kind 10 and age 0 (0.30 rounds down)",
          three["score_parts"]["kind"] == 10 and three["score_parts"]["age"] == 0 and three["score"] == 55, three)
    check("order: entries sort by score, highest first",
          [e["issue"] for e in entries] == [1, 2, 3] and [e["score"] for e in entries] == [105, 60, 55], entries)
    check("order: top shares the sorted order", [e["issue"] for e in res["top"]] == [1, 2, 3], res["top"])


# ---- 24: inherited priority ---------------------------------------------------------------------------

def inherited_priority():
    snaps = {"alpha": snap("alpha", stops=[stop("alpha", 2, NOW.isoformat())])}
    linked = [{"issue": 2, "met": False}]
    res = run(snaps, {"alpha": [tk(1, 90, requires=linked), tk(2, 30)]})
    two = by_issue(res)[2]
    check("inherited: a ticket required by a live priority-90 ticket scores priority 90",
          two["score_parts"]["priority"] == 90, two)
    check("inherited: its priority field stays the stored 30", two["priority"] == 30, two)
    res = run(snaps, {"alpha": [tk(1, 90, requires=linked, state="done"), tk(2, 30)]})
    two = by_issue(res)[2]
    check("inherited: once the requiring ticket is done the part is its own 30",
          two["score_parts"]["priority"] == 30 and two["priority"] == 30, two)


# ---- 25: hidden repo ----------------------------------------------------------------------------------

def hidden_repo_contributes_nothing():
    res = run({"alpha": snap("alpha", questions=[question("alpha", 1, ago(hours=1))]),
               "beta": snap("beta", questions=[question("beta", 7, ago(hours=1))],
                            gates=[gate("beta", 8, ago(days=3))], stops=[stop("beta", 9, ago(days=5))])},
              {"beta": [tk(7, 100), tk(8, 100), tk(9, 100)]}, {"repos": {"beta": {"shown": False}}}, top=1)
    check("hidden repo: no entry from it, stops and priority-100 cards included",
          [(e["repo"], e["issue"]) for e in res["entries"]] == [("alpha", 1)], res["entries"])
    check("hidden repo: nothing in top from it", [e["repo"] for e in res["top"]] == ["alpha"], res["top"])
    check("hidden repo: nothing in rest", res["rest"] == {}, res["rest"])


# ---- 26: broken merge ---------------------------------------------------------------------------------

def broken_merge_part():
    res = run({"alpha": snap("alpha", stops=[stop("alpha", 1, NOW.isoformat(), cls="merge", stage="merge"),
                                             stop("alpha", 2, NOW.isoformat(), cls="human", stage="merge_gate")])},
              {"alpha": [tk(1, 30), tk(2, 30)]})
    got = by_issue(res)
    check("broken merge: a merge-stage stop of class merge gets broken_merge 100",
          got[1]["score_parts"]["broken_merge"] == 100 and got[1]["score"] == 130, got[1])
    check("broken merge: a merge_gate stop of class human gets broken_merge 0",
          got[2]["score_parts"]["broken_merge"] == 0 and got[2]["score"] == 30, got[2])


# ---- 26c, 26d: overlay ---------------------------------------------------------------------------------

def write_heals(repo, doc):
    path = TMP / "tower" / repo / "heals.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))


def overlay_merge_contended():
    repo = "ov-merge"
    since = ago(seconds=30)  # inside the 2-minute merge-contended cool-off
    at_merge = stop(repo, 1, since, cls="merge-contended", stage="merge")
    elsewhere = stop(repo, 2, since, cls="merge-contended", stage="ship")
    write_heals(repo, {"updated": NOW.isoformat(), "pending": [1, 2],
                       "pending_stops": {"1": "%s@%s" % (at_merge["flow"], since),
                                         "2": "%s@%s" % (elsewhere["flow"], since)}})
    got = heals.overlay(repo, snap(repo, stops=[at_merge, elsewhere]), NOW)
    issues = [s["issue"] for s in got["stops"]]
    check("overlay: a pending merge-contended stop at stage merge is still shown", 1 in issues, got["stops"])
    check("overlay: a pending merge-contended stop at another stage is still hidden", 2 not in issues, got["stops"])


def overlay_stalled_ages_from_answer():
    repo = "ov-stalled"
    item = question(repo, 4, ago(days=3))
    answered_at = ago(days=1)
    item.update(answered_at=answered_at, last_answer=ago(days=3, seconds=30))
    write_heals(repo, {"updated": NOW.isoformat(), "stalled": [4]})
    got = heals.overlay(repo, snap(repo, questions=[item]), NOW)
    entry = next((s for s in got["stops"] if s["issue"] == 4), None)
    check("overlay stalled: the entry's since is the batch answered_at",
          entry is not None and entry["since"] == answered_at, entry)
    check("overlay stalled: the entry's last_answer is empty", entry is not None and entry["last_answer"] == "",
          entry)
    res = needs.queue({repo: got}, {repo: [tk(4, 30)]}, {}, NOW, with_entries=True)
    four = by_issue(res)[4]
    check("overlay stalled: its age counts from the answer (1 day: 5), with no quick return",
          four["score_parts"]["age"] == 5 and four["score_parts"]["quick_return"] == 0 and four["score"] == 35, four)


for fn in (gateway_auto_flag, heal_pass_resumes_with_auto, heals_source_only_auto_resumes, score_fields_and_order,
           inherited_priority, hidden_repo_contributes_nothing, broken_merge_part, overlay_merge_contended,
           overlay_stalled_ages_from_answer):
    try:
        fn()
    except Exception as exc:
        import traceback
        traceback.print_exc()
        check("%s: ran to the end" % fn.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
