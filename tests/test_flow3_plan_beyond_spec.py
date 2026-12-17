#!/usr/bin/env python3
"""Spec test for typed words on a beyond-the-ticket card (#1232). The plan agents are the fake claude binary; the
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
TMP = Path(temp_dir(prefix="flow3-beyond-spec-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import context, heal, questions, repoconfig, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan, worktree  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 typed words on a beyond-the-ticket card")

CARD = "beyond-b1"
PLAN = {"goal": "Add the thing", "non_goals": [], "acceptance_criteria": [{"id": "c1", "text": "It works"}],
        "units": [{"id": "u1", "title": "Core", "files": ["src/mod.py"], "steps": ["write it"], "acceptance": ["c1"]}],
        "interfaces": [],
        "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_mod.py",
                       "home": "tests/test_mod.py"}]}
BEYOND = {"id": "b1", "finding": "The exporter drops rows.", "where": "src/export.py", "raised_by": ["Rachel"],
          "same_bug_sibling": False, "recommended": "fix_here", "reason": "unrelated code", "fix_cost": "two files",
          "leave_risk": "exports stay short", "issue_title": "Exporter drops rows", "issue_body": "Details"}


def script(calls, default):
    Path(str(SCRIPT) + ".consumed").unlink(missing_ok=True)
    SCRIPT.write_text(json.dumps({"calls": calls, "default": {"output": default}}))


def beyond_card_flow(issue):
    """A plan stage run up to its open beyond-the-ticket card."""
    origin, clone = TMP / ("o%d.git" % issue), TMP / ("c%d" % issue)
    yml = "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, confirm_plan: false}\n"
    seeded_repo(TMP, origin, clone, {
        ".claude/flow.yaml": yml, "README.md": "hi\n",
        "docs/principles.md": "# Goal\nA small tool.\n\n## P-x: Reuse\nStatement: Reuse the helper.\n"
                              "Spirit: One place to fix.\nRevisit if: The helper does not fit.\n"}, set_head=True)
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
    repoconfig.external_config_file(clone).write_text(yml)
    (origin / "flow3" / "issues").mkdir(parents=True)
    (origin / "flow3" / "issues" / ("%d.md" % issue)).write_text("# Ticket\n\n\nAdd a thing to src/mod.py.\n")
    ctx = context.build(FlowDir.create(repoconfig.repo_name(clone), issue, "Ticket", clone))
    worktree.run(ctx)
    scouts = [{"role": "north_star_scout", "label": lens,
               "output": {"sources_read": ["docs/principles.md"], "unreadable": [], "related": []}}
              for lens in ("adrs", "docs")]
    experts = [{"name": n, "why": "w"} for n in ("Rachel", "Tara TypeSafe", "Uncle Bob")]
    script([{"role": "plan_selector", "output": {"stakes": {"summary": "S", "level": "low"}, "experts": experts}}]
           + scouts + [{"role": "plan_synthesis",
                        "output": {"status": "done", "plan": PLAN, "beyond_ticket": [BEYOND]}},
                       {"role": "plan_auditor", "output": {"verdict": "pass"}}], {"advice": ["x"]})
    plan.run(ctx)
    return ctx


def reader(option_id):
    """A stand-in for read_free_text: every card reads clearly as `option_id` (none when empty)."""
    def read(ctx, stage, card, answer):
        return questions.FreeTextReading(option_id=option_id, instruction=answer.text, clear=True, heard=answer.text,
                                         plan_instead=False, pivot=False, directions=[])
    questions.read_free_text = read


def open_cards(ctx):
    return [c for c in (questions.open_batch(ctx.flow) or {}).get("cards", []) if c["status"] == "open"]


def issue_files(ctx):
    return sorted(p.name for p in (ctx.provider.data / "issues").glob("*.md"))


def test_typed_words_on_a_beyond_card():
    cases = ((1, "file_it", "put that in a ticket of its own"),
             (2, "", "only if the export is actually used by anyone"))
    for issue, option, words in cases:
        ctx = beyond_card_flow(issue)
        asked = open_cards(ctx)
        h.test_result("setup: the beyond-the-ticket card is open (%r)" % option,
                      [c["id"] for c in asked] == [CARD], repr(asked))
        before = issue_files(ctx)
        script([], {"answers": [], "directions": [], "unplaced": []})
        reader(option)
        kind, error = "", ""
        try:
            questions.apply_reply(ctx, "%s (own words): %s" % (CARD, words))
            kind = plan.run(ctx).kind
        except (FlowStop, RuntimeError) as exc:
            error = repr(exc)
        cards = open_cards(ctx)
        follow = [c for c in cards if CARD in (c["id"], c.get("followup_of"))]
        # The untouched original card still being open is not a follow-up.
        h.test_result("T12: words read as %r raise a follow-up and the flow waits on it" % option,
                      kind == "needs_human" and len(follow) == 1 and follow[0] not in asked,
                      repr((kind, error, cards)))
        filed = ctx.flow.data("plan").get("filed") or {}
        h.test_result("T12: words read as %r file nothing" % option,
                      not error and "b1" not in filed and issue_files(ctx) == before,
                      repr((error, filed, issue_files(ctx))))


test_typed_words_on_a_beyond_card()
h.summarize_and_exit()
