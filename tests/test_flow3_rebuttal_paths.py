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
changed["options"][1]["id"] = "kv-store"
h.test_result("saved: an option id changing means a new question", plan._saved_for(rb, changed) is None)
reworded = copy.deepcopy(q)
reworded["question"] = str(q.get("question") or "") + " (reworded)"
h.test_result("saved: the question text changing means a new question", plan._saved_for(rb, reworded) is None)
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

# ---- wrong-typed fields are reported, not silently dropped -----------------------------------
dropped = []
plan._checked({"positions": [
    "junk",
    {"question_id": "q1", "favours": "sql", "argument": "joins", "reply_to_strongest": 7,
     "criticisms": ["x", {"option": "kv", "problem": 5}]},
    {"question_id": "q1", "favours": "sql", "argument": 42},
]}, sent, dropped)
h.test_result("dropped: each wrong-typed field is described", len(dropped) == 5, repr(dropped))

# ---- which stops are final for one call ------------------------------------------------------
from scripts.flow3.types import FlowStop  # noqa: E402
h.test_result("stop: an API rejection is final for that expert",
              plan._call_is_final(FlowStop("runner", "claude reported an API error 404: gone")))
h.test_result("stop: a usage limit is resumable, not final",
              not plan._call_is_final(FlowStop("limit", "usage or rate limit reached (429)")))
h.test_result("stop: a killed process is resumable, not final",
              not plan._call_is_final(FlowStop("runner", "the claude process was killed (exit 137)")))

# ---- _migrate_legacy --------------------------------------------------------------------------
saved, said = [], []
plan._save = lambda ctx, d: saved.append(1)  # type: ignore[assignment]
plan.record.journal = lambda flow, text: said.append(text)  # type: ignore[assignment]


class _Ctx:
    flow = object()


rb = {"seen": ["q1", "gone"], "final": {"q1": {"id": "q1"}, "gone": {"id": "gone"},
                                         "q2": {"fp": "f", "q": {"id": "q2"}}}}
plan._migrate_legacy(_Ctx(), {"rebuttal": rb}, rb, [q])
h.test_result("migrate: a seen id becomes its fingerprint, an unknown one is dropped",
              rb["seen"] == {"q1": plan._fingerprint(q)}, repr(rb["seen"]))
h.test_result("migrate: a bare final card is wrapped, a current one kept, an orphan dropped",
              rb["final"] == {"q1": {"fp": plan._fingerprint(q), "q": {"id": "q1"}},
                              "q2": {"fp": "f", "q": {"id": "q2"}}}, repr(rb["final"]))
h.test_result("migrate: it saves once and journals the dropped count",
              len(saved) == 1 and len(said) == 1 and "1 legacy entry dropped" in said[0], repr(said))

# ---- _run_round: a resumable stop leaves the expert to be retried -----------------------------
from scripts.flow3 import heal as heal_mod  # noqa: E402

plan.common.reviewers = lambda stage: [{"name": "Ann"}, {"name": "Bob"}]  # type: ignore[assignment]
plan.common.persona_text = lambda e: "persona"  # type: ignore[assignment]
plan.prompts.render = lambda *a, **k: "prompt"  # type: ignore[assignment]
plan._spec = lambda ctx, role, text, label, **k: label  # type: ignore[assignment]


def stopping_call(ctx, spec):
    if spec == "rebuttal:Bob":
        raise FlowStop("limit", "usage or rate limit reached (429)")
    raise FlowStop("runner", "claude reported an API error 404: gone")


heal_mod.call = stopping_call  # type: ignore[assignment]
d = {"chosen": ["Ann", "Bob"], "advice": {}}
rb2 = {"rounds": [], "calls": 0}
rnd = {"split": ["q1"], "unanimous": [], "unchecked": [], "answers": {}, "failed": {}, "sent": [],
       "turns": 0, "cost_usd": 0.0, "moved": [], "complete": False}
rb2["rounds"].append(rnd)
d["rebuttal"] = rb2
inp = {"title": "t", "body": "b", "principles": "", "directions": ""}
try:
    plan._run_round(_Ctx(), d, rnd, [q], inp)
    raised = None
except FlowStop as exc:
    raised = exc
h.test_result("round: a resumable stop ends the stage", raised is not None and raised.cls == "limit", repr(raised))
h.test_result("round: the stopped expert is not recorded as failed, and stays charged",
              "Bob" not in rnd["failed"] and "Bob" in rnd["sent"], repr(rnd))
h.test_result("round: an expert whose call is final is recorded as not answering",
              rnd["failed"].get("Ann") == "not answered: its call failed", repr(rnd["failed"]))
h.test_result("round: the round is not complete, so a resume runs it again", rnd["complete"] is False)

h.summarize_and_exit()
