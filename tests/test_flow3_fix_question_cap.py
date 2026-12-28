#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/fix.py at the question-round cap: the fixer's open questions are kept, the stop
is resumable and names them, and a resume asks them first without calling the fixer again. Also: a fixer that
doubts a free-text answer with a new question puts a new card in front of the person. Fake claude binary only.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
HOME = TMP / "home"
os.environ["FLOW3_HOME"] = str(HOME)
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, gitops, heal, questions, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import fix  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)  # restored before the summary
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
_REAL_CAP = fix.MAX_QUESTION_ROUNDS
_counter = {"n": 0}


def finding(fid: str, file: str) -> Dict[str, Any]:
    return {"id": fid, "lens": "Uncle Bob", "file": file, "line": 3, "severity": "high", "title": "Title " + fid,
            "detail": "Detail " + fid, "suggestion": "Suggest " + fid, "status": "confirmed", "bucket": "doing_it"}


class Box:
    """A fix-step sandbox: a fresh repo, a flow whose review round holds the findings, and a scripted fake."""

    def __init__(self, name: str, findings: List[Dict[str, Any]]) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        yml = ["provider: local", "check:", "  fast: 'true'", "  full: 'true'", "  timeout_secs: 60",
               "budget:", "  soft_usd: 15.0", "  hard_usd: 40.0"]
        origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        fresh_repo(TMP, origin, self.clone, {".claude/flow.yaml": "\n".join(yml) + "\n", "README.md": "hi\n"},
                   set_head=True)
        self.flow = FlowDir.create(name, 1, "Ticket " + name, self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        base = gitops.head_sha(self.clone)
        self.flow.set_data("worktree", {"base_sha": base})
        triage = {"doing_it": [{"finding_id": f["id"], "fix": "Do " + f["id"], "files": [f["file"]]} for f in findings],
                  "needs_you": [], "needs_measurement": [], "deferred": [], "gut_check": ""}
        self.flow.set_data("review", {"rounds": [{"round": 0, "from": base, "to": base, "findings": findings,
                                                  "triage": triage, "measurements": []}], "phase": "done"})
        self.ctx = context.build(self.flow)
        self._log = self.ctl / "log-none.jsonl"

    def script(self, calls: List[Dict[str, Any]]) -> None:
        _counter["n"] += 1
        path = self.ctl / ("script%d.json" % _counter["n"])
        path.write_text(json.dumps({"calls": calls}))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(path)
        self._log = self.ctl / ("log%d.jsonl" % _counter["n"])
        os.environ["FLOW3_FAKE_LOG"] = str(self._log)

    def launches(self) -> List[Dict[str, Any]]:
        if not self._log.exists():
            return []
        return [json.loads(x) for x in self._log.read_text().splitlines() if x.strip()]

    def roles(self) -> List[str]:
        return [str(x.get("role")) for x in self.launches()]


def question(qid: str, text: str) -> Dict[str, Any]:
    """A risk question: risk questions always become cards."""
    return {"id": qid, "question": text, "context": "Naming a helper in src/a.py.", "kind": "risk",
            "reversible": True, "risk": "Wrong name renames a public helper.", "recommended": "a",
            "options": [{"id": "a", "label": "A", "consequence": "Uses A."},
                        {"id": "b", "label": "B", "consequence": "Uses B."}]}


def asks(label: str, *qs: Dict[str, Any]) -> Dict[str, Any]:
    return {"role": "fixer", "label": label,
            "output": {"status": "needs_answers", "summary": "asked", "questions": list(qs)}}


def open_cards(box: Box) -> List[Dict[str, Any]]:
    batch = questions.open_batch(box.flow) or {}
    return [c for c in batch.get("cards", []) if c.get("status") == "open"]


def card_holds(card: Dict[str, Any], qid: str) -> bool:
    return card.get("id") == qid


h = Harness("flow3 fix question-cap tests")

# -- at the cap the open question is kept and the stop names it --------------------------------
fix.MAX_QUESTION_ROUNDS = 1
try:
    b = Box("cap", [finding("r0-1", "src/a.py")])
    q1 = question("q1", "Which name for the helper?")
    q2 = question("q2", "Should the old name stay as an alias?")
    b.script([asks("unit-a1-1", q1), asks("unit-a1-1-answers", q2)])
    first = fix.run(b.ctx)
    parked_ok = first.kind == "needs_human" and any(card_holds(c, "q1") for c in open_cards(b))
    questions.apply_reply(b.ctx, "q1: a")
    stop: Optional[FlowStop] = None
    try:
        fix.run(b.ctx)
    except FlowStop as exc:
        stop = exc
    h.test_result("the first round's question parks the stage as a card",
                  parked_ok, "%s %s" % (first, open_cards(b)))
    h.test_result("past the cap the fix step stops, resumable, naming the open question's id and text",
                  stop is not None and stop.resumable is True and "Still open: q2 (" in stop.reason
                  and "Should the old name stay as an alias?" in stop.reason,
                  str(stop and (stop.cls, stop.reason, stop.resumable)))
    pend = b.flow.data(fix.PROGRESS).get("pending") or {}
    h.test_result("the fix state saved the pending questions with their unit and session",
                  pend.get("unit") == "a1-1" and [q.get("id") for q in pend.get("questions") or []] == ["q2"]
                  and bool(pend.get("session")), str(pend))

    # -- a resume asks the held question first, without calling the fixer ---------------------
    b.script([])
    res = fix.run(b.ctx)
    cards = open_cards(b)
    h.test_result("a resume after the cap stop asks the held question as a card",
                  res.kind == "needs_human" and any(card_holds(c, "q2") for c in cards),
                  "%s %s" % (res, [c.get("id") for c in cards]))
    h.test_result("no fixer call is made before the held question's card",
                  "fixer" not in b.roles(), str(b.roles()))
finally:
    fix.MAX_QUESTION_ROUNDS = _REAL_CAP

# -- a fixer that doubts a free-text answer puts a new card in front of the person ---------------
b = Box("doubt", [finding("r0-1", "src/a.py")])
b.script([asks("unit-a1-1", question("q1", "Which name for the helper?"))])
res = fix.run(b.ctx)
h.test_result("the fixer's question parks the stage", res.kind == "needs_human", str(res))
doubt = question("q-doubt", 'You wrote "call it fetch_all"; that clashes with an existing helper. Use it anyway?')
b.script([asks("unit-a1-1-answers", doubt)])
questions.apply_reply(b.ctx, "q1: call it fetch_all, it reads better")
res = fix.run(b.ctx)
cards = open_cards(b)
h.test_result("after a free-text answer, a fixer's new doubt question becomes a new open card",
              res.kind == "needs_human" and any(card_holds(c, "q-doubt") for c in cards)
              and "fixer" in b.roles(),
              "%s %s %s" % (res, [c.get("id") for c in cards], b.roles()))

if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS
    h.summarize_and_exit()
