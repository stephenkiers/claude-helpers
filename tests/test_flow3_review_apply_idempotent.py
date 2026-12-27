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
from scripts.flow3 import tickets as review_tickets  # noqa: E402
from scripts.flow3.steps import review  # noqa: E402
from scripts.flow3.types import Answer  # noqa: E402

h = Harness("Flow v3 review apply-answers idempotence")

review._save = lambda flow, cur, phase: None  # type: ignore[assignment]
filed = []
real_file = review._file_deferral
review._file_deferral = lambda ctx, cur, item, f, timing: filed.append(item["finding_id"]) or "filed #9"  # type: ignore[assignment]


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

# file_start files the issue and queues it in Tower (#1290); a finding about this ticket's own code waits for it.
review.record.journal = lambda flow, line: None  # type: ignore[assignment]
review._file_deferral = real_file  # type: ignore[assignment]


class _StartCtx(_Ctx):
    repo, issue = "demo", 7
    repo_root = TMP
    flow = type("F", (), {"path": TMP, "get": lambda self, key: None, "data": lambda self, name: {}})()
    provider = None  # an issue already on record is not filed or looked up again


def start(fid, number, scope):
    cur = {"filed": {fid: {"issue": number, "title": "Follow up " + fid}}}
    triage = {"needs_you": [{"finding_id": fid, "deferral": {"scope": scope}}], "doing_it": [], "deferred": []}
    review._apply_answers(_StartCtx(), cur, triage, {fid: Answer(fid, "file_start", "Start it", "human")},
                          {fid: finding(fid)})
    return triage["deferred"][0]["reason"]


outside, own = start("f3", 11, "beyond"), start("f4", 12, "own_change")
rows = {r["issue"]: r for r in review_tickets.load("demo")}
h.test_result("a finding outside the ticket is queued in Tower with nothing to wait for",
              rows.get(11, {}).get("state") == "queued" and not rows[11].get("requires"), repr(rows))
h.test_result("a finding about this ticket's own code is queued, blocked by this ticket",
              rows.get(12, {}).get("state") == "queued" and rows[12].get("requires") == [7], repr(rows))
h.test_result("the reason says what happened", "#11" in outside and "queued" in outside and "waiting for #7" in own,
              repr((outside, own)))
again = start("f5", 12, "beyond")
h.test_result("an issue Tower already has keeps its one row and what it waits for",
              "#12" in again and [r["requires"] for r in review_tickets.load("demo") if r["issue"] == 12] == [[7]], again)

# An option the card never offered decides nothing (#1290).
odd = {"needs_you": [{"finding_id": "f6", "deferral": {"scope": "beyond", "options": [{"id": "fix"}, {"id": "file_it"}]}}],
       "doing_it": [], "deferred": []}
stored, again = review._apply_answers(_StartCtx(), {}, odd, {"f6": Answer("f6", "file_soon", "Soon", "human")},
                                      {"f6": finding("f6")})
h.test_result("an unknown option files nothing and the card is asked again",
              again == ["f6"] and stored == {} and len(odd["needs_you"]) == 1 and odd["deferred"] == [], repr((again, odd)))

# go_ahead (the plan agreed after a typed answer) is accepted on every kind of card and files nothing.
for label, item in (("private security", {"finding_id": "g1", "deferral": {"private_security": True}}),
                    ("deferral", {"finding_id": "g1", "deferral": {"scope": "beyond"}}),
                    ("optioned question", {"finding_id": "g1", "question": {"options": [{"id": "fix"}]}})):
    agreed = {"needs_you": [item], "doing_it": [], "deferred": []}
    stored, again = review._apply_answers(
        _StartCtx(), {}, agreed, {"g1": Answer("g1", "go_ahead", "my own words", "human")}, {"g1": finding("g1")})
    h.test_result("go_ahead on a %s card defers with the words, and is not asked again" % label,
                  again == [] and agreed["needs_you"] == [] and agreed["doing_it"] == []
                  and agreed["deferred"][0]["reason"] == "you answered: my own words"
                  and 9 not in [r["issue"] for r in review_tickets.load("demo")], repr((again, agreed)))

# A stop while acting on answers keeps them until every one is applied.
cur = {}
real_apply = review._apply_answers


def die(*args, **kwargs):
    raise KeyboardInterrupt()


review._apply_answers = die  # type: ignore[assignment]
try:
    review._settle_answers(_StartCtx(), cur, {}, {"f7": Answer("f7", "file_it", "File it", "human")}, {}, {"f7": ["f7"]})
except KeyboardInterrupt:
    pass
review._apply_answers = real_apply  # type: ignore[assignment]
h.test_result("answers being applied are saved, so a stop part way loses none",
              review._saved_answer(cur["applying"]["f7"]) == Answer("f7", "file_it", "File it", "human"), repr(cur))

h.summarize_and_exit()
