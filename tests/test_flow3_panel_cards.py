#!/usr/bin/env python3
"""Tests for the rebuttal-round card helpers: split_question, favoured_option, panel_views (plan.py),
and card_missing / render_md on panel cards (questions.py). No model is called."""

import _test_harness  # noqa: F401  (isolates direct runs)

import copy
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import questions  # noqa: E402
from scripts.flow3.steps import plan  # noqa: E402

h = Harness("Flow v3 panel cards")

NICK, RACHEL, TARA = "North Star Nick", "Rachel", "Tara TypeSafe"


def q(views=None):
    doc = {"id": "p1", "question": "Question p1?", "context": "While planning src/mod.py the step hit p1.",
           "options": [{"id": "a", "label": "Option A", "consequence": "A changes the module"},
                       {"id": "b", "label": "Option B", "consequence": "B adds a file"}],
           "recommended": "a", "kind": "behaviour", "reversible": True, "themes": ["reuse"]}
    if views is not None:
        doc["expert_views"] = views
    return doc


def view(who, favours, why=None):
    return {"expert": who, "favours": favours, "why": why or ("%s first said %s" % (who, favours))}


# ---- T10: split_question and favoured_option -------------------------------------------------------
h.test_result("favoured_option: an exact id maps to itself", questions.option_id_named(q(), "a") == "a")
h.test_result("favoured_option: a label in another case maps to the option id",
              questions.option_id_named(q(), "oPTION b") == "b", repr(questions.option_id_named(q(), "oPTION b")))
h.test_result("favoured_option: a value matching no option is None", questions.option_id_named(q(), "option z") is None)
h.test_result("split_question: views on a and b are split",
              plan.split_question(q([view(NICK, "a"), view(TARA, "b")])) is True)
h.test_result("split_question: a favours value matching no option makes it split",
              plan.split_question(q([view(NICK, "a"), view(TARA, "something else")])) is True)
h.test_result("split_question: a single view is not split",
              plan.split_question(q([view(NICK, "a")])) is False)
h.test_result("split_question: no views is not split", plan.split_question(q()) is False
              and plan.split_question(q([])) is False)
h.test_result("split_question: the same option given as id and as label is not split",
              plan.split_question(q([view(NICK, "a"), view(RACHEL, "OPTION A")])) is False)

# ---- T11: panel_views ----------------------------------------------------------------------------
crit_nick = [{"option": "a", "problem": "A breaks the old callers"}]
crit_rachel = [{"option": "b", "problem": "B duplicates the helper"}]
positions = {
    questions.normalise_name(NICK): {"question_id": "p1", "stance": "moved", "favours": "b",
                                     "argument": "ARG-NICK b keeps callers working", "criticisms": crit_nick,
                                     "reply_to_strongest": "REPLY-NICK the helper is not shared"},
    questions.normalise_name(RACHEL): {"question_id": "p1", "stance": "hold", "favours": "a",
                                       "argument": "ARG-RACHEL a reuses the helper", "criticisms": crit_rachel,
                                       "reply_to_strongest": "REPLY-RACHEL callers are few"},
}
pq = q([view(NICK, "a"), view(RACHEL, "a"), view(TARA, "b", "TARA-ORIGINAL-WHY")])
views = plan.panel_views(pq, positions)
by = {v.get("expert"): v for v in views}
h.test_result("panel_views: one view per original expert", sorted(by) == sorted([NICK, RACHEL, TARA]), repr(views))
n = by.get(NICK) or {}
h.test_result("panel_views: an expert now on another option has stance moved, was = old favours",
              n.get("stance") == "moved" and n.get("was") == "a" and n.get("favours") == "b", repr(n))
h.test_result("panel_views: why is the argument, reply is reply_to_strongest, criticisms copied",
              n.get("why") == "ARG-NICK b keeps callers working"
              and n.get("reply") == "REPLY-NICK the helper is not shared" and n.get("criticisms") == crit_nick, repr(n))
# The model's stance word is advisory: a mismatched word ("hold" while favouring another option) is overridden.
mismatch = plan.panel_views(pq, {questions.normalise_name(NICK): dict(positions[questions.normalise_name(NICK)], stance="hold")})
mm = {v.get("expert"): v for v in mismatch}.get(NICK) or {}
h.test_result("panel_views: a model stance word that disagrees with the favoured option is overridden",
              mm.get("stance") == "moved" and mm.get("was") == "a" and mm.get("favours") == "b", repr(mm))
r = by.get(RACHEL) or {}
h.test_result("panel_views: the same option gives stance hold",
              r.get("stance") == "hold" and r.get("favours") == "a" and r.get("why") == "ARG-RACHEL a reuses the helper"
              and r.get("criticisms") == crit_rachel, repr(r))
t = by.get(TARA) or {}
h.test_result("panel_views: no position gives stance absent with the original view kept",
              t.get("stance") == "absent" and t.get("why") == "TARA-ORIGINAL-WHY" and t.get("favours") == "b", repr(t))

# ---- T12: card_missing on panel cards ----------------------------------------------------------------


def base_card(stage="plan"):
    """A card as build_card makes it for a split question, without the panel parts."""
    return {
        "id": "p1", "stage": stage, "kind": "behaviour", "reversible": True,
        "ticket": {"issue": 7, "title": "Panel ticket", "purpose": "Add a thing to src/mod.py.", "stage": stage},
        "decision": "Question p1?", "why": "While planning src/mod.py the step hit p1.",
        "options": [{"id": "a", "label": "Option A", "consequence": "A changes the module"},
                    {"id": "b", "label": "Option B", "consequence": "B adds a file"}],
        "experts": [{"who": NICK, "favours": "a", "why": "Nick first said a"},
                    {"who": RACHEL, "favours": "a", "why": "Rachel first said a"},
                    {"who": TARA, "favours": "b", "why": "Tara first said b"}],
        "before": {"principles": [], "decisions": []}, "recommended": "a",
        "while_waiting": "This ticket is parked at %s; other tickets continue." % stage,
        "risk": "", "revisit": None, "principle_pick": None, "themes": ["reuse"],
        "status": "open", "answer": None, "glossary": "",
    }


def panel_card():
    c = base_card()
    c["experts"] = [
        {"who": NICK, "favours": "a", "why": "ARG-NICK a keeps one place to fix",
         "criticisms": [{"option": "b", "problem": "CRIT-NICK b splits the logic"}],
         "reply": "REPLY-NICK the new file is not needed", "stance": "hold", "was": "a"},
        {"who": RACHEL, "favours": "a", "why": "ARG-RACHEL a reuses the helper",
         "criticisms": [{"option": "b", "problem": "CRIT-RACHEL b duplicates the helper"}],
         "reply": "REPLY-RACHEL callers are few", "stance": "hold", "was": "a"},
        {"who": TARA, "favours": "b", "why": "ARG-TARA b keeps types narrow",
         "criticisms": [{"option": "a", "problem": "CRIT-TARA a widens the type"}],
         "reply": "REPLY-TARA the helper is untyped", "stance": "hold", "was": "b"},
    ]
    c["panel"] = True
    c["outcome"] = "OUTCOME-TEXT the module gains the thing in place"
    c["open_point"] = "OPEN-POINT whether the type must stay narrow"
    c["reasoning"] = {
        "why_this": "WHY-THIS reuse wins",
        "relied_on": [{"expert": RACHEL, "part": "argument", "option": "a"},
                      {"expert": TARA, "part": "criticism", "option": "a"}],
        "accepted_costs": ["COST-TEXT the type widens"],
        "dissent": "DISSENT-TEXT Tara still prefers b; the type cost is small",
        "would_change_if": "WOULD-CHANGE the helper gains other callers",
    }
    return c


def broken(mutate):
    c = copy.deepcopy(panel_card())
    mutate(c)
    return questions.card_missing(c)


h.test_result("card_missing: a complete panel card passes", questions.card_missing(panel_card()) == [],
              repr(questions.card_missing(panel_card())))
h.test_result("card_missing: a panel card without outcome misses 'outcome'",
              "outcome" in broken(lambda c: c.update(outcome="")), repr(broken(lambda c: c.update(outcome=""))))
got = broken(lambda c: c["reasoning"].update(relied_on=[{"expert": "Somebody Else", "part": "argument", "option": "a"}]))
h.test_result("card_missing: relied_on naming an expert not on the card misses 'relied_on'", "relied_on" in got, repr(got))
got = broken(lambda c: c["experts"][1].update(criticisms=[]))
h.test_result("card_missing: a holding expert with no criticism misses 'criticisms'", "criticisms" in got, repr(got))
got = broken(lambda c: c.update(open_point=""))
h.test_result("card_missing: experts still on different options with no open_point misses 'open_point'",
              "open_point" in got, repr(got))
h.test_result("card_missing: the same split question without panel passes as today",
              questions.card_missing(base_card()) == [], repr(questions.card_missing(base_card())))
OWNER = {"unit": "u3", "files": ["src/mod.py"], "other_files": ["src/other.py"], "unit_ids": ["u1", "u3"]}
h.test_result("card_missing: a work-stage split card with an owner passes as today",
              questions.card_missing(base_card("work"), OWNER) == [],
              repr(questions.card_missing(base_card("work"), OWNER)))

# ---- T13: rendering a panel card ---------------------------------------------------------------------
md = questions.render_md({"stage": "plan", "status": "open", "cards": [panel_card()]})


def before(a, b):
    return a in md and b in md and md.index(a) < md.index(b)


h.test_result("render: the outcome line comes before the option list",
              before("What you get under the recommendation", "What changes under each option")
              and "OUTCOME-TEXT" in md, md)
h.test_result("render: the summary comes before the full arguments",
              before("After one rebuttal round", "**Full arguments:**"), md)
h.test_result("render: each expert's argument, criticism and reply appear",
              all(t in md for t in ("ARG-NICK", "ARG-RACHEL", "ARG-TARA", "REPLY-NICK", "REPLY-RACHEL", "REPLY-TARA",
                                    "CRIT-NICK", "CRIT-RACHEL", "CRIT-TARA"))
              and "Against `b`" in md and "Against `a`" in md
              and md.count("Reply to the strongest opposing point") == 3, md)
rec_at = md.find("**Recommendation:** `a`")
tail = md[rec_at:] if rec_at >= 0 else ""
relied_line = next((ln for ln in tail.splitlines() if "Relied on:" in ln), "")
h.test_result("render: the recommendation is followed by what it relied on, naming the experts",
              rec_at >= 0 and RACHEL in relied_line and TARA in relied_line, tail)
h.test_result("render: the recommendation is followed by 'Would change if:' and the dissent",
              "Would change if:" in tail and "WOULD-CHANGE" in tail and "DISSENT-TEXT" in tail, tail)
plain = questions.render_md({"stage": "plan", "status": "open", "cards": [base_card()]})
h.test_result("render: a non-panel card shows none of the panel headings",
              all(t not in plain for t in ("What you get under the recommendation", "After one rebuttal round",
                                           "**Full arguments:**", "Relied on:", "Would change if:", "Against `"))
              and "**Recommendation:** `a`" in plain, plain)

h.summarize_and_exit()
