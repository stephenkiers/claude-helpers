#!/usr/bin/env python3
"""Spec tests for typed answers in the fix stage (#1232). The fix agents are the fake claude binary; the
free-text reader is stubbed in process."""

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

from scripts.flow3 import context, gitops, heal, mustdo, questions, repoconfig, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import fix  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 typed answers in the fix stage")


def fix_box(issue, bucket, calls):
    """A sandbox whose last review round holds one finding, with the fake claude scripted by `calls`."""
    origin, clone = TMP / ("o%d.git" % issue), TMP / ("c%d" % issue)
    seeded_repo(TMP, origin, clone, {".claude/flow.yaml": "provider: local\ncheck: {fast: 'true', full: 'true'}\n"})
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Fix ticket", clone)
    flow.set("worktree", str(clone))
    flow.set("base", "main")
    base = gitops.head_sha(clone)
    flow.set_data("worktree", {"base_sha": base})
    finding = {"id": "r0-1", "lens": "Uncle Bob", "file": "src/a.py", "line": 3, "severity": "low", "title": "T",
               "detail": "D", "suggestion": "S", "status": "confirmed", "bucket": bucket}
    doing = [{"finding_id": "r0-1", "fix": "Do it", "files": ["src/a.py"]}] if bucket == "doing_it" else []
    flow.set_data("review", {"phase": "done", "rounds": [{
        "round": 0, "from": base, "to": base, "findings": [finding], "measurements": [], "last_round": True,
        "triage": {"doing_it": doing, "needs_you": [], "needs_measurement": [], "deferred": [], "gut_check": ""}}]})
    # Any call not listed (a voice split of the reply) places nothing.
    SCRIPT.write_text(json.dumps({"calls": calls, "default": {"output": {
        "answers": [], "directions": [], "unplaced": []}}}))
    return context.build(flow)


def reader(option_id):
    """A stand-in for read_free_text: every card reads clearly as `option_id`."""
    def read(ctx, stage, card, answer):
        return questions.FreeTextReading(option_id=option_id, instruction=answer.text, clear=True, heard=answer.text,
                                         plan_instead=False, pivot=False, directions=[])
    questions.read_free_text = read


def open_cards(ctx):
    return [c for c in (questions.open_batch(ctx.flow) or {}).get("cards", []) if c["status"] == "open"]


def run_fix(ctx):
    """(result, stop, error). A run that cannot go on is reported by the assertions, not as a crash."""
    try:
        return fix.run(ctx), None, ""
    except FlowStop as stop:
        return None, stop, ""
    except RuntimeError as exc:
        return None, None, str(exc)


def test_gate_words_grant_nothing():
    ctx = fix_box(1, "deferred", [])
    ctx.flow.set_data("mustdo", {"items": [{"id": "r0-1", "source": "answer", "text": "T", "severity": "high",
                                            "status": "open", "reason": "", "disposition": "", "issue": None}]})
    run_fix(ctx)
    gate = [c["id"] for c in open_cards(ctx)]
    h.test_result("setup: the gate asks one card", len(gate) == 1, repr(gate))
    reader("leave")
    questions.apply_reply(ctx, "%s (own words): leave it, the old name is public API" % gate[0])
    res, stop, error = run_fix(ctx)
    row = mustdo.items(ctx.flow)[0]
    h.test_result("T9: typed words at the fix gate grant nothing",
                  stop is None and res is not None and res.kind == "needs_human" and row["status"] == "open"
                  and not row["disposition"], repr((res, stop, error, row)))
    cards = open_cards(ctx)
    ids = sorted(o["id"] for c in cards for o in c["options"])
    h.test_result("T9: one follow-up card offers go_ahead and the original options",
                  len(cards) == 1 and ids == sorted(["go_ahead", "retry", "file_it", "leave", "hand"]), repr(cards))
    h.test_result("T9: the follow-up says what will be done instead",
                  "going to do instead" in json.dumps(cards).lower(), repr(cards))


def asks(label, qid, question):
    """A fixer call that returns one question, always one for the human (kind risk)."""
    q = {"id": qid, "question": question, "context": "Working on src/a.py.", "kind": "risk", "reversible": True,
         "risk": "A wrong choice breaks callers.", "recommended": "a",
         "options": [{"id": "a", "label": "A", "consequence": "Uses A."},
                     {"id": "b", "label": "B", "consequence": "Uses B."}]}
    return {"role": "fixer", "label": label, "output": {"status": "needs_answers", "summary": "asked",
                                                        "questions": [q]}}


def test_follow_up_doubts_after_typed_answers():
    resumed = "unit-a1-1-answers"
    ctx = fix_box(2, "doing_it", [
        asks("unit-a1-1", "q-one", "Which name for the helper?"),
        asks(resumed, "q-two", "Should the old callers keep working?"),
        asks(resumed, "q-three", "Is the timeout part of the contract?"),
        asks(resumed, "q-followup-four", "May the public signature change?")])
    reader("a")
    res, stop, error = run_fix(ctx)
    h.test_result("setup: the fixer's first question parks the stage",
                  res is not None and res.kind == "needs_human", repr((res, stop, error)))
    for asked, follow_up in (("q-one", "q-two"), ("q-two", "q-three")):
        questions.apply_reply(ctx, "%s (own words): go with the first one, I think" % asked)
        res, stop, error = run_fix(ctx)
        h.test_result("T16: the fixer's doubt after the typed answer to %s becomes a card" % asked,
                      res is not None and res.kind == "needs_human" and [c["id"] for c in open_cards(ctx)] == [follow_up],
                      repr((res, stop, error, open_cards(ctx))))
    questions.apply_reply(ctx, "q-three (own words): go with the first one, I think")
    res, stop, error = run_fix(ctx)
    named = "%s %s %s" % (stop.reason, stop.evidence, stop.tried) if stop else ""
    h.test_result("T14: past the question rounds the stop is resumable and names the pending follow-up",
                  stop is not None and stop.resumable and "q-followup-four" in named, repr((res, stop, error)))


test_gate_words_grant_nothing()
test_follow_up_doubts_after_typed_answers()
h.summarize_and_exit()
