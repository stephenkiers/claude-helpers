#!/usr/bin/env python3
"""A stop's own card (#1420): which stops have a written card, the checks every card passes, the one bounded model
call for a stop nobody planned for, and what the readers show."""

import _test_harness  # noqa: F401  (isolates direct runs)
import copy
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-stop-card-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ["FLOW3_FAKE_LOG"] = str(TMP / "calls.jsonl")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import engine, heal, inbox, record, runner, stop_actions, stop_card, stop_copy, stop_note  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowStop, StageResult, make_stop  # noqa: E402

h = Harness("flow3 stop card")
PROJECT = TMP / "project"
KINDS = stop_actions.KINDS
CFG = SimpleNamespace(hard_usd=20.0, soft_usd=10.0, source="external", ignored=(), models={})
UNPLANNED = ("check", "tests/test_x.py::test_y failed after the fixes ran out")
REPLY = {
    "headline": "The date test fails outside UTC",
    "why_blocked": "The new test compares local time with UTC, so it fails on this machine.",
    "why_matters": "The ticket cannot go to review while its own test is red.",
    "decision": "Should the test pin its time zone, or should the code convert the date?",
    "options": [{"kind": "resume_note", "effect": "The next step pins the zone in the test."},
                {"kind": "claude_prompt", "effect": "You look at the date code by hand first."}],
    "recommended_kind": "resume_note", "recommended_why": "The code is right; only the test assumes a zone.",
    "suggestion": "Pin the zone in the test to UTC.",
}
_issue = [100]


def git(*args, cwd=PROJECT):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=str(cwd), check=True,
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def blocked(needs, what="run the generator", reason="the step needs it"):
    return heal.blocked_stop(SimpleNamespace(flow=new_flow()), "implementer",
                             {"status": "blocked", "summary": "s", "blocked": {"needs": needs, "what": what,
                                                                               "reason": reason}}, None, [])


def new_flow(title="Fix the date test"):
    _issue[0] += 1
    return FlowDir.create("acme.widgets", _issue[0], title, PROJECT)


def script(*calls):
    (TMP / "calls.jsonl").write_text("", encoding="utf-8")
    _issue[0] += 1  # a new file each time: the fake remembers which entries of a script it has used
    path = TMP / ("script%d.json" % _issue[0])
    path.write_text(json.dumps({"calls": list(calls), "default": {"mode": "no_output"}}), encoding="utf-8")
    os.environ["FLOW3_FAKE_SCRIPT"] = str(path)


def launches():
    return [json.loads(line) for line in (TMP / "calls.jsonl").read_text(encoding="utf-8").splitlines()]


def outcomes(flow):
    return [(e.get("outcome"), e.get("reason")) for e in flow.events() if e.get("kind") == "stop_card"]


def run_stop(cls, reason, *calls, flow=None, stage="implement", spent=0.0, build=None, switch=None, worktree=None):
    """Run a flow into this stop through the engine, with the model call allowed; returns (flow, stop on disk)."""
    flow = flow or new_flow()
    if worktree:
        flow.set("worktree", str(worktree))
        flow.set("branch", "work")
    if spent:
        flow.event("call", cost_usd=spent)
    script(*calls)

    def fail(_ctx):
        raise FlowStop(cls, reason)

    stages = {s: (lambda _c: StageResult("done")) for s in
              ("worktree", "plan", "spec_tests", "implement", "review", "fix", "ship", "merge")}
    stages[stage] = fail
    ctx = build or (lambda f: SimpleNamespace(flow=f, cfg=CFG, repo_root=PROJECT))
    old = os.environ.pop(stop_card.SWITCH_ENV, None)
    if switch is not None:
        os.environ[stop_card.SWITCH_ENV] = switch
    try:
        engine.run_flow(flow, Event("start"), stages, ctx)
    finally:
        os.environ.pop(stop_card.SWITCH_ENV, None)
        if old is not None:
            os.environ[stop_card.SWITCH_ENV] = old
    return flow, record.read_stop(flow) or {}


def model_doc(**over):
    return stop_card._from_reply(dict(copy.deepcopy(REPLY), **over))


def bad(doc, resume_blocked=False):
    return stop_card.problems(doc, *UNPLANNED, resume_blocked=resume_blocked, facts={"title": "T", "stage": "fix"})


def test_registry():
    shell, other, env, human = (blocked(n) for n in ("shell", "other_file", "environment", "human"))
    dirty = "the worktree has uncommitted changes: a.py"
    cases = [
        ("a failed model call", ("runner", "the implementer call failed: exit 1", "implement", None), "fixed"),
        ("an exception that quotes one", ("runner", "ValueError: the x call failed", "plan", None), None),
        ("dirty beats the last blocked record", ("human", dirty, "implement", {"needs": "other_file"}),
         "dirty-worktree"),
        ("shell", (shell.cls, shell.reason, "implement", {"needs": "shell"}), "blocked-shell"),
        ("other file", (other.cls, other.reason, "implement", {"needs": "other_file"}), "blocked-other-file"),
        ("environment", (env.cls, env.reason, "implement", {"needs": "environment"}), "blocked-environment"),
        ("a person's need", (human.cls, human.reason, "implement", {"needs": "human"}), None),
        ("the merge gate", ("human", "hold", "merge_gate", None), "stopped-at-gate"),
        ("a check", UNPLANNED + ("fix", None), None),
        ("a class from the future", ("brand-new", "x", "fix", None), None),
    ] + [(c, (c, "x", "plan", None), "fixed") for c in ("limit", "budget", "config", "held", "split", "not_fit")]
    wrong = [(name, stop_card.planned(*args)) for name, args, want in cases if stop_card.planned(*args) != want]
    h.test_result("each stop is fixed, composed or unplanned as the registry says", not wrong, str(wrong))


def test_advice():
    shell, other = blocked("shell"), blocked("other_file")
    h.test_result("a needed command has its own headline",
                  stop_copy.describe("implement", shell.reason)["headline"]
                  == "A step needs a command the agent cannot run", shell.reason)
    h.test_result("a file the agent may not edit says that a plain resume is refused",
                  "A plain resume is refused until something there changes."
                  in stop_copy.describe("implement", other.reason)["recommended"], other.reason)
    quoted = "the unit failed; the worker wrote: 'a command run, which it cannot do'"
    h.test_result("words quoted from a worker do not pick a card's wording",
                  stop_copy.describe("implement", quoted) == stop_copy.describe("implement", "x"), quoted)


_REASONS = {"dirty-worktree": ("human", "uncommitted changes in a.py"), "stopped-at-gate": ("human", "hold"),
            "test-edit-questions": ("implement", "asked questions while editing existing tests"),
            "kept-asking": ("implement", "unit 2 kept asking questions"),
            "hand-edit-uncommitted": ("implement", "the hand edit is not committed"),
            "already-merged": ("merge", "PR #5 was already merged"), "base-red": ("base-red", "main is red"),
            "merge-contended": ("merge-contended", "main kept moving"),
            "dependency": ("dependency", "this ticket depends on #7"), "blocked-shell": ("implement", "x"),
            "blocked-other-file": ("implement", "x"), "blocked-environment": ("environment", "x")}


def test_question_cap():
    wrong = []
    for cls, reason in (("implement", "unit 2 kept asking questions"), ("implement", "the test author kept asking "
                        "questions"), ("conflict", "the conflicts in a.py kept raising questions"),
                        ("implement", "the implementer kept asking questions while editing existing tests")):
        kinds = stop_actions.kinds_for(cls, reason)
        if stop_copy.special_id(cls, reason) != "kept-asking" or kinds[0] != "resume":
            wrong.append((cls, reason, kinds))
    h.test_result("a question-round cap recommends a plain resume, conflicts included", not wrong, str(wrong))
    old = stop_actions.kinds_for("implement", _REASONS["test-edit-questions"][1])
    h.test_result("an older test-question stop recommends a plain resume too", old[0] == "resume", str(old))


def test_composed():
    wrong, refused = [], []
    for card_id in stop_card.composed_ids():
        cls, reason = _REASONS[card_id]
        for held in (False, True):
            facts = {"cls": cls, "reason": reason, "stage": "implement", "issue": 3, "title": "T", "purpose": "P",
                     "dependency": 7, "resume_blocked": held, "resume_blocker": "The worktree is not ready."}
            doc = stop_card.compose(card_id, facts)
            found = stop_card.problems(doc, cls, reason, resume_blocked=held, facts=facts)
            pick = [a["kind"] for a in doc["actions"] if a["recommended"]]
            shown = [a["kind"] for a in stop_actions.actions_for(cls, reason, json.loads(json.dumps(doc)))
                     if a["recommended"]]
            if found or shown != pick or any(a["label"] != KINDS[a["kind"]][0] for a in doc["actions"]):
                wrong.append((card_id, held, found, pick, shown))
            if held and set(pick) & {"resume", "resume_note"}:
                refused.append(card_id)
    h.test_result("every composed card passes the card checks and its pick is the one shown", not wrong, str(wrong))
    h.test_result("no composed card recommends a resume flow3 would refuse", not refused, str(refused))
    doc = stop_card.compose("blocked-other-file", {"cls": "implement", "reason": "x", "issue": 3, "title": "T",
                                                   "files": ["f%d.py" % i for i in range(7)]})
    said = json.dumps(doc)
    h.test_result("a long list of blocked files is cut to five and a count",
                  "f4.py and 2 more" in said and "f5.py" not in said, said)


def test_model_checks():
    h.test_result("a valid reply passes", bad(model_doc()) == [], str(bad(model_doc())))
    note, prompt = REPLY["options"]
    effect = lambda text: {"options": [dict(note, effect=text), prompt]}  # noqa: E731
    cases = {
        "one option": {"options": [note]}, "a kind twice": {"options": [note, note]},
        "a kind not offered": {"options": [note, {"kind": "raise_budget", "effect": "x"}]},
        "no recommendation": {"recommended_kind": "recheck"},
        "put away as the pick": {"options": [note, {"kind": "abandon", "effect": "x"}], "recommended_kind": "abandon"},
        "a long headline": {"headline": "x" * 121}, "a long effect": effect("x" * 301),
        "a direction override": effect("safe \u202e txt"), "a C1 control": {"decision": "one\u0085two?"},
        "an empty reason": {"why_matters": "  "}, "a long suggestion": {"suggestion": "x" * 2001},
    }
    passed = [name for name, over in cases.items() if not bad(model_doc(**over))]
    h.test_result("a reply that breaks a rule is rejected", not passed, str(passed))
    h.test_result("a resume is not recommended while flow3 would refuse it", bool(bad(model_doc(), True)))
    stored = json.dumps(model_doc(suggestion=None))
    h.test_result("a stored card has no null, note or amount",
                  "null" not in stored and '"note"' not in stored and '"usd"' not in stored, stored)
    good = dict(json.loads(json.dumps(model_doc())), cls=UNPLANNED[0], reason=UNPLANNED[1], stage="fix")
    spoilt = copy.deepcopy(good)
    spoilt["card"]["decision"] = "a\x1b[31mb"
    h.test_result("a reader gets the card, and None for no card or a damaged one",
                  stop_card.view(good) == good["card"] and stop_card.view({"cls": "check"}) is None
                  and stop_card.view(spoilt) is None and stop_card.view(None) is None)
    h.test_result("a damaged card gives the class wording and actions, not half of the card",
                  stop_actions.headline_for(spoilt) is None
                  and stop_actions.actions_for(*UNPLANNED, spoilt) == stop_actions.actions_for(*UNPLANNED))


def test_model_call():
    flow, stop = run_stop(*UNPLANNED, {"role": "stop_card", "output": REPLY})
    made = launches()
    h.test_result("an unplanned stop makes one call and stores the card",
                  [c["role"] for c in made] == ["stop_card"] and (stop.get("card") or {}).get("source") == "model"
                  and stop.get("headline") == REPLY["headline"] and outcomes(flow) == [("attached", "model")],
                  "%s %s %s" % (made, stop, outcomes(flow)))
    item = next(s for s in inbox.collect("acme.widgets")["stops"] if s["issue"] == flow.get("issue"))
    text = inbox.render(dict(inbox.collect("acme.widgets"), stops=[item], questions=[], merge_gates=[]))
    h.test_result("the inbox shows the card's words and its decision",
                  item["card"] == stop["card"] and item["copy"]["headline"] == REPLY["headline"]
                  and "Decide: %s" % REPLY["decision"] in text, text)
    h.test_result("a note is read against the card's own decision",
                  stop_note.stop_card(item)["decision"] == REPLY["decision"])
    record.write_stop(flow, make_stop("check", "another failure", "fix", "resume"))
    again = record.read_stop(flow) or {}
    h.test_result("the next stop keeps nothing of this card",
                  not {"card", "headline", "actions"} & {k for k, v in again.items() if v}, str(again))


def same_stop(flow, stop):
    return (stop.get("cls"), stop.get("reason"), stop.get("stage")) == (*UNPLANNED, "implement") \
        and not stop.get("card") and flow.flow_state().status == "stopped"


def test_call_goes_wrong():
    kept = {}
    for name, call in {"failed": {"mode": "api_error"}, "no output": {"mode": "no_output"},
                       "not the schema": {"output": {"headline": 3}},
                       "a rejected card": {"output": dict(REPLY, headline="x" * 121)}}.items():
        kept[name] = run_stop(*UNPLANNED, call)
    real, stop_card.draft = stop_card.draft, lambda *a: 1 // 0
    try:
        kept["an exception"] = run_stop(*UNPLANNED)
    finally:
        stop_card.draft = real
    real_run, asked = runner.run, []

    def timed_out(spec, *args, **kw):
        asked.append(kw)
        return SimpleNamespace(ok=False, output=None, subtype="timeout")

    runner.run = timed_out
    try:
        kept["a timeout"] = run_stop(*UNPLANNED)
    finally:
        runner.run = real_run
    lost = [name for name, (flow, stop) in kept.items() if not same_stop(flow, stop) or len(outcomes(flow)) != 1]
    h.test_result("a call that goes wrong leaves the stop as it was, with one event", not lost, str(lost))
    h.test_result("the call may wait only a short time for a slot",
                  asked == [{"max_wait_secs": stop_card.SLOT_WAIT_SECS}], str(asked))
    flow, stop = kept["a rejected card"]
    h.test_result("a rejected card leaves the class headline and actions",
                  outcomes(flow)[0][0] == "rejected" and stop_actions.headline_for(stop) is None
                  and stop_actions.actions_for(*UNPLANNED, stop) == stop_actions.actions_for(*UNPLANNED),
                  str(outcomes(flow)))


def test_no_call():
    valid = {"output": REPLY}
    fixed, _ = run_stop("budget", "spend reached the ceiling", valid)
    calls = {"fixed": (len(launches()), outcomes(fixed))}
    flow, stop = run_stop("dependency", "this ticket depends on #7", valid)
    h.test_result("a composed card is stored without a call",
                  launches() == [] and (stop.get("card") or {}).get("source") == "code"
                  and stop.get("headline") == "Waiting on #7", str(stop))
    flow, stop = run_stop(*UNPLANNED, valid, switch="0")
    calls["switched off"] = (len(launches()), outcomes(flow)[0][0], same_stop(flow, stop))
    flow, stop = run_stop(*UNPLANNED, valid, spent=25.0)
    calls["limit spent"] = (len(launches()), outcomes(flow)[0][0] if outcomes(flow) else None)
    runner.note_limit(time.time() + 3600)
    try:
        flow, stop = run_stop(*UNPLANNED, valid)
        calls["usage limit"] = (len(launches()), outcomes(flow)[0][0], same_stop(flow, stop))
    finally:
        (TMP / "home" / "limit.json").unlink()
    h.test_result("no call for a fixed stop, a spent ticket, a usage limit or with the switch off",
                  calls == {"fixed": (0, []), "switched off": (0, "skipped", True), "limit spent": (0, "skipped"),
                            "usage limit": (0, "skipped", True)}, str(calls))


def test_unfinished_merge():
    wt = TMP / "wt"
    git("worktree", "add", "-q", "-b", "work", str(wt))
    (wt / "a.txt").write_text("one\n", encoding="utf-8")
    git("add", "a.txt", cwd=wt)
    git("commit", "-q", "-m", "a", cwd=wt)
    _, clean = run_stop("base-red", "main is red", worktree=wt)
    git("checkout", "-q", "-b", "other", "HEAD~1", cwd=wt)
    (wt / "b.txt").write_text("two\n", encoding="utf-8")
    git("add", "b.txt", cwd=wt)
    git("commit", "-q", "-m", "b", cwd=wt)
    git("checkout", "-q", "work", cwd=wt)
    git("merge", "-q", "--no-commit", "--no-ff", "other", cwd=wt)
    bad_picks = []
    for cls, reason in [("base-red", "main is red"), ("dependency", "this ticket depends on #7"), UNPLANNED]:
        flow, stop = run_stop(cls, reason, {"output": REPLY}, worktree=wt)
        pick = [a["kind"] for a in stop.get("actions") or [] if a["recommended"]]
        if set(pick) & {"resume", "resume_note"} or (cls != "check" and not pick):
            bad_picks.append((cls, pick, outcomes(flow)))
    h.test_result("with an unfinished merge no card recommends a resume", clean.get("card") and not bad_picks,
                  "%s %s" % (clean, bad_picks))


def test_attach_guard():
    flow, _ = run_stop(*UNPLANNED, switch="0")
    path = flow.path / "stop.json"
    before = path.read_bytes()
    other = make_stop("check", "a different reason", "implement", "resume")
    kept = record.attach_stop_card(flow, other, model_doc())
    h.test_result("a card for another stop is not attached", kept is False and path.read_bytes() == before)
    path.unlink()
    h.test_result("a card for a stop that is gone is not attached",
                  record.attach_stop_card(flow, other, model_doc()) is False and not path.exists())


def test_suggestion_is_unconfirmed():
    flow, stop = run_stop(*UNPLANNED, {"role": "stop_card", "output": REPLY})
    unclear = {"option_id": "", "clear": False, "directions": [], "heard": "?"}
    out = stop_note.run(flow, REPLY["suggestion"], lambda f, c, a: dict(unclear), from_suggestion=True)
    h.test_result("a suggestion whose reading is unclear saves no direction and says so",
                  out["saved"] is False and out["action"] is None and not flow.get("directions")
                  and "Nothing was saved" in out["why"], str(out))
    clear = dict(unclear, option_id="resume_note", clear=True)
    typed = "Pin the zone, and keep the old test."
    out = stop_note.run(flow, typed, lambda f, c, a: dict(clear), from_suggestion=True)
    h.test_result("a clear one is a proposal to confirm, holding the person's own words",
                  (out["action"] or {}).get("kind") == "resume_note" and (out["action"] or {}).get("note") == typed
                  and out["saved"] is False and not flow.get("directions"), str(out))


def test_plain_stop():
    flow, stop = run_stop(*UNPLANNED, switch="0")
    data = inbox.collect("acme.widgets")
    item = next(s for s in data["stops"] if s["issue"] == flow.get("issue"))
    text = inbox.render(dict(data, stops=[item], questions=[], merge_gates=[]))
    want = stop_copy.describe(*UNPLANNED)
    h.test_result("a stop with no card reads as it did before",
                  item["card"] is None and {k: item["copy"][k] for k in want} == want
                  and item["actions"] == stop_actions.actions_for(*UNPLANNED) and "Decide:" not in text, str(item))


if __name__ == "__main__":
    PROJECT.mkdir()
    git("init", "-q", "-b", "main")
    git("commit", "-q", "--allow-empty", "-m", "i")
    test_registry()
    test_advice()
    test_question_cap()
    test_composed()
    test_model_checks()
    test_model_call()
    test_call_goes_wrong()
    test_no_call()
    test_unfinished_merge()
    test_attach_guard()
    test_suggestion_is_unconfirmed()
    test_plain_stop()
    h.summarize_and_exit()
