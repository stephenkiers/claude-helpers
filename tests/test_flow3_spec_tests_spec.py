#!/usr/bin/env python3
"""Spec test for typed answers in the spec_tests stage (#1232). The test author and the voice agent are the fake
claude binary; the free-text reader is stubbed in process."""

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
from scripts.flow3.steps import spec_tests  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 typed answers in the spec_tests stage")


def asks(qid, text):
    """A test author call that stops to ask one question."""
    q = {"id": qid, "question": text, "context": "Writing tests/test_a.py.", "kind": "risk", "reversible": True,
         "risk": "A wrong choice tests the wrong behaviour.", "recommended": "a",
         "options": [{"id": "a", "label": "A", "consequence": "Tests A."},
                     {"id": "b", "label": "B", "consequence": "Tests B."}]}
    return {"role": "test_author", "output": {"status": "needs_answers", "summary": "asked", "questions": [q]}}


def box():
    """A sandbox whose plan has one spec test file."""
    origin, clone = TMP / "origin.git", TMP / "clone"
    seeded_repo(TMP, origin, clone, {".claude/flow.yaml": "provider: local\ncheck: {fast: 'true', full: 'true'}\n",
                                     "README.md": "hi\n"}, set_head=True)
    flow = FlowDir.create(repoconfig.repo_name(clone), 1, "Ticket", clone)
    flow.set("worktree", str(clone))
    flow.set("base", "main")
    flow.set_data("worktree", {"base_sha": gitops.head_sha(clone)})
    flow.set_data("plan", {"phase": "done", "plan": {
        "goal": "g", "non_goals": [], "acceptance_criteria": [{"id": "ac1", "text": "it works"}],
        "units": [{"id": "u1", "title": "first", "files": ["src/a.py"], "steps": ["write a"], "acceptance": ["ac1"]}],
        "interfaces": [], "untestable_reason": "", "existing_test_edits": [],
        "test_spec": [{"id": "t1", "behaviour": "f works", "test_file": "tests/test_a.py"}]}})
    return context.build(flow)


def read(ctx, stage, card, answer):
    """A stand-in for read_free_text: clear words that pick no option."""
    return questions.FreeTextReading(option_id="", instruction=answer.text, clear=True, heard=answer.text,
                                     plan_instead=False, pivot=False, directions=[])


def open_cards(ctx):
    return [c for c in (questions.open_batch(ctx.flow) or {}).get("cards", []) if c["status"] == "open"]


def test_follow_up_doubt_becomes_a_card():
    words = "use the otter queue"
    SCRIPT.write_text(json.dumps({"calls": [
        asks("q-park", "Which queue?"),
        asks("q-doubt", "You said '%s'. Retries too?" % words),
        {"role": "voice", "output": {"answers": [], "directions": [], "unplaced": []}}]}))
    ctx = box()
    questions.read_free_text = read
    first = spec_tests.run(ctx).kind
    h.test_result("setup: the test author's first question is the open card",
                  first == "needs_human" and [c["id"] for c in open_cards(ctx)] == ["q-park"], repr(open_cards(ctx)))
    kind, error = "", ""
    try:
        questions.apply_reply(ctx, "q-park (own words): " + words)
        kind = spec_tests.run(ctx).kind
    except (FlowStop, RuntimeError) as exc:
        error = repr(exc)
    cards = open_cards(ctx)
    h.test_result("T17: the test author's doubt after the typed answer becomes a new card",
                  kind == "needs_human" and [c["id"] for c in cards] == ["q-doubt"], repr((kind, error, cards)))
    launches = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    authors = [x["prompt"] for x in launches if x["role"] == "test_author"]
    h.test_result("T17: the doubt comes from an author that was given the typed words",
                  len(authors) == 2 and words in authors[1], repr(authors[1:]))


test_follow_up_doubt_becomes_a_card()
h.summarize_and_exit()
