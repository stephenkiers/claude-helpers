#!/usr/bin/env python3
"""
Tests for the plan rebuttal round (scripts/flow3/steps/plan.py): the pure helpers, the stop classification built by
heal.py, the round's resume and skip paths, and the plain-words absence reasons on a card. No model is called.

Every module attribute this file replaces is replaced inside `patched(...)`, which restores it on exit (even when a
test fails), so the file is safe to collect into a larger process.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import copy
import os
import sys
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-rebuttal-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import questions, record, runner  # noqa: E402
from scripts.flow3 import heal as heal_mod  # noqa: E402
from scripts.flow3.steps import common, plan  # noqa: E402
from scripts.flow3 import prompts, voice  # noqa: E402
from scripts.flow3.types import (ABSENT_CALL, ABSENT_CAP, ABSENT_NO_OUTPUT, ABSENT_NO_POSITIONS,  # noqa: E402
                                 ABSENT_PROMPT, ABSENT_ROSTER, CallResult, CallSpec, FlowStop, absent_code, absent_text)

h = Harness("Flow v3 plan rebuttal paths")


def patched(*patches):
    """Replace each (object, name, value) for the length of a `with` block; every one is restored on exit."""
    stack = ExitStack()
    for target, name, value in patches:
        stack.enter_context(mock.patch.object(target, name, value))
    return stack


def card(**extra):
    q = {
        "id": "q1",
        "question": "Which store?",
        "options": [{"id": "sql", "label": "SQL", "consequence": "joins"},
                    {"id": "kv", "label": "Key-value", "consequence": "simple"}],
        "recommended": "sql",
        "expert_views": [
            {"expert": "Ann", "favours": "sql", "why": "joins matter"},
            {"expert": "Bob", "favours": "kv", "why": "simple wins"},
        ],
    }
    q.update(extra)
    return q


# ---- split detection and option mapping -------------------------------------------------------
q = card()
h.test_result("split: two different favoured options is a split", plan.split_question(q) is True)
same = card(expert_views=[{"expert": "Ann", "favours": "sql", "why": "a"},
                          {"expert": "Bob", "favours": "SQL", "why": "b"}])
h.test_result("split: agreement on one option is not a split", plan.split_question(same) is False)
one = card(expert_views=[{"expert": "Ann", "favours": "sql", "why": "a"}])
h.test_result("split: fewer than two views is never a split", plan.split_question(one) is False)
bad = card(expert_views=[{"expert": "Ann", "favours": "sql", "why": "a"},
                         {"expert": "Bob", "favours": "no such option", "why": "b"}])
h.test_result("split: a favours value naming no option counts as a split", plan.split_question(bad) is True)
h.test_result("favoured_option: matches a label ignoring case", questions.option_id_named(q, "key-VALUE") == "kv")

# ---- checked positions from one expert -------------------------------------------------------
sent = [q]
out = {"positions": [
    {"question_id": "q1", "favours": "sql", "argument": "joins", "reply_to_strongest": None,
     "criticisms": [{"option": "kv", "problem": "no joins"}, {"option": "sql", "problem": "self"},
                    {"option": "nope", "problem": "x"}, "junk"]},
    {"question_id": "q1", "favours": "sql", "argument": 42},
    {"question_id": "other", "favours": "sql", "argument": "stray"},
]}
checked = plan._checked(out, sent)
h.test_result("checked: keeps the one valid position", checked is not None and len(checked["positions"]) == 1)
if checked is not None:
    pos = checked["positions"][0]
    h.test_result("checked: keeps only criticisms of other real options",
                  pos["criticisms"] == [{"option": "kv", "problem": "no joins"}], repr(pos["criticisms"]))
    h.test_result("checked: a non-text reply becomes empty", pos["reply_to_strongest"] == "")
h.test_result("checked: no valid position gives None",
              plan._checked({"positions": [{"question_id": "q1", "favours": "sql", "argument": " "}]}, sent) is None)

# ---- panel views after the round --------------------------------------------------------------
positions = {questions.normalise_name("Ann"): {"favours": "sql", "argument": "joins matter", "criticisms": [],
                                               "reply_to_strongest": "fine"}}
views = plan.panel_views(q, positions, {questions.normalise_name("Bob"): ABSENT_ROSTER})
by_name = {v["expert"]: v for v in views}
h.test_result("panel: an answering expert holds", by_name["Ann"]["stance"] == "hold", repr(by_name["Ann"]))
h.test_result("panel: a non-answering expert is absent with its code",
              by_name["Bob"]["stance"] == "absent" and by_name["Bob"]["absent_reason"] == ABSENT_ROSTER,
              repr(by_name["Bob"]))
moved = plan.panel_views(q, {questions.normalise_name("Bob"): {"favours": "sql", "argument": "now joins"}})
h.test_result("panel: a changed favour is moved, from the original",
              [v for v in moved if v["expert"] == "Bob"][0]["stance"] == "moved")

# ---- saved rounds and skips -------------------------------------------------------------------
rb = {}
fp = plan._fingerprint(q)
rb["final"] = {"q1": {"fp": fp, "q": {"id": "q1"}}}
h.test_result("saved: a matching question reuses its post-round card", plan._saved_for(rb, q) == {"id": "q1"})
changed = copy.deepcopy(q)
changed["options"][1]["id"] = "kv-store"
h.test_result("saved: an option id changing means a new question", plan._saved_for(rb, changed) is None)
reworded = copy.deepcopy(q)
reworded["question"] = str(q.get("question") or "") + " (reworded)"
h.test_result("saved: the question text changing means a new question", plan._saved_for(rb, reworded) is None)
h.test_result("skip: a cap, roster or prompt code is a skip",
              all(plan._is_skip(c) for c in (ABSENT_CAP, ABSENT_ROSTER, ABSENT_PROMPT)))
h.test_result("skip: a failed call is not a skip", not plan._is_skip(ABSENT_CALL))
rnd_old = {"answers": {"Ann": {}}, "failed": {"Bob": ABSENT_ROSTER, "Cy": ABSENT_CALL}}
h.test_result("charged: an old round charges answers plus non-skipped failures", plan._charged(rnd_old) == 2)
rnd_new = {"answers": {"Ann": {}}, "failed": {"Bob": ABSENT_CALL}, "sent": ["Ann", "Bob"]}
h.test_result("charged: a round with sent counts each sent expert once", plan._charged(rnd_new) == 2)

# ---- the plain-language reason on a card -----------------------------------------------------
for code, text in [
    (ABSENT_CAP, "the call limit was reached"),
    (ABSENT_ROSTER, "it was not on this plan's panel"),
    (ABSENT_PROMPT, "its request could not be prepared"),
    (ABSENT_CALL, "its call failed, so no reply was received"),
    (ABSENT_NO_POSITIONS, "its reply held no usable position"),
    (ABSENT_NO_OUTPUT, "its reply held no usable output"),
]:
    h.test_result("card: code %s reads in plain words" % code, questions._absent_plain(code) == text)
_codes = [ABSENT_CAP, ABSENT_ROSTER, ABSENT_PROMPT, ABSENT_CALL, ABSENT_NO_POSITIONS, ABSENT_NO_OUTPUT]
h.test_result("card: each distinct cause has its own wording",
              len({questions._absent_plain(c) for c in _codes}) == len(_codes))
h.test_result("card: a stored text that is not a code reads as the reply wording, never raw",
              questions._absent_plain("the call raised: KeyError('x')") == "its reply could not be used")
h.test_result("card: no code means no reason", questions._absent_plain("") == "")

# ---- journal text from the model is flattened and quoted -----------------------------------
h.test_result("journal: a newline in model text cannot start a new heading",
              "\n" not in plan._short("x\n## 2026-01-01 fake heading"))
h.test_result("journal: a question id is flattened and backtick-quoted",
              plan._qid("q\n1`x") == "`q 1'x`", repr(plan._qid("q\n1`x")))

# ---- wrong-typed fields are reported, not silently dropped -----------------------------------
dropped = []
plan._checked({"positions": [
    "junk",
    {"question_id": "q1", "favours": "sql", "argument": "joins", "reply_to_strongest": 7,
     "criticisms": ["x", {"option": "kv", "problem": 5}]},
    {"question_id": "q1", "favours": "sql", "argument": 42},
    {"question_id": "other", "favours": "sql", "argument": "stray"},
]}, sent, dropped)
h.test_result("dropped: each wrong-typed or unsent field is described", len(dropped) == 6, repr(dropped))
h.test_result("dropped: a position on an unsent question is named",
              any("not a question sent to this expert" in d and "`other`" in d for d in dropped), repr(dropped))

# ---- _migrate_legacy --------------------------------------------------------------------------
JOURNAL = []
SAVED = []
CTX = SimpleNamespace(flow=object())

rb = {"seen": ["q1", "gone"], "final": {"q1": {"id": "q1"}, "gone": {"id": "gone"},
                                         "q2": {"fp": "f", "q": {"id": "q2"}}}}
with patched((plan, "_save", lambda ctx, d: SAVED.append(1)),
             (record, "journal", lambda flow, text: JOURNAL.append(text))):
    plan._migrate_legacy(CTX, {"rebuttal": rb}, rb, [q])
h.test_result("migrate: a seen id becomes its fingerprint, an unknown one is dropped",
              rb["seen"] == {"q1": plan._fingerprint(q)}, repr(rb["seen"]))
h.test_result("migrate: a bare orphan is dropped; a current-shape entry is kept without a matching question",
              rb["final"] == {"q1": {"fp": plan._fingerprint(q), "q": {"id": "q1"}},
                              "q2": {"fp": "f", "q": {"id": "q2"}}}, repr(rb["final"]))
h.test_result("migrate: it saves once and journals the dropped count",
              len(SAVED) == 1 and len(JOURNAL) == 1 and "1 legacy entry dropped" in JOURNAL[0], repr(JOURNAL))


# ---- stop finality is built by heal.py's own path ---------------------------------------------
class _Flow:
    """The part of a flow that heal.call reads: events, cost and a path."""

    def __init__(self) -> None:
        self.path = TMP / "flow"
        self.events: list = []

    def event(self, kind: str, **fields: object) -> None:
        self.events.append((kind, fields))

    def total_cost(self) -> float:
        return 0.0

    def get(self, key: str) -> None:
        return None

    def data(self, stage: str) -> dict:
        return {}


def _heal_ctx() -> SimpleNamespace:
    return SimpleNamespace(flow=_Flow(), cfg=SimpleNamespace(hard_usd=1e9, soft_usd=1e9, models={}))


def heal_stop(result: CallResult) -> FlowStop:
    """The FlowStop heal.call raises when the runner returns `result` on every launch (the runner is stubbed)."""
    spec = CallSpec(role="plan_rebuttal", prompt="p", schema={}, cwd=Path("."))
    with patched((runner, "run", lambda spec, flow, models: result), (record, "journal", lambda f, t: None)):
        try:
            heal_mod.call(_heal_ctx(), spec)
        except FlowStop as exc:
            return exc
    raise AssertionError("heal.call did not stop")


def call_result(**fields: object) -> CallResult:
    base = {"ok": False, "role": "plan_rebuttal", "model": "m"}
    base.update(fields)
    return CallResult(**base)  # type: ignore[arg-type]


FOUR_OH_FOUR = call_result(api_error_status=404, result_text="gone", parsed=True)
SCHEMA_BAD = call_result(parsed=True, schema_errors=("bad field",), session_id="s")
DENIED = call_result(parsed=True, permission_denials=({"tool_name": "Bash", "tool_input": {"command": "rm x"}},))
TIMED_OUT = call_result(parsed=False, timed_out=True)
KILLED = call_result(parsed=False, exit_code=137)
LIMITED = call_result(parsed=True, rate_limit={"status": "rejected"})

h.test_result("heal stop: an API 4xx is final for that expert", not heal_stop(FOUR_OH_FOUR).resumable)
h.test_result("heal stop: a schema rejection that survived its resume is final", not heal_stop(SCHEMA_BAD).resumable)
h.test_result("heal stop: a denied tool is final", not heal_stop(DENIED).resumable)
h.test_result("heal stop: a repeated timeout (retry exhausted) is final", not heal_stop(TIMED_OUT).resumable)
h.test_result("heal stop: a killed process is resumable", heal_stop(KILLED).resumable)
with mock.patch.dict(os.environ, {"FLOW3_LIMIT_CEILING_SECS": "0"}):
    h.test_result("heal stop: a usage limit past the wait ceiling is resumable", heal_stop(LIMITED).resumable)

# ---- _run_round: the round's calls, resumes, caps and skips -----------------------------------
INP = {"title": "t", "body": "b", "principles": "", "directions": ""}


def ok_reply(name: str) -> CallResult:
    """A rebuttal reply: Ann keeps SQL and Bob keeps key-value, each with a criticism of the other."""
    favours, against, reply = ("sql", "kv", "joins still matter") if name == "Ann" else ("kv", "sql", "simple still wins")
    return CallResult(ok=True, role="plan_rebuttal", model="m", num_turns=2, cost_usd=0.01,
                      output={"positions": [{"question_id": "q1", "favours": favours, "argument": name + " argument",
                                             "criticisms": [{"option": against, "problem": "a real cost"}],
                                             "reply_to_strongest": reply}]})


PANEL_OK = CallResult(ok=True, role="plan_synthesis", model="m", output={"questions": []}, session_id="s2")


def scripted(script: dict, calls: list):
    """A stand-in for heal.call. Each label in `script` gives its outcomes in order; otherwise the call succeeds."""

    def call(ctx: object, spec: str) -> CallResult:
        calls.append(spec)
        queue = script.get(spec)
        if queue:
            outcome = queue.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        if spec == "synthesis-panel":
            return PANEL_OK
        return ok_reply(spec.split(":", 1)[1])

    return call


def new_round(chosen=("Ann", "Bob")):
    qq = card()
    rnd = {"split": ["q1"], "unanimous": [], "unchecked": [], "answers": {}, "failed": {}, "sent": [],
           "turns": 0, "cost_usd": 0.0, "moved": [], "complete": False}
    rbk = {"rounds": [rnd], "calls": 0}
    dd = {"chosen": list(chosen), "advice": {}, "rebuttal": rbk}
    return qq, dd, rbk, rnd


def run_round(dd, rnd, qq, script, calls, roster=("Ann", "Bob"), extra=()):
    """Run one round with every model call and module write stubbed. Returns the FlowStop it raised, or None."""
    with patched((plan, "_save", lambda ctx, d: None),
                 (common, "reviewers", lambda stage: [{"name": n} for n in roster]),
                 (common, "persona_text", lambda e: "persona"),
                 (prompts, "render", lambda *a, **k: "prompt"),
                 (plan, "_spec", lambda ctx, role, text, label, **k: label),
                 (heal_mod, "call", scripted(script, calls)),
                 (record, "journal", lambda flow, text: JOURNAL.append(text)),
                 (voice, "directions_text", lambda flow: ""),
                 (questions, "build_card", lambda ctx, stage, question, *a, **k: dict(question)),
                 *extra):
        try:
            plan._run_round(CTX, dd, rnd, [qq], INP)
            return None
        except FlowStop as exc:
            return exc


def ran_stop(cls: str, turns: int = 2) -> FlowStop:
    """A resumable stop of one expert's call that ran for `turns` turns before it was stopped."""
    stop = FlowStop(cls, "the process was killed (137)", resumable=True)
    stop.turns = turns
    return stop


# A resumable stop ends the stage, and the expert is not recorded as failed.
qq, dd, rbk, rnd = new_round()
calls: list = []
limit_stop = FlowStop("limit", "usage or rate limit reached (429)", resumable=True)
raised = run_round(dd, rnd, qq, {"rebuttal:Bob": [limit_stop]}, calls)
h.test_result("round: a resumable stop ends the stage", raised is limit_stop, repr(raised))
h.test_result("round: the stopped expert is not recorded as failed, and stays charged",
              "Bob" not in rnd["failed"] and "Bob" in rnd["sent"], repr(rnd))
h.test_result("round: the expert that answered is kept", "Ann" in rnd["answers"], repr(rnd["answers"]))
h.test_result("round: the round is not complete, so a resume runs it again", rnd["complete"] is False)
h.test_result("round: a usage-limit stop uses no attempt (it is about the run)", rnd.get("attempts", {}) == {},
              repr(rnd.get("attempts")))
h.test_result("round: the stop is journalled with the expert's name",
              any("Bob's call was stopped" in t for t in JOURNAL), repr(JOURNAL[-1:]))

# Resume after the stop: Bob is called again, his answer is recorded and reaches the card, and he is charged once.
raised = run_round(dd, rnd, qq, {}, calls)
h.test_result("resume: the round finishes when the resumed call succeeds", raised is None and rnd["complete"] is True,
              repr(raised))
h.test_result("resume: Bob is called again on re-entry", calls.count("rebuttal:Bob") == 2, repr(calls))
h.test_result("resume: Bob's answer is recorded", "Bob" in rnd["answers"], repr(rnd["answers"]))
card_views = {v["expert"]: v for v in rbk["final"]["q1"]["q"]["expert_views"]}
h.test_result("resume: Bob's reply reaches the card", card_views.get("Bob", {}).get("reply") == "simple still wins",
              repr(card_views))
h.test_result("resume: the cap is not charged twice", rbk["calls"] == 2 and plan._charged(rnd) == 2,
              repr((rbk["calls"], plan._charged(rnd))))

# A resumable stop of a call that ran, repeated: the expert is recorded as not answering and the round goes on.
qq, dd, rbk, rnd = new_round()
calls = []
run_round(dd, rnd, qq, {"rebuttal:Bob": [ran_stop("environment")]}, calls)
# The script is per run, so the second stop is handed to the resumed run.
raised = run_round(dd, rnd, qq, {"rebuttal:Bob": [ran_stop("environment")]}, calls)
h.test_result("attempts: after the cap the round finishes", raised is None and rnd["complete"] is True, repr(raised))
h.test_result("attempts: a call stopped on every attempt is recorded as its call failing",
              rnd["failed"].get("Bob") == ABSENT_CALL, repr(rnd["failed"]))
h.test_result("attempts: Bob was called on each attempt, not more", calls.count("rebuttal:Bob") == 2, repr(calls))
h.test_result("attempts: the counted attempts are the cap",
              rnd.get("attempts") == {"Bob": plan.MAX_RESUMABLE_ATTEMPTS}, repr(rnd.get("attempts")))
h.test_result("attempts: a resumable stop of a call that used no turns is counted",
              plan._counts_as_attempt(ran_stop("environment", turns=0)) is True)
h.test_result("attempts: a stop of a call that ran is counted", plan._counts_as_attempt(ran_stop("environment")) is True)
h.test_result("attempts: a usage-limit stop is never counted, even after turns",
              plan._counts_as_attempt(ran_stop("limit")) is False)

# Zero-turn stops (a runner or environment failure at launch, or a killed process) are counted and capped too: two in
# a row end with the expert recorded as its call failing, and the round goes on. Nothing waits on the run.
qq, dd, rbk, rnd = new_round()
calls = []
zero_script = {"rebuttal:Bob": [ran_stop("runner", turns=0), ran_stop("runner", turns=0)]}
first = run_round(dd, rnd, qq, zero_script, calls)
second = run_round(dd, rnd, qq, zero_script, calls)
h.test_result("zero turns: the first resumable stop of a call that used no turns stops the stage",
              first is not None and first.cls == "runner", repr(first))
h.test_result("zero turns: two such stops in a row end with the expert failed as its call, and the round goes on",
              second is None and rnd["failed"].get("Bob") == ABSENT_CALL and rnd["complete"] is True,
              repr((second, rnd["failed"])))
h.test_result("zero turns: the expert was called once per attempt, and the cap is the counted attempts",
              calls.count("rebuttal:Bob") == 2 and rnd.get("attempts") == {"Bob": plan.MAX_RESUMABLE_ATTEMPTS},
              repr((calls, rnd.get("attempts"))))

# The decision is typed, not worded: a stop whose text reads like a usage limit but is not typed resumable is final.
qq, dd, rbk, rnd = new_round()
calls = []
worded = FlowStop("runner", "usage limit reached, please wait")
raised = run_round(dd, rnd, qq, {"rebuttal:Bob": [worded]}, calls)
h.test_result("typed: a limit-worded stop that is not typed resumable is recorded as the call failing",
              raised is None and rnd["failed"].get("Bob") == ABSENT_CALL and "Bob" not in rnd.get("attempts", {}),
              repr(rnd))

# Run-level stops: two budget stops in a row (even though Bob's call ran) stop the stage each time, use no attempt,
# leave Bob unfailed, and Bob is called again on resume and answers.
qq, dd, rbk, rnd = new_round()
calls = []


def budget_stop() -> FlowStop:
    return ran_stop("budget", turns=3)


script = {"rebuttal:Bob": [budget_stop(), budget_stop()]}
first = run_round(dd, rnd, qq, script, calls)
second = run_round(dd, rnd, qq, script, calls)
h.test_result("budget: the first budget stop is resumable and stops the stage",
              first is not None and first.cls == "budget", repr(first))
h.test_result("budget: a repeat budget stop also stops the stage, with no attempt used",
              second is not None and second.cls == "budget" and rnd.get("attempts", {}) == {}, repr((second, rnd)))
h.test_result("budget: two run-level stops leave Bob unfailed", "Bob" not in rnd["failed"], repr(rnd["failed"]))
third = run_round(dd, rnd, qq, {}, calls)
h.test_result("budget: on resume Bob is called again and answers, and the round completes",
              third is None and "Bob" in rnd["answers"] and rnd["complete"] is True
              and calls.count("rebuttal:Bob") == 3, repr((third, rnd["failed"], calls)))

# A failure of one call that a retry would repeat is recorded, and the round goes on.
qq, dd, rbk, rnd = new_round()
calls = []
final_stop = heal_stop(SCHEMA_BAD)
raised = run_round(dd, rnd, qq, {"rebuttal:Bob": [final_stop]}, calls)
h.test_result("final: a schema stop from heal does not stop the stage", raised is None, repr(raised))
h.test_result("final: the expert is recorded as its call failing", rnd["failed"].get("Bob") == ABSENT_CALL,
              repr(rnd["failed"]))
h.test_result("final: the round completes", rnd["complete"] is True)
views = {v["expert"]: v for v in rbk["final"]["q1"]["q"]["expert_views"]}
h.test_result("final: the card says the call failed, in plain words",
              questions._absent_plain(views["Bob"].get("absent_reason", "")) == "its call failed, so no reply was received",
              repr(views.get("Bob")))

qq, dd, rbk, rnd = new_round()
calls = []
raised = run_round(dd, rnd, qq, {"rebuttal:Bob": [heal_stop(TIMED_OUT), heal_stop(TIMED_OUT)]}, calls)
h.test_result("final: a repeated timeout from heal is recorded and the round goes on",
              raised is None and rnd["failed"].get("Bob") == ABSENT_CALL and rnd["complete"] is True, repr(rnd["failed"]))

qq, dd, rbk, rnd = new_round()
calls = []
raised = run_round(dd, rnd, qq, {"rebuttal:Bob": [FlowStop("runner", "claude reported an API error 404: gone")]},
                   calls)
h.test_result("final: a plain runner stop with no resumable flag is recorded, not retried",
              raised is None and rnd["failed"].get("Bob") == ABSENT_CALL, repr(rnd["failed"]))

# Skips: the call cap, the plan roster and a prompt that cannot be built. Each reason reads plainly on the card.
qq, dd, rbk, rnd = new_round()
calls = []
run_round(dd, rnd, qq, {}, calls, extra=((plan, "MAX_REBUTTAL_CALLS", 0),))
h.test_result("skip: the call cap skips both experts with the cap code",
              rnd["failed"] == {"Ann": ABSENT_CAP, "Bob": ABSENT_CAP} and calls == [], repr(rnd["failed"]))
h.test_result("skip: a capped expert reads as the call limit on the card",
              questions._absent_plain(rnd["failed"]["Ann"]) == "the call limit was reached")

qq, dd, rbk, rnd = new_round()
calls = []
run_round(dd, rnd, qq, {}, calls, roster=("Ann",))
h.test_result("skip: an expert not in the plan roster gets the roster code", rnd["failed"].get("Bob") == ABSENT_ROSTER,
              repr(rnd["failed"]))
h.test_result("skip: a rostered-out expert reads as not on the panel",
              questions._absent_plain(rnd["failed"].get("Bob", "")) == "it was not on this plan's panel")


def render_bob_fails(name: str, **values: object) -> str:
    if values.get("expert") == "Bob":
        raise ValueError("the template is missing")
    return "prompt"


qq, dd, rbk, rnd = new_round()
calls = []
run_round(dd, rnd, qq, {}, calls, extra=((prompts, "render", render_bob_fails),))
h.test_result("skip: a prompt that cannot be built gets the prompt code", rnd["failed"].get("Bob") == ABSENT_PROMPT,
              repr(rnd["failed"]))
h.test_result("skip: a prompt that cannot be built is never sent",
              "rebuttal:Bob" not in calls and "rebuttal:Ann" in calls, repr(calls))
h.test_result("skip: a prompt-build failure reads as not prepared",
              questions._absent_plain(ABSENT_PROMPT) == "its request could not be prepared")

# ---- a saved round in the old 'skipped: ...' wording reads as codes ----------------------------
legacy_rnd = {"split": ["q1"], "answers": {}, "failed": {
    "Ann": "skipped: rebuttal call cap reached",
    "Bob": "skipped: not in the plan roster",
    "Cy": "not answered: its call failed",
    "Dee": ABSENT_CAP,
}, "turns": 0, "cost_usd": 0.0}
legacy_rb = {"rounds": [legacy_rnd]}
h.test_result("legacy: a save with old text needs normalising", plan._normalise_rounds(legacy_rb) is True)
h.test_result("legacy: old skip and call texts become absence codes",
              legacy_rnd["failed"] == {"Ann": ABSENT_CAP, "Bob": ABSENT_ROSTER, "Cy": ABSENT_CALL, "Dee": ABSENT_CAP},
              repr(legacy_rnd["failed"]))
h.test_result("legacy: normalising a second time changes nothing", plan._normalise_rounds(legacy_rb) is False)
h.test_result("legacy: the old skips are not charged, the failed call is", plan._charged(legacy_rnd) == 1,
              repr(plan._charged(legacy_rnd)))
h.test_result("legacy: the card reads the old reasons in plain words",
              [questions._absent_plain(legacy_rnd["failed"][n]) for n in ("Ann", "Bob", "Cy")] == [
                  "the call limit was reached", "it was not on this plan's panel",
                  "its call failed, so no reply was received"])
h.test_result("legacy: the report counts the old skips as skipped",
              "- calls made: 1; skipped: 3; not answering: 1" in plan._rebuttal_text(legacy_rb),
              plan._rebuttal_text(legacy_rb))
h.test_result("legacy: a 'skipped:' prompt-build reason maps to the prompt code",
              plan._absent_code("skipped: the template is missing") == ABSENT_PROMPT)
h.test_result("legacy: 'skipped: could not capture context' maps to the prompt code",
              plan._absent_code("skipped: could not capture context") == ABSENT_PROMPT)
h.test_result("legacy: a skip text that only contains 'cap' as part of a word is not the cap code",
              plan._absent_code("skipped: capacity planning") == ABSENT_PROMPT)
h.test_result("legacy: a text that does not start with 'skipped:' is a failed call",
              plan._absent_code("rebuttal call cap reached") == ABSENT_CALL)
# The branch of _normalise_rounds that leaves a round alone: a round that is not a dict, or whose `failed` is not a dict.
odd_rb = {"rounds": ["junk", {"split": ["q1"]}, {"failed": "not a dict"}]}
h.test_result("legacy: a round that is not a dict, or has no failed dict, is left alone",
              plan._normalise_rounds(odd_rb) is False and odd_rb["rounds"][2] == {"failed": "not a dict"},
              repr(odd_rb))
h.test_result("typed: absent_code accepts only the exact codes",
              absent_code(ABSENT_CAP) == ABSENT_CAP and absent_code("cap ") is None
              and absent_code("skipped: rebuttal call cap reached") is None)
h.test_result("typed: absent_text of a code is its plain words",
              absent_text(ABSENT_ROSTER) == "it was not on this plan's panel" and absent_text("") == "")

# ---- run() normalises a saved round on load, before any other step reads it -------------------
class _LoadStop(Exception):
    """Raised by the stand-in for _inputs, so run() stops right after the load step."""


def _stop_at_inputs(ctx: object, d: dict) -> dict:
    raise _LoadStop()


saved_load: dict = {}
load_flow = SimpleNamespace(
    data=lambda stage: {"phase": "audit", "rebuttal": {"rounds": [{
        "split": ["q1"], "answers": {}, "failed": {"Ann": "skipped: rebuttal call cap reached"},
        "turns": 0, "cost_usd": 0.0}]}},
    set_data=lambda stage, value: saved_load.update(d=copy.deepcopy(value)))
with patched((plan, "_inputs", _stop_at_inputs)):
    try:
        plan.run(SimpleNamespace(flow=load_flow))
    except _LoadStop:
        pass
saved_failed = (((saved_load.get("d") or {}).get("rebuttal") or {}).get("rounds") or [{}])[0].get("failed")
h.test_result("load: run() rewrites an old-wording round as its code before reading the inputs",
              saved_failed == {"Ann": ABSENT_CAP}, repr(saved_load))

# ---- model-supplied question ids cannot forge a journal heading -------------------------------
FORGED = "x\n## 2026-01-01 forged heading"
JOURNAL.clear()
with patched((record, "journal", lambda flow, text: JOURNAL.append(text))):
    plan._take_model_fields(CTX, {"id": FORGED, "options": [{"id": "a"}], "recommended": "a"}, {"outcome": "  "})
h.test_result("journal: a question id with a newline and heading writes no new line",
              len(JOURNAL) == 1 and "\n" not in JOURNAL[0] and "`x ## 2026-01-01 forged heading`" in JOURNAL[0],
              repr(JOURNAL))

JOURNAL.clear()
with patched((record, "journal", lambda flow, text: JOURNAL.append(text))):
    took = plan._take_model_fields(CTX, {"id": "q1", "options": [{"id": "a"}], "recommended": "a", "impact": "OLD"},
                                   {"impact": "NEW-IMPACT the team ships a day earlier"})
    kept = plan._take_model_fields(CTX, {"id": "q1", "options": [{"id": "a"}], "recommended": "a", "impact": "OLD"},
                                   {"impact": " "})
h.test_result("the post-rebuttal synthesis may rewrite impact; an empty one keeps the earlier value",
              took.get("impact") == "NEW-IMPACT the team ships a day earlier" and kept.get("impact") == "OLD"
              and any("impact" in t for t in JOURNAL), repr((took, kept, JOURNAL)))

JOURNAL.clear()
qq, dd, rbk, rnd = new_round()
rnd["split"] = ["q1\n## 2026-01-01 forged heading"]  # no question matches, so no expert is called
run_round(dd, rnd, qq, {}, [], roster=())
h.test_result("journal: a split id with a newline writes no new line",
              any("no expert answered" in t for t in JOURNAL) and all("\n" not in t for t in JOURNAL), repr(JOURNAL))

h.summarize_and_exit()
