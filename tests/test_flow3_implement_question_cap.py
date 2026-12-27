#!/usr/bin/env python3
"""
flow3 #1232 slice 3: the implement step never loses an implementer's question to the question-round cap, and a
question the implementer raises after a typed answer (its doubt about the person's own words) becomes a new card.
Fake claude binary only.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path
from typing import Any, Dict

sys.path.insert(0, str(Path(__file__).resolve().parent))
from flow3_implement_common import (  # noqa: E402
    _REAL_SLEEPS,
    card_of,
    h,
    labels,
    mkbox,
    mkplan,
    question,
)
from scripts.flow3 import heal, questions, runner  # noqa: E402
from scripts.flow3.steps import implement  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402


def asking(label: str, qid: str) -> Dict[str, Any]:
    q = dict(question(qid, "risk"), question="Do you mean %s?" % qid)
    return {"role": "implementer", "label": label,
            "output": {"status": "needs_answers", "summary": "asking", "questions": [q]}}


DONE_A = {"role": "implementer", "label": "unit-u1-answers", "write_files": {"src/a.py": "x = 2\n"},
          "output": {"status": "done", "summary": "did it"}}

# -- after a typed answer, the implementer's doubt is a new card -------------------------------------
b = mkbox("iq-doubt", mkplan(two=False))
b.results("pass", "pass")
b.script([asking("unit-u1", "q-first"), asking("unit-u1-answers", "q-doubt")], default={"output": DONE_A["output"]})
r1 = implement.run(b.ctx)
h.test_result("the implementer's first question parks the unit on a card",
              r1.kind == "needs_human" and card_of(b).get("id") == "q-first", r1.kind)
questions.apply_reply(b.ctx, "q-first: call it Widget and keep the old name as an alias")
r2 = implement.run(b.ctx)
card = card_of(b) if r2.kind == "needs_human" else {}
h.test_result("after a typed answer, an implementer returning needs_answers produces a new card shown to the person",
              r2.kind == "needs_human" and card.get("id") == "q-doubt" and card.get("status") == "open",
              "%s %s" % (r2.kind, str(card)[:200]))
prompts = [str(x.get("prompt") or "") for x in b.launches()]
h.test_result("the resumed implementer was given the person's own words",
              any("Widget" in p for p in prompts), str([p[:80] for p in prompts]))

# -- the question-round cap holds the open question and a resume asks it -----------------------------
_rounds = implement.MAX_QUESTION_ROUNDS
implement.MAX_QUESTION_ROUNDS = 1
try:
    b = mkbox("iq-cap", mkplan(two=False))
    b.results("pass", "pass")
    b.script([asking("unit-u1", "q-first"), asking("unit-u1-answers", "q-doubt")],
             default={"output": DONE_A["output"]})
    implement.run(b.ctx)
    questions.apply_reply(b.ctx, "q-first: call it Widget")
    stop = None
    try:
        implement.run(b.ctx)
    except FlowStop as e:
        stop = e
    pend = b.flow.data("implement").get("pending") or {}
    h.test_result("at the cap with a question pending, the stop is resumable and names the open question",
                  stop is not None and stop.resumable and "q-doubt" in stop.reason and "Do you mean q-doubt?" in stop.reason,
                  str(stop and (stop.cls, stop.reason, stop.resumable)))
    h.test_result("the open question is saved with the unit, so the stop loses nothing",
                  [q.get("id") for q in pend.get("questions") or []] == ["q-doubt"] and pend.get("unit") == "u1",
                  str(pend))
    before = labels(b)
    b.script([DONE_A])
    r3 = implement.run(b.ctx)
    card = card_of(b) if r3.kind == "needs_human" else {}
    h.test_result("a resume asks the held question as a card, on a fresh budget, with no implementer call first",
                  r3.kind == "needs_human" and card.get("id") == "q-doubt" and labels(b) == [],
                  "%s %s before=%s now=%s" % (r3.kind, str(card)[:120], before, labels(b)))
    questions.apply_reply(b.ctx, "q-doubt: a")
    r4 = implement.run(b.ctx)
    h.test_result("answering the held question resumes the implementer and the unit finishes",
                  r4.kind == "done" and labels(b) == ["unit-u1-answers"]
                  and not (b.flow.data("implement").get("pending") or {}),
                  "%s %s" % (r4.kind, labels(b)))
finally:
    implement.MAX_QUESTION_ROUNDS = _rounds

if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS
    h.summarize_and_exit()
