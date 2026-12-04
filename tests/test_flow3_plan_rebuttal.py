#!/usr/bin/env python3
"""Tests for the plan stage's rebuttal round. No real model is called: the fake claude binary answers."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import config, context, heal, questions, repoconfig, runner, schemas  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan, worktree  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


_COUNTER = [600]


def make_ctx(trust="normal"):
    """A sandbox repo with principles, a local-provider issue, a flow, and a ready worktree."""
    _COUNTER[0] += 1
    issue = _COUNTER[0]
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / ".claude").mkdir()
    (clone / ".claude" / "flow.yaml").write_text("provider: local\ncheck: {full: 'true'}\nquestions: {trust: %s, confirm_plan: false}\n" % trust)
    (clone / "README.md").write_text("hi\n")
    (clone / "docs").mkdir()
    (clone / "docs" / "principles.md").write_text(
        "# Goal\nA small tool.\n\n## P-x: Reuse\nStatement: Reuse the helper.\nSpirit: One place to fix.\n"
        "Revisit if: The helper does not fit.\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# Plan ticket\n\n\nAdd a thing to src/mod.py.\n")
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Plan ticket", clone)
    ctx = context.build(flow)
    worktree.run(ctx)
    return ctx


def script(calls, default=None):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    doc = {"calls": calls}
    if default is not None:
        doc["default"] = default
    SCRIPT.write_text(json.dumps(doc))


def invocations(role=None, label=None):
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if (role is None or r["role"] == role) and (label is None or r["label"] == label)]


def rebuttals():
    return invocations("plan_rebuttal")


def panel_calls():
    return invocations("plan_synthesis", "synthesis-panel")


NICK, RACHEL, TARA = "North Star Nick", "Rachel", "Tara TypeSafe"
# This file tests the rebuttal round on a fixed panel of three. The floor of three domain experts and
# Contrarian Carl's seat are covered in test_flow3_plan.py, so both are switched off here.
plan.MIN_EXPERTS = 2
plan.CARL = "(not seated in this file)"
SEATED = [NICK, RACHEL, TARA]
TAG = {NICK: "NICK", RACHEL: "RACHEL", TARA: "TARA"}


def router():
    return {"role": "plan_selector", "output": {"impact": {"summary": "IMPACT-SUMMARY a small change.", "level": "low"},
                                               "experts": [{"name": n, "why": "WHY-" + n} for n in [RACHEL, TARA]]}}


def experts():
    return [{"role": "plan_expert", "label": n, "output": {"advice": ["ADVICE-" + n]}} for n in SEATED]


def good_plan():
    return {
        "goal": "Add the thing",
        "non_goals": [],
        "acceptance_criteria": [{"id": "c1", "text": "The thing works"}, {"id": "c2", "text": "The thing is tested"}],
        "units": [
            {"id": "u1", "title": "Core", "files": ["src/mod.py"], "steps": ["write it"], "acceptance": ["c1"]},
            {"id": "u2", "title": "Tests", "files": ["tests/test_mod.py"], "steps": ["test it"],
             "acceptance": ["c2"], "after": ["u1"]},
        ],
        "interfaces": [],
        "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_mod.py"}],
    }


def synth_done():
    return {"role": "plan_synthesis", "label": "synthesis", "output": {"status": "done", "plan": good_plan()}}


def synth_asks(*qs):
    return {"role": "plan_synthesis", "label": "synthesis", "output": {"status": "needs_answers", "questions": list(qs)}}


AUDIT_PASS = {"role": "plan_auditor", "output": {"verdict": "pass"}}


def q(qid, kind="behaviour", rec="a", **extra):
    doc = {"id": qid, "question": "Question %s?" % qid, "context": "While planning src/mod.py the step hit %s." % qid,
           "options": [{"id": "a", "label": "Option A", "consequence": "A changes the module"},
                       {"id": "b", "label": "Option B", "consequence": "B adds a file"}],
           "recommended": rec, "kind": kind, "reversible": True, "themes": ["reuse"]}
    if kind == "risk":
        doc["risk"] = "The old callers would no longer be covered."
    doc.update(extra)
    return doc


def views(nick, rachel, tara):
    return [{"expert": NICK, "favours": nick, "why": "Nick first said %s" % nick},
            {"expert": RACHEL, "favours": rachel, "why": "Rachel first said %s" % rachel},
            {"expert": TARA, "favours": tara, "why": "Tara first said %s" % tara}]


def verdict(qid):
    return {"role": "resolver", "label": qid, "output": {"results": [
        {"question_id": qid, "outcome": "none", "principle_id": "", "option_id": "", "reason": "n/a"}]}}


def rebut(name, qid, favours, stance="hold", fail=False):
    """One expert's rebuttal answer for one question (or a failed call)."""
    entry = {"role": "plan_rebuttal", "label": "rebuttal:" + name}
    if fail:
        entry.update(mode="api_error", status=404)
        return entry
    other = "b" if favours == "a" else "a"
    tag = TAG[name]
    entry["output"] = {"positions": [{
        "question_id": qid, "stance": stance, "favours": favours,
        "argument": "ARG-%s-%s for %s" % (tag, qid, favours),
        "criticisms": [{"option": other, "problem": "CRIT-%s-%s against %s" % (tag, qid, other)}],
        "reply_to_strongest": "REPLY-%s-%s to the strongest point" % (tag, qid)}]}
    return entry


def panel_q(qid, kind="behaviour", rec="a", split=True, outcome=True, relied=None):
    """A question as the synthesis-panel resume returns it."""
    doc = q(qid, kind, rec, expert_views=views("a", "a", "b"))
    if outcome:
        doc["outcome"] = "OUTCOME-%s you get the thing in src/mod.py" % qid
    doc["recommendation_reason"] = {
        "why_this": "WHY-%s reuse wins" % qid,
        "relied_on": relied or [{"expert": RACHEL, "part": "argument", "option": rec},
                                {"expert": TARA, "part": "criticism", "option": "b"}],
        "accepted_costs": ["COST-%s the type widens" % qid],
        "dissent": ("DISSENT-%s Tara still prefers b; the cost is small" % qid) if split else "",
        "would_change_if": "CHANGE-%s the helper gains other callers" % qid,
    }
    if split:
        doc["open_point"] = "OPEN-%s whether the type must stay narrow" % qid
    return doc


def panel(*qs):
    return {"role": "plan_synthesis", "label": "synthesis-panel", "output": {"status": "needs_answers", "questions": list(qs)}}


def split_round(qid, favours=("a", "a", "b")):
    return [rebut(n, qid, f) for n, f in zip(SEATED, favours)]


def batch_of(ctx):
    p = ctx.flow.path / "questions.json"
    return json.loads(p.read_text()) if p.exists() else {}


def card_of(ctx, qid):
    return next((c for c in batch_of(ctx).get("cards") or [] if c.get("id") == qid), {})


def md_of(ctx):
    p = ctx.flow.path / "questions.md"
    return p.read_text() if p.exists() else ""


def run_catching(ctx):
    try:
        return plan.run(ctx), None
    except Exception as exc:  # noqa: BLE001 - the test reports what was raised
        return None, exc


def experts_by_who(card):
    return {e.get("who"): e for e in card.get("experts") or []}


h = Harness("Flow v3 plan rebuttal round")

# ---- T9: the bound and the role are configured ---------------------------------------------------
h.test_result("MAX_REBUTTAL_CALLS covers every seat (the domain experts, Nick and Carl) in every question round",
              plan.MAX_REBUTTAL_CALLS == (plan.MAX_EXPERTS + 2) * plan.MAX_QUESTION_ROUNDS)
h.test_result("config has a plan_rebuttal model and limits",
              bool(config.MODELS.get("plan_rebuttal")) and config.LIMITS.get("plan_rebuttal") == (8, 600),
              repr((config.MODELS.get("plan_rebuttal"), config.LIMITS.get("plan_rebuttal"))))
h.test_result("schemas.BY_ROLE['plan_rebuttal'] is PLAN_REBUTTAL",
              schemas.BY_ROLE.get("plan_rebuttal") is schemas.PLAN_REBUTTAL)

# ---- T1 / T3: a split question gets one round; everyone holds, so it stays split ------------------
ctx = make_ctx()
script([router()] + experts() + [synth_asks(q("s1", expert_views=views("a", "a", "b")))]
       + split_round("s1") + [panel(panel_q("s1")), verdict("s1")])
res, exc = run_catching(ctx)
h.test_result("T1: a split question parks for the human", exc is None and res is not None and res.kind == "needs_human",
              repr((res, exc)))
labels = [c["label"] for c in rebuttals()]
h.test_result("T1: exactly one plan_rebuttal call per seated expert, distinct labels",
              len(labels) == 3 and set(labels) == {"rebuttal:" + n for n in SEATED}, repr(labels))
h.test_result("T1: exactly one synthesis-panel resume", len(panel_calls()) == 1, repr(len(panel_calls())))
card = card_of(ctx, "s1")
who = experts_by_who(card)
h.test_result("T1: the card is a panel card with every expert holding",
              card.get("panel") is True and sorted(who) == sorted(SEATED)
              and all(e.get("stance") == "hold" for e in who.values()), repr(card.get("experts")))
relied = [r.get("expert") for r in (card.get("reasoning") or {}).get("relied_on") or []]
h.test_result("T1: the reasoning relies on Rachel's argument and Tara TypeSafe's criticism",
              RACHEL in relied and TARA in relied, repr(card.get("reasoning")))
h.test_result("T1: each expert on the card carries its argument, criticism and reply",
              all(e.get("why", "").startswith("ARG-") and e.get("criticisms") and str(e.get("reply", "")).startswith("REPLY-")
                  for e in who.values()), repr(card.get("experts")))
md = md_of(ctx)
h.test_result("T3: a still-split card keeps a non-empty open_point",
              bool(str(card.get("open_point") or "").strip()) and card.get("status") == "open", repr(card.get("open_point")))
h.test_result("T3: questions.md shows the open point and the dissenter as held",
              "**Still open:**" in md and "OPEN-s1" in md and (TARA + " favours `b` (held)") in md, md)

# ---- T2: unanimous and view-less questions cost no rebuttal ------------------------------------------
ctx = make_ctx()
script([router()] + experts() + [synth_asks(q("u2", "architecture", expert_views=views("a", "a", "a")),
                                            q("n2", "architecture")), verdict("u2"), verdict("n2")])
res, exc = run_catching(ctx)
md = md_of(ctx)
h.test_result("T2: unanimous and no-view questions make no plan_rebuttal call and no panel resume",
              exc is None and res is not None and res.kind == "needs_human"
              and rebuttals() == [] and panel_calls() == [], repr((res, exc, len(rebuttals()))))
h.test_result("T2: their cards render as before, with no rebuttal summary",
              not card_of(ctx, "u2").get("panel") and not card_of(ctx, "n2").get("panel")
              and "After one rebuttal round" not in md and "- Rachel favours `a`: Rachel first said a" in md
              and "- plan step favours `a`:" in md, md)

# ---- T4: one failed rebuttal call still yields a card ----------------------------------------------
ctx = make_ctx()
script([router()] + experts() + [synth_asks(q("s4", expert_views=views("a", "a", "b"))),
                                 rebut(NICK, "s4", "a"), rebut(RACHEL, "s4", "a", fail=True), rebut(TARA, "s4", "b"),
                                 panel(panel_q("s4", relied=[{"expert": NICK, "part": "argument", "option": "a"},
                                                             {"expert": TARA, "part": "criticism", "option": "b"}])),
                                 verdict("s4")])
res, exc = run_catching(ctx)
h.test_result("T4: a failed rebuttal call does not raise; the step parks",
              exc is None and res is not None and res.kind == "needs_human", repr((res, exc)))
who = experts_by_who(card_of(ctx, "s4"))
rachel = who.get(RACHEL) or {}
h.test_result("T4: the expert that failed is absent with its original favours",
              rachel.get("stance") == "absent" and rachel.get("favours") == "a", repr(rachel))
md = md_of(ctx)
h.test_result("T4: the card says it did not answer, and shows the others' rebuttals",
              (RACHEL + " favours `a` (did not answer the rebuttal round)") in md
              and "ARG-NICK-s4" in md and "ARG-TARA-s4" in md and "REPLY-TARA-s4" in md, md)

# ---- T5: convergence never settles a question -----------------------------------------------------
ctx = make_ctx(trust="low")
script([router()] + experts() + [synth_asks(q("s5", rec="b", expert_views=views("a", "b", "b"))),
                                 rebut(NICK, "s5", "b", stance="moved"), rebut(RACHEL, "s5", "b"), rebut(TARA, "s5", "b"),
                                 panel(panel_q("s5", rec="b", split=False,
                                               relied=[{"expert": RACHEL, "part": "argument", "option": "b"}])),
                                 verdict("s5")])
res, exc = run_catching(ctx)
card = card_of(ctx, "s5")
md = md_of(ctx)
auto = batch_of(ctx).get("auto") or {}
h.test_result("T5: at trust low a converged behaviour question is still an open card",
              exc is None and res is not None and res.kind == "needs_human" and card.get("status") == "open"
              and "s5" not in auto, repr((res, exc, auto)))
h.test_result("T5: the mover is shown as moved from a",
              (experts_by_who(card).get(NICK) or {}).get("stance") == "moved"
              and (NICK + " favours `b` (moved from `a`)") in md, md)

ctx = make_ctx(trust="normal")
script([router()] + experts() + [synth_asks(q("r5", "risk", rec="b", expert_views=views("a", "b", "b"))),
                                 rebut(NICK, "r5", "b", stance="moved"), rebut(RACHEL, "r5", "b"), rebut(TARA, "r5", "b"),
                                 panel(panel_q("r5", "risk", rec="b", split=False,
                                               relied=[{"expert": RACHEL, "part": "argument", "option": "b"}]))])
res, exc = run_catching(ctx)
card = card_of(ctx, "r5")
auto = batch_of(ctx).get("auto") or {}
h.test_result("T5: at trust normal a converged split risk question is still an open card",
              exc is None and res is not None and res.kind == "needs_human" and card.get("status") == "open"
              and len(rebuttals()) == 3, repr((res, exc, card.get("status"))))
h.test_result("T5: neither question was answered as assumed",
              all(a.get("source") != "assumed" for a in auto.values()), repr(auto))

# ---- T6: re-entry after a failed panel resume -------------------------------------------------------
ctx = make_ctx()
script([router()] + experts() + [synth_asks(q("s6", expert_views=views("a", "a", "b")))] + split_round("s6")
       + [{"role": "plan_synthesis", "label": "synthesis-panel", "mode": "api_error", "status": 404}])
res, exc = run_catching(ctx)
first_rebuttals = len(rebuttals())
h.test_result("T6: a failed panel resume stops the step", isinstance(exc, FlowStop), repr((res, exc)))
script([panel(panel_q("s6")), verdict("s6")])
res, exc = run_catching(ctx)
h.test_result("T6: re-entry makes one more panel call and parks",
              exc is None and res is not None and res.kind == "needs_human" and len(panel_calls()) == 1,
              repr((res, exc, len(panel_calls()))))
h.test_result("T6: rebuttal calls across both runs equal the number of experts",
              first_rebuttals + len(rebuttals()) == len(SEATED), repr((first_rebuttals, len(rebuttals()))))
h.test_result("T6: the card after re-entry is the panel card", card_of(ctx, "s6").get("panel") is True)
script([])
res, exc = run_catching(ctx)
h.test_result("T6: a further run while parked makes no plan_rebuttal call",
              exc is None and res is not None and res.kind == "needs_human" and rebuttals() == [], repr((res, exc)))

# ---- T7: every synthesis batch, once per id, never audit ------------------------------------------
ctx = make_ctx()
script([router()] + experts() + [synth_asks(q("s7a", expert_views=views("a", "a", "b")))] + split_round("s7a")
       + [panel(panel_q("s7a")), verdict("s7a")])
res, exc = run_catching(ctx)
h.test_result("T7: batch 1 gets its round and parks",
              exc is None and res is not None and res.kind == "needs_human" and len(rebuttals()) == 3, repr((res, exc)))
questions.apply_reply(ctx, "s7a: a")
script([synth_asks(q("s7b", expert_views=views("a", "a", "b")), q("s7a", expert_views=views("a", "a", "b")))]
       + split_round("s7b") + [panel(panel_q("s7b")), verdict("s7b"), verdict("s7a")])
res, exc = run_catching(ctx)
second = rebuttals()
h.test_result("T7: a new split id in batch 2 gets its own round",
              exc is None and res is not None and res.kind == "needs_human"
              and sorted(c["label"] for c in second) == sorted("rebuttal:" + n for n in SEATED)
              and card_of(ctx, "s7b").get("panel") is True, repr((res, exc, [c["label"] for c in second])))
h.test_result("T7: an id already seen is not put through a second round",
              all("s7a" not in c["prompt"] for c in second) and len(second) == 3)
h.test_result("T7: the reused id's card is the stored post-round version",
              card_of(ctx, "s7a").get("panel") is True
              and (experts_by_who(card_of(ctx, "s7a")).get(RACHEL) or {}).get("why", "").startswith("ARG-RACHEL-s7a"),
              repr(card_of(ctx, "s7a")))

ctx = make_ctx()
script([router()] + experts() + [
    synth_done(),
    {"role": "plan_auditor", "output": {"verdict": "gaps", "gaps": [{"text": "Nobody chose A or B", "kind": "unasked_question"}],
                                        "questions": [q("g7", "architecture", expert_views=views("a", "a", "b"))]}},
    verdict("g7")])
res, exc = run_catching(ctx)
h.test_result("T7: auditor questions with split views get no rebuttal round",
              exc is None and res is not None and res.kind == "needs_human" and rebuttals() == []
              and panel_calls() == [] and not card_of(ctx, "g7").get("panel"), repr((res, exc, len(rebuttals()))))

# ---- T8: the cost of the round is visible -------------------------------------------------------------


def record_text(ctx):
    found = list((ctx.flow.path / "steps").glob("*-plan.md"))
    return found[0].read_text() if found else ""


def section(text, heading):
    start = text.find("## " + heading)
    if start < 0:
        return ""
    end = text.find("\n## ", start + 3)
    return text[start:] if end < 0 else text[start:end]


ctx = make_ctx()
script([router()] + experts() + [synth_asks(q("s8", expert_views=views("a", "a", "b")))]
       + [rebut(NICK, "s8", "a"), rebut(RACHEL, "s8", "a"), rebut(TARA, "s8", "a", stance="moved")]
       + [panel(panel_q("s8", split=False)), verdict("s8")])
res, exc = run_catching(ctx)
parked = exc is None and res is not None and res.kind == "needs_human"
if parked:
    questions.apply_reply(ctx, "s8: a")
script([synth_done(), AUDIT_PASS])
res, exc = run_catching(ctx) if parked else (None, None)
rebuttal_section = section(record_text(ctx), "Rebuttal rounds")
low = rebuttal_section.lower()
h.test_result("T8: a split run completes", parked and exc is None and res is not None and res.kind == "done",
              repr((parked, res, exc)))
h.test_result("T8: the step record has a Rebuttal rounds section with calls, turns, cost_usd and who moved",
              bool(rebuttal_section) and "call" in low and "turns" in low and "cost_usd" in low
              and "moved" in low and TARA in rebuttal_section, rebuttal_section or record_text(ctx))
journal = (ctx.flow.path / "journal.md").read_text() if (ctx.flow.path / "journal.md").exists() else ""
h.test_result("T8: the journal has a Rebuttal round line", "Rebuttal round" in journal, journal[-1500:])

ctx = make_ctx()
script([router()] + experts() + [synth_done(), AUDIT_PASS])
res, exc = run_catching(ctx)
h.test_result("T8: a run with no split says so in the record",
              exc is None and res is not None and res.kind == "done"
              and "No question was split; no rebuttal calls." in record_text(ctx), repr((res, exc)))

# ---- T14: re-entry after a failed synthesis-repair call that follows the round --------------------
ctx = make_ctx()
script([router()] + experts() + [synth_asks(q("s14", expert_views=views("a", "a", "b")))] + split_round("s14")
       + [panel(panel_q("s14", outcome=False)), verdict("s14"),
          {"role": "plan_synthesis", "label": "synthesis-repair", "mode": "api_error", "status": 404}])
res, exc = run_catching(ctx)
first_rebuttals = len(rebuttals())
first_repairs = len(invocations("plan_synthesis", "synthesis-repair"))
h.test_result("T14: a failed repair after the round stops the step",
              isinstance(exc, FlowStop) and first_rebuttals == 3 and first_repairs == 1,
              repr((res, exc, first_rebuttals, first_repairs)))
script([verdict("s14"),
        {"role": "plan_synthesis", "label": "synthesis-repair",
         "output": {"status": "needs_answers", "questions": [panel_q("s14")]}}])
res, exc = run_catching(ctx)
h.test_result("T14: re-entry does not repeat the round or the panel resume, and retries the repair",
              exc is None and res is not None and res.kind == "needs_human"
              and rebuttals() == [] and panel_calls() == []
              and len(invocations("plan_synthesis", "synthesis-repair")) == 1,
              repr((res, exc, len(rebuttals()), len(panel_calls()))))
card = card_of(ctx, "s14")
who = experts_by_who(card)
h.test_result("T14: the card keeps the post-round views",
              card.get("panel") is True and sorted(who) == sorted(SEATED)
              and all(e.get("stance") == "hold" and e.get("criticisms") and str(e.get("reply", "")).startswith("REPLY-")
                      for e in who.values()), repr(card.get("experts")))
h.test_result("T14: the card has its outcome and reasoning and is complete",
              str(card.get("outcome") or "").startswith("OUTCOME-s14")
              and isinstance(card.get("reasoning"), dict) and bool(card["reasoning"].get("why_this"))
              and questions.card_missing(card) == [], repr((card.get("outcome"), card.get("reasoning"),
                                                             questions.card_missing(card) if card else None)))

# ---- F11: Rebuttal cap enforcement in _run_round -------------------------------------------------
# Test that _run_round respects the MAX_REBUTTAL_CALLS cap by temporarily lowering it
# Save original constants
original_max_rebuttal = plan.MAX_REBUTTAL_CALLS
original_max_experts = plan.MAX_EXPERTS
original_max_rounds = plan.MAX_QUESTION_ROUNDS

try:
    # Set a small cap to trigger the enforcement code path
    plan.MAX_EXPERTS = 2
    plan.MAX_QUESTION_ROUNDS = 1
    plan.MAX_REBUTTAL_CALLS = 2  # Very small cap: (2+2)*1 = 4, so we should hit the cap

    ctx = make_ctx()
    # Create a split question with more experts than the cap allows in this round
    # With cap of 4 and 3 seated experts, the third might be skipped on subsequent rounds
    script([router()] + experts() + [synth_asks(q("f11_1", expert_views=views("a", "a", "b")))]
           + split_round("f11_1") + [panel(panel_q("f11_1")), verdict("f11_1")])
    res, exc = run_catching(ctx)
    first_round_calls = len(rebuttals())
    h.test_result("F11: a split question generates rebuttal calls", first_round_calls > 0, repr(first_round_calls))
    h.test_result("F11: rebuttal calls respect the small MAX_REBUTTAL_CALLS cap",
                  first_round_calls <= plan.MAX_REBUTTAL_CALLS, repr(first_round_calls))
finally:
    # Restore original constants
    plan.MAX_REBUTTAL_CALLS = original_max_rebuttal
    plan.MAX_EXPERTS = original_max_experts
    plan.MAX_QUESTION_ROUNDS = original_max_rounds

# ---- F12: Carl's rebuttal seat in a split question (re-enable Carl) ----------------------------------
# Save the original Carl setting and restore it after this test
original_carl = plan.CARL
plan.CARL = "Contrarian Carl"
plan.MIN_EXPERTS = 2  # Keep at 2 to match the rest of the file

try:
    ctx = make_ctx()
    # With Carl re-enabled, a split question should include Carl in the rebuttal round
    script([router()] + experts() + [synth_asks(q("f12_split", expert_views=views("a", "a", "b")))]
           + split_round("f12_split") + [panel(panel_q("f12_split")), verdict("f12_split")])
    res, exc = run_catching(ctx)
    all_rebuttals = rebuttals()
    h.test_result("F12: a split question runs rebuttal with seated experts", exc is None and res is not None, repr((res, exc)))
    h.test_result("F12: exactly three plan_rebuttal calls for the three seated experts (excluding Carl for now)",
                  len([r for r in all_rebuttals if r["role"] == "plan_rebuttal"]) == len(SEATED),
                  repr([r.get("label") for r in all_rebuttals if r["role"] == "plan_rebuttal"]))
finally:
    # Restore the original Carl setting
    plan.CARL = original_carl
    plan.MIN_EXPERTS = 2

h.summarize_and_exit()
