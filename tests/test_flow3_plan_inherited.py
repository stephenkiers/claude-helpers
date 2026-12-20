#!/usr/bin/env python3
"""Tests for the plan stage in a split child (#1144 T11, T12): the parent's answers are inherited (seeded into
d['qa'] and the experts' and auditor's prompts), and an edited 'Already decided' section raises one card.
No real model is called: the fake claude binary answers."""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-inherit-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import context, heal, questions, repoconfig, runner, split_record, tickets  # noqa: E402
from scripts.flow3.plan_split import DECIDED_HEADING  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import plan, worktree  # noqa: E402
from scripts.flow3.types import Answer  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

PARENT = 9000
ANSWER = "Cache it per request"
EDITED = "EDITED-DECISION use no cache at all"
SECTION = DECIDED_HEADING + "\n- Use the cache? -> " + ANSWER + "\n"
NICK = "North Star Nick"
PICKED = ["Rachel", "Tara TypeSafe", "Uncle Bob"]
_COUNTER = [700]


def body_with(section):
    return "# Plan ticket\n\n\nAdd a thing to src/mod.py.\n\n" + section


def make_child(section_in_body, confirm=False):
    """A sandbox repo, a child issue whose body holds `section_in_body`, a split record from PARENT, a ready worktree."""
    _COUNTER[0] += 1
    issue = _COUNTER[0]
    origin, clone = TMP / ("o%d.git" % issue), TMP / ("c%d" % issue)
    text = ("provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal, confirm_plan: %s}\n"
            % ("true" if confirm else "false"))
    seeded_repo(TMP, origin, clone, {".claude/flow.yaml": text, "README.md": "hi\n",
                                     "docs/principles.md": "# Goal\nA small tool.\n"})
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
    repoconfig.external_config_file(clone).write_text(text)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text(body_with(section_in_body))
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Plan ticket", clone)
    ctx = context.build(flow)
    worktree.run(ctx)
    ruling = {"parent": PARENT, "question_id": "q-cache", "stage": "plan", "kind": "behaviour",
              "question": "Use the cache?", "options": [{"id": "yes", "label": ANSWER}, {"id": "no", "label": "No cache"}],
              "option_id": "yes", "answer_text": ANSWER, "reason": "", "source": "human"}
    split_record.write(ctx.repo, {
        "parent": PARENT, "parent_flow": "flow-%d" % PARENT, "group_id": "epic-%d" % PARENT,
        "children": [{"number": issue, "title": "Plan ticket", "depends_on": []}],
        "decided_text": {str(issue): "- Use the cache? -> " + ANSWER}, "rulings": [ruling], "directions": []})
    return ctx


def script(calls):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls, "default": {"output": {"advice": ["x"]}}}))


def invocations(role=None):
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if role is None or r["role"] == role]


def scouts():
    return [{"role": "north_star_scout", "label": lens, "output": {"sources_read": ["docs/principles.md"],
                                                                    "unreadable": [], "related": []}}
            for lens in ("adrs", "docs")]


def router():
    return {"role": "plan_selector", "output": {"stakes": {"summary": "A small change.", "level": "low"},
                                               "experts": [{"name": n, "why": "w"} for n in PICKED]}}


def experts():
    return [{"role": "plan_expert", "label": n, "output": {"advice": ["ADVICE-" + n]}}
            for n in [NICK] + PICKED] + scouts()


def good_plan():
    return {"goal": "Add the thing", "non_goals": [],
            "acceptance_criteria": [{"id": "c1", "text": "The thing works"}],
            "units": [{"id": "u1", "title": "Core", "files": ["src/mod.py"], "steps": ["write it"], "acceptance": ["c1"]}],
            "interfaces": [],
            "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": "tests/test_mod.py",
                          "home": "tests/test_mod.py"}]}


def fresh_question():
    return {"id": "fresh", "question": "Which logger?", "context": "While planning src/mod.py the step hit logging.",
            "options": [{"id": "a", "label": "Option A", "consequence": "A changes the module"},
                        {"id": "b", "label": "Option B", "consequence": "B adds a file"}],
            "recommended": "a", "kind": "architecture", "reversible": True, "themes": ["logging"]}


SYN_ASKS = {"role": "plan_synthesis", "output": {"status": "needs_answers", "questions": [fresh_question()]}}
SYN_DONE = {"role": "plan_synthesis", "output": {"status": "done", "plan": good_plan()}}
AUDIT_PASS = {"role": "plan_auditor", "output": {"verdict": "pass"}}
NO_RULE = {"role": "resolver", "label": "fresh", "output": {"results": [
    {"question_id": "fresh", "outcome": "none", "principle_id": "", "option_id": "", "reason": "n/a"}]}}


def card_ids(ctx):
    return [c["id"] for c in (questions.open_batch(ctx.flow) or {}).get("cards") or []]


def parent_rows(ctx):
    return [r for r in ctx.flow.data("plan").get("qa") or [] if r.get("source") == "parent"]


h = Harness("Flow v3 plan inherited answers")

# ---- T11: the parent's answer is inherited, an unrelated question is still a card ---------------------------
ctx = make_child(SECTION)
script([router()] + experts() + [SYN_ASKS, NO_RULE])
res = plan.run(ctx)
expert_prompts = [c["prompt"] for c in invocations("plan_expert")]
qa = ctx.flow.data("plan").get("qa") or []
h.test_result("T11: the parent's answer is in d['qa'], labelled 'you, on #<parent>'",
              any(r.get("by") == "you, on #%d" % PARENT and ANSWER in str(r.get("answer")) for r in qa), repr(qa))
h.test_result("T11: every expert's prompt lists the inherited answer under 'Answers already given'",
              len(expert_prompts) == 4 and all("Answers already given" in p and ANSWER in p for p in expert_prompts))
h.test_result("T11: a question unrelated to the inherited answers is still a card",
              res.kind == "needs_human" and card_ids(ctx) == ["fresh"], repr((res, card_ids(ctx))))
questions.apply_reply(ctx, "fresh: a")
script([SYN_DONE, AUDIT_PASS])
res = plan.run(ctx)
audit = invocations("plan_auditor")
h.test_result("T11: the auditor's prompt lists the inherited answer too",
              res.kind == "done" and len(audit) >= 1 and "Answers already given" in audit[0]["prompt"]
              and ANSWER in audit[0]["prompt"], repr(res))

# ---- T12: an edited 'Already decided' section raises one card; each answer seeds differently -----------------
for choice in ("saved", "edited"):
    ctx = make_child(DECIDED_HEADING + "\n- Use the cache? -> " + EDITED + "\n")
    script([router()] + experts() + [SYN_DONE, AUDIT_PASS])
    res = plan.run(ctx)
    h.test_result("T12 (%s): an edited section raises one must_ask card 'plan-inherit-edit', no model call yet" % choice,
              res.kind == "needs_human" and card_ids(ctx) == ["plan-inherit-edit"] and invocations() == [],
              repr((res, card_ids(ctx))))
    questions.apply_reply(ctx, "plan-inherit-edit: %s" % choice)
    res = plan.run(ctx)
    prompts = "\n".join(c["prompt"] for c in invocations())
    rows = parent_rows(ctx)
    if choice == "saved":
        h.test_result("T12 (saved): the saved answers are seeded",
                      len(rows) == 1 and ANSWER in str(rows[0].get("answer")) and "Answers already given" in prompts,
                      repr(rows))
    else:
        passed = str(ctx.flow.data("plan").get("inherited_text") or "")
        h.test_result("T12 (edited): no answers are seeded and the edited text is passed as a direction",
                      rows == [] and EDITED in prompts and "Your edited decisions for this ticket:" in prompts
                      and "Your edited decisions for this ticket:\n- Use the cache? -> " + EDITED in passed,
                      repr((rows, passed)))

# ---- the edited-section card does not stand in for the plan confirm card ------------------------------------
ctx = make_child(DECIDED_HEADING + "\n- Use the cache? -> " + EDITED + "\n", confirm=True)
script([router()] + experts() + [SYN_DONE, AUDIT_PASS])
plan.run(ctx)
questions.apply_reply(ctx, "plan-inherit-edit: saved")
res = plan.run(ctx)
h.test_result("after the edited-section card, the plan confirm card is still shown",
              res.kind == "needs_human" and card_ids(ctx) == ["plan-confirm"], repr((res, card_ids(ctx))))

# ---- a reply in words keeps the saved answers, with the edit and the words as notes --------------------------
ctx = make_child(DECIDED_HEADING + "\n- Use the cache? -> " + EDITED + "\n")
script([])
plan.run(ctx)
WORDS = "use the saved ones, my edit was a typo"
d = dict(ctx.flow.data("plan"))
plan._inherit_choice(ctx, d, {plan.INHERIT_ID: Answer(plan.INHERIT_ID, "", WORDS, "human")})
passed = str(d.get("inherited_text") or "")
h.test_result("a free-text reply carries the saved answers, the edited text and the human's words",
              len(parent_rows(ctx)) == 1 and ANSWER in passed and EDITED in passed and WORDS in passed
              and (d.get("inherited") or {}).get("words") == WORDS, repr((parent_rows(ctx), passed)))

# ---- removing the whole section is an edit ------------------------------------------------------------------
ctx = make_child("")
script([])
res = plan.run(ctx)
h.test_result("a removed 'Already decided' section raises the edited-section card",
              res.kind == "needs_human" and card_ids(ctx) == ["plan-inherit-edit"], repr((res, card_ids(ctx))))

# ---- a child planned before the record exists is not cached as having no parent ------------------------------
ctx = make_child(SECTION)
record_path = tickets.repo_dir(ctx.repo) / "splits" / ("%d.json" % PARENT)
saved_record = split_record.read(ctx.repo, PARENT)
assert saved_record is not None
body = {"ticket_body": {"text": body_with(SECTION) + "\n## Goal\n\nA thing.\n\nSplit from #%d.\n" % PARENT}}
record_path.unlink()
d = dict(body)
plan._seed_inherited(ctx, d)
h.test_result("with no record yet, a split child's lookup is not cached", "inherited" not in d, repr(d))
record_path.write_text("not json")
plan._seed_inherited(ctx, d)
h.test_result("with an unreadable record, a split child's lookup is not cached", "inherited" not in d, repr(d))
split_record.write(ctx.repo, saved_record)
plan._seed_inherited(ctx, d)
h.test_result("once the record is written, the next run inherits",
              (d.get("inherited") or {}).get("parent") == PARENT and len(d.get("qa") or []) == 1, repr(d))

# ---- a record readable only after a card was raised is still inherited, and the synthesis hears it ------------
ctx = make_child(SECTION + "\n## Goal\n\nA thing.\n\nSplit from #%d.\n" % PARENT)
record_path = tickets.repo_dir(ctx.repo) / "splits" / ("%d.json" % PARENT)
saved_text = record_path.read_text()
record_path.write_text("not json")
script([router()] + experts() + [SYN_ASKS, NO_RULE])
res = plan.run(ctx)
h.test_result("with an unreadable record the first run parks on the synthesis card",
              res.kind == "needs_human" and card_ids(ctx) == ["fresh"] and parent_rows(ctx) == [],
              repr((res, card_ids(ctx))))
record_path.write_text(saved_text)
questions.apply_reply(ctx, "fresh: a")
script([SYN_DONE, SYN_DONE, AUDIT_PASS])
res = plan.run(ctx)
heard = [c["prompt"] for c in invocations("plan_synthesis")]
audit = invocations("plan_auditor")
h.test_result("after the card is answered the parent's answer is inherited, and synthesis and auditor hear it",
              res.kind == "done" and len(parent_rows(ctx)) == 1 and any(ANSWER in p for p in heard)
              and len(audit) >= 1 and ANSWER in audit[0]["prompt"], repr((res, parent_rows(ctx), len(heard))))

# ---- a gap answer reaches only the ticket it was asked about ------------------------------------------------
ctx = make_child(SECTION)
rec = split_record.read(ctx.repo, PARENT)
assert rec is not None
rec["children"].insert(0, {"number": 9100, "title": "Sibling", "depends_on": []})
for index, answer in ((0, "SIBLING-ONLY-GAP"), (1, "MY-OWN-GAP")):
    rec["rulings"].append({
        "parent": PARENT, "question_id": "split-ready-%d-1" % index, "stage": "plan", "kind": "behaviour",
        "question": "Which storage %d?" % index, "options": [], "option_id": "", "answer_text": answer,
        "reason": "", "source": "gap"})
split_record.write(ctx.repo, rec)
d = {"ticket_body": {"text": body_with(SECTION)}}
plan._seed_inherited(ctx, d)
seeded = repr(d.get("qa")) + str(d.get("inherited_text"))
h.test_result("a sibling's gap answer is not seeded; this ticket's own gap answer is",
              "SIBLING-ONLY-GAP" not in seeded and "MY-OWN-GAP" in seeded, seeded)

h.summarize_and_exit()
