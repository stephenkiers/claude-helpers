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

from scripts.flow3 import comments, context, heal, questions, repoconfig, runner  # noqa: E402
from scripts.flow3.provider import IssueComment  # noqa: E402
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
                                                                   shape="helper_%s: int" % unit), unit=unit)
keys = [a["addendum"]["key"] for a in addenda(ctx)]
h.test_result("two units asking q1 at implement both keep their addenda",
              len(keys) == 2 and len(set(keys)) == 2, repr(keys))

# ---- re-answering the same card replaces its own addendum ---------------------------------------

card = {"id": "q1", "decision": "Which name for the helper?", "unit": "u1"}
questions.amend_plan_interfaces(ctx, "implement", card, Answer("q1", "", "again", "human", shape="again: int"),
                                unit="u1")
h.test_result("re-answering the same card replaces its addendum, not the other unit's",
              len(addenda(ctx)) == 2 and sorted(a["signature"] for a in addenda(ctx)) == ["again: int", "helper_u2: int"],
              repr(addenda(ctx)))

# ---- an unquoted or wrong ticket tag is downgraded to a guess ------------------------------------

ctx = make_ctx()
checked = questions.Sources(body=BODY, comments="", plan="", readable=True, truncated=False)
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
implement_stage.check_revisit("fix", {"Q1": Answer("Q1", "accept", "ok", "human")})
h.test_result("an ordinary answer does not stop the flow", True)

h.summarize_and_exit()
