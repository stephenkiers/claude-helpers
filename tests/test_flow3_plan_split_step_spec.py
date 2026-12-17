#!/usr/bin/env python3
"""Spec test for typed words on the plan split card (#1232). The plan agents are the fake claude binary; the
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
TMP = Path(temp_dir(prefix="flow3-split-spec-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import context, heal, plan_split, questions, repoconfig, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan, worktree  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 typed words on the plan split card")

UNITS = [dict({"id": "u%d" % i, "title": "Part %d" % i, "files": ["src/m%d.py" % i], "steps": ["do it"],
               "acceptance": ["c1"]}, **({"after": ["u%d" % (i - 1)]} if i > 1 else {})) for i in range(1, 7)]
PLAN = {"goal": "Add many things", "non_goals": [], "acceptance_criteria": [{"id": "c1", "text": "It works"}],
        "units": UNITS, "interfaces": [],
        "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_m1.py",
                       "home": "tests/test_m1.py"}]}
SPLIT = {"tickets": [
    {"title": "Split A", "summary": "The first half.", "units": ["u1", "u2", "u3"], "after": []},
    {"title": "Split B", "summary": "The second half.", "units": ["u4", "u5", "u6"], "after": [0]},
], "why": "Each half ships alone."}


def script(calls, default):
    Path(str(SCRIPT) + ".consumed").unlink(missing_ok=True)
    SCRIPT.write_text(json.dumps({"calls": calls, "default": {"output": default}}))


def split_card_flow(issue):
    """A plan stage run up to its open split card."""
    origin, clone = TMP / ("o%d.git" % issue), TMP / ("c%d" % issue)
    yml = "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, confirm_plan: false}\n"
    seeded_repo(TMP, origin, clone, {
        ".claude/flow.yaml": yml, "README.md": "hi\n",
        "docs/principles.md": "# Goal\nA small tool.\n\n## P-x: Reuse\nStatement: Reuse the helper.\n"
                              "Spirit: One place to fix.\nRevisit if: The helper does not fit.\n"}, set_head=True)
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
    repoconfig.external_config_file(clone).write_text(yml)
    (origin / "flow3" / "issues").mkdir(parents=True)
    (origin / "flow3" / "issues" / ("%d.md" % issue)).write_text("# Big ticket\n\n\nAdd many things.\n")
    ctx = context.build(FlowDir.create(repoconfig.repo_name(clone), issue, "Big ticket", clone))
    worktree.run(ctx)
    scouts = [{"role": "north_star_scout", "label": lens,
               "output": {"sources_read": ["docs/principles.md"], "unreadable": [], "related": []}}
              for lens in ("adrs", "docs")]
    experts = [{"name": n, "why": "w"} for n in ("Rachel", "Tara TypeSafe", "Uncle Bob")]
    script([{"role": "plan_selector", "output": {"stakes": {"summary": "S", "level": "low"}, "experts": experts}}]
           + scouts + [{"role": "plan_synthesis", "output": {"status": "done", "plan": PLAN}},
                       {"role": "plan_auditor", "output": {"verdict": "pass"}},
                       {"role": "plan_split", "output": SPLIT}], {"advice": ["x"]})
    plan.run(ctx)
    return ctx


def reader(option_id):
    """A stand-in for read_free_text: every card reads clearly as `option_id`."""
    def read(ctx, stage, card, answer):
        return questions.FreeTextReading(option_id=option_id, instruction=answer.text, clear=True, heard=answer.text,
                                         plan_instead=False, pivot=False, directions=[])
    questions.read_free_text = read


def open_cards(ctx):
    return [c for c in (questions.open_batch(ctx.flow) or {}).get("cards", []) if c["status"] == "open"]


def test_typed_words_on_the_split_card():
    cases = ((1, "split", "yes, break it up into smaller tickets"),
             (2, "continue", "keep it all in the one ticket"))
    for issue, option, words in cases:
        ctx = split_card_flow(issue)
        asked = [c["id"] for c in open_cards(ctx)]
        h.test_result("setup: the split card is open (%s)" % option, asked == [plan_split.SPLIT_ID], repr(asked))
        script([], {"answers": [], "directions": [], "unplaced": []})
        reader(option)
        kind, error = "", ""
        try:
            questions.apply_reply(ctx, "%s (own words): %s" % (plan_split.SPLIT_ID, words))
            kind = plan.run(ctx).kind
        except (FlowStop, RuntimeError) as exc:
            error = repr(exc)
        cards = open_cards(ctx)
        follow = [c for c in cards if plan_split.SPLIT_ID in (c["id"], c.get("followup_of"))]
        h.test_result("T11: words read as %s raise a follow-up and the flow waits on it" % option,
                      kind == "needs_human" and len(follow) == 1, repr((kind, error, cards)))
        split = ctx.flow.data("plan").get("split") or {}
        h.test_result("T11: words read as %s neither split nor continue" % option,
                      not error and split.get("choice") not in ("split", "continue") and not split.get("filed")
                      and ctx.provider.sub_issues(ctx.issue) == [], repr((error, split)))


test_typed_words_on_the_split_card()
h.summarize_and_exit()
