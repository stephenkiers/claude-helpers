#!/usr/bin/env python3
"""
Tests for fact questions in scripts/flow3/questions.py: a fact is settled only by a quote the driver can
find in the ticket, and a fact nobody can find becomes a proposal card the human accepts, changes, or
declines. No real model is called: the fake claude binary answers.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import re
import subprocess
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
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402
from flow3_fake_claude import generate  # noqa: E402

from scripts.flow3 import comments, context, heal, plan_interfaces, questions, record, repoconfig, runner, schemas  # noqa: E402
from scripts.flow3.provider import IssueComment, ProviderError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Answer, FlowStop  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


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
MARK = "(added at spec_tests, question Q1)"

_COUNTER = [0]


def make_ctx(body=BODY, plan_body=True, with_principles=False, trust="normal", issue_comments=None):
    """A sandbox repo, a local-provider issue, a flow with a stored plan, and its Ctx."""
    _COUNTER[0] += 1
    issue = _COUNTER[0]
    origin = TMP / ("o%d.git" % issue)
    clone = TMP / ("c%d" % issue)
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / ".claude").mkdir()
    text = "provider: local\ncheck: {full: 'true'}\nquestions: {trust: %s}\n" % trust
    (clone / ".claude" / "flow.yaml").write_text(text)
    # trust only counts from the outside file
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)
    repoconfig.external_config_file(clone).write_text(text)
    (clone / "README.md").write_text("hi\n")
    if with_principles:
        (clone / "docs").mkdir()
        (clone / "docs" / "principles.md").write_text(
            "# Goal\nA small tool.\n\n## P-x: Reuse\nStatement: Reuse the helper.\nSpirit: One place to fix.\n"
            "Revisit if: The helper does not fit.\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# Retry ticket\n\n%s" % body)
    plan_data = {"phase": "done", "plan": json.loads(json.dumps(PLAN))}
    if plan_body:
        plan_data["ticket_body"] = {"text": body, "read_at": "2026-12-01T00:00:00Z"}
    if issue_comments is not None:
        (issues / ("%d.comments.json" % issue)).write_text(json.dumps(issue_comments))
        objs = [IssueComment(author=c["author"], association=c["association"], created=c["created"], body=c["body"])
                for c in issue_comments]
        sel = comments.select(objs)
        plan_data["comments_block"] = {"text": comments.render(sel, "t%d" % issue), "tag": "t%d" % issue,
                                       "shown": len(sel.shown), "trusted": sum(1 for s in sel.shown if s.trusted),
                                       "hidden": {}, "read_at": "2026-12-01T00:00:00Z"}
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Retry ticket", clone)
    flow.set("worktree", str(clone))
    flow.set_data("plan", plan_data)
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


def fact_q(qid="Q1"):
    return {"id": qid, "question": "How many attempts may a fetch make?",
            "context": "Writing the spec test for fetch retries in tests/test_fetch.py.",
            "options": [{"id": "a", "label": "Three attempts", "consequence": "The test expects 3 attempts."},
                        {"id": "b", "label": "Five attempts", "consequence": "The test expects 5 attempts."}],
            "recommended": "a", "kind": "fact", "reversible": True, "themes": ["retries"]}


def scout(qid="Q1", found=True, source="ticket_body", quote=QUOTE):
    entry = {"question_id": qid, "found": found, "option_id": "", "answer": "5 attempts" if found else "",
             "evidence": "read the ticket" if found else ""}
    if found:
        entry["source"] = source
        entry["quote"] = quote
    return {"role": "fact_scout", "output": {"answers": [entry]}}


PARTS = [
    {"name": "retry_limit", "value": "RETRY_LIMIT = 5", "source": "ticket", "where": "the ticket body",
     "is_guess": False, "quote": QUOTE},
    {"name": "backoff_seconds", "value": "BACKOFF_SECONDS = 0.25", "source": "invented", "where": "",
     "is_guess": True},
]
GUESSES = ["backoff_seconds: nothing in the ticket or the repo says how long to wait"]


def _fit(schema, value):
    """Shape a dict to an object schema: keep the keys the schema names, fill the required ones it lacks."""
    props = schema.get("properties", {})
    out = {}
    for key, sub in props.items():
        if key in value:
            v = value[key]
            items = sub.get("items") if isinstance(sub, dict) else None
            if isinstance(v, list) and isinstance(items, dict) and items.get("type") == "object":
                v = [_fit(items, x) if isinstance(x, dict) else x for x in v]
            out[key] = v
        elif key in schema.get("required", []):
            out[key] = generate(sub)
    return out


def proposer_output(qid="Q1", parts=None, guesses=None):
    """What a proposer returns, shaped to schemas.BY_ROLE['proposer'] so the runner's validator accepts it."""
    proposal = {"question_id": qid, "parts": PARTS if parts is None else parts,
                "guesses": GUESSES if guesses is None else guesses}
    schema = schemas.BY_ROLE.get("proposer")
    if not isinstance(schema, dict):
        return proposal

    def walk(s):
        if not isinstance(s, dict) or s.get("type") != "object":
            return None
        props = s.get("properties", {})
        if "parts" in props:
            return _fit(s, proposal)
        for key, sub in props.items():
            inner = sub.get("items") if sub.get("type") == "array" else sub
            got = walk(inner)
            if got is not None:
                rest = _fit(s, {})
                rest[key] = [got] if sub.get("type") == "array" else got
                return rest
        return None

    shaped = walk(schema)
    return shaped if shaped is not None else proposal


def proposer(qid="Q1", parts=None, guesses=None):
    return {"role": "proposer", "output": proposer_output(qid, parts, guesses)}


FAIL = {"role": "proposer", "mode": "api_error", "status": 400}


def option_ids(card):
    return [o["id"] for o in card.get("options") or []]


def interfaces(ctx):
    return list((ctx.flow.data("plan").get("plan") or {}).get("interfaces") or [])


h = Harness("Flow v3 fact questions and proposals")

# ---- T1: a fact the ticket body states is settled by the scout's quote -------------------------

ctx = make_ctx()
script([scout()])
auto, human = questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
a = auto.get("Q1")
h.test_result("T1: a quote found in the ticket body settles the fact: no card, no batch file",
              human == [] and a is not None and questions.open_batch(ctx.flow) is None
              and not (ctx.flow.path / "questions.json").exists(), repr((auto, human)))
h.test_result("T1: the answer is a fact whose reason names the ticket body and quotes it",
              a is not None and a.source == "fact" and "ticket body" in a.reason.lower() and QUOTE in a.reason,
              repr(a))
h.test_result("T1: no proposer call is made", invocations("proposer") == [], repr(invocations("proposer")))

# ---- T2: a quote that is not in the body does not settle it --------------------------------------

ctx = make_ctx()
script([scout(quote="The retry limit is 9 attempts"), proposer()])
auto, human = questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
h.test_result("T2: a quote missing from the ticket body is not a fact; the proposer runs and a card is made",
              "Q1" not in auto and [c["id"] for c in human] == ["Q1"] and len(invocations("proposer")) == 1
              and human[0].get("from_fact") is True and isinstance(human[0].get("proposal"), dict)
              and "accept" in option_ids(human[0]), repr((auto, human)))

# ---- T3: a comment quote counts only from a project member ---------------------------------------

COMMENT = "Decided on the call: the retry limit is 7 attempts for every fetch."
CQUOTE = "the retry limit is 7 attempts"
outsider = [{"author": "drive-by", "association": "none", "created": "2026-11-01T10:00:00Z", "body": COMMENT}]
ctx = make_ctx(body="Add retries to the fetcher.\n", issue_comments=outsider)
script([scout(source="comment", quote=CQUOTE), proposer()])
auto, human = questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
h.test_result("T3: a quote found only in a comment by someone who is not a project member does not settle it",
              "Q1" not in auto and [c["id"] for c in human] == ["Q1"], repr((auto, human)))

member = [{"author": "maintainer", "association": "owner", "created": "2026-11-01T10:00:00Z", "body": COMMENT}]
ctx = make_ctx(body="Add retries to the fetcher.\n", issue_comments=member)
script([scout(source="comment", quote=CQUOTE), proposer()])
auto, human = questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
h.test_result("T3: the same quote in a project member's comment settles it",
              "Q1" in auto and auto["Q1"].source == "fact" and human == [], repr((auto, human)))

# ---- T4: a fact nobody found becomes a proposal card, shaped by the stage ------------------------

ctx = make_ctx()
script([scout(found=False), proposer()])
auto, human = questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
card = human[0] if human else {}
prop = card.get("proposal") or {}
h.test_result("T4: at spec_tests the proposal card is a risk card with risk text",
              card.get("kind") == "risk" and str(card.get("risk") or "").strip() != "" and card.get("from_fact") is True,
              repr(card))
h.test_result("T4: the proposal gives each part with its source",
              [(p.get("name"), p.get("value"), p.get("source")) for p in prop.get("parts") or []]
              == [(p["name"], p["value"], p["source"]) for p in PARTS], repr(prop))
h.test_result("T4: options are accept, accept_changes, leave_untested, recommending accept",
              option_ids(card) == ["accept", "accept_changes", "leave_untested"] and card.get("recommended") == "accept"
              and questions.card_missing(card) == [], repr((option_ids(card), card.get("recommended"))))
md = (ctx.flow.path / "questions.md").read_text() if (ctx.flow.path / "questions.md").exists() else ""
h.test_result("T4: questions.md shows a Proposal section and what is still a guess",
              "Proposal" in md and "Still a guess" in md, md[:600])

for stage in ("implement", "fix"):
    ctx = make_ctx()
    script([scout(found=False), proposer()])
    auto, human = questions.resolve(ctx, stage, [fact_q()], propose=True)
    card = human[0] if human else {}
    h.test_result("T4: at %s the third option is revisit_plan and the kind is architecture" % stage,
                  option_ids(card) == ["accept", "accept_changes", "revisit_plan"]
                  and card.get("kind") == "architecture" and card.get("recommended") == "accept",
                  repr((option_ids(card), card.get("kind"))))

# ---- T5: a principle never answers a fact miss, even at normal trust -----------------------------

ctx = make_ctx(with_principles=True, trust="normal")
script([scout(found=False), proposer()],
       default={"output": {"results": [{"question_id": "Q1", "outcome": "decides", "principle_id": "P-x",
                                        "option_id": "a", "reason": "reuse"}]}})
auto, human = questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
h.test_result("T5: at normal trust a deciding principle does not answer: a proposal card, no resolver call",
              auto == {} and [c["id"] for c in human] == ["Q1"] and human[0].get("from_fact") is True
              and isinstance(human[0].get("proposal"), dict) and invocations("resolver") == [],
              repr((auto, human, len(invocations("resolver")))))

# ---- T6: no proposal could be drafted -----------------------------------------------------------

def degraded(stage, proposer_entry):
    c = make_ctx()
    script([scout(found=False), proposer_entry])
    stop = None
    cards = []
    try:
        _, cards = questions.resolve(c, stage, [fact_q()], propose=True)
    except FlowStop as exc:
        stop = exc
    return c, (cards[0] if cards else {}), stop


for label, entry in (("a failed call", FAIL), ("empty parts", proposer(parts=[], guesses=[]))):
    ctx, card, stop = degraded("spec_tests", entry)
    note = " ".join(str(card.get(k) or "") for k in ("no_proposal", "why")).lower()
    h.test_result("T6 (%s): no FlowStop; the card says no proposal could be drafted" % label,
                  stop is None and "could not draft a suggestion" in note, repr((stop, card)))
    h.test_result("T6 (%s): spec_tests options are provide and leave_untested; a risk card with risk text" % label,
                  option_ids(card) == ["provide", "leave_untested"] and card.get("kind") == "risk"
                  and str(card.get("risk") or "").strip() != "", repr((option_ids(card), card.get("kind"))))
    h.test_result("T6 (%s): events.jsonl has a proposal_failed event" % label,
                  any(e.get("kind") == "proposal_failed" for e in ctx.flow.events()),
                  repr([e.get("kind") for e in ctx.flow.events()]))

ctx, card, stop = degraded("implement", FAIL)
h.test_result("T6: at implement the degraded card is architecture with provide and revisit_plan",
              stop is None and card.get("kind") == "architecture" and option_ids(card) == ["provide", "revisit_plan"]
              and any(e.get("kind") == "proposal_failed" for e in ctx.flow.events()),
              repr((stop, option_ids(card), card.get("kind"))))

# ---- T7: a from_fact card with neither a proposal nor a no_proposal note is incomplete ------------

ctx = make_ctx()
plain = fact_q("Q7")
plain["options"] = [{"id": "provide", "label": "Give the value", "consequence": "The step uses what you give."},
                    {"id": "skip", "label": "Skip it", "consequence": "The step goes on without it."}]
plain["recommended"] = "provide"
card = questions.build_card(ctx, "spec_tests", plain)
card["from_fact"] = True
card["proposal"] = None
card.pop("no_proposal", None)
h.test_result("T7: card_missing names the missing proposal", "proposal" in questions.card_missing(card),
              repr(questions.card_missing(card)))

# ---- T8: accepting the proposal hands its parts to the step and amends the plan ------------------

ctx = make_ctx()
before = len(interfaces(ctx))
script([scout(found=False), proposer()])
questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
script([], default={"mode": "api_error", "status": 404})
res = questions.apply_reply(ctx, "Q1: accept")
h.test_result("T8: a fast-path 'Q1: accept' closes the card", res["answered"] == ["Q1"] and res["complete"] is True,
              repr(res))
got = questions.take_answers(ctx, "spec_tests")
text = questions.answers_for_prompt(got)
h.test_result("T8: the answer text carries every part's name and value, not 'Accept the proposal'",
              all(p["name"] in text and p["value"] in text for p in PARTS) and "Accept the proposal" not in text, text)
after = interfaces(ctx)
added = [i for i in after if isinstance(i, dict) and isinstance(i.get("addendum"), dict)]
h.test_result("T8: the plan's interfaces gain one entry marked with the stage and question",
              len(after) == before + 1 and len(added) == 1 and added[0]["addendum"].get("stage") == "spec_tests"
              and added[0]["addendum"].get("question_id") == "Q1", repr(after))
h.test_result("T8: interfaces_text shows where the entry was added",
              MARK in plan_interfaces.interfaces_text(plan_interfaces.plan_of(ctx)),
              plan_interfaces.interfaces_text(plan_interfaces.plan_of(ctx)))

# ---- T9: accepting with changes ------------------------------------------------------------------

ctx = make_ctx()
before = len(interfaces(ctx))
script([scout(found=False), proposer()])
questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
script([], default={"output": {"answers": [], "directions": [], "unplaced": []}})
res = questions.apply_reply(ctx, "Q1: accept_changes")
h.test_result("T9: a fast-path accept_changes with no change text leaves the card open with an unplaced note",
              res["complete"] is False and "Q1" in res["still_open"] and "Could not place" in res["summary"],
              repr(res))
CHANGE = "use a backoff of 2 seconds instead"
script([{"role": "voice", "output": {"answers": [
    {"question_id": "Q1", "option_id": "accept_changes", "answer": CHANGE, "reason_quote": CHANGE,
     "confidence": "high"}], "directions": [], "unplaced": []}}])
res = questions.apply_reply(ctx, "Take the proposal but %s." % CHANGE)
h.test_result("T9: a spoken accept_changes with change text closes the card", res["answered"] == ["Q1"], repr(res))
typed = record.read_free_text_rows(ctx.flow)
h.test_result("T9: the change is kept in the typed-answer record as said, without the proposal, as fact_provided",
              [r["text"] for r in typed if r["kind"] == "answer" and r["reading"]] == [CHANGE]
              and typed[-1].get("outcome") == "fact_provided", repr(typed))
raw_batch = json.loads((ctx.flow.path / "questions.json").read_text())
got = questions.take_answers(ctx, "spec_tests")
text = questions.answers_for_prompt(got)
h.test_result("T9: the answer carries the proposal, 'Changes from you:' and the change text",
              all(p["value"] in text for p in PARTS) and "Changes from you:" in text and CHANGE in text, text)
card = next(c for c in raw_batch["cards"] if c["id"] == "Q1")
again = Answer("Q1", "accept", "accepted on a second look", "human")
questions.amend_plan_interfaces(ctx, "spec_tests", card, again)
keyed = [i for i in interfaces(ctx) if isinstance(i, dict) and str((i.get("addendum") or {}).get("key") or "").startswith("spec_tests:Q1:")]
h.test_result("T9: answering the same question again replaces the addendum instead of adding a second",
              len(keyed) == 1 and len(interfaces(ctx)) == before + 1, repr(interfaces(ctx)))

# ---- T10: re-entry drafts the proposal once -------------------------------------------------------

ctx = make_ctx()
script([scout(found=False), scout(found=False), proposer()], default={"mode": "api_error", "status": 400})
_, first = questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
_, second = questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
h.test_result("T10: resolving the same unanswered fact twice makes one proposer call, same proposal on both cards",
              len(invocations("proposer")) == 1 and first and second
              and isinstance(first[0].get("proposal"), dict)
              and first[0].get("proposal") == second[0].get("proposal"),
              repr((len(invocations("proposer")), first and first[0].get("proposal"),
                    second and second[0].get("proposal"))))

# ---- T11: the ticket cannot be read -------------------------------------------------------------


class DownProvider:
    def __init__(self, inner):
        self.inner = inner

    def get_issue(self, number):
        raise ProviderError("the issue tracker is down")

    def __getattr__(self, name):
        return getattr(self.inner, name)


ctx = make_ctx(plan_body=False)
ctx.provider = DownProvider(ctx.provider)  # type: ignore[assignment]
src = questions.ticket_sources(ctx)
h.test_result("T11: with no stored body and a failing provider the sources are not readable",
              src.get("readable") is False, repr(src))
script([scout(found=False), proposer()])
auto, human = questions.resolve(ctx, "spec_tests", [fact_q()], propose=True)
why = str((human[0] if human else {}).get("why") or "")
h.test_result("T11: the proposal card says the ticket could not be read",
              bool(human) and re.search(r"could ?n[o']t be read", why.lower()) is not None, why)

# ---- T14: the plan stage does not propose ---------------------------------------------------------

ctx = make_ctx()
script([scout(found=False), proposer()])
auto, human = questions.resolve(ctx, "plan", [fact_q()], propose=False)
card = human[0] if human else {}
h.test_result("T14: with propose=False a fact miss makes no proposer call and keeps the worker's options",
              invocations("proposer") == [] and option_ids(card) == ["a", "b"] and not card.get("proposal"),
              repr((option_ids(card), len(invocations("proposer")))))

# ---- #1386: typed words on a fact card are read; a clear reading is followed, an unclear one is checked ----


def reader(option="", clear=True):
    return {"role": "free_text_reader", "output": {
        "option_id": option, "instruction": "use the words as the value", "clear": clear, "heard": "five attempts",
        "plan_instead": "Use five attempts.", "pivot": "", "directions": []}}


def outcomes(ctx):
    return [r["outcome"] for r in record.read_free_text_rows(ctx.flow) if r["kind"] == "outcome"]


def addenda(ctx):
    return [i for i in interfaces(ctx) if isinstance(i, dict) and isinstance(i.get("addendum"), dict)]


WORDS = "a fetch makes 5 attempts, then fails"
ctx, card, _ = degraded("spec_tests", FAIL)
script([reader("provide")])
res = questions.apply_reply(ctx, "Q1: %s" % WORDS)
got = questions.take_answers(ctx, "spec_tests")
h.test_result("#1386: words that clearly give the fact amend the interfaces with the words as said",
              res["answered"] == ["Q1"] and [a["signature"] for a in addenda(ctx)] == [WORDS]
              and got["Q1"].option_id == "provide" and got["Q1"].text == WORDS
              and outcomes(ctx) == ["fact_provided"] and len(invocations("free_text_reader")) == 1,
              repr((res, addenda(ctx), got, outcomes(ctx))))

ctx, card, _ = degraded("spec_tests", FAIL)
script([reader("leave_untested")])
res = questions.apply_reply(ctx, "Q1: no, don't test this")
got = questions.take_answers(ctx, "spec_tests")
h.test_result("#1386: 'no, don't test this' is followed as leave_untested, the words kept, nothing amended",
              res["answered"] == ["Q1"] and addenda(ctx) == [] and [a.question_id for a in questions.left_untested(got)] == ["Q1"]
              and "don't test this" in got["Q1"].text and outcomes(ctx) == ["read_as:leave_untested"],
              repr((res, got, outcomes(ctx))))

ctx, card, _ = degraded("implement", FAIL)
script([reader("revisit_plan")])
res = questions.apply_reply(ctx, "Q1: stop, rethink the plan")
got = questions.take_answers(ctx, "implement")
revisit = questions.revisit_requested(got)
h.test_result("#1386: 'stop, rethink the plan' is followed as revisit_plan, the words kept",
              res["answered"] == ["Q1"] and revisit is not None and "rethink the plan" in revisit.text
              and addenda(ctx) == [], repr((res, got)))

for label, call in (("unclear words", reader("provide", clear=False)), ("clear words naming no option", reader())):
    ctx, card, _ = degraded("spec_tests", FAIL)
    script([call])
    res = questions.apply_reply(ctx, "Q1: hmm, whatever the server allows")
    batch = questions.open_batch(ctx.flow)
    check = next((c for c in batch["cards"] if c["id"] == "Q1-words-1"), {})
    h.test_result("#1386: %s on a fact card raise a check card and change nothing" % label,
                  res["answered"] == [] and res["sent_back"] == ["Q1-words-1"] and "Q1-words-1" in res["still_open"]
                  and [c["id"] for c in batch["cards"]] == ["Q1-words-1"] and check.get("status") == "open"
                  and str(check.get("decision") or "").startswith("Is this what you meant?")
                  and addenda(ctx) == [] and outcomes(ctx) == ["sent_back"]
                  and any(e["kind"] == "typed_answer_sent_back" for e in ctx.flow.events()),
                  repr((res, batch, outcomes(ctx))))

script([])
res = questions.apply_reply(ctx, "Q1: hmm, whatever the server allows")
h.test_result("#1386: the same reply sent again is not read a second time",
              res["answered"] == [] and invocations("free_text_reader") == [] and "Already taken" in res["summary"],
              repr(res))

ctx, card, _ = degraded("spec_tests", FAIL)
script([reader("provide", clear=False)])
questions.apply_reply(ctx, "Q1: %s" % WORDS)
script([])
res = questions.apply_reply(ctx, "Q1-words-1: yes")
got = questions.take_answers(ctx, "spec_tests")
keys = [a["addendum"]["key"] for a in addenda(ctx)]
h.test_result("#1386: yes on a fact check card gives the fact it read, under the original question's addendum key",
              res["answered"] == ["Q1-words-1"] and [a["signature"] for a in addenda(ctx)] == [WORDS]
              and len(keys) == 1 and keys[0].startswith("spec_tests:Q1:") and got["Q1"].option_id == "provide"
              and got["Q1"].text == WORDS, repr((res, addenda(ctx), got)))

ctx, card, _ = degraded("spec_tests", FAIL)
script([{"role": "free_text_reader", "mode": "api_error", "status": 404}])
try:
    questions.apply_reply(ctx, "Q1: %s" % WORDS)
    stopped = False
except FlowStop:
    stopped = True
batch = questions.open_batch(ctx.flow)
h.test_result("#1386: a failed read is a stop that leaves the fact card open and the plan unchanged",
              stopped and [(c["id"], c["status"]) for c in batch["cards"]] == [("Q1", "open")] and addenda(ctx) == [],
              repr(batch))


h.summarize_and_exit()
