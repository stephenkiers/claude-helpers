#!/usr/bin/env python3
"""Spec tests for typed answers in the ship stage (#1232). The conflict resolver is the fake claude binary;
the free-text reader is stubbed in process."""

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
SCRIPT, LOG = TMP / "fake-script.json", TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import context, gitops, heal, questions, repoconfig, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import ship  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 typed answers in the ship stage")


def conflicted_box():
    """A flow whose branch and base both changed shared.txt, so ship has to call the conflict resolver."""
    origin, clone = TMP / "origin.git", TMP / "clone"
    files = {".claude/flow.yaml": "provider: local\ncheck: {fast: 'true', full: 'true'}\n", "shared.txt": "base\n"}
    seeded_repo(TMP, origin, clone, files, set_head=True)
    branch = "flow3/1-greet"

    def commit(text):
        (clone / "shared.txt").write_text(text)
        gitops.git(["commit", "-q", "-am", text.strip()], clone)

    gitops.git(["checkout", "-q", "-b", branch], clone)
    commit("mine\n")
    gitops.git(["checkout", "-q", "main"], clone)
    commit("theirs\n")
    gitops.git(["push", "-q", "origin", "main"], clone)
    gitops.git(["checkout", "-q", branch], clone)
    flow = FlowDir.create(repoconfig.repo_name(clone), 1, "Greet", clone)
    flow.set("worktree", str(clone))
    flow.set("branch", branch)
    flow.set("base", "main")
    flow.set_data("plan", {"phase": "done", "plan": {"goal": "g", "units": [{"id": "u1", "title": "greet"}]}})
    return context.build(flow)


def resolver_asks(qid, question):
    SCRIPT.write_text(json.dumps({"default": {"output": {
        "status": "needs_answers", "summary": "The greetings disagree.", "questions": [{
            "id": qid, "question": question, "context": "shared.txt was changed on both sides.",
            "options": [{"id": "a", "label": "Ours", "consequence": "The branch text stays."},
                        {"id": "b", "label": "Theirs", "consequence": "The main text stays."}],
            "recommended": "a", "kind": "behaviour", "reversible": True}]}}}))


def read_as_clear(ctx, stage, card, answer):
    return questions.FreeTextReading(option_id="", instruction=answer.text, clear=True, heard=answer.text,
                                     plan_instead=False, pivot=False, directions=[])


def test_follow_up_doubt_after_a_typed_answer():
    words = "keep both greetings on separate lines"
    ctx = conflicted_box()
    questions.read_free_text = read_as_clear
    error, kind, cards, prompts = "", "", [], []
    try:
        resolver_asks("q1", "Which greeting stays?")
        ship.run(ctx)
        questions.apply_reply(ctx, "q1 (own words): " + words)
        LOG.unlink()
        resolver_asks("q2", "You said '%s'. Which line comes first?" % words)
        kind = ship.run(ctx).kind
        batch = questions.open_batch(ctx.flow) or {}
        cards = [(batch.get("stage"), c["id"]) for c in batch.get("cards", []) if c["status"] == "open"]
        prompts = [row["prompt"] for row in map(json.loads, LOG.read_text().splitlines())
                   if row["role"] == "conflict_resolver"]
    except (FlowStop, RuntimeError) as exc:
        error = repr(exc)
    h.test_result("T18: the resolver's doubt after a typed answer is a new ship card",
                  kind == "needs_human" and cards == [("ship", "q2")], "%s %s %r" % (error, kind, cards))
    told = [" ".join(p.split()).lower() for p in prompts]
    h.test_result("T18: the resolver is told the person's own words are the decision",
                  len(told) == 1 and words in told[0] and "own words are the decision" in told[0],
                  "%s %r" % (error, prompts))


test_follow_up_doubt_after_a_typed_answer()
h.summarize_and_exit()
