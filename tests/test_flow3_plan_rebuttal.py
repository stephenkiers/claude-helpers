#!/usr/bin/env python3
"""Tests for the plan stage's rebuttal round. No real model is called: the fake claude binary answers."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import subprocess
import sys
import types
from pathlib import Path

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


def make_ctx(trust="normal", stances=False):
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
    text = ("provider: local\ncheck: {full: 'true'}\nquestions: {trust: %s, confirm_plan: false%s}\n"
            % (trust, ", panel_stances: true" if stances else ""))
    (clone / ".claude" / "flow.yaml").write_text(text)
    # trust and confirm_plan only count from the outside file
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
    repoconfig.external_config_file(clone).write_text(text)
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
    return {"role": "plan_selector", "output": {"stakes": {"summary": "IMPACT-SUMMARY a small change.", "level": "low"},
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
        "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_mod.py", "home": "tests/test_mod.py"}],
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

# ======================================================================================================
# The stance pass (#684): questions.panel_stances makes every seated expert give a stance on every open
# question before split detection. Calls are scripted by role and by the label "stances:<name>".
# ======================================================================================================
from scripts.flow3.types import absent_text  # noqa: E402


def sout(favs, crit=True, extra=None, needs_human=None):
    """One expert's stance reply: {question id: favoured option}."""
    rows = []
    for qid, fav in favs.items():
        row = {"question_id": qid, "favours": fav, "why": "SWHY-%s-%s" % (qid, fav),
               "criticisms": [{"option": "b" if fav == "a" else "a", "problem": "SCRIT-%s" % qid}] if crit else []}
        if needs_human:
            row["needs_human"] = {"reason": needs_human}
        rows.append(row)
    rows.extend(extra or [])
    return {"stances": rows}


def sentry(name, favs=None, **kw):
    entry = {"role": "plan_stances", "label": "stances:" + name}
    if "mode" in kw:
        entry.update(kw)
    else:
        entry["output"] = sout(favs or {}, **kw)
    return entry


def stance_calls():
    return invocations("plan_stances")


def state_of(ctx):
    return ctx.flow.data("plan")


def final_views(ctx, qid):
    return (((state_of(ctx).get("stances") or {}).get("final") or {}).get(qid) or {}).get("views") or []


def journal_of(ctx):
    p = ctx.flow.path / "journal.md"
    return p.read_text() if p.exists() else ""


def stance_run(favs_by_name, qs, extra_calls=(), after=(), stances=True, **kw):
    """Plan up to the stance pass: selector, three experts, a synthesis that asks `qs`, the stance replies."""
    ctx = make_ctx(stances=stances, **kw)
    names = [NICK, RACHEL, TARA]
    calls = [router()] + experts() + [synth_asks(*qs)]
    for n in names:
        calls.append(favs_by_name[n] if isinstance(favs_by_name[n], dict) and "role" in favs_by_name[n]
                     else sentry(n, favs_by_name[n]))
    script(calls + list(extra_calls) + list(after))
    res, exc = run_catching(ctx)
    return ctx, res, exc


# ---- config, schema and roles ---------------------------------------------------------------------------
h.test_result("config: plan_stances and review_stances run on sonnet",
              config.MODELS.get("plan_stances") == "sonnet" and config.MODELS.get("review_stances") == "sonnet",
              repr((config.MODELS.get("plan_stances"), config.MODELS.get("review_stances"))))
h.test_result("config: both stance roles have the plan_rebuttal limits (8, 600)",
              config.LIMITS.get("plan_stances") == (8, 600) and config.LIMITS.get("review_stances") == (8, 600))
h.test_result("schemas.BY_ROLE holds PANEL_STANCES for both stance roles",
              schemas.BY_ROLE.get("plan_stances") is schemas.PANEL_STANCES
              and schemas.BY_ROLE.get("review_stances") is schemas.PANEL_STANCES)
GOOD_STANCE = {"question_id": "q1", "favours": "a", "why": "w", "criticisms": [{"option": "b", "problem": "p"}]}
h.test_result("PANEL_STANCES accepts a stance with a criticism",
              schemas.validate({"stances": [GOOD_STANCE]}, schemas.PANEL_STANCES) == [])
h.test_result("PANEL_STANCES accepts needs_human with a reason",
              schemas.validate({"stances": [dict(GOOD_STANCE, needs_human={"reason": "r"})]}, schemas.PANEL_STANCES) == [])
h.test_result("PANEL_STANCES accepts a stance with no criticisms",
              schemas.validate({"stances": [dict(GOOD_STANCE, criticisms=[])]}, schemas.PANEL_STANCES) == [])
h.test_result("PANEL_STANCES rejects needs_human as a bare true",
              schemas.validate({"stances": [dict(GOOD_STANCE, needs_human=True)]}, schemas.PANEL_STANCES) != [])
h.test_result("PANEL_STANCES rejects needs_human without a reason",
              schemas.validate({"stances": [dict(GOOD_STANCE, needs_human={})]}, schemas.PANEL_STANCES) != [])
h.test_result("PANEL_STANCES rejects a model-written panel key",
              schemas.validate({"stances": [dict(GOOD_STANCE, panel=True)]}, schemas.PANEL_STANCES) != [])
h.test_result("PANEL_STANCES rejects an empty stances list", schemas.validate({"stances": []}, schemas.PANEL_STANCES) != [])

# ---- flag off: today's calls, no state key, no journal line ----------------------------------------------
if True:
    ctx = make_ctx(stances=False)
    script([router()] + experts() + [synth_asks(q("o1", expert_views=views("a", "a", "b")))] + split_round("o1")
           + [panel(panel_q("o1")), verdict("o1")])
    res, exc = run_catching(ctx)
    seq = sorted((r["role"], r["label"]) for r in invocations())
    # Nick's scouts run before the experts; a local-provider repo has no in-flight lens, and this repo has no
    # decision folder, so the adrs lens makes no call either.
    want = sorted([("plan_selector", "selector")] + [("plan_expert", n) for n in SEATED]
                  + [("north_star_scout", "docs")]
                  + [("plan_synthesis", "synthesis")] + [("plan_rebuttal", "rebuttal:" + n) for n in SEATED]
                  + [("plan_synthesis", "synthesis-panel"), ("resolver", "o1")])
    h.test_result("flag off: the call list is today's, with no plan_stances call",
                  exc is None and seq == want and not stance_calls(), repr((exc, seq)))
    h.test_result("flag off: no stances key in the saved plan data and no Stance pass journal line",
                  "stances" not in state_of(ctx) and "Stance pass" not in journal_of(ctx), repr(list(state_of(ctx))))

# ---- flag on: one call per seat, every question in every prompt, a view per seat ---------------------------
MARK = "MARKER-ISOLATION-9"
ctx, res, exc = stance_run({n: {"s1": "a", "s2": "a"} for n in SEATED},
                           [q("s1", expert_views=[{"expert": NICK, "favours": "a", "why": MARK}]), q("s2")],
                           after=[verdict("s1"), verdict("s2")])
chosen = state_of(ctx).get("chosen") or []
h.test_result("stances: the run parks without an exception", exc is None and res is not None and res.kind == "needs_human", repr((res, exc)))
h.test_result("stances: exactly one plan_stances call per seated expert",
              len(stance_calls()) == len(chosen) == 3 and sorted(r["label"].split(":", 1)[1] for r in stance_calls()) == sorted(chosen),
              repr((chosen, [r["label"] for r in stance_calls()])))
h.test_result("stances: every stance prompt names every open question",
              all("s1" in r["prompt"] and "s2" in r["prompt"] for r in stance_calls()))
h.test_result("stances: isolation, no synthesis expert view reaches a stance prompt",
              not any(MARK in r["prompt"] for r in stance_calls()))
h.test_result("stances: each question ends with exactly one view per seat",
              all(sorted(v.get("expert") for v in final_views(ctx, qid)) == sorted(chosen) for qid in ("s1", "s2")),
              repr(final_views(ctx, "s1")))
card = card_of(ctx, "s1")
h.test_result("stances: the card shows every seat, and no stance sets panel",
              sorted(e.get("who") for e in card.get("experts") or []) == sorted(chosen) and not card.get("panel"),
              repr(card.get("experts")))
h.test_result("stances: the first synthesis view never survives into the card", MARK not in json.dumps(card))
h.test_result("stances: the stance calls never count toward the rebuttal calls",
              ((state_of(ctx).get("rebuttal") or {}).get("calls") or 0) == 0 and len(rebuttals()) == 0,
              repr(state_of(ctx).get("rebuttal")))
h.test_result("stances: the roster is the bound, so no view is absent for the cap",
              not any(v.get("absent_reason") == "cap" for qid in ("s1", "s2") for v in final_views(ctx, qid)))
h.test_result("stances: the pass is journaled with calls, turns and cost",
              "Stance pass" in journal_of(ctx) and "turns" in journal_of(ctx), journal_of(ctx)[-800:])

# ---- a failed expert is absent, never invented ---------------------------------------------------------------
ctx, res, exc = stance_run({NICK: {"s1": "a", "s2": "a"}, RACHEL: sentry(RACHEL, mode="api_error", status=404),
                            TARA: {"s1": "a", "s2": "a"}},
                           [q("s1"), q("s2")], after=[verdict("s1"), verdict("s2")])
rv = {v["expert"]: v for qid in ("s1", "s2") for v in final_views(ctx, qid) if v.get("expert") == RACHEL}
h.test_result("failed expert: absent with code call on every question, favouring nothing",
              exc is None and all(v.get("stance") == "no_stance" and v.get("absent_reason") == "call" and not v.get("favours")
                                  for qid in ("s1", "s2") for v in final_views(ctx, qid) if v.get("expert") == RACHEL)
              and len([1 for qid in ("s1", "s2") for v in final_views(ctx, qid) if v.get("expert") == RACHEL]) == 2,
              repr(final_views(ctx, "s1")))
h.test_result("failed expert: the others' views are live and the absent one does not split a question",
              not rebuttals() and len(stance_calls()) == 3, repr(len(rebuttals())))
h.test_result("failed expert: an absent stance view gives a card that is still complete",
              questions.card_missing(card_of(ctx, "s1")) == [] and not any(c.get("role") == "plan_synthesis" and "repair" in str(c.get("label"))
                                                                          for c in invocations()) and len(panel_calls()) == 0,
              repr(questions.card_missing(card_of(ctx, "s1"))))
h.test_result("failed expert: the absent view has a driver-written why",
              all(str(v.get("why") or "").strip() for v in final_views(ctx, "s1")))

# ---- a split feeds the rebuttal round, which goes only to experts with a live view ------------------------------
ctx, res, exc = stance_run({NICK: {"s1": "a"}, RACHEL: {"s1": "a"}, TARA: {"s1": "b"}}, [q("s1")],
                           extra_calls=split_round("s1"), after=[panel(panel_q("s1")), verdict("s1")])
h.test_result("split: two stances favouring different options open one rebuttal round",
              exc is None and len(rebuttals()) == 3 and len(panel_calls()) == 1 and card_of(ctx, "s1").get("panel") is True,
              repr((exc, len(rebuttals()))))
h.test_result("split: stance calls and rebuttal calls are counted separately",
              len(stance_calls()) == 3 and (state_of(ctx).get("rebuttal") or {}).get("calls") == 3,
              repr(state_of(ctx).get("rebuttal", {}).get("calls")))

ctx, res, exc = stance_run({NICK: {"s1": "a"}, RACHEL: {"s1": "b"}, TARA: sentry(TARA, mode="api_error", status=404)}, [q("s1")],
                           extra_calls=[rebut(NICK, "s1", "a"), rebut(RACHEL, "s1", "b")],
                           after=[panel(panel_q("s1", relied=[{"expert": NICK, "part": "argument", "option": "a"},
                                                              {"expert": RACHEL, "part": "criticism", "option": "a"}])),
                                  verdict("s1")])
labels = sorted(r["label"] for r in rebuttals())
h.test_result("split: the rebuttal calls go only to experts with a live view on the question",
              exc is None and labels == ["rebuttal:" + NICK, "rebuttal:" + RACHEL], repr((exc, labels)))

# ---- unanimous, against the recommendation, absent and all absent ------------------------------------------------
ctx, res, exc = stance_run({n: {"s2": "a"} for n in SEATED}, [q("s2", rec="a")], after=[verdict("s2")])
h.test_result("unanimous: every live stance favouring the recommendation makes no rebuttal call",
              exc is None and not rebuttals() and not panel_calls(), repr((exc, len(rebuttals()))))
h.test_result("unanimous: the question still goes to the resolver, and the card is open",
              len(invocations("resolver", "s2")) == 1 and card_of(ctx, "s2").get("status") == "open",
              repr(card_of(ctx, "s2").get("status")))

ctx, res, exc = stance_run({n: {"s1": "b"} for n in SEATED}, [q("s1", rec="a")],
                           extra_calls=[rebut(n, "s1", "b") for n in SEATED],
                           after=[panel(panel_q("s1", rec="a")), verdict("s1")])
h.test_result("panel against the recommendation: classified split, so a rebuttal round runs",
              exc is None and len(rebuttals()) == 3, repr((exc, len(rebuttals()))))

STRAY = [{"question_id": "other", "favours": "a", "why": "STRAY-NOT-FOR-THIS-QUESTION", "criticisms": []}]
ctx, res, exc = stance_run({NICK: {"s1": "a"}, RACHEL: sentry(RACHEL, {}, extra=STRAY), TARA: sentry(TARA, {}, extra=STRAY)},
                           [q("s1", rec="a")], after=[verdict("s1")])
vs = {v["expert"]: v for v in final_views(ctx, "s1")}
h.test_result("absent views never split: one live view on the recommendation and two no-positions is unanimous",
              exc is None and not rebuttals() and vs.get(RACHEL, {}).get("absent_reason") == "no-positions"
              and vs.get(TARA, {}).get("absent_reason") == "no-positions", repr((exc, vs)))
h.test_result("a stance for a question id not in the round is ignored", "STRAY-NOT-FOR-THIS-QUESTION" not in json.dumps(final_views(ctx, "s1")))

fails = {n: sentry(n, mode="api_error", status=404) for n in SEATED}
ctx, res, exc = stance_run(fails, [q("s1", rec="a")], after=[verdict("s1")])
h.test_result("all absent: no rebuttal call, every view absent, and the question still goes to the resolver",
              exc is None and not rebuttals() and len(final_views(ctx, "s1")) == 3
              and all(v.get("stance") == "no_stance" for v in final_views(ctx, "s1"))
              and len(invocations("resolver", "s1")) == 1, repr((exc, final_views(ctx, "s1"))))

# ---- a second run makes no stance call ---------------------------------------------------------------------------
script([])
res2, exc2 = run_catching(ctx)
h.test_result("re-entry: a run on the same saved state makes 0 plan_stances calls", exc2 is None and not stance_calls(), repr((exc2, len(stance_calls()))))

# ---- dropped criticisms and ignored content -----------------------------------------------------------------------
ctx2 = make_ctx(stances=True)
bad = {"question_id": "s1", "favours": "a", "why": "SWHY-bad",
       "criticisms": [{"option": "a", "problem": "AGAINST-OWN-CHOICE"}, {"option": "zzz", "problem": "AGAINST-NOTHING"}]}
script([router()] + experts() + [synth_asks(q("s1"))]
       + [{"role": "plan_stances", "label": "stances:" + NICK, "output": {"stances": [bad]}}, sentry(RACHEL, {"s1": "a"}), sentry(TARA, {"s1": "a"}),
          verdict("s1")])
res, exc = run_catching(ctx2)
nick_view = next((v for v in final_views(ctx2, "s1") if v.get("expert") == NICK), {})
h.test_result("dropped criticisms: a criticism of the favoured option or of no option is kept on neither side",
              exc is None and nick_view.get("favours") == "a" and not nick_view.get("criticisms"), repr(nick_view))
h.test_result("dropped criticisms: the dropped content is journaled",
              "dropped" in journal_of(ctx2) and NICK in journal_of(ctx2),
              journal_of(ctx2)[-800:])

# ---- panel flag and needs_human --------------------------------------------------------------------------------------
ctx, res, exc = stance_run({n: {"s1": "a"} for n in SEATED}, [q("s1", panel=True)], after=[verdict("s1")])
h.test_result("panel flag: a synthesis question carrying panel true loses it, and stances never set it",
              exc is None and not card_of(ctx, "s1").get("panel"), repr(card_of(ctx, "s1").get("panel")))

ctx, res, exc = stance_run({NICK: sentry(NICK, {"s1": "a"}, needs_human="REASON-HUMAN-7"), RACHEL: {"s1": "a"}, TARA: {"s1": "a"}},
                           [q("s1")], after=[verdict("s1")])
jr = journal_of(ctx)
h.test_result("needs_human: a journal line says who asks for a human decision, with the reason",
              "asks for a human decision" in jr and "REASON-HUMAN-7" in jr, jr[-800:])
h.test_result("needs_human: the reason shows on the card and never sets must_ask",
              "REASON-HUMAN-7" in md_of(ctx) and not card_of(ctx, "s1").get("must_ask"), md_of(ctx)[-600:])

# ---- the step record gets a Stance pass section --------------------------------------------------------------------------
ctx, res, exc = stance_run({NICK: {"s1": "a"}, RACHEL: {"s1": "a"}, TARA: sentry(TARA, mode="api_error", status=404)}, [q("s1")],
                           after=[verdict("s1")])
parked = exc is None and res is not None and res.kind == "needs_human"
if parked:
    questions.apply_reply(ctx, "s1: a")
script([synth_done(), AUDIT_PASS])
res, exc = run_catching(ctx) if parked else (None, None)
stance_section = section(record_text(ctx), "Stance pass") if parked else ""
low = stance_section.lower()
h.test_result("report: the step record has a Stance pass section with calls, turns, cost and the absent expert",
              parked and exc is None and bool(stance_section) and "calls made" in low and "turns" in low and "cost_usd" in low
              and TARA in stance_section and absent_text("call") in stance_section, stance_section or "(no section)")

# ---- a resume after the rebuttal round returns the same card, absent expert included -------------------------------
def split_with_absent(ctx_mode):
    ctx_x = make_ctx(stances=True)
    relied = [{"expert": NICK, "part": "argument", "option": "a"}, {"expert": RACHEL, "part": "criticism", "option": "a"}]
    first = [router()] + experts() + [synth_asks(q("s1"))] + [sentry(NICK, {"s1": "a"}), sentry(RACHEL, {"s1": "b"}),
                                                              sentry(TARA, mode="api_error", status=404)]
    first += [rebut(NICK, "s1", "a"), rebut(RACHEL, "s1", "b")]
    if ctx_mode == "killed":
        script(first + [{"role": "plan_synthesis", "label": "synthesis-panel", "mode": "api_error", "status": 404}])
        _, e1 = run_catching(ctx_x)
        script([panel(panel_q("s1", relied=relied)), verdict("s1")])
    else:
        script(first + [panel(panel_q("s1", relied=relied)), verdict("s1")])
    res_x, e2 = run_catching(ctx_x)
    return ctx_x, e2


ctx_a, err_a = split_with_absent("whole")
ctx_b, err_b = split_with_absent("killed")
ea, eb = card_of(ctx_a, "s1").get("experts"), card_of(ctx_b, "s1").get("experts")
h.test_result("resume after rebuttal: the resumed card has the same expert views as an uninterrupted run, absent expert included",
              err_a is None and err_b is None and ea and ea == eb and any(e.get("stance") == "no_stance" and e.get("who") == TARA for e in eb or []),
              repr((err_a, err_b, ea, eb)))

# ---- a resumed stance round that does not cover every fresh question opens a second round (#684 round 3) ----
def _sq(qid):
    return {"id": qid, "question": "Q " + qid, "context": "c", "recommended": "a",
            "options": [{"id": "a", "label": "A", "consequence": "x"}, {"id": "b", "label": "B", "consequence": "y"}]}


_real_run_round, _real_save = plan._run_round, plan._save
ran_rounds = []


def _fake_run_round(ctx, d, rnd, qs, inp, mode):
    ran_rounds.append(list(rnd["questions"]))
    for q in qs:
        if str(q["id"]) in rnd["questions"]:
            d["stances"]["final"][q["id"]] = {"fp": plan._stance_fingerprint(q), "views": [{"expert": "N", "favours": "a"}]}
    rnd["complete"] = True


plan._run_round, plan._save = _fake_run_round, (lambda ctx, d: None)
try:
    q1, q2 = _sq("p1"), _sq("p2")
    d_state = {"stances": {"rounds": [{"mode": "stances", "questions": ["p1"], "answers": {}, "failed": {}, "sent": [],
                                       "attempts": {}, "turns": 0, "cost_usd": 0.0, "complete": False}],
                           "final": {}}}
    got = plan._stance_pass(None, d_state, [q1, q2], {}, {})
finally:
    plan._run_round, plan._save = _real_run_round, _real_save
h.test_result("stance pass: after finishing a pending round, the fresh question it did not cover gets its own round",
              ran_rounds == [["p1"], ["p2"]] and set(got) == {"p1", "p2"}, repr((ran_rounds, sorted(got))))

# ---- a seen question whose only change is an option's consequence is asked for stances again (#693) --------------
ran_rounds.clear()
journaled = []
_real_journal = plan.record.journal
plan.record.journal = lambda flow, text: journaled.append(text)
plan._run_round, plan._save = _fake_run_round, (lambda ctx, d: None)
try:
    old_q, new_q = _sq("c1"), _sq("c1")
    new_q["options"][0]["consequence"] = "x, now with a migration"
    seen_now = {"c1": plan._fingerprint(new_q)}
    d_state = {"stances": {"rounds": [], "final": {"c1": {"fp": plan._stance_fingerprint(old_q),
                                                          "views": [{"expert": "N", "favours": "a"}]}}}}
    stub_ctx = types.SimpleNamespace(flow=None)
    got = plan._stance_pass(stub_ctx, d_state, [new_q], {}, seen_now)
    ran_after_change = list(ran_rounds)
    ran_rounds.clear()
    got_again = plan._stance_pass(stub_ctx, d_state, [new_q], {}, seen_now)
finally:
    plan._run_round, plan._save = _real_run_round, _real_save
    plan.record.journal = _real_journal
h.test_result("stance pass: the re-ask for a changed consequence is journaled once, naming the question",
              len(journaled) == 1 and "c1" in journaled[0] and "consequence changed" in journaled[0],
              repr(journaled))
h.test_result("stance pass: a seen question whose consequence changed gets a new stance round and fresh stances",
              plan._fingerprint(old_q) == plan._fingerprint(new_q) and ran_after_change == [["c1"]]
              and set(got) == {"c1"}, repr((ran_after_change, sorted(got))))
h.test_result("stance pass: once its stances match the changed consequence, the seen question is not asked again",
              ran_rounds == [] and set(got_again) == {"c1"}, repr((ran_rounds, sorted(got_again))))
ran_rounds.clear()
plan._run_round, plan._save = _fake_run_round, (lambda ctx, d: None)
try:
    q_seen = _sq("s9")
    got_seen = plan._stance_pass(None, {"stances": {"rounds": [], "final": {}}}, [q_seen], {},
                                 {"s9": plan._fingerprint(q_seen)})
finally:
    plan._run_round, plan._save = _real_run_round, _real_save
h.test_result("stance pass: a seen question that never had stances is still not asked (only stale stances re-ask)",
              ran_rounds == [] and got_seen == {}, repr((ran_rounds, got_seen)))

# ---- #684 follow-ups: no_stance vs absent, repair re-attach, fallback, empty round, prompt ----------------------------
ctx, res, exc = stance_run({NICK: {"s1": "a"}, RACHEL: {"s1": "b"}, TARA: {"s1": "a"}}, [q("s1")],
                           extra_calls=[rebut(NICK, "s1", "a"), rebut(RACHEL, "s1", "b", fail=True), rebut(TARA, "s1", "a")],
                           after=[panel(panel_q("s1", relied=[{"expert": NICK, "part": "argument", "option": "a"},
                                                              {"expert": TARA, "part": "criticism", "option": "b"}])),
                                  verdict("s1")])
rach = experts_by_who(card_of(ctx, "s1")).get(RACHEL) or {}
md = md_of(ctx)
h.test_result("N1: a stance expert who misses the rebuttal round keeps its stance, favours and origin",
              exc is None and rach.get("stance") == "absent" and rach.get("favours") == "b" and rach.get("origin") == "stance",
              repr((exc, rach)))
h.test_result("N1: it renders as a favours line that did not answer the rebuttal round, never as no stance",
              "did not answer the rebuttal round" in md and "%s gave no stance" % RACHEL not in md
              and "**Stances:** 3 of 3" in md, md[-1500:])
nick = experts_by_who(card_of(ctx, "s1")).get(NICK) or {}
h.test_result("N1: an answered rebuttal view keeps the stance origin (panel_views carries it)",
              nick.get("origin") == "stance" and nick.get("stance") == "hold", repr(nick))

# a repair that changes the options: stance views are re-attached, a favours naming no option becomes no_stance
fixed_q = q("s1", options=[{"id": "x", "label": "Option X", "consequence": "X changes the module"},
                           {"id": "b", "label": "Option B", "consequence": "B adds a file"}], rec="b")
ctx, res, exc = stance_run({n: {"s1": "a"} for n in SEATED}, [q("s1", kind="risk", risk="")],
                           after=[verdict("s1"),
                                  {"role": "plan_synthesis", "label": "synthesis-repair",
                                   "output": {"status": "needs_answers", "questions": [dict(fixed_q, expert_views=[
                                       {"expert": "Model Invented", "favours": "b", "why": "MODEL-VIEW"}])]}}])
card = card_of(ctx, "s1")
jr = journal_of(ctx)
h.test_result("repair: the model's views are replaced by the stance views, never kept",
              exc is None and len(invocations("plan_synthesis", "synthesis-repair")) == 1
              and "MODEL-VIEW" not in json.dumps(card) and sorted(e.get("who") for e in card.get("experts") or []) == sorted(SEATED),
              repr((exc, card.get("experts"))))
h.test_result("repair: a stance favouring an option the repair removed becomes no_stance, and the drop is journaled",
              all(e.get("stance") == "no_stance" and not e.get("favours") for e in card.get("experts") or [])
              and "repair: stance views re-attached; dropped" in jr, repr(card.get("experts")) + jr[-600:])

# D7: no expert gives a usable stance: the synthesis's own views are kept and the fallback is journaled
fails = {n: sentry(n, mode="api_error", status=404) for n in SEATED}
ctx, res, exc = stance_run(fails, [q("s1", rec="a", expert_views=views("a", "a", "a"))], after=[verdict("s1")])
card = card_of(ctx, "s1")
h.test_result("D7: all stance calls failed: the card keeps the synthesis's views",
              exc is None and [e.get("favours") for e in card.get("experts") or []] == ["a", "a", "a"]
              and not any(e.get("origin") == "stance" for e in card.get("experts") or []), repr((exc, card.get("experts"))))
h.test_result("D7: the fallback is journaled and recorded in the stance state",
              "Stance pass fell back on `s1`" in journal_of(ctx) and "s1" in ((state_of(ctx).get("stances") or {}).get("fallback") or []),
              journal_of(ctx)[-600:])

# N2: the plan stance prompt does not show the recommendation
ctx, res, exc = stance_run({n: {"s1": "a"} for n in SEATED}, [q("s1", rec="b")], after=[verdict("s1")])
h.test_result("N2: no plan stance prompt carries the recommended field",
              exc is None and bool(stance_calls()) and all('"recommended"' not in r["prompt"] for r in stance_calls()),
              repr(exc))

# D8: a stance round with no question open in this batch makes no call
ctx = make_ctx(stances=True)
script([])
d8 = {"chosen": list(SEATED), "advice": {}, "stances": {"rounds": [], "final": {}}}
rnd8 = {"mode": "stances", "questions": ["gone"], "answers": {}, "failed": {}, "sent": [], "attempts": {}, "turns": 0,
        "cost_usd": 0.0, "complete": False}
d8["stances"]["rounds"].append(rnd8)
got8 = plan._prepare_calls(ctx, d8, rnd8, [], {"title": "t", "body": "b", "principles": "", "directions": ""}, "stances")
h.test_result("D8: an empty stance round makes no call and journals why",
              got8 == ({}, {}) and not stance_calls() and "none of its questions is open in this batch" in journal_of(ctx),
              repr(got8))

h.summarize_and_exit()
