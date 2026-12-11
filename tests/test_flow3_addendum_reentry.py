#!/usr/bin/env python3
"""
Tests that plan addenda stay correct when a step is killed between writing the addendum and saving the
question batch, and then run again: a re-run replaces or removes the addendum instead of leaving a stale
or duplicate one. Also the addendum key, drop_plan_addendum and the one-line signature. No real model is
called: the fake claude binary answers.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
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

from scripts.flow3 import context, heal, plan_interfaces, questions, repoconfig, runner, schemas  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Answer  # noqa: E402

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
PARTS = [{"name": "retry_limit", "value": "RETRY_LIMIT = 5", "source": "ticket", "where": "the ticket body",
          "is_guess": False, "quote": QUOTE}]

_COUNTER = [0]


def make_ctx():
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
    text = "provider: local\ncheck: {full: 'true'}\nquestions: {trust: normal}\n"
    (clone / ".claude" / "flow.yaml").write_text(text)
    repoconfig.external_config_file(clone).parent.mkdir(parents=True, exist_ok=True)  # trust only counts outside
    repoconfig.external_config_file(clone).write_text(text)
    (clone / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    issues = origin / "flow3" / "issues"
    issues.mkdir(parents=True)
    (issues / ("%d.md" % issue)).write_text("# Retry ticket\n\n%s" % BODY)
    plan_data = {"phase": "done", "plan": json.loads(json.dumps(PLAN)),
                 "ticket_body": {"text": BODY, "read_at": "2026-12-01T00:00:00Z"}}
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Retry ticket", clone)
    flow.set("worktree", str(clone))
    flow.set_data("plan", plan_data)
    return context.build(flow)


def script(calls):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls}))


def fact_q(qid="Q1"):
    return {"id": qid, "question": "How many attempts may a fetch make?",
            "context": "Writing the spec test for fetch retries in tests/test_fetch.py.",
            "options": [{"id": "a", "label": "Three attempts", "consequence": "The test expects 3 attempts."},
                        {"id": "b", "label": "Five attempts", "consequence": "The test expects 5 attempts."}],
            "recommended": "a", "kind": "fact", "reversible": True, "themes": ["retries"]}


def human_q(qid="Q2"):
    return {"id": qid, "question": "May the retry loop sleep between attempts?",
            "context": "The fetch retry loop could block a caller.",
            "options": [{"id": "yes", "label": "Yes", "consequence": "Callers may wait."},
                        {"id": "no", "label": "No", "consequence": "Retries are immediate."}],
            "recommended": "no", "kind": "risk", "risk": "A sleeping loop could stall callers.",
            "reversible": True, "themes": ["retries"]}


def scout(answer="5 attempts", found=True):
    entry = {"question_id": "Q1", "found": found, "option_id": "", "answer": answer if found else "",
             "evidence": "read the ticket" if found else ""}
    if found:
        entry["source"] = "ticket_body"
        entry["quote"] = QUOTE
    return {"role": "fact_scout", "output": {"answers": [entry]}}


def proposer():
    proposal = {"question_id": "Q1", "parts": PARTS, "guesses": []}
    schema = schemas.BY_ROLE.get("proposer")

    def fit(s, value):
        out = {}
        for key in s.get("properties", {}):
            if key in value:
                out[key] = value[key]
        return out

    def walk(s):
        if not isinstance(s, dict) or s.get("type") != "object":
            return None
        props = s.get("properties", {})
        if "parts" in props:
            return fit(s, proposal)
        for key, sub in props.items():
            inner = sub.get("items") if sub.get("type") == "array" else sub
            got = walk(inner)
            if got is not None:
                return {key: [got] if sub.get("type") == "array" else got}
        return None

    shaped = walk(schema) if isinstance(schema, dict) else None
    return {"role": "proposer", "output": shaped if shaped is not None else proposal}


def voice_accept_changes(change):
    return {"role": "voice", "output": {"answers": [
        {"question_id": "Q1", "option_id": "accept_changes", "answer": change, "reason_quote": change,
         "confidence": "high"}], "directions": [], "unplaced": []}}


def interfaces(ctx):
    return list((ctx.flow.data("plan").get("plan") or {}).get("interfaces") or [])


def addenda(ctx, key=None, qid=None):
    out = []
    for i in interfaces(ctx):
        a = i.get("addendum") if isinstance(i, dict) else None
        if isinstance(a, dict) and (key is None or a.get("key") == key) and (qid is None or a.get("question_id") == qid):
            out.append(i)
    return out


def killed(fn):
    """Run fn with _save_batch raising, as if the process died right before the batch was written."""
    real = questions._save_batch

    def boom(flow, batch):
        raise RuntimeError("killed before the batch was saved")

    questions._save_batch = boom
    died = False
    try:
        fn()
    except RuntimeError as exc:
        died = "killed before" in str(exc)
    finally:
        questions._save_batch = real
    return died


def open_card(ctx, qid="Q1"):
    batch = questions.open_batch(ctx.flow) or {"cards": []}
    return next((c for c in batch["cards"] if c["id"] == qid), None)


def proposal_card_ctx(stage):
    ctx = make_ctx()
    script([scout(found=False), proposer()])
    questions.resolve(ctx, stage, [fact_q()], propose=True)
    return ctx


h = Harness("Flow v3 addendum re-entry")

A = "use a backoff of 2 seconds"
B = "use a backoff of 9 minutes"

# ---- T1: a re-run accept_changes replaces the addendum -------------------------------------------

ctx = proposal_card_ctx("spec_tests")
card = open_card(ctx)
key = questions._addendum_key("spec_tests", card)
script([voice_accept_changes(A)])
died = killed(lambda: questions.apply_reply(ctx, "Take the proposal but %s." % A))
first = addenda(ctx, key)
h.test_result("T1: the killed reply left the plan with the addendum and the batch open",
              died and len(first) == 1 and A in first[0]["signature"] and questions.open_batch(ctx.flow) is not None,
              repr((died, interfaces(ctx))))
script([voice_accept_changes(B)])
res = questions.apply_reply(ctx, "Take the proposal but %s." % B)
after = addenda(ctx, key)
h.test_result("T1: the re-run leaves exactly one addendum with that key, carrying the new shape",
              res["answered"] == ["Q1"] and len(after) == 1 and B in after[0]["signature"]
              and A not in after[0]["signature"], repr(after))

# ---- T2: a re-run that does not accept removes the addendum --------------------------------------

for stage, leave in (("spec_tests", "leave_untested"), ("implement", "revisit_plan")):
    ctx = proposal_card_ctx(stage)
    card = open_card(ctx)
    key = questions._addendum_key(stage, card)
    other = dict(card, unit="u2")
    script([voice_accept_changes(A)])
    killed(lambda: questions.apply_reply(ctx, "Take the proposal but %s." % A))
    questions.amend_plan_interfaces(ctx, stage, other, Answer("Q1", "accept", "x", "human", shape="other: 1"))
    h.test_result("T2 (%s): before the re-run the addendum exists" % stage, len(addenda(ctx, key)) == 1,
                  repr(interfaces(ctx)))
    script([])
    res = questions.apply_reply(ctx, "Q1: %s" % leave)
    h.test_result("T2 (%s): answering %s removes this card's addendum" % (stage, leave),
                  res["answered"] == ["Q1"] and addenda(ctx, key) == [], repr(interfaces(ctx)))
    h.test_result("T2 (%s): another unit's addendum with the same question id stays" % stage,
                  len(addenda(ctx, questions._addendum_key(stage, other))) == 1, repr(interfaces(ctx)))

# ---- T3: resolve re-run replaces or removes a fact's addendum -------------------------------------

ctx = make_ctx()
SHAPE1, SHAPE2 = "retry_limit: RETRY_LIMIT = 5", "retry_limit: RETRY_LIMIT = 7"
qs = lambda: [fact_q("Q1"), human_q("Q2")]  # noqa: E731
script([scout(SHAPE1)])
died = killed(lambda: questions.resolve(ctx, "spec_tests", qs(), propose=True))
first = addenda(ctx, qid="Q1")
h.test_result("T3: the killed resolve left an addendum for the fact settled from the ticket",
              died and len(first) == 1 and SHAPE1 in first[0]["signature"], repr((died, interfaces(ctx))))
script([scout(SHAPE2)])
auto, human = questions.resolve(ctx, "spec_tests", qs(), propose=True)
second = addenda(ctx, qid="Q1")
h.test_result("T3: the re-run with a different shape leaves exactly one addendum, with the new shape",
              "Q1" in auto and [c["id"] for c in human] == ["Q2"] and len(second) == 1
              and SHAPE2 in second[0]["signature"] and SHAPE1 not in second[0]["signature"], repr((auto, interfaces(ctx))))
script([scout(found=False), proposer()])
auto, human = questions.resolve(ctx, "spec_tests", qs(), propose=True)
h.test_result("T3: a re-run where the fact is not settled shows a proposal card and removes the addendum",
              "Q1" not in auto and "Q1" in [c["id"] for c in human] and addenda(ctx, qid="Q1") == [],
              repr((auto, [c["id"] for c in human], interfaces(ctx))))

# T3, proposal form: an accepted proposal card's addendum (killed before its batch save) is replaced
# or removed by a resolve re-run, so exactly one addendum is left for the fact.
PROP_PLAIN = dict(id="Q1", decision=fact_q()["question"], unit="")

ctx = proposal_card_ctx("spec_tests")
prop_key = questions._addendum_key("spec_tests", open_card(ctx))
script([voice_accept_changes(A)])
killed(lambda: questions.apply_reply(ctx, "Take the proposal but %s." % A))
h.test_result("T3 (proposal form): the killed reply left a proposal-form addendum",
              len(addenda(ctx, prop_key)) == 1, repr(interfaces(ctx)))
script([scout(SHAPE1)])
auto, human = questions.resolve(ctx, "spec_tests", qs(), propose=True)
h.test_result("T3 (proposal form): a re-run that settles the fact leaves one addendum, under the plain key",
              "Q1" in auto and len(addenda(ctx, qid="Q1")) == 1
              and len(addenda(ctx, questions._addendum_key("spec_tests", PROP_PLAIN))) == 1
              and addenda(ctx, prop_key) == [], repr(interfaces(ctx)))

ctx = proposal_card_ctx("spec_tests")
prop_key = questions._addendum_key("spec_tests", open_card(ctx))
script([voice_accept_changes(A)])
killed(lambda: questions.apply_reply(ctx, "Take the proposal but %s." % A))
h.test_result("T3 (proposal form, unsettled): the killed reply left a proposal-form addendum",
              len(addenda(ctx, prop_key)) == 1, repr(interfaces(ctx)))
script([scout(found=False), proposer()])
auto, human = questions.resolve(ctx, "spec_tests", qs(), propose=True)
h.test_result("T3 (proposal form, unsettled): a re-run where the fact is unsettled removes the proposal-form addendum",
              "Q1" not in auto and "Q1" in [c["id"] for c in human] and addenda(ctx, qid="Q1") == [],
              repr((auto, [c["id"] for c in human], interfaces(ctx))))

fact_cards = questions._fact_addendum_cards("spec_tests", fact_q(), {"unit": "u1"})
fact_keys = {questions._addendum_key("spec_tests", c) for c in fact_cards}
h.test_result("T3: _fact_addendum_cards returns the plain and the proposal form, each with the unit",
              [c["decision"] for c in fact_cards] == [fact_q()["question"], "Proposed answer for: " + fact_q()["question"]]
              and all(c["id"] == "Q1" and c["unit"] == "u1" for c in fact_cards) and len(fact_keys) == 2,
              repr(fact_cards))

# ---- T4: drop_plan_addendum ----------------------------------------------------------------------

ctx = make_ctx()
c1 = {"id": "Q1", "decision": "first question", "unit": ""}
c2 = {"id": "Q2", "decision": "second question", "unit": ""}
questions.amend_plan_interfaces(ctx, "spec_tests", c1, Answer("Q1", "accept", "one", "human", shape="one: 1"))
questions.amend_plan_interfaces(ctx, "spec_tests", c2, Answer("Q2", "accept", "two", "human", shape="two: 2"))
k1, k2 = questions._addendum_key("spec_tests", c1), questions._addendum_key("spec_tests", c2)
questions.drop_plan_addendum(ctx, "spec_tests", c1)
left = interfaces(ctx)
h.test_result("T4: only the item with the matching key is removed",
              addenda(ctx, k1) == [] and len(addenda(ctx, k2)) == 1
              and any(i.get("name") == "fetch" for i in left) and len(left) == 2, repr(left))
questions.drop_plan_addendum(ctx, "spec_tests", c1)
h.test_result("T4: dropping a key that has no item changes nothing", interfaces(ctx) == left, repr(interfaces(ctx)))
questions.drop_plan_addendum(ctx, "implement", c2)
h.test_result("T4: the same card at another stage has a different key and changes nothing",
              interfaces(ctx) == left, repr(interfaces(ctx)))
ctx.flow.set_data("plan", {"phase": "done"})
ok = True
try:
    questions.drop_plan_addendum(ctx, "spec_tests", c1)
except Exception as exc:  # noqa: BLE001
    ok = False
    print(exc)
h.test_result("T4: a flow with no plan dict is a no-op", ok and ctx.flow.data("plan") == {"phase": "done"},
              repr(ctx.flow.data("plan")))

# ---- T5: the signature is one line ---------------------------------------------------------------

ctx = make_ctx()
card = {"id": "Q5", "decision": "what are the fields?", "unit": ""}
questions.amend_plan_interfaces(ctx, "spec_tests", card, Answer("Q5", "accept", "t", "human", shape="name: str\n  count: int\n"))
entry = addenda(ctx, qid="Q5")
h.test_result("T5: the stored signature has its whitespace collapsed",
              len(entry) == 1 and entry[0]["signature"] == "name: str count: int", repr(entry))
rows = [r for r in plan_interfaces.interfaces_text(plan_interfaces.plan_of(ctx)).splitlines()
        if "name: str count: int" in r]
h.test_result("T5: interfaces_text renders it on one line ending with where it was added",
              len(rows) == 1 and rows[0].endswith("(added at spec_tests, question Q5)"), repr(rows))

# ---- T6: the addendum key ------------------------------------------------------------------------

unitless = {"id": "Q1", "decision": "how many?"}
empty = {"id": "Q1", "decision": "how many?", "unit": ""}
k_none, k_empty = questions._addendum_key("spec_tests", unitless), questions._addendum_key("spec_tests", empty)
h.test_result("T6: a card with no unit and a card with unit '' share a key that ends with ':'",
              k_none == k_empty and k_none.endswith(":"), repr((k_none, k_empty)))
h.test_result("T6: a card with a unit has a different key",
              questions._addendum_key("spec_tests", dict(empty, unit="u1")) != k_empty, "")
h.test_result("T6: two unitless cards with different decision text have different keys",
              questions._addendum_key("spec_tests", dict(unitless, decision="how few?")) != k_none, "")

h.summarize_and_exit()
