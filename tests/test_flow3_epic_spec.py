#!/usr/bin/env python3
"""Spec tests for typed answers in an epic group (#1232). The epic matcher is the fake claude binary; the
free-text reader is stubbed in process."""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import io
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
(TMP / "userhome").mkdir()
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ.pop("FLOW3_STAGES", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import cli, context, epic, questions, record, repoconfig, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import StageResult  # noqa: E402

h = Harness("Flow v3 typed answers in an epic group")

# `apply` mode, set outside the repo where it counts: a ruling with a chosen option would be applied here.
YAML = 'provider: "local"\ncheck:\n  full: "true"\nquestions:\n  epic_answers: "apply"\n'
ORIGIN, CLONE = TMP / "origin.git", TMP / "clone"
seeded_repo(TMP, ORIGIN, CLONE, {".claude/flow.yaml": YAML}, set_head=True)
repoconfig.external_config_file(CLONE).parent.mkdir(parents=True, exist_ok=True)
repoconfig.external_config_file(CLONE).write_text(YAML)
(ORIGIN / "flow3" / "issues").mkdir(parents=True)
for n in (1, 2):
    (ORIGIN / "flow3" / "issues" / ("%d.md" % n)).write_text("# Wall %d\n\nBuild wall %d.\n" % (n, n))


def plan_stage(ctx):
    """Asks which material the ticket's wall is built from, then takes the answer."""
    issue = int(ctx.flow.get("issue"))
    if questions.open_batch(ctx.flow) is not None:
        questions.take_answers(ctx, "plan")
        return StageResult("done", {})
    _, cards = questions.resolve(ctx, "plan", [{
        "id": "q%d" % issue, "kind": "architecture", "reversible": True, "themes": ["building-materials"],
        "question": "What is wall %d built from?" % issue, "context": "The step needs the material.",
        "options": [{"id": "wood", "label": "Wood", "consequence": "A timber frame"},
                    {"id": "brick", "label": "Brick", "consequence": "A brick wall"}],
        "recommended": "wood"}])
    return StageResult("needs_human" if cards else "done", {})


STAGES = {name: (lambda ctx: StageResult("done", {})) for name in
          ("worktree", "spec_tests", "implement", "review", "fix", "ship", "merge")}
STAGES["plan"] = plan_stage


def script(calls):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed")):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls, "default": {"output": {
        "answers": [], "directions": [], "unplaced": []}}}))


def run_ticket(issue):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        cli.main(["run", str(issue), "--repo-root", str(CLONE), "--title", "Wall %d" % issue], stages=STAGES)
    return out.getvalue() + err.getvalue()


def read_as_clear(ctx, stage, card, answer):
    """A stand-in for read_free_text: clear words that pick no option."""
    return questions.FreeTextReading(option_id="", instruction=answer.text, clear=True, heard=answer.text,
                                     plan_instead=False, pivot=False, directions=[])


def test_typed_ruling_is_context_on_another_tickets_card():
    words = "Use reclaimed oak off the old barn, not anything new."
    repo = repoconfig.repo_name(CLONE)
    tickets.add(repo, 100, "Epic", requires=[1, 2], kind="epic")
    questions.read_free_text = read_as_clear
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        cli.main(["doctor", "--repo-root", str(CLONE)], stages=STAGES)

    script([])
    log = run_ticket(1)
    questions.apply_reply(context.build(FlowDir.find(repo, 1)), "q1 (own words): " + words)
    rows = epic.read_rulings(repo, "epic-100")
    h.test_result("T19: a typed answer with no option becomes an option-less ruling in the person's words",
                  [(r.get("answer"), r.get("answer_text")) for r in rows] == [("", words)], "%r %s" % (rows, log))

    ruling = str(rows[-1].get("id")) if rows else "R1"
    script([{"role": "epic_matcher", "label": "q2", "output": {
        "ruling_id": ruling, "option_id": "wood", "confidence": "high", "reason": "same material decision"}}])
    log = run_ticket(2)
    flow = FlowDir.find(repo, 2)
    batch = questions.open_batch(flow) or {}
    cards = [c for c in batch.get("cards") or [] if c.get("status") == "open"]
    h.test_result("T19: the similar card on the other ticket is still raised",
                  flow.flow_state().status == "waiting_human" and [c["id"] for c in cards] == ["q2"],
                  "%s %r %s" % (flow.flow_state().status, cards, log))
    note = (cards[0].get("earlier") or {}) if cards else {}
    shown = questions.render_md(batch) if cards else ""
    h.test_result("T19: the card shows the typed words as context from that ruling",
                  note.get("ruling_id") == ruling and note.get("answer_text") == words and words in shown,
                  "%r %s" % (note, shown))
    applied = [d for d in record.read_decisions(flow) if d.get("question_id") == "q2" and d.get("answer")]
    h.test_result("T19: the typed ruling is never applied to the other card",
                  bool(cards) and not cards[0].get("answer") and applied == [], repr(applied))


test_typed_ruling_is_context_on_another_tickets_card()
h.summarize_and_exit()
