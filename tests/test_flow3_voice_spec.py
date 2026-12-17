#!/usr/bin/env python3
"""Spec test for directions found inside typed card answers (#1232). The voice agent is the fake claude binary;
the free-text reader is stubbed in process. One git sandbox is shared by both flows."""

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

from scripts.flow3 import context, questions, repoconfig, voice  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

h = Harness("Flow v3 directions from typed answers")
ORIGIN, CLONE = TMP / "origin.git", TMP / "clone"
seeded_repo(TMP, ORIGIN, CLONE, {".claude/flow.yaml": "provider: local\ncheck: {full: 'true'}\n"})
(ORIGIN / "flow3" / "issues").mkdir(parents=True)


def make_batch(issue):
    """A flow on the shared sandbox with one open batch of two cards, q1 and q2."""
    (ORIGIN / "flow3" / "issues" / ("%d.md" % issue)).write_text("# T%d\n\nDo it.\n" % issue)
    flow = FlowDir.create(repoconfig.repo_name(CLONE), issue, "T%d" % issue, CLONE)
    flow.set_data("plan", {"phase": "done", "plan": {"units": [], "interfaces": []}})
    ctx = context.build(flow)
    cards = [questions.build_card(ctx, "plan", {
        "id": qid, "question": "Question %s?" % qid, "context": "The step hit %s." % qid, "kind": "behaviour",
        "options": [{"id": "a", "label": "Foo", "consequence": "c a"}, {"id": "b", "label": "Bar", "consequence": "c b"}],
        "recommended": "a", "reversible": True}) for qid in ("q1", "q2")]
    (flow.path / "questions.json").write_text(json.dumps(
        {"stage": "plan", "status": "open", "created": "2026-12-01T00:00:00Z", "cards": cards, "auto": {}}))
    return ctx


def voice_says(answers=(), directions=()):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed")):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"default": {"output": {
        "answers": list(answers), "directions": list(directions), "unplaced": []}}}))


def reader(directions):
    """A stand-in for read_free_text: every answer is clear; `directions` maps a card id to what it also found."""
    def read(ctx, stage, card, answer):
        return questions.FreeTextReading(
            option_id="", instruction=answer.text, clear=True, heard=answer.text, plan_instead=False, pivot=False,
            directions=directions.get(card["id"], []))
    questions.read_free_text = read


def tagged(ctx):
    return [(d.get("text"), d.get("question_id")) for d in ctx.flow.get("directions") or []]


def test_general_instruction_in_card_text():
    rule = "Never add a background daemon"
    words = "Use the queue here. And from now on never add a background daemon."

    ctx = make_batch(1)
    voice_says()
    reader({"q1": [{"text": rule}]})
    questions.apply_reply(ctx, "q1 (own words): %s\nq2: b" % words)
    h.test_result("T4: an instruction in a marked card answer is a direction tagged with that card, and nothing "
                  "else (not the reply) is saved as one", tagged(ctx) == [(rule, "q1")], repr(tagged(ctx)))
    h.test_result("T4: that direction binds later steps", rule in voice.directions_text(ctx.flow),
                  voice.directions_text(ctx.flow))

    ctx = make_batch(2)
    voice_says([{"question_id": "q1", "text_verbatim": words, "confidence": "high"}],
               [{"text": rule, "question_id": "q1"}])
    reader({})
    questions.apply_reply(ctx, "For the first one: %s The second I will look at later." % words)
    h.test_result("T4: an instruction in a split-out card part keeps its card id, and the reply is not saved as a "
                  "direction", tagged(ctx) == [(rule, "q1")], repr(tagged(ctx)))


test_general_instruction_in_card_text()
h.summarize_and_exit()
