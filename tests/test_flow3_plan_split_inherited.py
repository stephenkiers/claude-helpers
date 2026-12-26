#!/usr/bin/env python3
"""
Tests for plan_split.inherited_from_log (#1144 T3): which logged answers a split child inherits from its parent.
The rows are built through the real questions decision-row path.
"""
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import questions  # noqa: E402
from scripts.flow3.plan_split import inherited_from_log  # noqa: E402
from scripts.flow3.types import Answer  # noqa: E402

h = Harness("flow3 plan split inherited")

FLOW = "flow-1144"
PARENT = 1144
OPTIONS = [{"id": "yes", "label": "Yes, cache it"}, {"id": "no", "label": "No cache"}]


def row(qid: str, answer: Answer, flow: str = FLOW) -> Dict[str, Any]:
    ctx = SimpleNamespace(flow=SimpleNamespace(name=flow), issue=PARENT)
    card = {"decision": "Question %s?" % qid, "kind": "behaviour", "themes": [], "options": OPTIONS}
    return questions._decision_row(ctx, "plan", card, answer)


human = row("q-human", Answer("q-human", "yes", "Yes, cache it", "human", reason="my call"))
free = row("q-free", Answer("q-free", "", "Whatever is fastest", "human"))
epic = row("q-epic", Answer("q-epic", "no", "No cache", "epic", ruling_id="R7"))
first = row("q-over", Answer("q-over", "yes", "Yes, cache it", "human"))
overruling = dict(row("q-over", Answer("q-over", "no", "No cache", "human", reason="changed my mind")), overruled=True)
dropped = [
    row("q-panel", Answer("q-panel", "yes", "Yes, cache it", "consensus", consensus_experts=("a", "b", "c"))),
    row("q-principle", Answer("q-principle", "yes", "Yes, cache it", "principle", principle_id="P1")),
    row("q-driver", Answer("q-driver", "yes", "Yes, cache it", "driver")),
    row("plan-split", Answer("plan-split", "yes", "Yes, cache it", "human")),
    row("split-ready-0-1", Answer("split-ready-0-1", "yes", "Yes, cache it", "human")),
    row("q-other", Answer("q-other", "yes", "Yes, cache it", "human"), flow="other-flow"),
]

got = inherited_from_log([human, free, epic, first, *dropped, overruling], FLOW, PARENT)
by_id = {r["question_id"]: r for r in got}
detail = "\n%r" % (got,)

h.test_result("keeps exactly the human, epic, free-text and overruled answers",
              sorted(by_id) == ["q-epic", "q-free", "q-human", "q-over"] and len(got) == 4, detail)
h.test_result("human answer carries its option, source and parent",
              by_id["q-human"]["option_id"] == "yes" and by_id["q-human"]["source"] == "human"
              and by_id["q-human"]["parent"] == PARENT and by_id["q-human"]["question"] == "Question q-human?", detail)
h.test_result("epic answer keeps its ruling as the source",
              by_id["q-epic"]["source"] == "epic:R7" and by_id["q-epic"]["option_id"] == "no", detail)
h.test_result("overruled answer is replaced by the overruling one",
              by_id["q-over"]["option_id"] == "no" and by_id["q-over"]["reason"] == "changed my mind", detail)
h.test_result("free-text answer keeps an empty option id and its text",
              by_id["q-free"]["option_id"] == "" and by_id["q-free"]["answer_text"] == "Whatever is fastest", detail)

h.summarize_and_exit()
