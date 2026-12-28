#!/usr/bin/env python3
"""The closed table of stop actions (#1397, #1398), and the per-ticket budget raise that one of them runs."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-stop-actions-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import budget_raise, cli, heal, inbox, record, repoconfig, stop_actions, stop_copy, stop_note  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, FlowStop, make_stop  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402

h = Harness("flow3 stop actions")

BUDGET = "spend 21.40 USD reached the hard ceiling of 20.00 USD, set in the flow.yaml outside the repo"


def kinds(actions):
    return [a["kind"] for a in actions]


def pick(actions):
    return [a["kind"] for a in actions if a["recommended"]]


def by_kind(actions, kind):
    return next((a for a in actions if a["kind"] == kind), {})


def test_every_class():
    bad = []
    for cls in stop_copy.CLASSES + ("a-class-from-the-future", ""):
        acts = stop_actions.actions_for(cls, "")
        shaped = all(set(a) >= {"kind", "label", "effect", "recommended"} and a["label"] and a["effect"]
                     and a["kind"] in stop_actions.KINDS for a in acts)
        if not (shaped and set(kinds(acts)) & stop_actions.FORWARD and len(pick(acts)) == 1
                and len(set(kinds(acts))) == len(acts)):
            bad.append((cls, acts))
    h.test_result("every stop class has a forward action and exactly one recommendation", not bad, str(bad))
    h.test_result("no class falls back to the generic list by accident",
                  set(stop_actions.known_classes()) == set(stop_copy.CLASSES), str(stop_actions.known_classes()))


def test_class_specifics():
    died = kinds(stop_actions.actions_for(stop_copy.DRIVER_DIED))
    h.test_result("a dead driver offers only what flow3 accepts for a running flow", died == ["resume", "claude_prompt"],
                  str(died))
    merged = stop_actions.actions_for("merge", "PR #5 was already merged")
    h.test_result("an already-merged stop recommends putting it away", pick(merged) == ["abandon"], str(merged))
    offered = [c for c in stop_copy.CLASSES if "raise_budget" in kinds(stop_actions.actions_for(c))]
    h.test_result("a budget raise is offered on a budget stop only", offered == ["budget"], str(offered))


def test_budget():
    raise_ = by_kind(stop_actions.actions_for("budget", BUDGET), "raise_budget")
    h.test_result("the raise names the limit and spend and suggests a higher limit",
                  raise_["usd"] == 33.0 and "$20.00" in raise_["effect"] and "$21.40" in raise_["effect"], str(raise_))
    after = stop_actions.actions_for("budget", BUDGET, raised_usd=40.0)
    h.test_result("once raised, the card recommends resuming and suggests above the raised limit",
                  pick(after) == ["resume"] and by_kind(after, "raise_budget")["usd"] == 60.0, str(after))


def test_own_actions():
    own = [
        {"kind": "resume_note", "label": "Retry with the smaller fix", "effect": "Uses the helper.",
         "recommended": True, "note": "Use the existing helper."},
        {"kind": "delete_branch", "label": "Delete the branch", "effect": "Removes it.", "recommended": True},
    ]
    acts = stop_actions.actions_for("check", "", {"actions": own})
    h.test_result("a stop's valid action comes first, with its note, and takes the recommendation",
                  acts[0]["kind"] == "resume_note" and acts[0]["note"] == "Use the existing helper."
                  and pick(acts) == ["resume_note"], str(acts[:1]))
    h.test_result("a stop's own effect cannot replace what the table says the button does",
                  acts[0]["effect"].startswith(stop_actions.KINDS["resume_note"][1]), acts[0]["effect"])
    unknown = by_kind(acts, "delete_branch")
    h.test_result("an unknown kind keeps its label, is marked unknown and is never recommended",
                  unknown.get("unknown") is True and unknown["label"] == "Delete the branch"
                  and unknown["recommended"] is False, str(unknown))
    h.test_result("the class defaults still follow", {"recheck", "resume", "abandon"} <= set(kinds(acts)), str(kinds(acts)))


def test_own_actions_refused():
    default = stop_actions.actions_for("budget", BUDGET)
    cases = {
        "not a list": {"kind": "resume"},
        "not an object": ["resume"],
        "no label": [{"kind": "resume"}],
        "label too long": [{"kind": "resume", "label": "x" * (stop_actions.LABEL_MAX + 1)}],
        "control character": [{"kind": "resume", "label": "a\x1b[31mb"}],
        "effect not text": [{"kind": "resume", "label": "Go", "effect": 3}],
        "recommended not a bool": [{"kind": "resume", "label": "Go", "recommended": "yes"}],
        "note on another kind": [{"kind": "resume", "label": "Go", "note": "x"}],
        "amount as text": [{"kind": "raise_budget", "label": "Raise", "usd": "50"}],
        "amount not finite": [{"kind": "raise_budget", "label": "Raise", "usd": float("nan")}],
        "amount a bool": [{"kind": "raise_budget", "label": "Raise", "usd": True}],
        "kind not a slug": [{"kind": "rm -rf /", "label": "Go"}],
    }
    kept = [name for name, own in cases.items()
            if stop_actions.actions_for("budget", BUDGET, {"actions": own}) != default]
    h.test_result("an action with a bad type or an over-long value is dropped", not kept, str(kept))
    held = stop_actions.actions_for("held", "", {"actions": [{"kind": "recheck", "label": "Recheck"}]})
    h.test_result("a stop cannot add a known kind its class refuses", "recheck" not in kinds(held), str(held))


def test_headline():
    ok = stop_actions.headline_for({"headline": " The lockfile is out of date "})
    bad = [stop_actions.headline_for({"headline": v})
           for v in ("", "x" * (stop_actions.HEADLINE_MAX + 1), "two\nlines", 7, None)]
    h.test_result("a stop's own headline is used only as one bounded line",
                  ok == "The lockfile is out of date" and bad == [None] * 5, "%r %r" % (ok, bad))


PROJECT = TMP / "project"
CFG = SimpleNamespace(hard_usd=20.0, soft_usd=10.0, source="external", ignored=())


def make_project():
    PROJECT.mkdir()
    for args in (["init", "-q", "-b", "main"],
                 ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "i"]):
        subprocess.run(["git"] + args, cwd=str(PROJECT), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def stopped(issue, cls="budget", status="stopped", spent=21.4):
    flow = FlowDir.create("acme.widgets", issue, "Ticket %d" % issue, PROJECT)
    reason = BUDGET if cls == "budget" else "it failed"
    flow.event("call", cost_usd=spent)
    stop = make_stop(cls, reason, "implement", "resume")
    flow.set_flow_state(FlowState(stage="implement", status=status, stop=stop if status == "stopped" else None))
    flow.event("stop", cls=cls, reason=reason, stage="implement")
    record.write_stop(flow, stop)
    return flow


def over_budget(flow):
    """The budget stop's reason when the flow's next model call is refused; None when it may run."""
    try:
        heal._budget_hard(SimpleNamespace(flow=flow, cfg=CFG))
    except FlowStop as exc:
        return exc.reason
    return None


def run_cli(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = cli.main(list(args))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue()


def test_raise_budget():
    one, other = stopped(1), stopped(2)
    settings = PROJECT / ".claude" / "flow.yaml"
    settings.parent.mkdir()
    settings.write_text("budget:\n  hard_usd: 20\n", encoding="utf-8")
    before = settings.read_text(encoding="utf-8")
    real, repoconfig.load = repoconfig.load, lambda _root: CFG
    try:
        code, out = run_cli("raise-budget", "1", "--usd", "40", "--repo", "acme.widgets")
        low = run_cli("raise-budget", "1", "--usd", "40", "--repo", "acme.widgets")
        nan = run_cli("raise-budget", "1", "--usd", "nan", "--repo", "acme.widgets")
    finally:
        repoconfig.load = real
    rec = one.data("budget_raise")
    h.test_result("raise-budget records the amount, the old limit and the time",
                  code == 0 and rec.get("usd") == 40.0 and rec.get("from_usd") == 20.0 and bool(rec.get("at")),
                  "%s %s %s" % (code, out, rec))
    h.test_result("the raised ticket may spend again and no other ticket may",
                  over_budget(one) is None and "20.00 USD" in str(over_budget(other)), str(over_budget(other)))
    heal.admit_stage(one, "implement", 20.0)
    h.test_result("the next stage is admitted under the raised limit",
                  one.data("budget_admitted") == {"stage": "implement"}, str(one.data("budget_admitted")))
    heal.end_stage(one)
    one.event("call", cost_usd=20.0)
    h.test_result("the raised limit is still a limit, and the stop says where it was set",
                  "40.00 USD" in str(over_budget(one)) and "raise-budget" in str(over_budget(one)), str(over_budget(one)))
    h.test_result("the raise neither resumes the flow nor edits flow.yaml",
                  one.flow_state().status == "stopped" and settings.read_text(encoding="utf-8") == before,
                  one.flow_state().status)
    h.test_result("an amount at or below the limit in force, or not a number, is refused",
                  low[0] == 1 and "not above" in low[1] and nan[0] == 1 and one.data("budget_raise") == rec,
                  "%s %s" % (low, nan))


def test_raise_refused():
    refused = []
    for issue, cls, status in ((3, "check", "stopped"), (4, "budget", "running")):
        flow = stopped(issue, cls, status)
        try:
            budget_raise.run(flow, 40.0, load_config=lambda _root: CFG)
        except budget_raise.RaiseRefused:
            refused.append(issue)
    h.test_result("only a ticket stopped on its budget can be raised", refused == [3, 4], str(refused))
    flow, busy = stopped(5), False
    with nonblocking_flock(flow.path / ".run.lock"):
        try:
            budget_raise.run(flow, 40.0, load_config=lambda _root: CFG)
        except budget_raise.RaiseBusy:
            busy = True
    h.test_result("a flow being driven is not raised", busy and not flow.data("budget_raise"), str(flow.data("budget_raise")))


def test_inbox_item():
    flow = stopped(6)
    path = flow.path / "stop.json"
    doc = record.read_stop(flow)
    doc.update(head="a" * 40, headline="Two thirds done", actions=[{"kind": "teleport", "label": "Teleport"}])
    path.write_text(json.dumps(doc), encoding="utf-8")
    flow.set_data("budget_raise", {"usd": 50.0})
    item = next(s for s in inbox.collect("acme.widgets")["stops"] if s["issue"] == 6)
    h.test_result("the inbox item carries the stop's headline, commit and actions",
                  item["copy"]["headline"] == "Two thirds done" and item["made_at"] == "a" * 40
                  and by_kind(item["actions"], "teleport").get("unknown") is True, str(item["actions"]))
    h.test_result("the inbox reads the recorded raise", pick(item["actions"]) == ["resume"], str(pick(item["actions"])))


def reading(option="", clear=True, directions=()):
    return {"option_id": option, "instruction": "", "clear": clear, "heard": "You want: %s" % option,
            "plan_instead": "", "pivot": "", "directions": list(directions)}


def typed(flow, text, got=None, error=None):
    """stop_note.run with a fake reader: (result, how many times it was asked, the saved directions)."""
    asked = []

    def reader(_flow, card, _answer):
        asked.append(card)
        if error:
            raise error
        return got

    out = stop_note.run(flow, text, reader)
    return out, asked, [d["text"] for d in flow.get("directions") or []]


def test_note_proposals():
    flow = stopped(10, "check")
    out, asked, saved = typed(flow, "just run it again", reading("resume"))
    h.test_result("typed words become a proposal from the card's own actions, and nothing is run or saved",
                  out["action"]["kind"] == "resume" and not out["saved"] and saved == []
                  and flow.flow_state().status == "stopped", str(out))
    h.test_result("the reader is offered exactly the card's actions",
                  [o["id"] for o in asked[0]["options"]] == kinds(stop_actions.actions_for("check")), str(asked))
    words = "resume, but keep the old parser"
    out, _, _ = typed(flow, words, reading("resume", directions=["a model's version of it"]))
    h.test_result("a resume with a direction carries the person's own words as the note",
                  out["action"]["kind"] == "resume_note" and out["action"]["note"] == words, str(out))
    amounts = [typed(stopped(11 + i), t, reading("raise_budget"))[0]["action"]["usd"]
               for i, t in enumerate(("raise it to $45", "raise it", "$30 or $50?", "raise to $99999"))]
    h.test_result("one amount in the words fills in the raise; otherwise the suggested one stays",
                  amounts == [45.0, 33.0, 33.0, 33.0], str(amounts))
    h.test_result("a proposed raise is not recorded", not FlowDir.find("acme.widgets", 11).data("budget_raise"))


def test_bounds_and_labels():
    h.test_result("an integer too large for a float is refused, not raised", stop_actions.valid_usd(10 ** 400) is False)
    mislabeled = [dict(a, label="Recheck") for a in stop_actions.actions_for("check") if a["kind"] == "resume"]
    got = stop_note.propose(mislabeled, reading("resume"), "go")
    h.test_result("a proposed action is labelled from the table, not by the stop's own label",
                  got is not None and got["label"] == stop_actions.KINDS["resume"][0], repr(got))


def test_note_saved():
    cases = {
        "unclear words": dict(got=reading("resume", clear=False)),
        "an action the card does not have": dict(got=reading("raise_budget")),
        "a refused model call": dict(error=FlowStop("budget", "no money", "", "")),
        "a broken reader": dict(error=RuntimeError("boom")),
    }
    lost = []
    for i, (name, kw) in enumerate(cases.items()):
        out, _, saved = typed(stopped(20 + i, "check"), "look at the parser", **kw)
        if out["action"] is not None or not out["saved"] or not out["why"] or saved != ["look at the parser"]:
            lost.append((name, out, saved))
    h.test_result("words that give no action are saved for the next step, with the reason", not lost, str(lost))
    dead = stopped(30, "check", "running")
    log = dead.path / "events.jsonl"
    rows = [dict(json.loads(line), ts="2026-01-01T00:00:00+00:00") for line in log.read_text(encoding="utf-8").splitlines()]
    log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")  # silent past the grace period
    out, asked, saved = typed(dead, "go on", reading("resume"))
    h.test_result("a dead driver's ticket saves the words without a model call",
                  asked == [] and out["saved"] and saved == ["go on"], str(out))


def test_note_refused():
    flow = stopped(31, "check")
    with nonblocking_flock(flow.path / ".run.lock"):
        try:
            typed(flow, "go on", reading("resume"))
            outcome = "read"
        except (stop_note.NoteBusy, stop_note.NoteRefused) as exc:
            outcome = type(exc).__name__
    h.test_result("a flow being driven is not read", outcome != "read" and not flow.get("directions"), outcome)


if __name__ == "__main__":
    make_project()
    test_every_class()
    test_class_specifics()
    test_budget()
    test_own_actions()
    test_own_actions_refused()
    test_headline()
    test_raise_budget()
    test_raise_refused()
    test_inbox_item()
    test_note_proposals()
    test_note_saved()
    test_bounds_and_labels()
    test_note_refused()
    h.summarize_and_exit()
