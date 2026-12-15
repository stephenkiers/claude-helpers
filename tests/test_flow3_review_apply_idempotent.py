#!/usr/bin/env python3
"""Resuming after a crash inside review._apply_answers must not add a finding, or file its issue, twice."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-apply-idem-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from _test_harness import Harness  # noqa: E402
from scripts.flow3.steps import review  # noqa: E402
from scripts.flow3.types import Answer  # noqa: E402

h = Harness("Flow v3 review apply-answers idempotence")

review._save = lambda flow, cur, phase: None  # type: ignore[assignment]
filed = []
review._file_deferral = lambda ctx, cur, item, f: filed.append(item["finding_id"]) or "filed #9"  # type: ignore[assignment]


class _Ctx:
    flow = object()


def finding(fid):
    return {"id": fid, "title": "t", "file": "a.py", "severity": "MEDIUM", "fix": "do it"}


# A crash left f1 in doing_it AND still in needs_you; f2 was in deferred and needs_you (file_it).
triage = {
    "needs_you": [{"finding_id": "f1"}, {"finding_id": "f2", "deferral": {"kind": "beyond_ticket"}}],
    "doing_it": [{"finding_id": "f1", "fix": "x", "files": ["a.py"]}],
    "deferred": [{"finding_id": "f2", "reason": "filed #7"}],
}
answers = {"f1": Answer("f1", "fix", "Fix it", "human"), "f2": Answer("f2", "file_it", "File it", "human")}
review._apply_answers(_Ctx(), {}, triage, answers, {"f1": finding("f1"), "f2": finding("f2")})
h.test_result("a resumed item is not added to doing_it twice",
              [x["finding_id"] for x in triage["doing_it"]] == ["f1"], repr(triage["doing_it"]))
h.test_result("a resumed item is not added to deferred twice, and its issue is not filed again",
              [x["finding_id"] for x in triage["deferred"]] == ["f2"] and filed == [], repr((triage["deferred"], filed)))
h.test_result("the move is finished: needs_you is empty", triage["needs_you"] == [], repr(triage["needs_you"]))

# file_start files the issue and queues it; only a finding about this ticket's own code waits for this ticket.
review.record.journal = lambda flow, line: None  # type: ignore[assignment]


launched: list = []
review.detach.launch_detached = lambda args, log: launched.append(args) or 1  # type: ignore[assignment]


class _StartCtx(_Ctx):
    repo, issue = "demo", 7
    repo_root = TMP
    flow = type("F", (), {"path": TMP})()


def start(fid, number, scope):
    cur = {"filed": {fid: {"issue": number, "title": "Follow up " + fid}}}
    triage = {"needs_you": [{"finding_id": fid, "deferral": {"scope": scope}}], "doing_it": [], "deferred": []}
    review._apply_answers(_StartCtx(), cur, triage, {fid: Answer(fid, "file_start", "Start it", "human")},
                          {fid: finding(fid)})
    return triage["deferred"][0]["reason"]


outside, own = start("f3", 11, "beyond"), start("f4", 12, "own_change")
rows = {r["issue"]: r for r in review.tickets.load("demo")}
h.test_result("a finding outside the ticket starts a flow right away, and is not queued",
              [a[:2] for a in launched] == [["run", "11"]] and 11 not in rows, repr((launched, rows)))
h.test_result("a finding about this ticket's own code is queued, blocked by this ticket",
              rows.get(12, {}).get("state") == "queued" and rows[12].get("requires") == [7], repr(rows))
h.test_result("the reason says what happened", "#11 is starting now" in outside and "blocked by this ticket" in own,
              repr((outside, own)))
h.test_result("an issue Tower already has is not started again",
              "was not started" in start("f5", 12, "beyond") and len(launched) == 1)
h.test_result("nothing is started when no issue was filed", "nothing was started" in start("f6", None, "beyond"))

h.summarize_and_exit()
