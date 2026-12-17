#!/usr/bin/env python3
"""Spec tests for typed answers on review cards (#1232). The review agents are the fake claude binary; the
free-text reader is stubbed in process."""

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
SCRIPT = TMP / "fake-script.json"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import context, heal, questions, repoconfig, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import review  # noqa: E402

heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 typed answers on review cards")


def review_box(issue, reviewers, needs_you, deferred):
    """A sandbox with one commit, and a scripted review round that ends on cards."""
    origin, clone = TMP / ("o%d.git" % issue), TMP / ("c%d" % issue)
    base = seeded_repo(TMP, origin, clone, {".claude/flow.yaml": "provider: local\ncheck: {full: 'true'}\n"})
    (origin / "flow3" / "issues").mkdir(parents=True)
    (origin / "flow3" / "issues" / ("%d.md" % issue)).write_text("# Review ticket\n\nBody.\n")
    flow = FlowDir.create(repoconfig.repo_name(clone), issue, "Review ticket", clone)
    flow.set("worktree", str(clone))
    flow.set("base", "main")
    flow.set_data("worktree", {"base_sha": base})
    flow.set_data("plan", {"plan": {"goal": "Add the a module.", "non_goals": []}})
    (clone / "src").mkdir()
    (clone / "src" / "a.py").write_text("x = 1\n")
    for args in (["add", "-A"], ["commit", "-q", "-m", "work"]):
        subprocess.run(["git"] + args, cwd=str(clone), check=True)
    findings = [f for fs in reviewers.values() for f in fs]
    scout = {"lenses": [{"lens": name, "candidates": [{"note": "n"}]} for name in reviewers]}
    calls = [{"role": "review_scout", "output": scout} for _ in range(6)]
    calls += [{"role": "north_star_scout", "label": lens,
               "output": {"sources_read": [], "unreadable": [], "related": []}} for lens in ("adrs", "docs")]
    calls += [{"role": "reviewer", "label": name, "output": {"findings": fs}} for name, fs in reviewers.items()]
    calls.append({"role": "verifier", "output": {"verdicts": [
        {"finding_id": "r0-%d" % (i + 1), "verdict": "confirmed", "evidence": "read it", "command": ""}
        for i in range(len(findings))]}})
    calls.append({"role": "triage", "output": {"doing_it": [], "needs_you": needs_you, "needs_measurement": [],
                                               "deferred": deferred, "gut_check": ""}})
    Path(str(SCRIPT) + ".consumed").unlink(missing_ok=True)  # the fake binary's memory of the last sandbox
    SCRIPT.write_text(json.dumps({"calls": calls}))
    ctx =context.build(flow)
    filed = []
    ctx.provider.create_issue = lambda title, body: (filed.append(title) or 77)  # type: ignore[method-assign]
    res = review.run(ctx)
    return ctx, res, filed


def finding(title, severity="low", file=""):
    return {"id": "model-id", "lens": "x", "file": file, "line": 3, "severity": severity, "title": title,
            "detail": "detail of " + title, "suggestion": "suggest " + title}


def asked(fid):
    return {"finding_id": fid, "question": {
        "id": "q", "question": "Should %s be fixed?" % fid, "context": "Found by a reviewer.",
        "options": [{"id": "fix", "label": "Fix it", "consequence": "The code changes"},
                    {"id": "leave", "label": "Leave as-is", "consequence": "The defect stays"}],
        "recommended": "fix", "kind": "behaviour", "reversible": True}}


def reader(readings):
    """A stand-in for read_free_text: `readings` maps a card id to (option id, clear)."""
    def read(ctx, stage, card, answer):
        option_id, clear = readings[card["id"]]
        return questions.FreeTextReading(option_id=option_id, instruction=answer.text, clear=clear, heard=answer.text,
                                         plan_instead=False, pivot=False, directions=[])
    questions.read_free_text = read


def open_cards(ctx):
    return [c for c in (questions.open_batch(ctx.flow) or {}).get("cards", []) if c["status"] == "open"]


def follow_ups(ctx, qid):
    return [c for c in open_cards(ctx) if qid in (c["id"], c.get("followup_of"))]


def settle_and_resume(ctx):
    """Answer what is still open with a plain pick that files nothing, then finish the round."""
    lines = []
    for c in open_cards(ctx):
        picks = [o["id"] for o in c["options"] if not o["id"].startswith("file")]
        lines.append("%s: %s" % (c["id"], "fix" if "fix" in picks else (picks or [c["recommended"]])[0]))
    if lines:
        questions.apply_reply(ctx, "\n".join(lines))
    res = review.run(ctx)
    return res, ctx.flow.data("review")["rounds"][0]["triage"]


def test_readings_on_review_cards():
    words = {"r0-1": "yes, patch the walrus path", "r0-2": "no, the otter is fine as it is",
             "r0-3": "put the heron on the tracker", "r0-4": "ticket the badger and begin it",
             "r0-5": "hmm, something about the newt"}
    ctx, res, filed = review_box(
        1, {"Uncle Bob": [finding("thing %d" % i, "low" if i else "high") for i in range(5)]},
        [asked("r0-1"), asked("r0-2"), asked("r0-5")],
        [{"finding_id": fid, "reason": "later", "kind": "beyond_ticket"} for fid in ("r0-3", "r0-4")])
    h.test_result("T8: the round asks a card per finding",
                  res.kind == "needs_human" and sorted(c["id"] for c in open_cards(ctx)) == sorted(words),
                  repr(open_cards(ctx)))
    reader({"r0-1": ("fix", True), "r0-2": ("leave", True), "r0-3": ("file_it", True),
            "r0-4": ("file_start", True), "r0-5": ("", False)})
    questions.apply_reply(ctx, "\n".join("%s (own words): %s" % (k, v) for k, v in words.items()))
    for fid in ("r0-3", "r0-4"):
        cards = [c for c in open_cards(ctx) if c.get("followup_of") == fid]
        h.test_result("T8: a filing reading on %s raises a follow-up quoting the words" % fid,
                      len(cards) == 1 and words[fid] in json.dumps(cards), repr(open_cards(ctx)))
    check = follow_ups(ctx, "r0-5")
    h.test_result("T8: an unclear reading raises an 'Is this what you meant?' card",
                  len(check) == 1 and "Is this what you meant?" in json.dumps(check), repr(check))
    h.test_result("T8: clear fix and defer readings leave no card open",
                  not follow_ups(ctx, "r0-1") and not follow_ups(ctx, "r0-2"), repr(open_cards(ctx)))
    res, triage = settle_and_resume(ctx)
    fixes = {i["finding_id"]: i["fix"] for i in triage["doing_it"]}
    h.test_result("T8: a clear fix reading goes to doing_it with the words", words["r0-1"] in fixes.get("r0-1", ""),
                  repr(triage))
    h.test_result("T8: a clear defer reading defers",
                  "r0-2" not in fixes and "r0-2" in [i["finding_id"] for i in triage["deferred"]], repr(triage))
    h.test_result("T8: a filing reading files no issue", filed == [], repr(filed))


def test_private_security_is_always_checked():
    words = "yes, patch the marmot leak"
    ctx, res, filed = review_box(
        2, {"Uncle Bob": [], review.SAGE: [finding("token is logged", "high", "src/s.py")]}, [],
        [{"finding_id": "r0-1", "reason": "another module", "kind": "beyond_ticket", "scope": "beyond",
          "issue_title": "Stop logging the token"}])
    h.test_result("T8: the security finding is held for a card",
                  res.kind == "needs_human" and [c["id"] for c in open_cards(ctx)] == ["r0-1"], repr(open_cards(ctx)))
    reader({"r0-1": ("fix", True)})
    questions.apply_reply(ctx, "r0-1 (own words): " + words)
    check = follow_ups(ctx, "r0-1")
    h.test_result("T8: a private_security finding gets the check card even when the reading is clear",
                  len(check) == 1 and "Is this what you meant?" in json.dumps(check) and words in json.dumps(check)
                  and filed == [], repr(check))


test_readings_on_review_cards()
test_private_security_is_always_checked()
h.summarize_and_exit()
