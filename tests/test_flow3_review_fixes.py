#!/usr/bin/env python3
"""
Tests for the review fixes in scripts/flow3/questions.py and the revisit stop in the implement and fix
steps: failed proposals are retried, a scout-settled fact records its source structurally, the plan's
addenda are unique per unit, a proposer's ticket or plan tag must be quoted, a missing scout source is not
settled, a budget stop from the proposer propagates, and a revisit stop holds on re-entry.
No real model is called: the fake claude binary answers.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="flow3-review-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

import subprocess  # noqa: E402

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, heal, questions, repoconfig, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import implement as implement_stage  # noqa: E402
from scripts.flow3.types import Answer, FlowStop  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

BODY = "Add retries to the fetcher.\n\nThe retry limit is 5 attempts, after which the fetch fails.\n"
QUOTE = "The retry limit is 5 attempts"
PLAN = {
    "goal": "Retry failed fetches", "non_goals": [],
    "acceptance_criteria": [{"id": "ac1", "text": "fetches are retried"}],
    "units": [{"id": "u1", "title": "add retries", "files": ["src/fetch.py"], "steps": ["wrap fetch"],
               "acceptance": ["ac1"]}],
    "interfaces": [{"name": "fetch", "signature": "def fetch(url: str) -> bytes", "file": "src/fetch.py"}],
    "test_spec": [{"id": "t1", "behaviour": "fetch retries", "test_file": "tests/test_fetch.py"}],
    "untestable_reason": "", "existing_test_edits": [],
}
_COUNTER = [0]


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_ctx(body=BODY):
    """A sandbox repo, a local-provider issue, a flow with a stored plan, and its Ctx."""
    _COUNTER[0] += 1
    issue = 9000 + _COUNTER[0]
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / ".claude").mkdir()
    (clone / ".claude" / "flow.yaml").write_text("provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal}\n")
    (clone / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# Retry ticket\n\n%s" % body)
    plan_data = {"phase": "done", "plan": json.loads(json.dumps(PLAN)),
                 "ticket_body": {"text": body, "read_at": "2026-12-01T00:00:00Z"}}
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Retry ticket", clone)
    flow.set("worktree", str(clone))
    flow.set_data("plan", plan_data)
    return context.build(flow)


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


def fact_q(qid="Q1"):
    return {"id": qid, "question": "How many attempts may a fetch make?",
            "context": "Writing the spec test for fetch retries in tests/test_fetch.py.",
            "options": [{"id": "a", "label": "Three attempts", "consequence": "The test expects 3 attempts."},
                        {"id": "b", "label": "Five attempts", "consequence": "The test expects 5 attempts."}],
            "recommended": "a", "kind": "fact", "reversible": True, "themes": ["retries"]}


def scout(qid="Q1", source="ticket_body", quote=QUOTE):
    entry = {"question_id": qid, "found": True, "option_id": "", "answer": "5 attempts", "evidence": "ticket",
             "source": source, "quote": quote}
    return {"role": "fact_scout", "output": {"answers": [entry]}}


def proposer(qid="Q1", parts=None):
    parts = parts if parts is not None else [
        {"name": "retry_limit", "value": "RETRY_LIMIT = 5", "source": "invented", "where": "", "is_guess": True}]
    return {"role": "proposer", "output": {"question_id": qid, "parts": parts, "guesses": ["retry_limit"]}}


FAIL = {"role": "proposer", "mode": "api_error", "status": 400}


def not_found(qid="Q1"):
    """The scout checks the question and finds nothing, so the question goes on to the proposer."""
    return {"role": "fact_scout", "output": {"answers": [{"question_id": qid, "found": False}]}}


def addenda(ctx):
    items = (ctx.flow.data("plan").get("plan") or {}).get("interfaces") or []
    return [i for i in items if isinstance(i, dict) and isinstance(i.get("addendum"), dict)]


h = Harness("Flow v3 review fixes")

# ---- a failed proposal is not cached: the next resolve retries it ------------------------------

ctx = make_ctx()
script([not_found(), FAIL])
auto, human = questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
h.test_result("a failed proposal leaves a degraded card and no cached draft",
              [c["id"] for c in human] == ["Q1"] and human[0].get("proposal") is None
              and not (ctx.flow.data("proposals") or {}), repr(human))
h.test_result("a failed proposal names no internal reason on the card",
              "api" not in str(human[0].get("no_proposal", "")).lower()
              and "could not draft" in str(human[0].get("no_proposal", "")), repr(human[0].get("no_proposal")))
script([not_found(), proposer()])
auto, human = questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
h.test_result("the second resolve retries the proposer and shows the draft",
              len(invocations("proposer")) == 1 and human and isinstance(human[0].get("proposal"), dict),
              repr(human))

# ---- a budget stop from the proposer is not swallowed --------------------------------------------

ctx = make_ctx()
_real_call = questions._call


def _budget(ctx_, spec):
    raise FlowStop("budget", "the budget is spent")


questions._call = _budget
stopped = None
try:
    questions._propose(ctx, "spec_tests", fact_q(), None)
except FlowStop as exc:
    stopped = exc.cls
finally:
    questions._call = _real_call
h.test_result("a budget stop from the proposer propagates", stopped == "budget", repr(stopped))

# ---- a scout answer with no source is not settled -----------------------------------------------

ctx = make_ctx()
script([scout(source=""), proposer()])
auto, human = questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
h.test_result("a scout answer with no source is unverified: not settled, so a card is shown",
              "Q1" not in auto and [c["id"] for c in human] == ["Q1"], repr((auto, human)))

# ---- a ticket-body settlement amends the plan and records its source -----------------------------

ctx = make_ctx()
script([scout()])
auto, human = questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
h.test_result("a ticket-body settlement records settled_from on the answer",
              auto.get("Q1") is not None and auto["Q1"].settled_from == "ticket_body", repr(auto))
h.test_result("a ticket-body settlement adds a plan addendum with the scout's shape",
              any(a["addendum"].get("question_id") == "Q1" and a.get("signature") == "5 attempts"
                  for a in addenda(ctx)), repr(addenda(ctx)))
h.test_result("a ticket-body settlement emits fact_settled",
              any(e.get("kind") == "fact_settled" for e in ctx.flow.events()))

# ---- two units that both ask q1 keep both addenda -----------------------------------------------

ctx = make_ctx()
for unit in ("u1", "u2"):
    card = {"id": "q1", "decision": "Which name for the helper?", "unit": unit}
    questions.amend_plan_interfaces(ctx, "implement", card, Answer("q1", "", "helper_%s" % unit, "fact",
                                                                   shape="helper_%s: int" % unit))
keys = [a["addendum"]["key"] for a in addenda(ctx)]
h.test_result("two units asking q1 at implement both keep their addenda",
              len(keys) == 2 and len(set(keys)) == 2, repr(keys))

# ---- re-answering the same card replaces its own addendum ---------------------------------------

card = {"id": "q1", "decision": "Which name for the helper?", "unit": "u1"}
questions.amend_plan_interfaces(ctx, "implement", card, Answer("q1", "", "again", "human", shape="again: int"))
h.test_result("re-answering the same card replaces its addendum, not the other unit's",
              len(addenda(ctx)) == 2 and sorted(a["signature"] for a in addenda(ctx)) == ["again: int", "helper_u2: int"],
              repr(addenda(ctx)))

# ---- an unquoted or wrong ticket tag is downgraded to a guess ------------------------------------

ctx = make_ctx()
checked = questions.Sources(body=BODY, comments="", plan="", digest_plan="", readable=True, truncated=False)
out = questions._propose_parts("Q1", {"parts": [
    {"name": "good", "value": "5", "source": "ticket", "quote": QUOTE},
    {"name": "bad", "value": "9", "source": "ticket", "quote": "The retry limit is 9 attempts"},
]}, checked)
parts = {p["name"]: p for p in (out or {}).get("parts", [])}
h.test_result("a ticket part whose quote is in the body keeps its source",
              parts.get("good", {}).get("source") == "ticket" and not parts["good"]["is_guess"], repr(parts))
h.test_result("a ticket part whose quote is not in the body is downgraded to a guess",
              parts.get("bad", {}).get("source") == "invented" and parts["bad"]["is_guess"], repr(parts))

# ---- a revisit stop holds, and the batch is not consumed by it ----------------------------------

stop = None
try:
    implement_stage.check_revisit("fix", {"Q1": Answer("Q1", "revisit_plan", "Stop", "human")})
except FlowStop as exc:
    stop = exc
h.test_result("a revisit_plan answer stops with a reason naming the stage it came from",
              stop is not None and stop.cls == "human" and "at fix" in stop.reason, repr(stop))
raised = False
try:
    implement_stage.check_revisit("fix", {"Q1": Answer("Q1", "accept", "ok", "human")})
except FlowStop:
    raised = True
h.test_result("an ordinary answer does not stop the flow", not raised)

# ---- peek leaves the batch open; take consumes it ------------------------------------------------

ctx = make_ctx()
_card = dict(fact_q())
_card["status"] = "answered"
_card["answer"] = {"question_id": "Q1", "option_id": "revisit_plan", "text": "Stop", "source": "human"}
_batch = {"stage": "fix", "status": "open", "auto": {}, "cards": [_card]}
questions._save_batch(ctx.flow, _batch)
peeked = questions.peek_answers(ctx, "fix")
h.test_result("peek_answers returns the answers of a fully answered batch",
              "Q1" in peeked and peeked["Q1"].option_id == "revisit_plan", repr(peeked))
h.test_result("peek_answers leaves the batch open",
              questions.open_batch(ctx.flow) is not None and questions._load_batch(ctx.flow)["status"] == "open")
taken = questions.take_answers(ctx, "fix")
h.test_result("take_answers returns the same answers and consumes the batch",
              "Q1" in taken and taken["Q1"].option_id == "revisit_plan"
              and questions._load_batch(ctx.flow)["status"] == "consumed", repr(taken))

# ---- a plan-tagged part whose quote is not in the plan is downgraded to a guess -----------------

plan_checked = questions.Sources(body=BODY, comments="", plan="The plan fixes the limit at 5 attempts",
                                 digest_plan="", readable=True, truncated=False)
plan_out = questions._propose_parts("Q1", {"parts": [
    {"name": "good", "value": "5", "source": "plan", "quote": "The plan fixes the limit at 5 attempts"},
    {"name": "bad", "value": "9", "source": "plan", "quote": "The plan fixes the limit at 9 attempts"},
]}, plan_checked)
plan_parts = {p["name"]: p for p in (plan_out or {}).get("parts", [])}
h.test_result("a plan part whose quote is in the plan keeps its source",
              plan_parts.get("good", {}).get("source") == "plan" and not plan_parts["good"]["is_guess"],
              repr(plan_parts))
h.test_result("a plan part whose quote is not in the plan is downgraded to a guess",
              plan_parts.get("bad", {}).get("source") == "invented" and plan_parts["bad"]["is_guess"],
              repr(plan_parts))

# ---- the proposal cache key: the ticket body changes it, an addendum does not ------------------

ctx = make_ctx()
src_a = questions.Sources(body=BODY, comments="", plan="", digest_plan=questions._digest_plan_text(ctx),
                          readable=True, truncated=False)
src_body = questions.Sources(body=BODY + "\nMore detail.\n", comments="", plan="",
                             digest_plan=src_a["digest_plan"], readable=True, truncated=False)
h.test_result("changing the ticket body changes the sources digest",
              questions._sources_digest(src_a) != questions._sources_digest(src_body))
card = {"id": "q1", "decision": "Which name for the helper?", "unit": "u1"}
questions.amend_plan_interfaces(ctx, "implement", card, Answer("q1", "", "helper", "fact", shape="helper: int"))
src_addendum = questions.Sources(body=BODY, comments="", plan="", digest_plan=questions._digest_plan_text(ctx),
                                 readable=True, truncated=False)
h.test_result("adding an addendum does not change the sources digest",
              questions._sources_digest(src_a) == questions._sources_digest(src_addendum),
              repr((src_a["digest_plan"], src_addendum["digest_plan"])))

# ---- a fact accepted on the card records its shape (and its changed shape) ---------------------

_proposal = {"parts": [{"name": "retry_limit", "value": "5", "source": "ticket"}], "guesses": []}
cards = {"Q1": {"id": "Q1", "from_fact": True, "proposal": _proposal,
                "options": [{"id": "accept", "label": "Accept"},
                            {"id": "accept_changes", "label": "Accept with changes"}]}}
placed = {"Q1": {"option_id": "accept", "text": "", "reason": ""}}
unplaced: list = []
questions._settle_fact_choices(cards, placed, unplaced)
h.test_result("accepting a proposal records its shape on the answer",
              placed.get("Q1", {}).get("shape") == "retry_limit: 5", repr(placed))

cards = {"Q1": {"id": "Q1", "from_fact": True, "proposal": _proposal,
                "options": [{"id": "accept", "label": "Accept"},
                            {"id": "accept_changes", "label": "Accept with changes"}]}}
placed = {"Q1": {"option_id": "accept_changes", "text": "use 3 instead", "reason": ""}}
unplaced = []
questions._settle_fact_choices(cards, placed, unplaced)
h.test_result("accepting with changes records the shape with the change line",
              placed.get("Q1", {}).get("shape") == "retry_limit: 5\nChanges from you: use 3 instead",
              repr(placed))

# ---- a scout answer with an unknown source is not settled ---------------------------------------

ctx = make_ctx()
script([scout(source="web_search"), proposer()])
auto, human = questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
h.test_result("a scout answer with an unknown source is unverified: not settled, so a card is shown",
              "Q1" not in auto and [c["id"] for c in human] == ["Q1"], repr((auto, human)))

# ---- apply_reply amends the plan before it saves the batch ---------------------------------------

ctx = make_ctx()
_card = dict(fact_q())
_card["status"] = "open"
_card["from_fact"] = True
_card["proposal"] = {"parts": [{"name": "retry_limit", "value": "5", "source": "ticket"}], "guesses": []}
_card["options"] = [{"id": "accept", "label": "Accept", "consequence": "Use the draft."},
                    {"id": "accept_changes", "label": "Accept with changes", "consequence": "Use a changed draft."}]
questions._save_batch(ctx.flow, {"stage": "spec_tests", "status": "open", "auto": {}, "cards": [_card]})
_seen = {}
_real_amend = questions.amend_plan_interfaces


def _spy_amend(ctx_, stage_, card_, answer_, *a, **kw):
    saved = questions._load_batch(ctx_.flow)
    _seen["status"] = [c.get("status") for c in saved["cards"]]
    return _real_amend(ctx_, stage_, card_, answer_, *a, **kw)


questions.amend_plan_interfaces = _spy_amend
try:
    questions.apply_reply(ctx, "Q1: accept")
finally:
    questions.amend_plan_interfaces = _real_amend
h.test_result("apply_reply amends the plan while the saved batch still has the card open",
              _seen.get("status") == ["open"], repr(_seen))
h.test_result("apply_reply then saves the batch with the card answered",
              [c.get("status") for c in questions._load_batch(ctx.flow)["cards"]] == ["answered"])

# ---- a multi-line accepted shape is stored as written, and still renders -----------------------

ctx = make_ctx()
_multi = "@dataclass\nclass Retry:\n    limit: int  # five\n    delay:  float"
card = {"id": "q1", "decision": "What shape for retry?", "unit": "u1"}
questions.amend_plan_interfaces(ctx, "implement", card, Answer("q1", "", "", "fact", shape=_multi))
_stored = [a.get("signature") for a in addenda(ctx)]
h.test_result("a multi-line accepted shape keeps its newlines and spacing in the stored signature",
              _stored == [_multi], repr(_stored))
_rendered = questions.plan_interfaces.interfaces_text(questions.plan_interfaces.plan_of(ctx))
h.test_result("a multi-line accepted shape still renders into the interfaces text",
              ("- What shape for retry?: " + _multi) in _rendered, repr(_rendered))

h.summarize_and_exit()
