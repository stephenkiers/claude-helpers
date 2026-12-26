#!/usr/bin/env python3
"""
Tests for the plan stage's question-round cap and own-words answers (scripts/flow3/steps/plan.py): the cap stop is
resumable and names what is still open; a synthesis doubt that quotes a typed answer is not a repeat; a reused
typed answer is shown as the decision. No real model is called: the fake claude binary answers.
"""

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
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import context, heal, questions, repoconfig, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan, worktree  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)  # restored before the summary
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 plan: question-round cap and own-words answers")
_COUNTER = [0]

NICK = "North Star Nick"
PICKED = ["Rachel", "Tara TypeSafe", "Uncle Bob"]
LENSES = ("adrs", "docs")  # a local-provider repo runs no in-flight lens


def make_ctx():
    """A sandbox repo with principles, a local-provider issue, a flow, and a ready worktree."""
    _COUNTER[0] += 1
    issue = _COUNTER[0]
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    text = "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, confirm_plan: false}\n"
    seeded_repo(TMP, origin, clone, {
        ".claude/flow.yaml": text, "README.md": "hi\n",
        "docs/principles.md":
            "# Goal\nA small tool.\n\n## P-x: Reuse\nStatement: Reuse the helper.\nSpirit: One place to fix.\n"
            "Revisit if: The helper does not fit.\n",
        "docs/adr/0001.md": "keep one helper\n"})
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
    repoconfig.external_config_file(clone).write_text(text)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# Plan ticket\n\n\nAdd a thing to src/mod.py.\n")
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Plan ticket", clone)
    ctx = context.build(flow)
    worktree.run(ctx)
    return ctx


def script(calls):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls}))


def invocations(role=None):
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if role is None or r["role"] == role]


def router():
    return {"role": "plan_selector", "output": {"stakes": {"summary": "a small change.", "level": "low"},
                                               "experts": [{"name": n, "why": "why"} for n in PICKED]}}


def experts():
    return ([{"role": "plan_expert", "label": n, "output": {"advice": ["ADVICE-" + n]}} for n in [NICK] + PICKED]
            + [{"role": "north_star_scout", "label": lens,
                "output": {"sources_read": ["docs/principles.md"], "unreadable": [], "related": []}} for lens in LENSES])


def good_plan():
    return {
        "goal": "Add the thing", "non_goals": [],
        "acceptance_criteria": [{"id": "c1", "text": "The thing works"}, {"id": "c2", "text": "The thing is tested"}],
        "units": [
            {"id": "u1", "title": "Core", "files": ["src/mod.py"], "steps": ["write it"], "acceptance": ["c1"]},
            {"id": "u2", "title": "Tests", "files": ["tests/test_mod.py"], "steps": ["test it"],
             "acceptance": ["c2"], "after": ["u1"]},
        ],
        "interfaces": [],
        "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_mod.py", "home": "tests/test_mod.py"}],
    }


def synth_asks(*qs):
    return {"role": "plan_synthesis", "output": {"status": "needs_answers", "questions": list(qs)}}


def synth_done():
    return {"role": "plan_synthesis", "output": {"status": "done", "plan": good_plan()}}


AUDIT_PASS = {"role": "plan_auditor", "output": {"verdict": "pass"}}


def q(qid, kind="architecture", **extra):
    doc = {"id": qid, "question": "Question %s?" % qid, "context": "While planning src/mod.py the step hit %s." % qid,
           "options": [{"id": "a", "label": "Option A", "consequence": "A changes the module"},
                       {"id": "b", "label": "Option B", "consequence": "B adds a file"}],
           "recommended": "a", "kind": kind, "reversible": True, "themes": ["reuse"]}
    doc.update(extra)
    return doc


def verdict(qid):
    return {"role": "resolver", "label": qid, "output": {"results": [
        {"question_id": qid, "outcome": "none", "principle_id": "", "option_id": "", "reason": "n/a"}]}}


def stop_of(ctx):
    try:
        plan.run(ctx)
    except FlowStop as exc:
        return exc
    return None


# ---- stage: the round cap's stop is resumable and names the open question ----------------------

_rounds = plan.MAX_QUESTION_ROUNDS
try:
    plan.MAX_QUESTION_ROUNDS = 1
    ctx = make_ctx()
    script([router()] + experts() + [synth_asks(q("h1")), verdict("h1")])
    plan.run(ctx)
    questions.apply_reply(ctx, "h1: b")
    script([synth_asks(q("h2", question="Which store holds the cache?"))])
    exc = stop_of(ctx)
    h.test_result("cap: a question past the round cap stops resumable, naming the open question's id and text",
                  exc is not None and exc.resumable is True and "Still open: h2 (Which store holds the cache?)" in exc.reason
                  and "plain resume" in exc.reason and ctx.flow.data("plan").get("q_rounds") == 1,
                  repr((exc, getattr(exc, "resumable", None))))
    script([verdict("h2")])
    exc = stop_of(ctx)
    cards = (questions.open_batch(ctx.flow) or {}).get("cards") or []
    h.test_result("cap: resuming that stop asks the held question as one more round",
                  exc is None and [c["id"] for c in cards] == ["h2"] and ctx.flow.data("plan")["q_rounds"] == 2,
                  repr((exc, [c.get("id") for c in cards])))

finally:
    plan.MAX_QUESTION_ROUNDS = _rounds

# A typed answer, doubted by the synthesis under the same id and text, is asked again (not a silent repeat).
WORDS = "use the existing sqlite file"
ctx = make_ctx()
script([router()] + experts() + [synth_asks(q("h1")), verdict("h1")])
plan.run(ctx)
questions.apply_reply(ctx, "h1: %s" % WORDS)
doubt = q("h1", context='You said "%s", but that file is read-only in CI; is that still what you want?' % WORDS)
script([synth_asks(doubt), verdict("h1")])
exc = stop_of(ctx)
row = plan._answered(ctx.flow.data("plan")).get("h1") or {}
cards = (questions.open_batch(ctx.flow) or {}).get("cards") or []
h.test_result("stage: a synthesis doubt quoting an own-words answer is asked as a card, not dropped as a repeat",
              exc is None and plan._own_words(row) and [c["id"] for c in cards] == ["h1"]
              and ctx.flow.data("plan")["q_rounds"] == 2,
              repr((row, exc, [c.get("id") for c in cards])))

# ---- _is_repeat: own-words doubts are new; an option-chosen repeat is still a repeat -----------

WORDS = "use the existing sqlite file"
own = {"id": "h1", "question": "Question h1?", "answer": WORDS, "by": "you", "reason": "", "source": "human", "option": ""}
picked = {"id": "h1", "question": "Question h1?", "answer": "Option B", "by": "you", "reason": "", "source": "human",
          "option": "b"}
quoting = q("h1", context='You said "%s"; the file is read-only in CI. Still want it?' % WORDS.upper())
h.test_result("_is_repeat: same id and text quoting an own-words answer is a doubt, not a repeat",
              plan._is_repeat({}, quoting, {"h1": own}) is False, "")
h.test_result("_is_repeat: same id and text with no quote of the typed words is still a repeat",
              plan._is_repeat({}, q("h1"), {"h1": own}) is True, "")
h.test_result("_is_repeat: a genuine repeat of an option-chosen answer is a repeat, even when it quotes the answer",
              plan._is_repeat({}, q("h1"), {"h1": picked}) is True
              and plan._is_repeat({}, q("h1", context="You picked Option B."), {"h1": picked}) is True, "")
h.test_result("_is_repeat: words the answered question already held are no quote (no doubt)",
              plan._is_repeat({}, q("h1", question="Question h1? (sqlite)"),
                              {"h1": dict(own, question="Question h1? (sqlite)", answer="sqlite")}) is True, "")
h.test_result("_own_words: only a human answer with words and no option",
              plan._own_words(own) and not plan._own_words(picked)
              and not plan._own_words(dict(own, source="principle")) and not plan._own_words(dict(own, answer="  ")), "")

# ---- _reused_text: an own-words answer is shown as the decision --------------------------------

text = plan._reused_text(["h1", "h2"], {"h1": dict(own, reason="read as: keep sqlite"), "h2": dict(picked, id="h2")})
h.test_result("_reused_text: an own-words answer is the decision, quoted, with its reading",
              '  The person answered in their own words (this is the decision): "%s"' % WORDS in text
              and "Reading: read as: keep sqlite" in text and "ask again only to doubt them" in text, text)
h.test_result("_reused_text: an option-chosen answer keeps the do-not-ask block",
              "Question h2 (already answered earlier; do not ask it again)" in text and "Chosen option: b" in text
              and "Chosen option: (not recorded)" not in text, text)

heal._sleep, runner._sleep = _REAL_SLEEPS
h.summarize_and_exit()
