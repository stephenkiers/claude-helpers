#!/usr/bin/env python3
"""Spec tests for typed answers on question cards (#1232). The voice agent is the fake claude binary; the
free-text reader is stubbed in process. One git sandbox is shared by every flow here."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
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
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import context, questions, repoconfig  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

h = Harness("Flow v3 typed answers")
ORIGIN, CLONE = TMP / "origin.git", TMP / "clone"
seeded_repo(TMP, ORIGIN, CLONE, {".claude/flow.yaml": "provider: local\ncheck: {full: 'true'}\n"})
(ORIGIN / "flow3" / "issues").mkdir(parents=True)


def card_q(qid, options=(("a", "Foo"), ("b", "Bar"))):
    return {"id": qid, "question": "Question %s?" % qid, "context": "The step hit %s." % qid, "kind": "behaviour",
            "options": [{"id": o, "label": label, "consequence": "c " + o} for o, label in options],
            "recommended": options[0][0], "reversible": True}


def make_batch(issue, stage, qs, fact=False):
    """A flow on the shared sandbox with one open batch holding a card per question."""
    (ORIGIN / "flow3" / "issues" / ("%d.md" % issue)).write_text("# T%d\n\nDo it.\n" % issue)
    flow = FlowDir.create(repoconfig.repo_name(CLONE), issue, "T%d" % issue, CLONE)
    flow.set_data("plan", {"phase": "done", "plan": {"units": [], "interfaces": []}})
    ctx = context.build(flow)
    cards = [questions.build_card(ctx, stage, q) for q in qs]
    if fact:
        for card in cards:
            card.update(from_fact=True, no_proposal="No suggestion could be drafted.")
    (flow.path / "questions.json").write_text(json.dumps(
        {"stage": stage, "status": "open", "created": "2026-12-01T00:00:00Z", "cards": cards, "auto": {}}))
    return ctx


def voice_says(answers=(), directions=()):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed")):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"default": {"output": {
        "answers": list(answers), "directions": list(directions), "unplaced": []}}}))


def reader(readings, seen):
    """A stand-in for read_free_text: `readings` maps a card id to fields; other cards are clear, no option."""
    def read(ctx, stage, card, answer):
        saved = [p.read_text() for p in (ctx.flow.path / "human").glob("*-reply.md")]
        seen.append((card["id"], answer.text, saved))
        fields = {"option_id": "", "instruction": answer.text, "clear": True, "heard": answer.text,
                  "plan_instead": False, "pivot": False, "directions": []}
        fields.update(readings.get(card["id"], {}))
        return questions.FreeTextReading(**fields)
    questions.read_free_text = read


def cards_of(ctx):
    return {c["id"]: c for c in json.loads((ctx.flow.path / "questions.json").read_text())["cards"]}


def open_for(ctx, qid):
    """The open card for a question: the card itself, or the one that follows it up."""
    return [c for c in cards_of(ctx).values() if c["status"] == "open" and qid in (c["id"], c.get("followup_of"))]


def snapshot(ctx, words):
    """Everything a resend must not add to: cards and answers, directions, and rows that carry the words."""
    rows = [line for p in TMP.glob("*home/**/*.jsonl") for line in p.read_text().splitlines()
            if any(w in line for w in words)]
    return (sorted((c["id"], c["status"], (c["answer"] or {}).get("text")) for c in cards_of(ctx).values()),
            [d["text"] for d in ctx.flow.get("directions") or []], len(rows))


def typed(card, text, entry):
    a = card.get("answer") or {}
    return (card["status"], a.get("option_id"), a.get("text"), a.get("source"), a.get("free_text"),
            a.get("entry")) == ("answered", "", text, "human", True, entry)


def test_marked_reply_and_resend():
    ctx = make_batch(1, "plan", [card_q("a", (("fix", "Fix it"), ("skip", "Skip"))), card_q("b"),
                                 card_q("c", (("k", "Keep it"), ("d", "Drop"))), card_q("d")])
    block = "Use the zebra queue.\n\nBut keep the zebra retries."
    reply = ("a: fix\nb (own words): %s\nc (own words): Keep it\nd (own words): zebra hmm whatever\n"
             "(general): No zebra wrappers." % block)
    voice_says(directions=[{"text": "No zebra wrappers."}])
    seen = []
    reader({"b": {"directions": [{"text": "Never add a zebra daemon"}]},
            "d": {"clear": False, "instruction": ""}}, seen)
    questions.apply_reply(ctx, reply)
    cards = cards_of(ctx)
    a = cards["a"]["answer"] or {}
    h.test_result("T2: the plain pick is recorded directly, never read by a model",
                  a.get("option_id") == "fix" and not a.get("free_text") and "a" not in [s[0] for s in seen],
                  repr((a, seen)))
    h.test_result("T2: a marked block keeps its blank lines and leaves out the general text",
                  typed(cards["b"], block, "marked"), repr(cards["b"]["answer"]))
    h.test_result("T2: words equal to an option label stay free text with no option",
                  typed(cards["c"], "Keep it", "marked"), repr(cards["c"]["answer"]))
    h.test_result("T2: the reply is saved before the words are read",
                  bool(seen) and all(reply in s[2] for s in seen), repr(seen))
    before = snapshot(ctx, ["zebra", "Keep it"])
    h.test_result("T6: the first send records directions and leaves a follow-up open",
                  bool(before[1]) and len(open_for(ctx, "d")) == 1, repr(before))
    questions.apply_reply(ctx, reply)
    after = snapshot(ctx, ["zebra", "Keep it"])
    h.test_result("T6: resending a marked reply adds nothing", after == before, repr((before, after)))


def test_split_reply_and_fact_cards():
    ctx = make_batch(2, "plan", [card_q(i) for i in ("q1", "q2", "q3", "q4", "q5", "q6")])
    first, second = "use the yak cache because it is cheap", "rename it to yak fetcher"
    reply = ("q3: b\nq6: Foo\nFor the first, %s. For the second, %s. Not sure about the fourth, maybe drop the yak."
             % (first, second))
    voice_says([{"question_id": qid, "text_verbatim": text, "confidence": conf} for qid, text, conf in (
        ("q1", first, "high"), ("q2", second, "high"), ("q4", "maybe drop the yak", "low"),
        ("q5", "ship the yak on friday", "high"))], [{"text": "Keep the yak diff small"}])
    reader({}, [])
    questions.apply_reply(ctx, reply)
    cards = cards_of(ctx)
    h.test_result("T3: each split part is a free-text answer in the person's words",
                  typed(cards["q1"], first, "split") and typed(cards["q2"], second, "split"), repr(cards))
    h.test_result("T3: the plain pick beside them is recorded", (cards["q3"]["answer"] or {}).get("option_id") == "b")
    for qid, why in (("q4", "low confidence"), ("q5", "words not in the reply")):
        left = open_for(ctx, qid)
        h.test_result("T3: %s leaves the card open with what was heard" % why,
                      len(left) == 1 and "This is what I heard:" in str(left[0].get("open_reason")), repr(left))
    h.test_result("T3: an `<id>: <words>` line is not matched to an option label",
                  (cards["q6"]["answer"] or {}).get("option_id", "") == "", repr(cards["q6"]["answer"]))
    before = snapshot(ctx, ["yak"])
    questions.apply_reply(ctx, reply)
    after = snapshot(ctx, ["yak"])
    h.test_result("T6: resending a split reply adds nothing", bool(before[1]) and after == before,
                  repr((before, after)))

    def facts(issue, stage, third, ids):
        opts = (("provide", "Give the value"), (third, "Other"))
        return make_batch(issue, stage, [card_q(i, opts) for i in ids], fact=True)

    voice_says()
    reader({"Q1": {"option_id": "provide"}, "Q2": {"option_id": "leave_untested"},
            "Q3": {"clear": False, "instruction": ""}, "Q4": {"option_id": "revisit_plan"}}, [])
    ctx = facts(3, "spec_tests", "leave_untested", ["Q1", "Q2", "Q3"])
    questions.apply_reply(ctx, "Q1 (own words): The limit is 5 attempts.\nQ2 (own words): No, don't test this\n"
                               "Q3 (own words): hmm, depends")
    added = {i["addendum"]["question_id"]: i["signature"]
             for i in ctx.flow.data("plan")["plan"]["interfaces"] if i.get("addendum")}
    h.test_result("T13: words that give the fact amend the interfaces, and nothing else does",
                  list(added) == ["Q1"] and "5 attempts" in added["Q1"], repr(added))
    q2 = cards_of(ctx)["Q2"]["answer"] or {}
    h.test_result("T13: 'don't test this' follows leave_untested", q2.get("option_id") == "leave_untested", repr(q2))
    h.test_result("T13: unclear words leave a check card open", len(open_for(ctx, "Q3")) == 1, repr(cards_of(ctx)))
    ctx = facts(4, "implement", "revisit_plan", ["Q4"])
    questions.apply_reply(ctx, "Q4 (own words): Stop, rethink the plan")
    q4 = cards_of(ctx)["Q4"]["answer"] or {}
    h.test_result("T13: 'rethink the plan' follows revisit_plan", q4.get("option_id") == "revisit_plan", repr(q4))


test_marked_reply_and_resend()
test_split_reply_and_fact_cards()
h.summarize_and_exit()
