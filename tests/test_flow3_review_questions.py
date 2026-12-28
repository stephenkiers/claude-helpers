#!/usr/bin/env python3
"""
Tests for reviewers' own questions in scripts/flow3/steps/review.py: _collect_questions gathers them across
reviewers, _ask_reviewers_questions puts them to the resolver before triage, and the reviewer schemas accept
output with and without them. No real model is called: the fake claude binary answers.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import context, heal, questions, repoconfig, runner, schemas  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import review  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)  # restored before the summary
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 review: reviewers' questions")
_COUNTER = [0]


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    """A sandbox repo (the clone is the worktree), a flow with a plan and a base sha, and its Ctx."""

    def __init__(self) -> None:
        _COUNTER[0] += 1
        n = _COUNTER[0]
        origin = TMP / ("o%d.git" % n)
        self.clone = TMP / ("c%d" % n)
        self.base = seeded_repo(TMP, origin, self.clone, {
            ".claude/flow.yaml": "provider: local\ncheck: {full: 'true'}\n",
            "README.md": "hi\n",
            "docs/adr/0001.md": "keep one helper\n",
        })
        issues = origin / "flow3" / "issues"
        issues.mkdir(parents=True)
        (issues / ("%d.md" % n)).write_text("# Review ticket\n\nBody.\n")
        self.flow = FlowDir.create(repoconfig.repo_name(self.clone), n, "Review ticket", self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        self.flow.set_data("worktree", {"base_sha": self.base})
        self.flow.set_data("plan", {"plan": {"goal": "Add the a module.", "non_goals": []}})
        self.ctx = context.build(self.flow)

    def commit(self, rel: str, text: str) -> None:
        p = self.clone / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "work"], self.clone)


def script(calls: List[Dict[str, Any]]) -> None:
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls}))


def invocations(role: Optional[str] = None) -> List[Dict[str, Any]]:
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if role is None or r["role"] == role]


def rq(qid: str, text: str, kind: str = "risk", context: str = "") -> Dict[str, Any]:
    """A reviewer's question, as a model would return it."""
    return {"id": qid, "question": text, "context": context or "The reviewer read src/a.py.",
            "options": [{"id": "keep", "label": "Keep it", "consequence": "Nothing changes"},
                        {"id": "drop", "label": "Drop it", "consequence": "The check goes"}],
            "recommended": "keep", "kind": kind, "reversible": True,
            "risk": "If dropped, nothing guards the input."}


def finding(title: str) -> Dict[str, Any]:
    return {"id": "model-id", "lens": "Somebody", "file": "src/a.py", "line": 1, "severity": "medium",
            "title": title, "detail": "detail of " + title, "suggestion": "suggest " + title}


# ---- _collect_questions: renumbered per round, deduped by text across reviewers ----------------

cur: Dict[str, Any] = {"round": 2}
review._collect_questions(cur, "Uncle Bob", {"findings": [], "questions": [
    rq("q1", "Should the guard stay?"), rq("q2", "Is the cache shared?"), "not a question"]})
review._collect_questions(cur, "Rachel", {"findings": [], "questions": [
    rq("q1", "  should the   GUARD stay? "), rq("q9", "Who owns the lock?")]})
review._collect_questions(cur, "Security Sage", {"findings": []})
held = cur["reviewer_questions"]
h.test_result("_collect_questions: ids renumbered r<round>-q<n> across reviewers, a repeat kept once",
              [q["id"] for q in held] == ["r2-q1", "r2-q2", "r2-q3"]
              and [q["question"] for q in held] == ["Should the guard stay?", "Is the cache shared?", "Who owns the lock?"],
              repr(held))
h.test_result("_collect_questions: each question's context names the reviewer who asked",
              held[0]["context"].startswith("Uncle Bob asks: ") and held[2]["context"].startswith("Rachel asks: "),
              repr([q["context"] for q in held]))

# ---- _ask_reviewers_questions: a risk question is carded, then the typed answer reaches triage text ----

box = Box()
cur = {"round": 0, "phase": "verified", "verified": True,
       "reviewer_questions": [dict(rq("x", "Should the input guard stay?"), id="r0-q1",
                                   context="Uncle Bob asks: the guard in src/a.py looks unused.")]}
script([])
first = review._ask_reviewers_questions(box.ctx, cur)
batch = questions.open_batch(box.flow) or {}
h.test_result("_ask_reviewers_questions: a risk question writes a card and returns False (waiting)",
              first is False and cur.get("reviewer_asked") == "waiting"
              and [c["id"] for c in batch.get("cards") or []] == ["r0-q1"] and batch.get("stage") == review.STAGE,
              repr((first, cur.get("reviewer_asked"), batch.get("stage"), [c.get("id") for c in batch.get("cards") or []])))
WORDS = "keep the guard but log every rejected input"
questions.apply_reply(box.ctx, "r0-q1: %s" % WORDS)
second = review._ask_reviewers_questions(box.ctx, cur)
h.test_result("_ask_reviewers_questions: after an own-words reply it returns True and the words are kept for triage",
              second is True and cur.get("reviewer_asked") == "done" and WORDS in str(cur.get("reviewer_answers"))
              and "own words" in str(cur.get("reviewer_answers")),
              repr((second, cur.get("reviewer_asked"), cur.get("reviewer_answers"))))
h.test_result("_ask_reviewers_questions: once done, a further call asks nothing and returns True",
              review._ask_reviewers_questions(box.ctx, cur) is True, "")
h.test_result("_ask_reviewers_questions: no reviewer questions is True with nothing written",
              review._ask_reviewers_questions(box.ctx, {"round": 1}) is True, "")

# ---- stage level: a reviewer's question parks the round before triage; the answer reaches triage ----

box = Box()
box.commit("src/a.py", "GUARD = 1\n")
scout_out = {"lenses": [{"lens": "Uncle Bob", "candidates": [{"file": "src/a.py", "line": 1, "note": "n"}]}]}
script([{"role": "review_scout", "output": scout_out} for _ in range(6)]
       + [{"role": "reviewer", "label": "Uncle Bob",
           "output": {"findings": [finding("T-UB")], "status": "needs_answers",
                      "questions": [rq("q1", "Should the input guard stay?")]}},
          {"role": "verifier", "output": {"verdicts": [
              {"finding_id": "r0-1", "verdict": "confirmed", "evidence": "seen", "command": ""}]}}])
res = review.run(box.ctx)
rdata = box.flow.data("review")
rcur = rdata.get("current") or {}
cards = (questions.open_batch(box.flow) or {}).get("cards") or []
h.test_result("stage: a reviewer's question parks the round before triage (needs_human, no triage call)",
              res.kind == "needs_human" and [c["id"] for c in cards] == ["r0-q1"] and not invocations("triage")
              and rdata.get("phase") == "waiting_questions" and rcur.get("reviewer_asked") == "waiting",
              repr((res, [c.get("id") for c in cards], rdata.get("phase"), [r["role"] for r in invocations()])))
questions.apply_reply(box.ctx, "r0-q1: %s" % WORDS)
script([{"role": "triage", "output": {"doing_it": [], "needs_you": [], "needs_measurement": [],
                                      "deferred": [], "gut_check": "none"}}])
res = review.run(box.ctx)
tri = invocations("triage")
called = sorted({r["role"] for r in invocations()})
h.test_result("stage: the resume calls no reviewer again and hands the typed answer to triage",
              res.kind == "done" and len(tri) == 1 and WORDS in tri[0]["prompt"]
              and "What the reviewers asked this round" in tri[0]["prompt"]
              and not invocations("reviewer") and not invocations("verifier") and not invocations("review_carl"),
              repr((res, called)))

# ---- schemas: every reviewer schema takes output with and without questions -------------------

plain = {"findings": [finding("T")]}
asking = {"findings": [finding("T")], "status": "needs_answers", "questions": [rq("q1", "Keep it?")]}
for name, schema, extra in (("REVIEWER", schemas.REVIEWER, {}),
                            ("REVIEW_CARL", schemas.REVIEW_CARL, {"challenges": []}),
                            ("FIX_REVIEW", schemas.FIX_REVIEW, {})):
    h.test_result("schemas.%s: valid without questions" % name,
                  schemas.validate(dict(plain, **extra), schema) == [], repr(schemas.validate(dict(plain, **extra), schema)))
    h.test_result("schemas.%s: valid with status and questions" % name,
                  schemas.validate(dict(asking, **extra), schema) == [], repr(schemas.validate(dict(asking, **extra), schema)))
h.test_result("schemas.REVIEWER: a bad status and a question missing its fields are rejected",
              schemas.validate(dict(plain, status="maybe"), schemas.REVIEWER) != []
              and schemas.validate(dict(plain, questions=[{"id": "q1"}]), schemas.REVIEWER) != []
              and schemas.validate({"questions": []}, schemas.REVIEWER) != [], "")

heal._sleep, runner._sleep = _REAL_SLEEPS
h.summarize_and_exit()
