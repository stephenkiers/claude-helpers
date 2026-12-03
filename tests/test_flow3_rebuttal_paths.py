#!/usr/bin/env python3
"""Tests for the pure helpers of the plan rebuttal round (scripts/flow3/steps/plan.py). No model is called."""

import copy
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="flow3-rebuttal-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import questions  # noqa: E402
from scripts.flow3.steps import plan  # noqa: E402

h = Harness("Flow v3 plan rebuttal paths")


def card(**extra):
    q = {
        "id": "q1",
        "question": "Which store?",
        "options": [{"id": "sql", "label": "SQL", "consequence": "joins"},
                    {"id": "kv", "label": "Key-value", "consequence": "simple"}],
        "recommended": "sql",
        "expert_views": [
            {"expert": "Ann", "favours": "sql", "why": "joins matter"},
            {"expert": "Bob", "favours": "kv", "why": "simple wins"},
        ],
    }
    q.update(extra)
    return q


# ---- split detection and option mapping -------------------------------------------------------
q = card()
h.test_result("split: two different favoured options is a split", plan.split_question(q) is True)
same = card(expert_views=[{"expert": "Ann", "favours": "sql", "why": "a"},
                          {"expert": "Bob", "favours": "SQL", "why": "b"}])
h.test_result("split: agreement on one option is not a split", plan.split_question(same) is False)
one = card(expert_views=[{"expert": "Ann", "favours": "sql", "why": "a"}])
h.test_result("split: fewer than two views is never a split", plan.split_question(one) is False)
bad = card(expert_views=[{"expert": "Ann", "favours": "sql", "why": "a"},
                         {"expert": "Bob", "favours": "no such option", "why": "b"}])
h.test_result("split: a favours value naming no option counts as a split", plan.split_question(bad) is True)
h.test_result("favoured_option: matches a label ignoring case", plan.favoured_option(q, "key-VALUE") == "kv")

# ---- checked positions from one expert -------------------------------------------------------
sent = [q]
out = {"positions": [
    {"question_id": "q1", "favours": "sql", "argument": "joins", "reply_to_strongest": None,
     "criticisms": [{"option": "kv", "problem": "no joins"}, {"option": "sql", "problem": "self"},
                    {"option": "nope", "problem": "x"}, "junk"]},
    {"question_id": "q1", "favours": "sql", "argument": 42},
    {"question_id": "other", "favours": "sql", "argument": "stray"},
]}
checked = plan._checked(out, sent)
h.test_result("checked: keeps the one valid position", checked is not None and len(checked["positions"]) == 1)
if checked is not None:
    pos = checked["positions"][0]
    h.test_result("checked: keeps only criticisms of other real options",
                  pos["criticisms"] == [{"option": "kv", "problem": "no joins"}], repr(pos["criticisms"]))
    h.test_result("checked: a non-text reply becomes empty", pos["reply_to_strongest"] == "")
h.test_result("checked: no valid position gives None",
              plan._checked({"positions": [{"question_id": "q1", "favours": "sql", "argument": " "}]}, sent) is None)

# ---- panel views after the round --------------------------------------------------------------
positions = {questions.normalise_name("Ann"): {"favours": "sql", "argument": "joins matter", "criticisms": [],
                                               "reply_to_strongest": "fine"}}
views = plan.panel_views(q, positions, {questions.normalise_name("Bob"): "not in the plan roster"})
by_name = {v["expert"]: v for v in views}
h.test_result("panel: an answering expert holds", by_name["Ann"]["stance"] == "hold", repr(by_name["Ann"]))
h.test_result("panel: a non-answering expert is absent with its reason",
              by_name["Bob"]["stance"] == "absent" and by_name["Bob"]["absent_reason"] == "not in the plan roster",
              repr(by_name["Bob"]))
moved = plan.panel_views(q, {questions.normalise_name("Bob"): {"favours": "sql", "argument": "now joins"}})
h.test_result("panel: a changed favour is moved, from the original",
              [v for v in moved if v["expert"] == "Bob"][0]["stance"] == "moved")

# ---- saved rounds and skips -------------------------------------------------------------------
rb = {}
fp = plan._fingerprint(q)
rb["final"] = {"q1": {"fp": fp, "q": {"id": "q1"}}}
h.test_result("saved: a matching question reuses its post-round card", plan._saved_for(rb, q) == {"id": "q1"})
changed = copy.deepcopy(q)
changed["options"][1]["label"] = "KV store"
h.test_result("saved: text or options changing means a new question", plan._saved_for(rb, changed) is None)
h.test_result("skip: a skipped reason is recognised", plan._is_skip("skipped: rebuttal call cap reached"))
h.test_result("skip: a failed call is not a skip", not plan._is_skip("not answered: no valid positions"))
rnd_old = {"answers": {"Ann": {}}, "failed": {"Bob": "skipped: x", "Cy": "not answered: y"}}
h.test_result("charged: an old round charges answers plus non-skipped failures", plan._charged(rnd_old) == 2)
rnd_new = {"answers": {"Ann": {}}, "failed": {"Bob": "not answered: z"}, "sent": ["Ann", "Bob"]}
h.test_result("charged: a round with sent counts each sent expert once", plan._charged(rnd_new) == 2)

# ---- the plain-language reason on a card -----------------------------------------------------
h.test_result("card: a cap skip reads in plain words", questions._absent_plain("skipped: rebuttal call cap reached")
              == "the call limit was reached")
h.test_result("card: an unknown raw reason never reaches the card",
              questions._absent_plain("the call raised: KeyError('x')") == "its reply could not be used")

h.summarize_and_exit()
