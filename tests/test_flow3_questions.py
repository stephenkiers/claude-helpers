#!/usr/bin/env python3
"""Tests for scripts/flow3/questions.py. No real model is called: the fake claude binary answers."""

import _test_harness  # noqa: F401  (isolates direct runs)

import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, List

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

from scripts.flow3 import context, principles, questions, record, repoconfig, schemas, voice  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


_COUNTER = [0]


def write_config(repo_root, text):
    """Write the config both in-repo and to the outside file (trust settings only count outside)."""
    (repo_root / ".claude" / "flow.yaml").write_text(text)
    ext = repoconfig.external_config_file(repo_root)
    ext.parent.mkdir(parents=True, exist_ok=True)
    ext.write_text(text)


def make_ctx(with_principles=True, title="Questions ticket", trust="normal"):
    """A sandbox repo (bare origin + clone), a local-provider issue, a flow, and its Ctx."""
    _COUNTER[0] += 1
    issue = _COUNTER[0]
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    text = "provider: local\ncheck: {full: 'true'}\nquestions: {trust: %s}\n" % trust
    files = {".claude/flow.yaml": text, "README.md": "hi\n"}
    if with_principles:
        files["docs/principles.md"] = (
            "# Goal\nA small tool.\n\n## P-x: Reuse\nStatement: Reuse the helper.\nSpirit: One place to fix.\n"
            "Revisit if: The helper does not fit.\n")
    seeded_repo(TMP, origin, clone, files)
    write_config(clone, text)  # the in-repo copy is unchanged; this also writes the outside file
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# %s\n\n\nThe first real line of the body.\nMore.\n" % title)
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, title, clone)
    return context.build(flow)


def script(calls, default=None):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    doc = {"calls": calls}
    if default is not None:
        doc["default"] = default
    SCRIPT.write_text(json.dumps(doc))


def invocations(role=None):
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if role is None or r["role"] == role]


def q(qid, kind="architecture", rec="a", **extra):
    doc = {"id": qid, "question": "Question %s?" % qid, "context": "While editing src/mod.py the step hit %s." % qid,
           "options": [{"id": "a", "label": "Option A", "consequence": "A changes the module"},
                       {"id": "b", "label": "Option B", "consequence": "B adds a file"}],
           "recommended": rec, "kind": kind, "reversible": True, "themes": ["reuse"]}
    doc.update(extra)
    return doc


def verdict(qid, outcome, pid="", option="", reason="because"):
    return {"results": [{"question_id": qid, "outcome": outcome, "principle_id": pid, "option_id": option, "reason": reason}]}


def decision_rows(ctx):
    return principles.read_decisions(ctx.repo)


h = Harness("Flow v3 questions")

# ---- resolver order (PLAN section 12, "Questions") --------------------------------------------

# A fact question is answered by the scout and never reaches the human.
ctx = make_ctx()
script([{"role": "fact_scout", "label": "f1", "output": {"answers": [
    {"question_id": "f1", "found": True, "option_id": "b", "answer": "B", "quote": "provider: local", "evidence": ".claude/flow.yaml line 1", "source": "repo"}]}}])
auto, human = questions.resolve(ctx, "plan", [q("f1", "fact")])
a = auto.get("f1")
h.test_result("fact question is answered by the scout", a is not None and a.source == "fact" and a.option_id == "b"
              and a.text == "Option B" and "provider: local" in a.reason and human == [], repr(auto))
h.test_result("fact answer: no batch, no resolver call, read-only tools, cwd is the repo",
              questions.open_batch(ctx.flow) is None and not (ctx.flow.path / "questions.json").exists()
              and invocations("resolver") == []
              and invocations("fact_scout")[0]["argv"][invocations("fact_scout")[0]["argv"].index("--tools") + 1] == "Read,Grep,Glob"
              and os.path.realpath(invocations("fact_scout")[0]["cwd"]) == os.path.realpath(str(ctx.repo_root)))
rows = decision_rows(ctx)
h.test_result("auto answer: decision file, decisions.jsonl row and journal line",
              (ctx.flow.path / "decisions" / "f1.json").exists() and len(rows) == 1 and rows[0]["source"] == "fact"
              and rows[0]["id"] == "f1" and rows[0]["answer"] == "b" and rows[0]["overruled"] is False
              and rows[0]["themes"] == ["reuse"] and rows[0]["flow"] == ctx.flow.name and rows[0]["issue"] == ctx.issue
              and (ctx.flow.path / "journal.md").read_text().count("Question f1") == 1)
why = record.why(ctx.flow, "f1")
h.test_result("record.why works for an auto answer", "Decided by: fact" in why and "provider: local" in why, why)

# ... even when the scout cannot decide.
ctx = make_ctx()
script([{"role": "fact_scout", "label": "f2", "output": {"answers": [{"question_id": "f2", "found": False}]}}])
auto, human = questions.resolve(ctx, "plan", [q("f2", "fact", rec="b")])
a = auto.get("f2")
h.test_result("fact the scout cannot decide goes to the human as a card, never assumed", a is None
              and [str(x.get("id")) for x in human] == ["f2"])

# A worktree, when it exists, is the scout's cwd.
# A repo answer whose quote is nowhere in the repo is the scout's word alone: the fact is not settled.
ctx = make_ctx()
script([{"role": "fact_scout", "label": "f1x", "output": {"answers": [
    {"question_id": "f1x", "found": True, "option_id": "b", "answer": "B", "quote": "text the repo does not hold",
     "evidence": "README.md line 1", "source": "repo"}]}}])
auto, human = questions.resolve(ctx, "plan", [q("f1x", "fact")])
h.test_result("a repo answer with a quote the repo does not hold is not settled as a fact",
              "f1x" not in auto or auto["f1x"].source != "fact", repr((auto, human)))
ctx = make_ctx()
script([{"role": "fact_scout", "label": "f1y", "output": {"answers": [
    {"question_id": "f1y", "found": True, "option_id": "b", "answer": "B", "source": "repo"}]}}])
auto, human = questions.resolve(ctx, "plan", [q("f1y", "fact")])
h.test_result("a repo answer with no quote and no evidence is not settled as a fact",
              "f1y" not in auto or auto["f1y"].source != "fact", repr((auto, human)))
ctx = make_ctx()
wt = TMP / "a-worktree"
wt.mkdir()
ctx.flow.set("worktree", str(wt))
(wt / "notes.txt").write_text("the worktree note\n")
script([{"role": "fact_scout", "output": {"answers": [{"question_id": "f3", "found": True, "answer": "free text",
                                                      "quote": "the worktree note", "source": "repo"}]}}])
auto, _ = questions.resolve(ctx, "plan", [q("f3", "fact")])
h.test_result("fact scout runs in the worktree; free-text finding", os.path.realpath(invocations("fact_scout")[0]["cwd"]) == os.path.realpath(str(wt))
              and auto["f3"].option_id == "" and auto["f3"].text == "free text" and auto["f3"].source == "fact")

# A detail with a deciding principle is answered principle:<id>.
ctx = make_ctx()
script([{"role": "resolver", "label": "d1", "output": verdict("d1", "decides", "P-x", "b", "the helper exists")}])
auto, human = questions.resolve(ctx, "plan", [q("d1", "detail", rec="a")])
a = auto.get("d1")
h.test_result("detail with a deciding principle is answered by it", a is not None and a.source == "principle"
              and a.principle_id == "P-x" and a.option_id == "b" and "Reuse the helper." in a.reason and human == [])
h.test_result("principle answer row source is principle:<id>", decision_rows(ctx)[0]["source"] == "principle:P-x"
              and "principle P-x" in (ctx.flow.path / "journal.md").read_text())
h.test_result("the resolver was given the principle text and the question",
              "Reuse the helper." in invocations("resolver")[0]["prompt"] and "Question d1?" in invocations("resolver")[0]["prompt"])

# A detail with no principle is assumed = recommended.
ctx = make_ctx()
script([{"role": "resolver", "label": "d2", "output": verdict("d2", "none")}])
auto, human = questions.resolve(ctx, "plan", [q("d2", "detail", rec="b")])
h.test_result("detail with no deciding principle is assumed = recommended", auto["d2"].source == "assumed"
              and auto["d2"].option_id == "b" and human == [])

# An unknown principle id is treated as none.
ctx = make_ctx()
script([{"role": "resolver", "label": "d3", "output": verdict("d3", "decides", "P-ghost", "b")}])
auto, human = questions.resolve(ctx, "plan", [q("d3", "detail", rec="a")])
h.test_result("a verdict naming an unknown principle is ignored", auto["d3"].source == "assumed" and auto["d3"].option_id == "a")

# Architecture/behaviour with "none" go to the human.
ctx = make_ctx()
script([], default={"output": verdict("x", "none")})
script([{"role": "resolver", "label": "a1", "output": verdict("a1", "none")},
        {"role": "resolver", "label": "b1", "output": verdict("b1", "none")}])
auto, human = questions.resolve(ctx, "plan", [q("a1", "architecture"), q("b1", "behaviour")])
h.test_result("architecture and behaviour with no principle go to the human",
              auto == {} and [c["id"] for c in human] == ["a1", "b1"] and all(c["status"] == "open" for c in human)
              and decision_rows(ctx) == [])

# Architecture with a directly deciding principle is answered by it.
ctx = make_ctx()
script([{"role": "resolver", "label": "a2", "output": verdict("a2", "decides", "P-x", "a")}])
auto, human = questions.resolve(ctx, "plan", [q("a2", "architecture")])
h.test_result("architecture with a directly deciding principle is answered by it",
              auto["a2"].source == "principle" and auto["a2"].principle_id == "P-x" and human == [])

# A "revisit" verdict goes to the human with the principle shown.
ctx = make_ctx()
script([{"role": "resolver", "label": "r1", "output": verdict("r1", "revisit", "P-x", "", "the helper does not fit here")}])
auto, human = questions.resolve(ctx, "plan", [q("r1", "behaviour")])
card = human[0]
h.test_result("revisit goes to the human with the principle and why on the card",
              auto == {} and card["revisit"] == {"principle_id": "P-x", "why": "the helper does not fit here"}
              and card["before"]["principles"] == [{"id": "P-x", "title": "Reuse", "statement": "Reuse the helper."}])
batch = questions.open_batch(ctx.flow)
md = (ctx.flow.path / "questions.md").read_text()
h.test_result("revisit shows in the markdown", "P-x" in md and "the helper does not fit here" in md and batch is not None)

# risk and purpose go to the human WITHOUT any resolver call, even when the fake would say "decides".
ctx = make_ctx()
script([], default={"output": verdict("whatever", "decides", "P-x", "a")})
auto, human = questions.resolve(ctx, "plan", [q("k1", "risk", risk="The only test of retries would be deleted."), q("p1", "purpose")])
h.test_result("risk and purpose reach the human with no resolver call",
              auto == {} and [c["id"] for c in human] == ["k1", "p1"] and invocations("resolver") == [] and invocations() == [])

# A question that names a protected path is a risk whatever kind the step gave it: it reaches the human.
ctx = make_ctx()
ctx.flow.set("protected", ["tests/test_spec_thing.py"])
script([], default={"output": verdict("whatever", "decides", "P-x", "a")})
auto, human = questions.resolve(ctx, "fix", [
    q("pp1", "detail", question="The test has to live in tests/test_spec_thing.py, which is protected. How should it be covered?"),
    q("pp2", "detail", context="The spec test tests/test_spec_thing.py expects a helper.")])
h.test_result("a detail naming a protected path becomes a risk for the human, with no resolver call for it",
              [c["id"] for c in human] == ["pp1"] and human[0]["kind"] == "risk" and "tests/test_spec_thing.py" in human[0]["risk"]
              and questions.card_missing(human[0]) == [] and "pp1" not in auto, repr((auto, human)))
h.test_result("a protected path named only in the context does not escalate", "pp2" in auto, repr(auto))

# The driver's own config is always protected, with no entry in the repo's protected list: a question whose
# option says to edit .claude/flow.yaml reaches the human as a risk.
ctx = make_ctx()
script([], default={"output": verdict("whatever", "decides", "P-x", "a")})
cfg_opts = [{"id": "a", "label": "Edit .claude/flow.yaml", "consequence": "Sets the retry limit in .claude/flow.yaml."},
            {"id": "b", "label": "Leave it", "consequence": "Keeps the current limit."}]
auto, human = questions.resolve(ctx, "plan", [q("cf1", "detail", question="Should the retry limit change?", options=cfg_opts)])
h.test_result("a detail whose option edits .claude/flow.yaml becomes a risk for the human, with no resolver call",
              [c["id"] for c in human] == ["cf1"] and human[0]["kind"] == "risk" and ".claude/flow.yaml" in human[0]["risk"]
              and "cf1" not in auto and invocations("resolver") == [], repr((auto, human)))

# #922: the protected check on questions ignores case, like every other protected check.
ctx = make_ctx()
ctx.flow.set("protected", ["tests/test_spec_thing.py"])
script([], default={"output": verdict("whatever", "decides", "P-x", "a")})
auto, human = questions.resolve(ctx, "fix", [
    q("pc922", "detail", question="The test has to live in Tests/Test_Spec_Thing.py, which is protected. How?")])
h.test_result("#922: a detail naming a protected path in another case is a risk for the human",
              [c["id"] for c in human] == ["pc922"] and human[0]["kind"] == "risk" and "pc922" not in auto,
              repr((auto, human)))
ctx = make_ctx()
script([], default={"output": verdict("whatever", "decides", "P-x", "a")})
case_opts = [{"id": "a", "label": "Edit .Claude/Flow.yaml", "consequence": "Sets the retry limit there."},
             {"id": "b", "label": "Leave it", "consequence": "Keeps the current limit."}]
auto, human = questions.resolve(ctx, "plan", [q("cf922", "detail", question="Should the retry limit change?",
                                                options=case_opts)])
h.test_result("#922: an option that edits the driver config named in another case is a risk for the human",
              [c["id"] for c in human] == ["cf922"] and human[0]["kind"] == "risk", repr((auto, human)))

# #816: an option that only cites the principles file, without changing it, is not forced onto a risk card.
ctx = make_ctx()
script([], default={"output": verdict("whatever", "decides", "P-x", "a")})
cite_opts = [{"id": "a", "label": "Name it fetch_all", "consequence": "Option a follows P-x in docs/principles.md."},
             {"id": "b", "label": "Name it load_all", "consequence": "Matches the older helper."}]
auto, human = questions.resolve(ctx, "plan", [q("pc1", "detail", question="Which name for the helper?", options=cite_opts)])
h.test_result("#816: a detail whose option only cites docs/principles.md reaches the resolver, not a risk card",
              "pc1" in auto and human == [] and invocations("resolver") != [], repr((auto, human)))
ctx = make_ctx()
script([], default={"output": verdict("whatever", "decides", "P-x", "a")})
edit_opts = [{"id": "a", "label": "Add a principle", "consequence": "Adds P-y to docs/principles.md."},
             {"id": "b", "label": "Leave it", "consequence": "No new principle."}]
auto, human = questions.resolve(ctx, "plan", [q("pc2", "detail", question="Record the naming rule?", options=edit_opts)])
h.test_result("#816: an option that changes docs/principles.md still goes to the human as a risk",
              [c["id"] for c in human] == ["pc2"] and human[0]["kind"] == "risk" and "pc2" not in auto, repr((auto, human)))

# With no principles at all, no resolver call is made.
ctx = make_ctx(with_principles=False)
script([], default={"output": verdict("whatever", "decides", "P-x", "a")})
auto, human = questions.resolve(ctx, "plan", [q("n1", "detail"), q("n2", "architecture")])
h.test_result("no principles: no resolver call; detail assumed, architecture asked",
              invocations("resolver") == [] and auto["n1"].source == "assumed" and [c["id"] for c in human] == ["n2"])

# Several questions at once: independent calls, all recorded, batch written with the auto answers.
ctx = make_ctx()
script([{"role": "resolver", "label": "m1", "output": verdict("m1", "decides", "P-x", "b")},
        {"role": "resolver", "label": "m2", "output": verdict("m2", "none")},
        {"role": "fact_scout", "label": "m3", "output": {"answers": [{"question_id": "m3", "found": True, "option_id": "a", "answer": "A",
                                                                      "quote": "provider: local", "source": "repo"}]}}])
auto, human = questions.resolve(ctx, "review", [q("m1", "detail"), q("m2", "behaviour"), q("m3", "fact")])
batch = json.loads((ctx.flow.path / "questions.json").read_text())
h.test_result("mixed batch: auto answers returned, human cards listed, batch carries both",
              sorted(auto) == ["m1", "m3"] and [c["id"] for c in human] == ["m2"] and batch["stage"] == "review"
              and batch["status"] == "open" and sorted(batch["auto"]) == ["m1", "m3"] and batch["auto"]["m1"]["principle_id"] == "P-x"
              and [c["id"] for c in batch["cards"]] == ["m2"] and batch["created"]
              and len(decision_rows(ctx)) == 2 and (ctx.flow.path / "questions.md").exists())
h.test_result("resolve with no questions does nothing", questions.resolve(ctx, "plan", []) == ({}, []))

# ---- cards --------------------------------------------------------------------------------------

ctx = make_ctx()
question = q("c1", "behaviour", expert_views=[{"expert": "Ada", "favours": "a", "why": "simpler"},
                                              {"expert": "Bob", "favours": "b", "why": "safer"}])
card = questions.build_card(ctx, "plan", question)
h.test_result("a complete card passes", questions.card_missing(card) == [], repr(questions.card_missing(card)))
h.test_result("card shape", card["ticket"] == {"issue": ctx.issue, "title": "Questions ticket",
                                                "purpose": "The first real line of the body.", "stage": "plan"}
              and card["decision"] == "Question c1?" and card["why"].startswith("While editing")
              and card["recommended"] == "a" and card["status"] == "open" and card["answer"] is None
              and [e["who"] for e in card["experts"]] == ["Ada", "Bob"] and card["reversible"] is True
              and "plan" in card["while_waiting"] and "other tickets continue" in card["while_waiting"], repr(card))
dflt = questions.build_card(ctx, "plan", q("c2"))
h.test_result("a step with no expert views gets one entry from the step itself",
              dflt["experts"] == [{"who": "plan step", "favours": "a", "why": dflt["why"]}])


def broken(mutate):
    c = copy.deepcopy(card)
    mutate(c)
    return questions.card_missing(c)


h.test_result("missing ticket", broken(lambda c: c.pop("ticket")) == ["ticket"] and broken(lambda c: c["ticket"].update(purpose="")) == ["ticket"])
h.test_result("missing decision", broken(lambda c: c.update(decision="")) == ["decision"])
h.test_result("missing why", broken(lambda c: c.update(why=" ")) == ["why"])
h.test_result("missing options (fewer than two)", broken(lambda c: c.update(options=c["options"][:1])) == ["options"])
h.test_result("missing options (an empty consequence)", "options" in broken(lambda c: c["options"][0].update(consequence="")))
h.test_result("missing experts", broken(lambda c: c.update(experts=[])) == ["experts"])
h.test_result("missing recommended", broken(lambda c: c.update(recommended="")) == ["recommended"])
h.test_result("recommended must be one of the option ids", broken(lambda c: c.update(recommended="zzz")) == ["recommended"])
h.test_result("missing while_waiting", broken(lambda c: c.update(while_waiting="")) == ["while_waiting"])
rcard = questions.build_card(ctx, "plan", q("c3", "risk", risk="Retries would be unproven."))
h.test_result("a complete risk card passes", questions.card_missing(rcard) == [])
rc = copy.deepcopy(rcard)
rc["risk"] = ""
h.test_result("risk card without a risk is incomplete", questions.card_missing(rc) == ["risk"])
nr = copy.deepcopy(card)
nr["risk"] = ""
h.test_result("only a risk card needs the risk", questions.card_missing(nr) == [])

# impact: copied by build_card, rendered, never required; older cards fall back to risk, then outcome.
icard = questions.build_card(ctx, "plan", q("c4", impact="IMPACT-TEXT customers see the new price a day sooner"))
h.test_result("build_card copies impact", icard["impact"] == "IMPACT-TEXT customers see the new price a day sooner")
h.test_result("a card without impact is still complete (impact is not required yet)",
              card["impact"] == "" and questions.card_missing(card) == [], repr(questions.card_missing(card)))
both = dict(icard, risk="RISK-TEXT retries would be unproven", outcome="OUTCOME-TEXT the price ships")
h.test_result("card_impact: impact wins over a filled risk and outcome, with no label",
              questions.card_impact(both) == {"text": "IMPACT-TEXT customers see the new price a day sooner",
                                              "source": "impact", "label": ""}, repr(questions.card_impact(both)))
old = copy.deepcopy(rcard)
old.pop("impact", None)
old["outcome"] = "OUTCOME-TEXT"
h.test_result("card_impact: an old card without impact falls back to risk, labelled",
              questions.card_impact(old) == {"text": "Retries would be unproven.", "source": "risk",
                                             "label": "from the risk"}, repr(questions.card_impact(old)))
old["risk"] = " "
h.test_result("card_impact: then to outcome, labelled",
              questions.card_impact(old)["source"] == "outcome" and questions.card_impact(old)["text"] == "OUTCOME-TEXT"
              and questions.card_impact(old)["label"])
old["outcome"] = ""
h.test_result("card_impact: nothing to show gives empty strings",
              questions.card_impact(old) == {"text": "", "source": "", "label": ""})
imd = questions.render_md({"stage": "plan", "status": "open", "cards": [icard]})
h.test_result("render: 'Why it matters' sits after 'Why it has come up' and before the options",
              "**Why it matters:** IMPACT-TEXT" in imd
              and imd.index("Why it has come up") < imd.index("Why it matters") < imd.index("What changes under each option"),
              imd)
h.test_result("render: a card without impact has no 'Why it matters' line",
              "Why it matters" not in questions.render_md({"stage": "plan", "status": "open", "cards": [card]}))
h.test_result("schema: QUESTION accepts a string impact and rejects a non-string one",
              schemas.validate(q("s1", impact="x"), schemas.QUESTION) == []
              and schemas.validate(q("s2", impact=3), schemas.QUESTION) != [])

# repair: called once, fixes the card.
ctx = make_ctx()
bad = q("w1", "behaviour", context="")
seen = []


def fix(items):
    seen.append(copy.deepcopy(items))
    return [q("w1", "behaviour")]


script([{"role": "resolver", "output": verdict("w1", "none")}], default={"output": verdict("w1", "none")})
auto, human = questions.resolve(ctx, "plan", [bad], repair=fix)
h.test_result("repair is called once with the missing parts and fixes the card",
              len(seen) == 1 and seen[0] == [{"id": "w1", "missing": ["why", "experts"]}] and len(human) == 1
              and questions.card_missing(human[0]) == [] and human[0]["why"].startswith("While editing"))

# repair keeps an impact the original had when the restated question leaves it out.
ctx = make_ctx()
script([{"role": "resolver", "output": verdict("w1", "none")}], default={"output": verdict("w1", "none")})
auto, human = questions.resolve(ctx, "plan", [q("w1", "behaviour", context="", impact="IMPACT-KEPT buyers wait a day")],
                                repair=lambda items: [q("w1", "behaviour")])
h.test_result("repair: a restated question without impact keeps the original's impact, and it renders",
              len(human) == 1 and human[0]["impact"] == "IMPACT-KEPT buyers wait a day"
              and "IMPACT-KEPT" in questions.render_md({"stage": "plan", "status": "open", "cards": human}),
              repr(human[0].get("impact") if human else None))

# still missing after repair, or no repair: a stop, and nothing half-recorded.
ctx = make_ctx()
calls = []


def no_fix(items):
    calls.append(items)
    return [q("w2", "behaviour", context="")]


stopped = None
try:
    questions.resolve(ctx, "plan", [q("ok1", "detail"), q("w2", "behaviour", context="")], repair=no_fix)
except FlowStop as exc:
    stopped = exc
h.test_result("a card still incomplete after repair is a runner stop", stopped is not None and stopped.cls == "runner"
              and "question card w2 is missing: why" in stopped.reason and len(calls) == 1)
h.test_result("a refused batch records nothing", decision_rows(ctx) == [] and not (ctx.flow.path / "questions.json").exists())
ctx = make_ctx()
stopped = None
try:
    questions.resolve(ctx, "plan", [q("w3", "behaviour", context="")])
except FlowStop as exc:
    stopped = exc
h.test_result("an incomplete card without repair is the same stop", stopped is not None and stopped.cls == "runner"
              and "question card w3 is missing" in stopped.reason)

# a risk question whose author left out the risk text still reaches the human, with a stated fallback.
ctx = make_ctx()
stopped = None
human = []
try:
    auto, human = questions.resolve(ctx, "implement", [q("nr1", "risk")])
except FlowStop as exc:
    stopped = exc
h.test_result("a risk question without risk text becomes a card, not a stop",
              stopped is None and [c["id"] for c in human] == ["nr1"] and questions.card_missing(human[0]) == []
              and "did not say" in human[0]["risk"] and "While editing src/mod.py" in human[0]["risk"])

# markdown: a risk card leads with the risk; prior decisions on a shared theme show date and reason, nothing pre-selected.
ctx = make_ctx()
principles.append_decision(ctx.repo, {"ts": "2026-02-03T10:00:00+00:00", "flow": "9-old", "issue": 9, "stage": "plan", "id": "old1",
                                      "question": "Earlier?", "kind": "architecture", "themes": ["Reuse"], "options": [],
                                      "answer": "a", "answer_text": "Extend the shared helper", "source": "human",
                                      "reason": "I do not want two copies", "verbatim": "", "overruled": False})
script([{"role": "resolver", "output": verdict("z", "none")}], default={"output": verdict("z", "none")})
auto, human = questions.resolve(ctx, "plan", [q("e1", "architecture"), q("k2", "risk", risk="Deleting the only retry test.")])
by_id = {c["id"]: c for c in human}
h.test_result("prior decisions on a shared theme are on the card", by_id["e1"]["before"]["decisions"] == [
    {"date": "2026-02-03", "issue": 9, "answer_text": "Extend the shared helper", "reason": "I do not want two copies", "source": "human"}],
    repr(by_id["e1"]["before"]))
md = (ctx.flow.path / "questions.md").read_text()
section = md.split("## [k2]")[1].split("## [")[0]
h.test_result("a risk card's markdown starts with the risk", section.startswith(" RISK\n\n**Risk:** Deleting the only retry test.\n"), repr(section[:120]))
e1 = md.split("## [e1]")[1].split("## [")[0]
h.test_result("markdown: what we decided before shows date and reason, context only",
              "2026-02-03" in e1 and "I do not want two copies" in e1 and "Extend the shared helper" in e1
              and "nothing is pre-selected" in e1 and by_id["e1"]["answer"] is None)
order = ["**Ticket:**", "**Decision:**", "**Why it has come up:**", "**What changes under each option:**",
         "**What the experts think:**", "**What we decided before**", "**Recommendation:**"]
idx = [e1.index(s) for s in order]
h.test_result("markdown sections are in the plan's order", idx == sorted(idx))
h.test_result("render_md of a batch with no cards still renders", "Questions waiting" in questions.render_md({"stage": "plan", "cards": [], "auto": {}}))

# ---- replies ------------------------------------------------------------------------------------

def fresh_batch(extra=None):
    c = make_ctx()
    script([{"role": "resolver", "label": "t1", "output": verdict("t1", "none")}, {"role": "resolver", "label": "t2", "output": verdict("t2", "none")}]
           + (extra or []), default={"output": verdict("zz", "none")})
    qs = [q("t1", "architecture"), q("t2", "behaviour"), q("t3", "detail", rec="b")]
    auto, human = questions.resolve(c, "plan", qs)
    assert sorted(auto) == ["t3"] and len(human) == 2
    return c


# The verbatim file is written before the voice call (make the call fail and check the file exists).
ctx = fresh_batch()
script([], default={"mode": "api_error", "status": 404})
reply = "I think the first one should be the second option, and for the other, Option A. Also keep it small."
stopped = None
try:
    questions.apply_reply(ctx, reply)
except FlowStop as exc:
    stopped = exc
saved = sorted((ctx.flow.path / "human").glob("*-reply.md"))
h.test_result("the verbatim reply is saved before anything interprets it", stopped is not None and len(saved) == 1
              and saved[0].read_text() == reply)
h.test_result("a failed interpretation leaves every card open", all(c["status"] == "open" for c in questions.open_batch(ctx.flow)["cards"]))

# The fast path makes zero model calls.
ctx = fresh_batch()
script([], default={"mode": "api_error", "status": 404})
res = questions.apply_reply(ctx, "t1: a\n\nt2=b\n")
batch = questions.open_batch(ctx.flow)
h.test_result("fast path: both answered with no model call", res["answered"] == ["t1", "t2"] and res["still_open"] == []
              and res["complete"] is True and res["directions"] == [] and invocations() == [])
h.test_result("fast path: answers carry source human, empty reason, verbatim path",
              all(c["answer"]["source"] == "human" and c["answer"]["reason"] == "" and c["answer"]["verbatim_path"].startswith("human/")
                  for c in batch["cards"]) and [c["answer"]["option_id"] for c in batch["cards"]] == ["a", "b"])
h.test_result("fast path: decision files and decisions.jsonl rows",
              (ctx.flow.path / "decisions" / "t1.json").exists() and (ctx.flow.path / "decisions" / "t2.json").exists()
              and sorted(r["id"] for r in decision_rows(ctx) if r["source"] == "human") == ["t1", "t2"])
interp = list((ctx.flow.path / "human").glob("*.interpretation.json"))
h.test_result("fast path: an interpretation is saved beside the reply", len(interp) == 1 and json.loads(interp[0].read_text())["fast_path"] is True)

# Not a fast path when an id or option is unknown, or two answers disagree: the model is asked.
ctx = fresh_batch()
spoken = {"answers": [], "directions": [], "unplaced": ["could not tell"]}
script([{"role": "voice", "output": spoken}])
res = questions.apply_reply(ctx, "zzz for the first one")
h.test_result("an unknown option id is not the fast path", len(invocations("voice")) == 1 and res["complete"] is False
              and res["still_open"] == ["t1", "t2"] and "could not tell" in res["summary"])

# A spoken reply covering two cards plus a direction.
ctx = fresh_batch()
spoken = {"answers": [
    {"question_id": "t1", "option_id": "b", "answer": "Option B", "reason_quote": "the second option is cleaner", "confidence": "high"},
    {"question_id": "t2", "option_id": "", "answer": "Do neither; split the ticket", "reason_quote": "it is two jobs", "confidence": "high"}],
    "directions": [{"text": "Stop adding wrappers around everything.", "quote": "stop adding wrappers"}], "unplaced": []}
script([{"role": "voice", "output": spoken}])
res = questions.apply_reply(ctx, "dictated: second option for the first. For the other, neither, split it. And stop adding wrappers.")
batch = questions.open_batch(ctx.flow)
ans = {c["id"]: c["answer"] for c in batch["cards"]}
h.test_result("a spoken reply answers both cards, quoting the human's words",
              res["answered"] == ["t1", "t2"] and res["complete"] is True and ans["t1"]["reason"] == "the second option is cleaner"
              and ans["t2"]["option_id"] == "" and ans["t2"]["text"] == "Do neither; split the ticket" and ans["t2"]["source"] == "human")
h.test_result("the direction is recorded in state and directions_text",
              res["directions"] == ["Stop adding wrappers around everything."]
              and [d["text"] for d in ctx.flow.get("directions")] == ["Stop adding wrappers around everything."]
              and ctx.flow.get("directions")[0]["source"] == "reply"
              and "1. Stop adding wrappers around everything." in voice.directions_text(ctx.flow))
h.test_result("the summary shows the answers, the quote and the direction",
              "the second option is cleaner" in res["summary"] and "Direction noted" in res["summary"])
rows = [r for r in decision_rows(ctx) if r["id"] == "t1"]
h.test_result("a spoken answer's row has the human's words and the verbatim path", rows[0]["reason"] == "the second option is cleaner"
              and rows[0]["verbatim"].startswith("human/") and rows[0]["source"] == "human")
h.test_result("record.why shows the human's words for a spoken answer", "the second option is cleaner" in record.why(ctx.flow, "t1"))
h.test_result("the interpretation is saved beside the reply", len(list((ctx.flow.path / "human").glob("*.interpretation.json"))) == 1)

# A low-confidence item stays open; a second reply closes it.
ctx = fresh_batch()
spoken = {"answers": [
    {"question_id": "t1", "option_id": "a", "answer": "Option A", "reason_quote": "go with A", "confidence": "high"},
    {"question_id": "t2", "option_id": "b", "answer": "Option B", "reason_quote": "", "confidence": "low"}],
    "directions": [], "unplaced": []}
script([{"role": "voice", "output": spoken}])
res = questions.apply_reply(ctx, "Go with A for the first. Hmm, maybe B on the other, not sure.")
h.test_result("a low-confidence item stays open and the reply is not complete", res["answered"] == ["t1"]
              and res["still_open"] == ["t2"] and res["complete"] is False and "Still open: t2" in res["summary"])
raised = False
try:
    questions.take_answers(ctx, "plan")
except RuntimeError:
    raised = True
h.test_result("take_answers with open cards raises", raised and questions.open_batch(ctx.flow) is not None)
res = questions.apply_reply(ctx, "t2: b")
h.test_result("a second reply closes it", res["answered"] == ["t2"] and res["still_open"] == [] and res["complete"] is True)

h.test_result("take_answers for another stage returns nothing and consumes nothing",
              questions.take_answers(ctx, "review") == {} and questions.open_batch(ctx.flow) is not None)
got = questions.take_answers(ctx, "plan")
h.test_result("take_answers returns auto and human answers", sorted(got) == ["t1", "t2", "t3"]
              and got["t3"].source == "assumed" and got["t3"].option_id == "b" and got["t1"].source == "human"
              and got["t1"].reason == "go with A" and got["t2"].option_id == "b")
h.test_result("take_answers consumes the batch", questions.open_batch(ctx.flow) is None
              and json.loads((ctx.flow.path / "questions.json").read_text())["status"] == "consumed"
              and questions.take_answers(ctx, "plan") == {})

text = questions.answers_for_prompt(got)
h.test_result("answers_for_prompt names id, option, who and why",
              "Question t1" in text and "Chosen option: a" in text and "Decided by: human" in text and "go with A" in text
              and "Decided by: assumed" in text and "Question t3" in text, text)
h.test_result("answers_for_prompt on nothing", questions.answers_for_prompt({}) == "")

# No open batch at all: the reply is still saved first, then refused.
ctx = make_ctx()
raised = False
try:
    questions.apply_reply(ctx, "hello")
except RuntimeError:
    raised = True
h.test_result("a reply with no open batch is refused after being saved", raised and len(list((ctx.flow.path / "human").glob("*-reply.md"))) == 1)

# ---- only a question a person alone can answer becomes a card (#570) ---------------------------

OWNER = {"unit": "u3", "files": ["src/mod.py"], "other_files": ["src/other.py"], "unit_ids": ["u1", "u3", "u7"]}
OWNERSHIP_OPTIONS = [
    {"id": "a", "label": "Leave src/other.py to its owner", "consequence": "u7 makes the edit later."},
    {"id": "b", "label": "Add src/other.py to this unit's file list", "consequence": "u3 edits both files now."}]


def driver_verdict(qid, driver_kind, reason="it is about how the work is split"):
    return {"results": [{"question_id": qid, "outcome": "none", "principle_id": "", "option_id": "",
                         "reason": reason, "who": "driver", "driver_kind": driver_kind}]}


# An ownership question from a unit's worker: the resolver says it is the driver's, so no card.
ctx = make_ctx(with_principles=False)
script([{"role": "resolver", "label": "o1", "output": driver_verdict("o1", "ownership")}])
auto, human = questions.resolve(ctx, "implement", [q("o1", "architecture")], owner=OWNER)
a = auto.get("o1")
h.test_result("ownership question from a unit is settled by the driver without a card",
              a is not None and a.source == "driver" and a.option_id == "" and "elsewhere" in a.text
              and human == [] and questions.open_batch(ctx.flow) is None
              and not (ctx.flow.path / "questions.json").exists(), repr(auto))
h.test_result("the settlement is journalled and recorded as the driver's",
              "the driver (not a question for a person)" in (ctx.flow.path / "journal.md").read_text()
              and decision_rows(ctx)[0]["source"] == "driver")
h.test_result("the resolver was asked who should answer, with no principles to go on",
              len(invocations("resolver")) == 1 and "no written principles" in invocations("resolver")[0]["prompt"])

# An option the driver cannot honour marks a bookkeeping question: settled with no model call at all.
ctx = make_ctx(with_principles=False)
script([])
auto, human = questions.resolve(ctx, "implement", [q("o2", "architecture", options=OWNERSHIP_OPTIONS)], owner=OWNER)
h.test_result("a question offering an option the driver cannot carry out is settled, not shown",
              auto["o2"].source == "driver" and "Option b" in auto["o2"].reason and human == []
              and invocations() == [] and questions.open_batch(ctx.flow) is None, repr(auto))

# Ordering and tooling get their own rule; a checkable fact goes to the scout.
ctx = make_ctx(with_principles=False)
script([{"role": "resolver", "label": "o3", "output": driver_verdict("o3", "tooling")},
        {"role": "resolver", "label": "o4", "output": driver_verdict("o4", "fact")},
        {"role": "fact_scout", "label": "o4", "output": {"answers": [
            {"question_id": "o4", "found": True, "option_id": "b", "answer": "B", "quote": "provider: local", "evidence": ".claude/flow.yaml line 1", "source": "repo"}]}}])
auto, human = questions.resolve(ctx, "implement", [q("o3", "behaviour"), q("o4", "behaviour")], owner=OWNER)
h.test_result("a tooling question gets the tooling rule; a checkable fact goes to the scout",
              auto["o3"].source == "driver" and "cannot run commands" in auto["o3"].text
              and auto["o4"].source == "fact" and auto["o4"].option_id == "b" and human == [], repr(auto))

# A real product question from a unit still reaches the person, with driver words explained.
ctx = make_ctx(with_principles=False)
script([{"role": "resolver", "label": "o5", "output": verdict("o5", "none")}])
auto, human = questions.resolve(ctx, "implement", [
    q("o5", "behaviour", question="Should unit u7 keep the old error text?")], owner=OWNER)
md = (ctx.flow.path / "questions.md").read_text()
h.test_result("a human question from a unit is still a card", auto == {} and [c["id"] for c in human] == ["o5"])
h.test_result("a card that uses the word unit says what a unit is",
              human[0]["glossary"].startswith(questions.GLOSSARY) and "**Terms:**" in md and "one slice of this ticket" in md,
              human[0].get("glossary", ""))

# Without an owner nothing changes: a plan question with no principles makes no resolver call.
ctx = make_ctx(with_principles=False)
script([])
auto, human = questions.resolve(ctx, "plan", [q("o6", "architecture")])
h.test_result("no owner and no principles: no resolver call, the card has no glossary",
              invocations() == [] and [c["id"] for c in human] == ["o6"] and human[0]["glossary"] == "")

# A detail from a unit is not worth a model call: it is assumed as before.
ctx = make_ctx(with_principles=False)
script([])
auto, human = questions.resolve(ctx, "implement", [q("o7", "detail", rec="b")], owner=OWNER)
h.test_result("a detail from a unit is assumed with no resolver call",
              auto["o7"].source == "assumed" and auto["o7"].option_id == "b" and invocations() == [])

# A risk card is never settled by the driver. One with an option the driver cannot carry out is
# rejected before it reaches the inbox.
RISK = "The spec test for mod would no longer be protected."
h.test_result("unhonourable names the options that ask to change how the work is split",
              questions.unhonourable({"options": OWNERSHIP_OPTIONS}, OWNER) == ["b"]
              and questions.unhonourable({"options": [
                  {"id": "x", "label": "Run the migration by hand", "consequence": "You run it manually."},
                  {"id": "y", "label": "Reorder the units", "consequence": "u7 goes first."},
                  {"id": "z", "label": "Keep the old name", "consequence": "Callers are unchanged."}]}, OWNER) == ["x", "y"]
              and questions.unhonourable({"options": q("n")["options"]}, OWNER) == []
              and questions.unhonourable({"options": OWNERSHIP_OPTIONS}) == [])  # no owner: never checked
ctx = make_ctx(with_principles=False)
script([])
stop = None
try:
    questions.resolve(ctx, "implement", [q("k1", "risk", risk=RISK, options=OWNERSHIP_OPTIONS)], owner=OWNER)
except FlowStop as exc:
    stop = exc
h.test_result("a card with an option the driver cannot honour is rejected before the inbox",
              stop is not None and stop.cls == "runner" and "an option the driver cannot carry out (b)" in stop.reason
              and questions.open_batch(ctx.flow) is None and not (ctx.flow.path / "questions.json").exists()
              and invocations("resolver") == [], str(stop))

# ... unless the step that asked can restate it with options the driver can carry out.
ctx = make_ctx(with_principles=False)
script([])
asked = []


def restate(incomplete):
    asked.extend(incomplete)
    return [q("k2", "risk", risk=RISK)]


auto, human = questions.resolve(ctx, "implement", [q("k2", "risk", risk=RISK, options=OWNERSHIP_OPTIONS)],
                                repair=restate, owner=OWNER)
h.test_result("the asking step gets one chance to restate the card with options that can be carried out",
              len(asked) == 1 and "cannot carry out" in asked[0]["missing"][0]
              and [c["id"] for c in human] == ["k2"] and questions.unhonourable(human[0]) == [])

# ---- F2, F3, F5: Driver settlement requires owner gate and valid driver_kind ----

# F2: Driver answer should NOT apply to plan questions without an owner
ctx_plan_no_owner = make_ctx(with_principles=False)
script([{"role": "resolver", "label": "plan_q", "output": driver_verdict("plan_q", "ownership")}])
auto, human = questions.resolve(ctx_plan_no_owner, "plan", [q("plan_q", "architecture")], owner=None)
h.test_result("F2: driver verdict on plan question without owner does not settle (goes to human)",
              auto == {} and [c["id"] for c in human] == ["plan_q"],
              f"auto={auto}, human_ids={[c['id'] for c in human]}")

# F5: Missing driver_kind should fail closed to 'human' (no settlement)
ctx_no_kind = make_ctx(with_principles=False)
script([{"role": "resolver", "label": "no_kind", "output": {"results": [
    {"question_id": "no_kind", "outcome": "none", "principle_id": "", "option_id": "",
     "reason": "test missing kind", "who": "driver"}  # Missing driver_kind
]}}])
auto, human = questions.resolve(ctx_no_kind, "implement", [q("no_kind", "architecture")], owner=OWNER)
h.test_result("F5: missing driver_kind defaults to human (not settled by driver)",
              auto == {} and [c["id"] for c in human] == ["no_kind"],
              f"auto={auto}, human_ids={[c['id'] for c in human]}")

# F5: Driver kinds must match vocabulary
h.test_result("F5: driver_kind vocabulary matches DRIVER_KINDS",
              all(kind in schemas.DRIVER_KINDS for kind in ["ownership", "ordering", "tooling", "fact"]),
              f"DRIVER_KINDS: {schemas.DRIVER_KINDS}")

# F3: _REORGANISE vocabulary - ownership questions should use driver's vocabulary, not product words
ctx_vocab = make_ctx(with_principles=False)
script([{"role": "resolver", "label": "own_vocab", "output": driver_verdict("own_vocab", "ownership")}])
auto, human = questions.resolve(ctx_vocab, "implement", [q("own_vocab", "architecture")], owner=OWNER)
# When driver settles an ownership question, it should be settled, not passed to human
settled = auto.get("own_vocab") is not None and auto["own_vocab"].source == "driver"
h.test_result("F3: ownership questions settled by driver are not marked for human review",
              settled and human == [],
              f"settled={settled}, human={human}")

# ---- low trust (the default): judgment questions always reach the human as cards ---------------

ctx_low = make_ctx(trust="low")
script([{"role": "resolver", "label": "l1", "output": verdict("l1", "decides", "P-x", "b", "reuse fits")}])
auto, human = questions.resolve(ctx_low, "plan", [q("l1", "architecture")])
card = human[0] if human else {}
md = (ctx_low.flow.path / "questions.md").read_text()
h.test_result("low trust: a deciding principle becomes a card, not an answer, and is shown",
              auto == {} and [c["id"] for c in human] == ["l1"]
              and [p["id"] for p in card["before"]["principles"]] == ["P-x"]
              and card["principle_pick"]["option_id"] == "b" and decision_rows(ctx_low) == []
              and "Principle P-x points to option `b`: reuse fits" in md and "What we decided before" in md,
              repr((auto, md)))

ctx_low = make_ctx(trust="low")
script([{"role": "resolver", "label": "l2", "output": verdict("l2", "none")}])
auto, human = questions.resolve(ctx_low, "plan", [q("l2", "detail", rec="b")])
h.test_result("low trust: a detail with no principle is a card with the step's recommendation",
              auto == {} and [c["id"] for c in human] == ["l2"] and human[0]["recommended"] == "b"
              and "**Recommendation:** `b`" in (ctx_low.flow.path / "questions.md").read_text(), repr((auto, human)))

ctx_low = make_ctx(with_principles=False, trust="low")
script([])
auto, human = questions.resolve(ctx_low, "plan", [q("l2b", "detail")])
h.test_result("low trust: a detail with no principles at all is a card too",
              auto == {} and [c["id"] for c in human] == ["l2b"], repr((auto, human)))

ctx_low = make_ctx(trust="low")
script([{"role": "fact_scout", "label": "l3", "output": {"answers": [
    {"question_id": "l3", "found": True, "option_id": "a", "answer": "A", "quote": "provider: local", "evidence": ".claude/flow.yaml", "source": "repo"}]}}])
auto, human = questions.resolve(ctx_low, "plan", [q("l3", "fact")])
h.test_result("low trust: a fact is checked by a scout and never asked",
              auto["l3"].source == "fact" and human == [] and invocations("resolver") == [], repr((auto, human)))

ctx_low = make_ctx(trust="low")
script([{"role": "resolver", "label": "l4", "output": driver_verdict("l4", "ownership")}])
auto, human = questions.resolve(ctx_low, "implement", [q("l4", "architecture")], owner=OWNER)
h.test_result("low trust: the driver's own bookkeeping is still settled without a card",
              auto["l4"].source == "driver" and human == [], repr((auto, human)))

ctx_low = make_ctx(trust="low")
script([])
auto, human = questions.resolve(ctx_low, "plan", [q("l5", "risk", risk="Data could be lost."),
                                                  q("l6", "purpose")])
h.test_result("low trust: risk and purpose go to the human",
              auto == {} and sorted(c["id"] for c in human) == ["l5", "l6"] and invocations("resolver") == [],
              repr((auto, human)))

ctx_norm = make_ctx(trust="normal")
script([{"role": "resolver", "label": "n1", "output": verdict("n1", "decides", "P-x", "b", "reuse fits")}])
auto, human = questions.resolve(ctx_norm, "plan", [q("n1", "architecture")])
h.test_result("normal trust: a deciding principle still answers", auto["n1"].source == "principle" and human == [],
              repr((auto, human)))
ctx_norm = make_ctx(trust="normal")
script([{"role": "resolver", "label": "n2", "output": verdict("n2", "none")}])
auto, human = questions.resolve(ctx_norm, "plan", [q("n2", "detail")])
h.test_result("normal trust: a detail with no principle takes the recommendation",
              auto["n2"].source == "assumed" and human == [], repr((auto, human)))
# -- round 2 (spec-blind author): F5 a worker's detail question at trust low gets a repair path
ctx_wl = make_ctx(trust="low")
seen_wl = []


def fix_wl(items):
    seen_wl.append(copy.deepcopy(items))
    return [q("wd1", "detail")]


script([{"role": "resolver", "output": verdict("wd1", "none")}], default={"output": verdict("wd1", "none")})
err_wl = None
auto_wl, human_wl = {}, []
try:
    auto_wl, human_wl = questions.resolve(ctx_wl, "implement", [q("wd1", "detail", context="")], repair=fix_wl)
except Exception as exc:  # noqa: BLE001 - recorded and asserted below
    err_wl = exc
h.test_result("F5: at trust low an incomplete worker detail question is repaired, not a runner stop",
              err_wl is None and len(seen_wl) == 1 and len(human_wl) == 1 and questions.card_missing(human_wl[0]) == [],
              "err=%r repairs=%d" % (err_wl, len(seen_wl)))


# ---- rebuttal-round cards: _panel_missing relied_on checks, _render_card, _round_summary ----

def panel_card(**over):
    c = {"panel": True, "outcome": "The helper is reused.", "open_point": "Whether the helper grows.",
         "options": [{"id": "a", "label": "A", "consequence": "x"}, {"id": "b", "label": "B", "consequence": "y"}],
         "reasoning": {"why_this": "Ada's argument decided it.", "would_change_if": "the helper grows",
                       "dissent": "Bob still thinks B is safer.",
                       "relied_on": [{"expert": "Ada", "part": "argument", "option": "a"},
                                     {"expert": "Bob", "part": "criticism", "option": "a"}]},
         "experts": [{"who": "Ada", "favours": "a", "why": "simpler", "stance": "hold",
                      "criticisms": [{"option": "b", "problem": "adds a file"}], "reply": "B is not safer."},
                     {"who": "Bob", "favours": "b", "why": "safer", "stance": "hold",
                      "criticisms": [{"option": "a", "problem": "couples modules"}]}]}
    c.update(over)
    return c


def panel_mut(mutate):
    c = panel_card()
    mutate(c)
    return questions._panel_missing(c)


h.test_result("a complete rebuttal card has nothing missing", questions._panel_missing(panel_card()) == [],
              repr(questions._panel_missing(panel_card())))
h.test_result("relied_on naming an option not on the card is missing",
              "relied_on" in panel_mut(lambda c: c["reasoning"]["relied_on"][0].update(option="zz")))
h.test_result("relied_on naming an unknown expert is missing",
              "relied_on" in panel_mut(lambda c: c["reasoning"]["relied_on"][0].update(expert="Zed")))
h.test_result("relied_on citing an argument with an empty why is missing",
              "relied_on" in panel_mut(lambda c: c["experts"][0].update(why="")))
h.test_result("relied_on citing a criticism the expert did not make is missing",
              "relied_on" in panel_mut(lambda c: c["experts"][1].update(criticisms=[])))
h.test_result("relied_on citing a criticism with an empty problem is missing",
              "relied_on" in panel_mut(lambda c: c["experts"][1]["criticisms"][0].update(problem=" ")))


def cite_reply(c, with_reply):
    c["reasoning"]["relied_on"][0] = {"expert": "Ada", "part": "reply", "option": ""}
    if not with_reply:
        c["experts"][0].pop("reply")


h.test_result("relied_on citing a reply that is not there is missing",
              "relied_on" in panel_mut(lambda c: cite_reply(c, False)))
h.test_result("relied_on citing a reply that is there is accepted",
              "relied_on" not in panel_mut(lambda c: cite_reply(c, True)))
h.test_result("relied_on with no citation at all is missing",
              "relied_on" in panel_mut(lambda c: c["reasoning"].update(relied_on=[])))

# _render_card: an absent expert gets its own line, with or without a stated reason.
TICKET = {"issue": 5, "title": "T", "purpose": "P", "stage": "plan"}
absent_card = {"id": "p1", "kind": "architecture", "ticket": TICKET, "decision": "D?", "why": "W",
               "options": [{"id": "a", "label": "A", "consequence": "x"}, {"id": "b", "label": "B", "consequence": "y"}],
               "reversible": True, "panel": True, "before": {}, "recommended": "a", "while_waiting": "ww",
               "experts": [{"who": "Ada", "favours": "a", "why": "simpler", "stance": "absent", "absent_reason": "call"},
                           {"who": "Bob", "favours": "b", "why": "safer", "stance": "absent"}]}
text = "\n".join(questions._render_card(absent_card))
h.test_result("an absent expert with a reason gets the reason on its line",
              "- Ada favours `a` (did not answer the rebuttal round): simpler" in text
              and "Did not answer the rebuttal round (its call failed, so no reply was received), so no criticisms are recorded" in text
              and "(call)" not in text, text)
h.test_result("an absent expert with no reason gets the plain absent line",
              "Did not answer the rebuttal round, so no criticisms are recorded; the earlier view stands." in text, text)
h.test_result("a card where nobody answered says so in the summary line",
              "No rebuttal answers were recorded for this question" in text, text)

# _round_summary: the no-answers message, and the moved/held/absent ordering.
h.test_result("_round_summary with only absent experts gives the no-answers message",
              questions._round_summary([{"who": "Ada", "stance": "absent"}]).startswith("No rebuttal answers were recorded"))
h.test_result("_round_summary lists moved, then held, then absent",
              questions._round_summary([{"who": "Ada", "favours": "a", "stance": "hold"},
                                        {"who": "Bob", "favours": "b", "was": "a", "stance": "moved"},
                                        {"who": "Cy", "stance": "absent"}])
              == "After one rebuttal round: Bob moved from `a` to `b`; Ada holds `a`; Cy did not answer the round.")

# ---- F13: _decide must_ask early return when must_ask=True with recommendation -----------
# Test that _decide returns early without auto-deciding when must_ask=True and there's a recommendation
ctx = make_ctx()
q_with_must_ask = q("f13_q", "architecture", rec="a", must_ask=True)
# When must_ask=True, even if recommended, _decide should not auto-decide
script([{"role": "resolver", "label": "f13_q", "output": verdict("f13_q", "decides", "P-x", "a", "reuse wins")}])
auto, human = questions.resolve(ctx, "plan", [q_with_must_ask])
h.test_result("F13: must_ask=True with recommendation does not auto-decide",
              auto.get("f13_q") is None and any(c.get("id") == "f13_q" for c in human),
              repr((auto, [c.get("id") for c in human])))

# ---- F3: strip_driver_fields helper test -----------------------------------------
# Test the strip_driver_fields function that removes driver-owned fields from cards
# The strip helper should be used consistently on _take, repair, and _audit_items paths
strip_driver_fields = questions.strip_driver_fields

# Create a test card with driver-owned fields that should be stripped
test_card = {
    "id": "test",
    "decision": "Test decision",
    "must_ask": True,
    "panel": False,
    "options": [{"id": "a", "label": "Option A"}],
    "other_field": "should_remain"
}

stripped = strip_driver_fields(test_card)
h.test_result("F3: strip_driver_fields removes must_ask field",
              "must_ask" not in stripped and "decision" in stripped,
              repr(stripped))
h.test_result("F3: strip_driver_fields preserves non-driver fields",
              stripped.get("other_field") == "should_remain",
              repr(stripped))

# ---- F10: Empty revise handling test --------------------------------------------------
# Test that strip_driver_fields also handles the panel field correctly
test_card_with_panel = {
    "id": "test_panel",
    "decision": "Test with panel",
    "panel": True,  # Driver-owned field
    "must_ask": False,
    "open_point": "test"  # Non-driver field
}
stripped_panel = strip_driver_fields(test_card_with_panel)
h.test_result("F10: strip_driver_fields also removes panel field if present",
              "panel" not in stripped_panel and "open_point" in stripped_panel,
              repr(stripped_panel))

# ---- stance conversion: stance_views, live_views, panel_mismatch and the stance card block (#684) ----
SQ = {"id": "q1", "question": "Which?", "context": "ctx", "recommended": "a",
      "options": [{"id": "a", "label": "Option A", "consequence": "x"}, {"id": "b", "label": "Option B", "consequence": "y"}]}
SEATS = ["Nick", "Tara", "Contrarian Carl"]
sv = questions.stance_views(
    SQ,
    {"Nick": {"stances": [{"question_id": "q1", "favours": "a", "why": "Nick says a",
                           "criticisms": [{"option": "b", "problem": "NICK-CRIT b adds a file"}]}]},
     "Contrarian Carl": {"stances": [{"question_id": "q2", "favours": "a", "why": "other question", "criticisms": []}]}},
    {"Tara": "call"}, SEATS)
h.test_result("stance_views: one view per seat, in seat order",
              [v.get("expert") for v in sv] == SEATS, repr(sv))
h.test_result("stance_views: an answering expert keeps favours, origin and criticisms",
              sv[0].get("favours") == "a" and sv[0].get("origin") == "stance"
              and "NICK-CRIT" in json.dumps(sv[0].get("criticisms")) and sv[0].get("stance") not in ("absent", "no_stance"), repr(sv[0]))
h.test_result("stance_views: a failed expert is no_stance with its code and no favours",
              sv[1].get("stance") == "no_stance" and sv[1].get("absent_reason") == "call" and sv[1].get("favours") == ""
              and sv[1].get("origin") == "stance", repr(sv[1]))
h.test_result("stance_views: an expert who answered only another question is no_stance as no-positions",
              sv[2].get("stance") == "no_stance" and sv[2].get("absent_reason") == "no-positions"
              and sv[2].get("favours") == "", repr(sv[2]))
h.test_result("stance_views: an absent view carries a non-empty driver-written why",
              all(str(v.get("why") or "").strip() for v in sv), repr([v.get("why") for v in sv]))
sv_bad = questions.stance_views(
    SQ, {"Nick": {"stances": [{"question_id": "q1", "favours": "zzz", "why": "RAW-WHY", "criticisms": []}]}}, {}, ["Nick"])
h.test_result("stance_views: a favours that names no option becomes no_stance no-positions, never kept as raw text",
              len(sv_bad) == 1 and sv_bad[0].get("stance") == "no_stance" and sv_bad[0].get("absent_reason") == "no-positions"
              and sv_bad[0].get("favours") == "" and "zzz" not in json.dumps(sv_bad), repr(sv_bad))
sv_model = questions.stance_views(
    SQ, {"Nick": {"stances": [{"question_id": "q1", "favours": "a", "why": "w", "criticisms": [],
                               "stance": "absent", "panel": True}]}}, {}, ["Nick"])
h.test_result("stance_views: a model-supplied stance or panel is never copied",
              sv_model[0].get("stance") not in ("absent", "no_stance") and "panel" not in sv_model[0], repr(sv_model))
sv_nh = questions.stance_views(
    SQ, {"Nick": {"stances": [{"question_id": "q1", "favours": "b", "why": "w", "criticisms": [],
                               "needs_human": {"reason": "budget call"}}]}}, {}, ["Nick"])
h.test_result("stance_views: needs_human becomes the reason text on the view",
              sv_nh[0].get("needs_human") == "budget call", repr(sv_nh))
sv_name = questions.stance_views(
    SQ, {"north star nick": {"stances": [{"question_id": "q1", "favours": "a", "why": "w", "criticisms": []}]}},
    {}, ["North Star Nick"])
h.test_result("stance_views: names match through normalise_name", sv_name[0].get("favours") == "a", repr(sv_name))

h.test_result("live_views drops every absent view",
              [v["expert"] for v in questions.live_views({"expert_views": sv})] == ["Nick"])
h.test_result("live_views of a question with no views is empty", questions.live_views({"expert_views": []}) == [])


def mm(favs, rec="a"):
    return questions.panel_mismatch({"recommended": rec, "expert_views": [
        {"expert": "E%d" % i, "favours": f, "why": "w"} if f else
        {"expert": "E%d" % i, "favours": "", "why": "w", "stance": "absent", "absent_reason": "call"}
        for i, f in enumerate(favs)]})


h.test_result("panel_mismatch names the live favoured ids once each",
              mm(["b", "b"]) == "The panel favours `b`; the recommendation is `a`.", repr(mm(["b", "b"])))
h.test_result("panel_mismatch lists several favoured ids in first-seen order",
              mm(["c", "b", "c"]) == "The panel favours `c`, `b`; the recommendation is `a`.", repr(mm(["c", "b", "c"])))
h.test_result("panel_mismatch is None when a live view favours the recommendation", mm(["a", "b"]) is None, repr(mm(["a", "b"])))
h.test_result("panel_mismatch is None with one live view on the recommendation", mm(["a"]) is None)
h.test_result("panel_mismatch is None with no live views", mm([None, None]) is None and mm([]) is None)
h.test_result("panel_mismatch ignores absent views when judging", mm([None, "b"]) is not None)

sv_card = questions.stance_views(
    SQ, {"Nick": {"stances": [{"question_id": "q1", "favours": "b", "why": "Nick prefers b", "criticisms": [],
                               "needs_human": {"reason": "budget call"}}]}},
    {"Tara": "call"}, SEATS)
stance_q = q("q1", "architecture", expert_views=sv_card)
stance_ctx = make_ctx()
stance_card = questions.build_card(stance_ctx, "plan", stance_q)
stance_md = questions.render_md({"stage": "plan", "cards": [stance_card], "auto": {}})
h.test_result("stance card: a card carrying an absent stance view is complete, so no repair is paid for",
              questions.card_missing(stance_card) == [], repr(questions.card_missing(stance_card)))
h.test_result("stance card: the block opens with how many experts answered",
              "**Stances:** 1 of 3 experts answered." in stance_md, stance_md)
h.test_result("stance card: a failed expert gets its own no-stance line",
              "- Tara gave no stance (its call failed, so no reply was received)." in stance_md, stance_md)
h.test_result("stance card: needs_human shows as a line asking for a human decision",
              "  - Asks for a human decision: budget call" in stance_md, stance_md)
h.test_result("stance card: a panel against the recommendation is shown even though panel is not set",
              "**Panel vs recommendation:** The panel favours `b`; the recommendation is `a`." in stance_md
              and not stance_card.get("panel"), stance_md)
plain_card = questions.build_card(stance_ctx, "plan", q("q2", "architecture", expert_views=[
    {"expert": "Nick", "favours": "a", "why": "Nick plain"}]))
plain_md = questions.render_md({"stage": "plan", "cards": [plain_card], "auto": {}})
h.test_result("a card with no stance views shows no Stances line",
              "**Stances:**" not in plain_md and "Panel vs recommendation" not in plain_md, plain_md)
h.test_result("stance_views output never makes a card_missing-fail on a no_stance view's why",
              any(v.get("stance") == "no_stance" for v in sv_card)
              and all(str(v.get("why") or "").strip() for v in sv_card if v.get("stance") == "no_stance"))

# ---- stance_views drops a blank reason and criticisms that name no other option (#684 round 3) ----
dropped_sv: list = []
sv_chk = questions.stance_views(
    SQ,
    {"Nick": {"stances": [{"question_id": "q1", "favours": "a", "why": "   ", "criticisms": []}]},
     "Tara": {"stances": [{"question_id": "q1", "favours": "a", "why": "Tara says a",
                           "criticisms": [{"option": "a", "problem": "SELF-CRIT"},
                                          {"option": "zzz", "problem": "GHOST-CRIT"},
                                          {"option": "Option B", "problem": "REAL-CRIT"}]}]}},
    {}, SEATS, dropped_sv)
by_sv = {v["expert"]: v for v in sv_chk}
h.test_result("stance_views: a stance with a whitespace-only why is no_stance (no positions), not a live view",
              by_sv["Nick"].get("stance") == "no_stance" and by_sv["Nick"].get("absent_reason") == questions.ABSENT_NO_POSITIONS
              and by_sv["Nick"].get("why", "").strip() != "", repr(by_sv["Nick"]))
h.test_result("stance_views: a criticism of the favoured option and of a non-existent option are dropped",
              by_sv["Tara"]["criticisms"] == [{"option": "b", "problem": "REAL-CRIT"}], repr(by_sv["Tara"]))
h.test_result("stance_views: every dropped stance and criticism is described",
              len(dropped_sv) == 3 and any("Nick" in d for d in dropped_sv)
              and any("favoured" in d for d in dropped_sv) and any("not an option" in d for d in dropped_sv),
              repr(dropped_sv))

# ---- #684 follow-ups: no_stance is separate from absent; re-attaching stance views ----
h.test_result("live_views: a rebuttal-absent view with a standing favours is live; a no_stance view is not",
              [v["expert"] for v in questions.live_views({"expert_views": [
                  {"expert": "A", "favours": "a", "why": "w", "stance": "absent", "origin": "stance"},
                  {"expert": "B", "favours": "", "why": "w", "stance": "no_stance", "absent_reason": "call"},
                  {"expert": "C", "favours": "", "why": "w", "stance": "absent"}]})] == ["A"])
ra_q = {"id": "q", "options": [{"id": "a", "label": "A", "consequence": "x"}, {"id": "c", "label": "C", "consequence": "y"}],
        "expert_views": [{"expert": "Model", "favours": "a", "why": "MODEL"}]}
ra_stance = [{"expert": "N", "favours": "a", "why": "wn", "origin": "stance",
              "criticisms": [{"option": "a", "problem": "OWN"}, {"option": "c", "problem": "KEEP"}]},
             {"expert": "R", "favours": "b", "why": "wr", "origin": "stance"},
             {"expert": "T", "favours": "", "why": "absent", "stance": "no_stance", "absent_reason": "call"}]
ra_drop: list = []
ra = questions.reattach_stance_views(ra_q, ra_stance, ra_drop)
ra_by = {v["expert"]: v for v in ra["expert_views"]}
h.test_result("reattach_stance_views: the model's views are replaced, one per stance expert, in order",
              [v["expert"] for v in ra["expert_views"]] == ["N", "R", "T"] and "MODEL" not in json.dumps(ra), repr(ra))
h.test_result("reattach_stance_views: a favours the card no longer offers becomes no_stance, and is noted",
              ra_by["R"].get("stance") == "no_stance" and not ra_by["R"].get("favours")
              and any("R" in d for d in ra_drop), repr((ra_by["R"], ra_drop)))
h.test_result("reattach_stance_views: criticisms are re-filtered against the card's options",
              "KEEP" in json.dumps(ra_by["N"]) and "OWN" not in json.dumps(ra_by["N"]), repr(ra_by["N"]))
h.test_result("reattach_stance_views: a no_stance view is carried as is",
              ra_by["T"].get("stance") == "no_stance" and ra_by["T"].get("absent_reason") == "call", repr(ra_by["T"]))

# r1-4: a repaired card with only fix and leave. A hold view whose only criticism names a removed option must come
# back absent, not as a hold with no criticisms (which card_missing would reject).
rp_card = {"id": "rp", "panel": True, "options": [{"id": "fix", "label": "Fix", "consequence": "x"},
                                                  {"id": "leave", "label": "Leave", "consequence": "y"}],
           "expert_views": [{"expert": "Ann", "favours": "fix", "why": "w", "stance": "hold",
                             "criticisms": [{"option": "old", "problem": "GONE"}], "origin": "stance"}]}
rp_stance = [{"expert": "Ann", "favours": "fix", "why": "w", "origin": "stance"}]
rp_drop: list = []
rp_out = questions.reattach_stance_views(rp_card, rp_stance, rp_drop)
rp_view = rp_out["expert_views"][0]
h.test_result("reattach_stance_views: a hold view left with no criticism on the card comes back absent",
              rp_view.get("stance") == "absent" and rp_view.get("absent_reason") == questions.ABSENT_NO_POSITIONS
              and rp_view.get("favours") == "fix" and rp_view.get("why") == "w" and rp_view.get("criticisms") == []
              and rp_view.get("origin") == "stance", repr(rp_view))
h.test_result("reattach_stance_views: the rebuilt card no longer reports missing criticisms",
              "criticisms" not in questions.card_missing(rp_out), repr(questions.card_missing(rp_out)))
h.test_result("reattach_stance_views: the dropped criticism and the lost criticisms are journaled",
              any("none left on the card's options" in d for d in rp_drop), repr(rp_drop))

# r1-21: a review card where every expert withdrew has no live view. It must not say "No expert disagreed".
wd_card = {"id": "wd", "kind": "architecture", "ticket": TICKET, "decision": "D?", "why": "W", "stage": "review",
           "options": [{"id": "a", "label": "A", "consequence": "x"}, {"id": "b", "label": "B", "consequence": "y"}],
           "reversible": True, "panel": True, "before": {}, "recommended": "a", "while_waiting": "ww",
           "outcome": "Go with A",
           "reasoning": {"why_this": "because", "relied_on": [], "would_change_if": "never"},
           "expert_views": [{"expert": "Ada", "favours": "", "why": "w", "stance": "no_stance",
                             "absent_reason": "withdrawn", "was": "a", "origin": "stance"}],
           "experts": [{"who": "Ada", "favours": "", "why": "w", "stance": "no_stance"}]}
wd_text = "\n".join(questions._render_card(wd_card))
h.test_result("review card with every expert withdrawn: 'No expert disagreed' is absent",
              "No expert disagreed" not in wd_text, wd_text)
h.test_result("review card with every expert withdrawn: the no-backer dissent line is present",
              "- Remaining dissent: none recorded; no expert backs any option after the round." in wd_text, wd_text)

# ---- Consensus tests (#693) ----

def stance_views_of(*picks):
    """Stance-pass views (origin "stance") for Alice, Contrarian Carl and Bob, favouring `picks` in that order."""
    return [{"expert": n, "favours": f, "why": "because", "criticisms": [], "origin": "stance"}
            for n, f in zip(("Alice", "Contrarian Carl", "Bob"), picks)]


# The marker tests below assert a shown marker, so the 1-in-8 hold-out is pinned off for them; the hold-out has its
# own tests at the end of this file, which restore the real function.
from scripts.flow3 import consensus  # noqa: E402
_REAL_HELD_OUT = consensus.held_out
consensus.held_out = lambda flow_name, question_id: False

# Test 22: With panel_stances off, resolver is identical to before this change
ctx22 = make_ctx(title="Consensus test 22", with_principles=False)
# Modify the config to ensure panel_stances is off (default)
write_config(ctx22.repo_root, "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal}\n")
script([])  # Empty script, all human
auto22, human22 = questions.resolve(ctx22, "plan", [q("q22", "architecture")])
rows22_no_stances = principles.read_decisions(ctx22.repo)
h.test_result("Test 22: With panel_stances off, resolved questions don't have consensus_eval or consensus keys in rows",
              any(c.get("id") == "q22" for c in human22) or "q22" in auto22,  # Question goes somewhere
              "Should have a resolved outcome")
h.test_result("Test 22: No consensus keys in rows when panel_stances is off",
              not any("consensus_pick" in row for row in rows22_no_stances if row.get("id") == "q22"),
              str(rows22_no_stances))

# Test 23: With stances on and show mode, eligible card with agreement renders marker, stays asked
ctx23 = make_ctx(title="Consensus test 23", with_principles=False)
write_config(ctx23.repo_root,
    "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, panel_stances: true, consensus: show}\n")
# Set up stances that agree on option 'a'
script([
    {"role": "resolver", "label": "resolve-q23", "output": {
        "batch": [{"question_id": "q23", "outcome": "open"}],
        "expert_views": [
            {"expert": "Alice", "favours": "a", "why": "good", "criticisms": []},
            {"expert": "Contrarian Carl", "favours": "a", "why": "solid", "criticisms": []},
            {"expert": "Bob", "favours": "a", "why": "best", "criticisms": []},
        ]
    }}
])
auto23, human23 = questions.resolve(ctx23, "plan", [q("q23", "architecture", expert_views=stance_views_of("a", "a", "a"))])
h.test_result("Test 23: With consensus show, card is still asked (not auto-answered)",
              any(card.get("id") == "q23" for card in human23), "Card should be in human questions")
card23 = next((card for card in human23 if card.get("id") == "q23"), {})
h.test_result("Test 23: Consensus evaluation sets consensus_eval and consensus keys in card",
              (card23.get("consensus_eval") or {}).get("pick") == "a"
              and (card23.get("consensus") or {}).get("option") == "a" and "q23" not in auto23, repr(card23))

# Test 25: Every eligible card's decision row carries consensus_pick and consensus_voters
ctx25 = make_ctx(title="Consensus test 25", with_principles=False)
write_config(ctx25.repo_root,
    "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, panel_stances: true, consensus: show}\n")
script([
    {"role": "resolver", "label": "resolve-q25", "output": {
        "batch": [{"question_id": "q25", "outcome": "open"}],
        "expert_views": [
            {"expert": "Alice", "favours": "a", "why": "good", "criticisms": []},
            {"expert": "Contrarian Carl", "favours": "b", "why": "solid", "criticisms": []},
            {"expert": "Bob", "favours": "a", "why": "best", "criticisms": []},
        ]
    }}
])
auto25, human25 = questions.resolve(ctx25, "plan", [q("q25", "architecture", expert_views=stance_views_of("a", "b", "a"))])
questions.apply_reply(ctx25, "q25: a\n")
rows25 = principles.read_decisions(ctx25.repo)
h.test_result("Test 25: Every eligible card's row carries consensus_pick and consensus_voters",
              any(row.get("id") == "q25" and "consensus_pick" in row and "consensus_voters" in row
                  for row in rows25),
              str(rows25))

# Test 27: Review question with agreement shows marker but card is still asked (no apply in review)
ctx27 = make_ctx(title="Consensus test 27", with_principles=False)
write_config(ctx27.repo_root,
    "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, panel_stances: true, consensus: apply}\n")
script([
    {"role": "resolver", "label": "resolve-q27-review", "output": {
        "batch": [{"question_id": "q27", "outcome": "open"}],
        "expert_views": [
            {"expert": "Alice", "favours": "a", "why": "good", "criticisms": []},
            {"expert": "Contrarian Carl", "favours": "a", "why": "solid", "criticisms": []},
            {"expert": "Bob", "favours": "a", "why": "best", "criticisms": []},
        ]
    }}
])
auto27, human27 = questions.resolve(ctx27, "review", [q("q27", "architecture", expert_views=stance_views_of("a", "a", "a"))])
h.test_result("Test 27: Review question with agreement is still carded, not auto-answered",
              any(card.get("id") == "q27" for card in human27) and "q27" not in auto27,
              "Review card should stay asked even with consensus apply")
card27 = next((card for card in human27 if card.get("id") == "q27"), {})
h.test_result("Test 27: the review card carries the consensus marker",
              (card27.get("consensus") or {}).get("option") == "a", repr(card27))


def agree_script(qid):
    script([{"role": "resolver", "label": "resolve-%s" % qid, "output": {
        "batch": [{"question_id": qid, "outcome": "open"}],
        "expert_views": [{"expert": n, "favours": "a", "why": "w", "criticisms": []}
                         for n in ("Alice", "Contrarian Carl", "Bob")]}}])


def consensus_ctx(title, mode):
    c = make_ctx(title=title, with_principles=False)
    write_config(c.repo_root,
        "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, panel_stances: true, consensus: %s}\n"
        % mode)
    return context.build(c.flow)


# Test 28: a shown marker is recorded on the decision row as consensus_shown true
ctx28 = consensus_ctx("Consensus test 28", "show")
agree_script("q28")
_, human28 = questions.resolve(ctx28, "plan", [q("q28", "architecture", expert_views=stance_views_of("a", "a", "a"))])
card28 = next((c for c in human28 if c.get("id") == "q28"), {})
questions.apply_reply(ctx28, "q28: a\n")
row28 = next((r for r in principles.read_decisions(ctx28.repo) if r.get("id") == "q28"), {})
h.test_result("Test 28: a shown marker sets consensus_eval.shown and the row's consensus_shown",
              (card28.get("consensus_eval") or {}).get("shown") is True and row28.get("consensus_shown") is True,
              "%r / %r" % (card28, row28))
h.test_result("Test 28: the card's consensus entry carries seated", "seated" in (card28.get("consensus") or {}),
              repr(card28))

# Test 29: a held-out agreement shows no marker, is still logged, and its row says consensus_shown false
consensus.held_out = lambda flow_name, question_id: True
ctx29 = consensus_ctx("Consensus test 29", "show")
agree_script("q29")
_, human29 = questions.resolve(ctx29, "plan", [q("q29", "architecture", expert_views=stance_views_of("a", "a", "a"))])
card29 = next((c for c in human29 if c.get("id") == "q29"), {})
questions.apply_reply(ctx29, "q29: a\n")
row29 = next((r for r in principles.read_decisions(ctx29.repo) if r.get("id") == "q29"), {})
h.test_result("Test 29: a held-out agreement has no marker on the card",
              "consensus" not in card29 and (card29.get("consensus_eval") or {}).get("pick") == "a", repr(card29))
h.test_result("Test 29: the held-out row records the pick with consensus_shown false",
              row29.get("consensus_pick") == "a" and row29.get("consensus_shown") is False, repr(row29))
consensus.held_out = lambda flow_name, question_id: False

# Test 30: apply answers a plan question; after the human overrules it, a re-plan shows the card and never re-applies
ctx30 = consensus_ctx("Consensus test 30", "apply")
agree_script("q30")
auto30, human30 = questions.resolve(ctx30, "plan",
                                    [q("q30", "architecture", expert_views=stance_views_of("a", "a", "a"))])
h.test_result("Test 30: apply answers the agreed plan question with source consensus",
              "q30" in auto30 and auto30["q30"].source == "consensus" and not any(c.get("id") == "q30" for c in human30),
              "%r / %r" % (auto30, human30))
principles.mark_overruled(ctx30.repo, ctx30.flow.name, "q30", "b", "the panel missed the migration cost")
agree_script("q30")
auto30b, human30b = questions.resolve(ctx30, "plan",
                                      [q("q30", "architecture", expert_views=stance_views_of("a", "a", "a"))])
card30b = next((c for c in human30b if c.get("id") == "q30"), {})
h.test_result("Test 30: after an overrule the re-plan cards the question instead of re-applying the panel's pick",
              "q30" not in auto30b and bool(card30b), "%r / %r" % (auto30b, human30b))
h.test_result("Test 30: the re-asked card shows the marker and records that the panel was overruled",
              (card30b.get("consensus") or {}).get("option") == "a"
              and (card30b.get("consensus_eval") or {}).get("overruled") is True, repr(card30b))

# Test 31: when the decision log cannot be read, overruled_ids says so, and apply fails closed and shows the card
from scripts.flow3 import panel_decided  # noqa: E402
_real_read = principles.read_decisions


def _broken_read(repo):
    raise OSError("disk gone")


principles.read_decisions = _broken_read
try:
    ids31, note31 = panel_decided.overruled_ids("any/repo", "1-flow")
finally:
    principles.read_decisions = _real_read
h.test_result("Test 31: overruled_ids turns an OSError into an empty set and a visible note",
              ids31 == set() and "could not be read" in note31 and "disk gone" in note31, "%r %r" % (ids31, note31))
ctx31 = consensus_ctx("Consensus test 31", "apply")
agree_script("q31")
_real_overruled = panel_decided.overruled_ids
panel_decided.overruled_ids = lambda repo, flow_name: (set(), "the decision log could not be read: disk gone")
try:
    auto31, human31 = questions.resolve(ctx31, "plan",
                                        [q("q31", "architecture", expert_views=stance_views_of("a", "a", "a"))])
finally:
    panel_decided.overruled_ids = _real_overruled
h.test_result("Test 31: an unreadable decision log means the agreement is shown, not applied",
              "q31" not in auto31 and any(c.get("id") == "q31" for c in human31), "%r / %r" % (auto31, human31))
journal31 = (ctx31.flow.path / "journal.md").read_text()
h.test_result("Test 31: at plan under apply the journal says the agreements were shown, not applied",
              "agreements were shown, not applied" in journal31, journal31)

# Test 32: the hold-out is deterministic and close to 1 in HOLD_OUT_EVERY
consensus.held_out = _REAL_HELD_OUT
picks32 = [consensus.held_out("12-some-flow", "q%d" % i) for i in range(1600)]
h.test_result("Test 32: held_out gives the same answer for the same flow and question",
              all(consensus.held_out("12-some-flow", "q%d" % i) == picks32[i] for i in range(1600)), "")
h.test_result("Test 32: held_out withholds roughly 1 in %d" % consensus.HOLD_OUT_EVERY,
              120 <= sum(picks32) <= 280, str(sum(picks32)))

# ---- same-flow reuse (#1118) ------------------------------------------------------------------
from scripts.flow3 import flow_rulings, mergegate  # noqa: E402
from scripts.flow3.types import Answer  # noqa: E402

ctx_r = make_ctx(with_principles=False, title="Reuse ticket")
record.write_decision(ctx_r.flow, {"id": "r0-1", "decision": "Fix the retry loop?", "kind": "behaviour",
                                   "options": q("x")["options"]}, Answer("r0-1", "b", "Option B", "human"), "review")
record.write_decision(ctx_r.flow, {"id": "r0-9", "decision": "Assumed one", "kind": "detail",
                                   "options": q("x")["options"]}, Answer("r0-9", "a", "Option A", "assumed"), "review")
rul = flow_rulings.rulings_of(ctx_r.flow)
h.test_result("reuse: only the human's answers are rulings, with their finding ids",
              [r["id"] for r in rul] == ["r0-1"] and rul[0]["findings"] == ["r0-1"] and rul[0]["answer"] == "b", repr(rul))
script([])
auto_r, human_r = questions.resolve(ctx_r, "review", [q("r1-1", "behaviour", repeat_of="r0-1", must_ask=True)])
a_r = auto_r.get("r1-1")
h.test_result("reuse: a repeat of an answered finding gets that answer, source reused, and parks no card",
              a_r is not None and a_r.source == "reused" and a_r.ruling_id == "r0-1" and a_r.option_id == "b"
              and human_r == [] and questions.open_batch(ctx_r.flow) is None and invocations("epic_matcher") == [],
              "%r / %r" % (auto_r, human_r))
ev_r = [e for e in ctx_r.flow.events() if e.get("kind") == "answer_reused"]
h.test_result("reuse: one answer_reused event naming the earlier question",
              len(ev_r) == 1 and ev_r[0].get("ruling") == "r0-1" and ev_r[0].get("match") == "rule", repr(ev_r))
gate_r = "\n".join(mergegate._decisions(ctx_r))
h.test_result("reuse: the merge gate lists the reused answer and the question it came from",
              "[r1-1]" in gate_r and "your earlier answer in this flow (r0-1)" in gate_r, gate_r)
script([])
auto_k, human_k = questions.resolve(ctx_r, "review", [q("r1-2", "risk", repeat_of="r0-1", risk="It can lose data.")])
h.test_result("reuse: a risk card with a matching earlier answer is still parked",
              "r1-2" not in auto_k and [c.get("id") for c in human_k] == ["r1-2"], "%r / %r" % (auto_k, human_k))
(ctx_r.flow.path / "questions.json").unlink()  # clear the risk card's batch before the next resolve
script([{"role": "epic_matcher", "label": "r1-3", "output": {"ruling_id": "r0-1", "option_id": "b",
                                                              "confidence": "high", "reason": "Same retry loop."}}])
auto_m, human_m = questions.resolve(ctx_r, "review", [q("r1-3", "behaviour")])
a_m = auto_m.get("r1-3")
h.test_result("reuse: with no rule match the matcher may apply an earlier answer in this flow",
              a_m is not None and a_m.source == "reused" and a_m.ruling_id == "r0-1" and human_m == []
              and len(invocations("epic_matcher")) == 1, "%r / %r" % (auto_m, human_m))
script([{"role": "epic_matcher", "label": "r1-4", "output": {"ruling_id": "r0-1", "option_id": "b",
                                                              "confidence": "high", "reason": "Same retry loop."}}])
auto_n, human_n = questions.resolve(ctx_r, "review", [q("r1-4", "behaviour", must_ask=True)])
h.test_result("reuse: a must_ask card without a rule match is never settled by the matcher",
              "r1-4" not in auto_n and [c.get("id") for c in human_n] == ["r1-4"]
              and invocations("epic_matcher") == [], "%r / %r" % (auto_n, human_n))

# ---- the human's answers a fix unit needs (#1553) ----
ctx_v = make_ctx(with_principles=False, title="Relevant answers")
_about = {"findings": ["r0-1"], "files": ["src/a.py"]}


def _decided(qid: str, option: str = "b", source: Any = "human", **card: Any) -> None:
    record.write_decision(ctx_v.flow, {"id": qid, "decision": "Decide %s?" % qid, "kind": "risk",
                                       "options": q("x")["options"], **card},
                          Answer(qid, option, "Option " + option.upper(), source), "fix")


def _relevant(ids: List[str], files: List[str]) -> List[Any]:
    return [(r["id"], r["answer"]) for r in flow_rulings.relevant(ctx_v.flow, ctx_v.repo, ids, files)]


_decided("w1", about=_about)
_decided("old")  # a card stored before cards said what they were about
_decided("r0-1")
for _src in ("principle", "driver", "assumed", "fact"):
    _decided("w-" + _src, source=_src, about=_about)
_decided("w2", about=_about)
_decided("merged", "split", about=_about)
h.test_result("#1553: a unit gets the human's answers on its findings, newest first, and nobody else's",
              _relevant(["r0-1"], []) == [("w2", "b"), ("r0-1", "b"), ("w1", "b")], repr(_relevant(["r0-1"], [])))
h.test_result("#1553: a shared file is enough, and an unrelated unit gets nothing",
              _relevant(["r0-7"], ["src/a.py"]) == [("w2", "b"), ("w1", "b")]
              and _relevant(["r0-7"], ["src/z.py"]) == [], repr(_relevant(["r0-7"], ["src/a.py"])))
h.test_result("#1553: a worker's question about a finding is not the ruling on the finding",
              (flow_rulings.by_finding(flow_rulings.rulings_of(ctx_v.flow), "r0-1") or {}).get("id") == "r0-1")
principles.mark_overruled(ctx_v.repo, ctx_v.flow.name, "w1", "a", "First thought.")
principles.mark_overruled(ctx_v.repo, ctx_v.flow.name, "w1", "b", "Second thought.")
principles.mark_overruled(ctx_v.repo, ctx_v.flow.name, "w1", "a", "It broke.")
principles.mark_overruled(ctx_v.repo, ctx_v.flow.name, "w-driver", "a", "My call.")
_rows_v = {r["id"]: r for r in flow_rulings.relevant(ctx_v.flow, ctx_v.repo, ["r0-1"], [])}
h.test_result("#1553: an overruled answer is there once, in its latest form, and an overruled driver answer is the human's",
              _rows_v["w1"]["answer"] == "a" and _rows_v["w1"]["reason"] == "It broke."
              and _rows_v["w1"]["answer_text"] == "Option A"
              and _rows_v["w-driver"]["answer"] == "a" and _relevant(["r0-1"], [])[0][0] == "w-driver", repr(_rows_v))
_decided("q-w2", "a", about=_about, asked_again={"id": "w2"})
h.test_result("#1553: the answer to a question asked again replaces the earlier one",
              ("q-w2", "a") in _relevant(["r0-1"], []) and "w2" not in dict(_relevant(["r0-1"], [])),
              repr(_relevant(["r0-1"], [])))

# Low stakes (#1118): a question the asking step marked low_stakes is settled with its recommendation, no card.
ctx_l = make_ctx(with_principles=False)
script([])
_BASIS = ['project rule P-4: "Keep one helper."']
auto_l, human_l = questions.resolve(ctx_l, "review", [q("l1", "architecture", rec="b", low_stakes="low severity, in a.py, which this ticket changes",
                                                        basis_verified=_BASIS)])
a_l = auto_l.get("l1")
h.test_result("low stakes: settled by the driver with the recommended option and no card, its reason the basis",
              a_l is not None and a_l.source == "driver" and a_l.option_id == "b" and human_l == []
              and a_l.settled == "low_stakes" and a_l.basis == tuple(_BASIS) and a_l.reason == _BASIS[0]
              and questions.open_batch(ctx_l.flow) is None,
              "%r / %r" % (auto_l, human_l))
h.test_result("low stakes: the journal names the driver and the merge gate overrule",
              "low stakes; overrule it at the merge gate" in (ctx_l.flow.path / "journal.md").read_text())
_row_l = [r for r in decision_rows(ctx_l) if r.get("id") == "l1"]
h.test_result("#1117: the decision row records how it was settled and the basis",
              len(_row_l) == 1 and _row_l[0].get("settled") == "low_stakes" and _row_l[0].get("basis") == _BASIS,
              repr(_row_l))
_gate_l = "\n".join(mergegate._decisions(ctx_l))
h.test_result("#1117: the merge gate lists a stakes-settled answer with its basis",
              "[l1]" in _gate_l and "settled without you (low stakes)" in _gate_l and _BASIS[0] in _gate_l
              and "overrule" in _gate_l, _gate_l)
ctx_nb = make_ctx(with_principles=False)
script([])
auto_nb, human_nb = questions.resolve(ctx_nb, "review", [
    q("n1", "architecture", rec="b", low_stakes="low severity, in a.py"),
    q("n2", "architecture", rec="b", low_stakes="low severity, in a.py", basis_verified=[]),
    q("n3", "architecture", rec="b", low_stakes="low severity, in a.py", basis_verified=_BASIS, no_low_stakes=True)])
h.test_result("#1117: an eligible question with no verified basis, an empty basis or a no_low_stakes mark is asked",
              auto_nb == {} and [c.get("id") for c in human_nb] == ["n1", "n2", "n3"], "%r / %r" % (auto_nb, human_nb))
ctx_mg = make_ctx(with_principles=False)
script([])
_covers = [{"id": "m-1", "title": "one"}, {"id": "m-2", "title": "two"}]
auto_mg, human_mg = questions.resolve(ctx_mg, "review", [
    q("m-1", "architecture", rec="b", covers=_covers, low_stakes="low severity, in a.py", basis_verified=_BASIS * 2)])
h.test_result("#1117 F4: a merged all-low card with a verified basis for its members is settled",
              "m-1" in auto_mg and auto_mg["m-1"].settled == "low_stakes" and human_mg == [],
              "%r / %r" % (auto_mg, human_mg))
ctx_f22 = make_ctx(with_principles=False)
record.write_decision(ctx_f22.flow, {"id": "s0-1", "decision": "Fix the loop?", "kind": "behaviour", "severity": "low",
                                     "options": q("x")["options"]}, Answer("s0-1", "b", "Option B", "human"), "review")
script([])
auto_up, human_up = questions.resolve(ctx_f22, "review", [q("s1-1", "behaviour", repeat_of="s0-1", must_ask=True,
                                                           severity="high")])
h.test_result("#1117 F22: a repeat that is now more severe than the answered finding is asked again",
              auto_up == {} and [c.get("id") for c in human_up] == ["s1-1"]
              and "now more severe" in (ctx_f22.flow.path / "journal.md").read_text(), "%r / %r" % (auto_up, human_up))
(ctx_f22.flow.path / "questions.json").unlink()
script([])
auto_dn, human_dn = questions.resolve(ctx_f22, "review", [q("s1-2", "behaviour", repeat_of="s0-1", must_ask=True,
                                                           severity="nit")])
h.test_result("#1117 F22: a repeat no more severe than the answered finding still reuses the answer",
              "s1-2" in auto_dn and auto_dn["s1-2"].source == "reused" and human_dn == [], "%r / %r" % (auto_dn, human_dn))
for kind in ("risk", "purpose"):
    ctx_k = make_ctx(with_principles=False)
    script([])
    auto_k2, human_k2 = questions.resolve(ctx_k, "review", [q("l2", kind, low_stakes="low severity, in a.py", risk="It can lose data.")])
    h.test_result("low stakes: a %s question is still asked" % kind,
                  "l2" not in auto_k2 and [c.get("id") for c in human_k2] == ["l2"], "%r / %r" % (auto_k2, human_k2))
# #1232: a line "card: words" closes that card with the words kept verbatim, no model call.
ctx = fresh_batch()
script([])
res = questions.apply_reply(ctx, "t1: Forbid exactly the five, and add a note\nsaying why.")
batch = questions.open_batch(ctx.flow)
ans = {c["id"]: c.get("answer") for c in batch["cards"]}
h.test_result("#1232 a free-text line answers its card verbatim, with no voice call",
              res["answered"] == ["t1"] and res["still_open"] == ["t2"] and not invocations("voice")
              and "saying why" in json.dumps(ans["t1"]), "%r / %r" % (res, ans))

# #1232: option picks and free text in one reply.
ctx = fresh_batch()
script([])
res = questions.apply_reply(ctx, "t1: a\nt2: Neither; split it in two.")
h.test_result("#1232 a pick and a free-text answer in one reply both land",
              res["answered"] == ["t1", "t2"] and res["complete"] is True and not invocations("voice"), "%r" % (res,))

# #1359: feedback puts the card again with what changed; the card stays open under the same id.
ctx = fresh_batch()
new_q = q("t1", "architecture", rec="b")
script([{"role": "reposer", "output": {"question": new_q, "what_changed": "Now recommends B, since the feedback showed A breaks CI."}}])
res = questions.apply_reply(ctx, "t1: feedback: option A breaks CI, rethink")
batch = questions.open_batch(ctx.flow)
card = [c for c in batch["cards"] if c["id"] == "t1"][0]
h.test_result("#1359 feedback re-poses the card: same id, still open, what changed recorded",
              res.get("reposed") == ["t1"] and "t1" in res["still_open"] and card["status"] == "open"
              and card["recommended"] == "b" and "breaks CI" in card["what_changed"]
              and len(card["feedback_rounds"]) == 1 and "Put again" in res["summary"], "%r / %r" % (res, card))

# Words with no option are checked first: ones that do not settle the card put it again instead of answering it.
ctx = fresh_batch()
script([{"role": "reply_triage", "output": {"proceed": False}},
        {"role": "reposer", "output": {"question": q("t1", "architecture", rec="b"), "what_changed": "Now B."}}])
res = questions.apply_reply(ctx, "t1: would the first one break CI?")
h.test_result("typed words that ask something back re-pose the card and answer nothing",
              res["answered"] == [] and res.get("reposed") == ["t1"] and "t1" in res["still_open"]
              and len(invocations("reply_triage")) == 1, "%r" % (res,))

ctx = fresh_batch()
script([{"role": "reply_triage", "mode": "api_error", "status": 404}])
try:
    questions.apply_reply(ctx, "t1: use the first way")
    stopped = False
except FlowStop:
    stopped = True
h.test_result("a failed reply check stops the flow and answers nothing",
              stopped and all(c["status"] == "open" for c in questions.open_batch(ctx.flow)["cards"]), "")

# #1359: a failed re-pose keeps the card unchanged and keeps the words.
ctx = fresh_batch()
script([{"role": "reposer", "mode": "api_error", "status": 404}])
res = questions.apply_reply(ctx, "t1: feedback: please look again")
h.test_result("#1359 a failed re-pose leaves the card open and says so",
              res.get("reposed") == [] and "t1" in res["still_open"] and "could not be put again" in res["summary"], "%r" % (res,))


def typed_rows(c):
    """The telemetry rows as (card, entry, text, outcome or None), in the order written."""
    rows = record.read_free_text_rows(c.flow)
    outcomes = {r["key"]: r["outcome"] for r in rows if r["kind"] == "outcome"}
    return [(r["question_id"], r["entry"], r["text"], outcomes.get(r["key"])) for r in rows if r["kind"] == "answer"]


h.test_result("telemetry: feedback that could not be used is kept as unplaced",
              typed_rows(ctx) == [("t1", "own", "please look again", "unplaced")], typed_rows(ctx))

# Telemetry: words typed on a card, words that pick an option, and a bare pick (which is not a typed answer).
ctx = fresh_batch()
script([])
reply = "t1: a \u2014 but keep it small\nt2: b"
questions.apply_reply(ctx, reply)
row = record.read_free_text_rows(ctx.flow)[0]
h.test_result("telemetry: words on a pick are kept with what they were read as; a bare pick is not",
              typed_rows(ctx) == [("t1", "own", "but keep it small", "read_as:a")]
              and row["reading"] == {"option_id": "a"} and row["stage"] == "plan"
              and (ctx.flow.path / row["human"]).read_text() == reply, typed_rows(ctx))

# Telemetry: resending a reply adds nothing, even though its answered card is closed and the rest is read by a model.
ctx = fresh_batch()
script([])
questions.apply_reply(ctx, "t1: Neither; split it in two.")
first = typed_rows(ctx)
script([{"role": "voice", "output": {"answers": [], "directions": [], "unplaced": ["t1 is not open"]}}])
questions.apply_reply(ctx, "t1: Neither; split it in two.")
h.test_result("telemetry: the same reply sent again adds no row",
              first == [("t1", "own", "Neither; split it in two.", None)] and typed_rows(ctx) == first
              and len(invocations("voice")) == 1, typed_rows(ctx))

# Telemetry: a dictated reply, split by the voice call; one part answers a card and one part has no place.
ctx = fresh_batch()
spoken = {"answers": [{"question_id": "t1", "option_id": "", "answer": "Do neither", "reason_quote": "two jobs",
                       "confidence": "high"},
                      {"question_id": "t2", "option_id": "a", "answer": "Maybe A", "confidence": "low"}],
          "directions": [], "unplaced": ["something about colours"]}
script([{"role": "voice", "output": spoken}] * 2)
reply = "neither for the first, two jobs. the other, A maybe. and colours"
questions.apply_reply(ctx, reply)
first = typed_rows(ctx)
h.test_result("telemetry: a split answer and each unplaced item are kept",
              sorted(first) == [("", "split", reply, "unplaced"), ("t1", "split", "Do neither", None),
                                ("t2", "split", reply, "unplaced")], first)
rows = [r for r in record.read_free_text_rows(ctx.flow) if r["kind"] == "answer"]
h.test_result("telemetry: the voice reading is stored as data, and an unplaced row says why",
              [r["reading"] for r in rows if r["question_id"] == "t1"]
              == [{"option_id": "", "answer": "Do neither", "reason_quote": "two jobs"}]
              and [r["note"] for r in rows if r["question_id"] == ""] == ["something about colours"], rows)
questions.apply_reply(ctx, reply)
h.test_result("telemetry: the same dictated reply sent again adds no row", typed_rows(ctx) == first, typed_rows(ctx))

# Telemetry: words addressed to a card that could not be used are kept as typed, not as the driver's note.
ctx = fresh_batch()
script([])
questions.apply_reply(ctx, "t1: use the first way\nt1: no, use the second way")
h.test_result("telemetry: two answers to one card keep both sets of words",
              typed_rows(ctx) == [("t1", "own", "use the first way\nno, use the second way", "unplaced")], typed_rows(ctx))

# Telemetry: feedback that puts the question again.
ctx = fresh_batch()
script([{"role": "reposer", "output": {"question": q("t1", "architecture", rec="b"), "what_changed": "Now B."}}])
questions.apply_reply(ctx, "t1: feedback: option A breaks CI, rethink")
h.test_result("telemetry: feedback that puts the card again is recorded as reposed, beside the card_reposed event",
              typed_rows(ctx) == [("t1", "own", "option A breaks CI, rethink", "reposed")]
              and [e["question"] for e in ctx.flow.events() if e["kind"] == "card_reposed"] == ["t1"], typed_rows(ctx))


# -- #1232: reading typed answers, follow-up and check cards ---------------------------------------------
def reading(option="", clear=True, **extra):
    return dict({"option_id": option, "instruction": "do it in two steps", "clear": clear, "heard": "two steps",
                 "plan_instead": "Split the work in two steps.", "pivot": "", "directions": []}, **extra)


def reader_call(**kw):
    return {"role": "free_text_reader", "output": reading(**kw)}


def typed(ctx, words="two steps please"):
    """t1 answered in words (t2 by a pick), read back from the batch as the step would see it."""
    questions.apply_reply(ctx, "t1: %s\nt2: b" % words)
    return next(c for c in questions.open_batch(ctx.flow)["cards"] if c["id"] == "t1")


def as_answer(card):
    raw = card["answer"]
    return Answer(card["id"], "", raw["text"], "human", verbatim_path=raw.get("verbatim_path") or "")


for label, call, gated, want_clear, want_option, want_outcome in (
        ("a clear option", dict(option="a"), False, True, "a", "read_as:a"),
        ("clear words with no option", dict(), False, True, "", "read_as:own_words"),
        ("unclear words", dict(clear=False), False, False, "", "sent_back"),
        ("an option the card does not have", dict(option="zzz", instruction=""), False, False, "", "sent_back"),
        ("any words on a gated card", dict(option="a"), True, True, "a", "followup")):
    ctx = fresh_batch()
    card = typed(ctx)
    script([reader_call(**call)])
    got = questions.read_free_text(ctx, "plan", card, as_answer(card), gated=gated)
    h.test_result("reader: %s is recorded as %s" % (label, want_outcome),
                  got["clear"] is want_clear and got["option_id"] == want_option
                  and typed_rows(ctx) == [("t1", "own", "two steps please", want_outcome)], "%r %r" % (got, typed_rows(ctx)))

ctx = fresh_batch()
card = typed(ctx)
follow = questions.followup_card(card, as_answer(card), reading(pivot="This drops the importer."))
originals = [o["id"] for o in card["options"]]
h.test_result("follow-up card: quotes the words, says the plan and the pivot, and is always asked",
              follow["id"] == "t1-words-1" and '"two steps please"' in follow["why"]
              and "This is what we're going to do instead: Split the work in two steps." in follow["why"]
              and "This drops the importer." in follow["why"] and follow["must_ask"] is True
              and follow["no_low_stakes"] is True and [o["id"] for o in follow["options"]] == ["go_ahead"] + originals,
              repr(follow))
again = questions.followup_card(follow, as_answer(dict(card, id="t1-words-1")), reading())
h.test_result("a typed answer on a follow-up makes the next one, with one go_ahead and the same originals",
              again["id"] == "t1-words-2" and [o["id"] for o in again["options"]] == ["go_ahead"] + originals, repr(again))
check = questions.clarify_card(card, as_answer(card), reading(clear=False))
h.test_result("check card: asks whether the reading is what was meant, with yes plus the originals",
              check["decision"] == "Is this what you meant? I read: two steps"
              and [o["id"] for o in check["options"]] == ["yes"] + originals and check["must_ask"] is True, repr(check))
after_check = questions.followup_card(check, as_answer(dict(card, id="t1-words-1")), reading())
h.test_result("Tower's fields: both cards name the card they came from; only a check card says what was heard",
              (follow["followup_of"], follow.get("open_reason")) == ("t1", None)
              and (check["followup_of"], check["open_reason"]) == ("t1", "This is what I heard: two steps")
              and (after_check["followup_of"], after_check.get("open_reason")) == ("t1-words-1", None), repr(after_check))
h.test_result("Tower's fields are the driver's: a model cannot set them",
              not {"open_reason", "followup_of"} & set(questions.strip_driver_fields(check)))

ctx = fresh_batch()
script([])
reply = "t1: yes please\nt2: b"
questions.apply_reply(ctx, reply)
script([reader_call()])
put = questions.put_back_typed(ctx, "plan", lambda qid: qid == "t1")
batch = questions.open_batch(ctx.flow)
h.test_result("put back: the typed card becomes its follow-up in the same batch and the other answer is kept",
              put is True and [(c["id"], c["status"]) for c in batch["cards"]] == [("t1-words-1", "open"), ("t2", "answered")]
              and not questions.peek_answers(ctx, "plan"), repr(batch))
script([])
res = questions.apply_reply(ctx, reply)
h.test_result("the same reply sent again neither answers the follow-up nor makes a second one",
              [c["id"] for c in questions.open_batch(ctx.flow)["cards"]] == ["t1-words-1", "t2"]
              and "t1-words-1" in res["still_open"] and invocations("free_text_reader") == []
              and "Already taken" in res["summary"], repr(res))
questions.apply_reply(ctx, "t1-words-1: go_ahead")
got = questions.take_answers(ctx, "plan") or {}
h.test_result("go_ahead comes back under the original question id with the words and the agreed plan",
              {"t1", "t2"} <= set(got) and "t1-words-1" not in got and got["t1"].option_id == "go_ahead" and got["t1"].words == "yes please"
              and got["t1"].plan_instead == "Split the work in two steps.", repr(got))

ctx = fresh_batch()
script([])
questions.apply_reply(ctx, "t1: two steps\nt2: b")
h.test_result("put back: a card that is not a gate is left as answered, with no model call",
              questions.put_back_typed(ctx, "plan", lambda qid: False) is False and invocations("free_text_reader") == [])
script([{"role": "free_text_reader", "mode": "api_error", "status": 404}])
try:
    questions.put_back_typed(ctx, "plan", lambda qid: qid == "t1")
    failed = False
except FlowStop:
    failed = True
card = next(c for c in questions.open_batch(ctx.flow)["cards"] if c["id"] == "t1")
h.test_result("put back: a failed read is a stop that keeps the typed answer in the batch",
              failed and card["status"] == "answered" and card["answer"]["text"] == "two steps", repr(card))


# How a reply was taken, card by card, for Tower's receipt.
def entries(reply, calls=(), then=None):
    """reply_entries for one reply to a fresh t1/t2 batch, as {card: (how, text)}. `then(ctx)` runs after it."""
    c = fresh_batch()
    before = copy.deepcopy(questions.open_batch(c.flow)["cards"])
    script(list(calls))
    questions.apply_reply(c, reply)
    if then is not None:
        then(c)
    got = questions.reply_entries(c.flow, before, questions.open_batch(c.flow)["cards"])
    return {e["question_id"]: (e["how"], e["text"]) for e in got}


def step_reads(action):
    """The step reading t1's typed answer: `action` is what it decides (questions.FOLLOW, CLARIFY, FOLLOWUP)."""
    def run(c):
        script([reader_call(option="a", clear=action != questions.CLARIFY)])
        questions.settle_typed(c, "plan", lambda card, r: (action, "a" if action == questions.FOLLOW else ""))
    return run


label_b = next(o["label"] for o in follow["options"] if o["id"] == "b")
unquoted_reply = {"role": "voice", "output": {
    "answers": [{"question_id": "t1", "option_id": "b", "answer": label_b, "reason_quote": "",
                 "confidence": "high"}], "directions": [], "unplaced": []}}
h.test_result("plain words a model turned into an option are reported as read, even with no quote",
              entries("the second colour please", [unquoted_reply]).get("t1") == ("read_as", label_b), "")
voice_reply = {"role": "voice", "output": {
    "answers": [{"question_id": "t1", "option_id": "b", "answer": label_b, "reason_quote": "the second one for colours",
                 "confidence": "high"}], "directions": [], "unplaced": []}}
repose_reply = {"role": "reposer", "output": {"question": q("t1", "architecture", rec="b"), "what_changed": "Now B."}}
for label, taken, wanted in (
        ("a bare pick, and an untouched card", entries("t1: b"), {"t1": ("option", label_b)}),
        ("typed words nobody has read yet", entries("t1: two steps\nt2: b"),
         {"t1": ("own_words", "two steps"), "t2": ("option", label_b)}),
        ("typed words read clearly as an option", entries("t1: the first\nt2: b", then=step_reads(questions.FOLLOW)),
         {"t1": ("read_as", "the first"), "t2": ("option", label_b)}),
        ("typed words sent back", entries("t1: hmm, maybe\nt2: b", then=step_reads(questions.CLARIFY)),
         {"t1": ("sent_back", "hmm, maybe"), "t2": ("option", label_b)}),
        ("typed words at a gate", entries("t1: yes please\nt2: b", then=step_reads(questions.FOLLOWUP)),
         {"t1": ("followup", "yes please"), "t2": ("option", label_b)}),
        ("feedback", entries("t1: feedback: think again", [repose_reply]), {"t1": ("reposed", "think again")}),
        ("a dictated pick", entries("I would take the second one for colours", [voice_reply]),
         {"t1": ("read_as", "the second one for colours")})):
    h.test_result("reply entries: %s" % label, taken == wanted, "%r, wanted %r" % (taken, wanted))
picked_words = entries("t1: a \u2014 but keep it small")
h.test_result("reply entries: a named option with a remark is a pick, and keeps the remark",
              picked_words["t1"][0] == "option" and "but keep it small" in picked_words["t1"][1], repr(picked_words))

shown = questions.answers_for_prompt({"t1": Answer("t1", "", "Do neither", "human")})
h.test_result("answers_for_prompt labels typed words as the decision",
              'The person answered in their own words (this is the decision): "Do neither"' in shown, shown)
shown = questions.answers_for_prompt({"t1": got["t1"]})
h.test_result("answers_for_prompt shows the agreed plan under the words",
              '(this is the decision): "yes please"' in shown and "Split the work in two steps." in shown, shown)
h.summarize_and_exit()
