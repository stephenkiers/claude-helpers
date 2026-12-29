#!/usr/bin/env python3
"""
Tests for a fixer's question whose option adds a file to its allowed list (scripts/flow3/steps/fix.py `grant` and
`cannot_add`, scripts/flow3/questions.py `check_adds`): choosing it adds the file, and an option the driver cannot
honour is never on the card. Fake claude binary only.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
HOME = TMP / "home"
os.environ["FLOW3_HOME"] = str(HOME)
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, gitops, heal, mergegate, principles, questions, record, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import fix, work  # noqa: E402
from scripts.flow3.types import ANSWER_SOURCES, Answer, FlowStop  # noqa: E402
from scripts.tower import mergecard  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)  # restored before the summary
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
_counter = {"n": 0}


def finding(fid: str, file: str) -> Dict[str, Any]:
    return {"id": fid, "lens": "Uncle Bob", "file": file, "line": 3, "severity": "high", "title": "Title " + fid,
            "detail": "Detail " + fid, "suggestion": "Suggest " + fid, "status": "confirmed", "bucket": "doing_it"}


class Box:
    """A fix-step sandbox: a fresh repo, a flow whose review round holds the findings, and a scripted fake."""

    def __init__(self, name: str, findings: List[Dict[str, Any]]) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        yml = ["provider: local", "protected_paths: ['golden/']", "check:", "  fast: 'true'",
               "  tests: 'true {files}'", "  full: 'true'", "  timeout_secs: 60",
               "budget:", "  soft_usd: 15.0", "  hard_usd: 40.0"]
        origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        fresh_repo(TMP, origin, self.clone, {".claude/flow.yaml": "\n".join(yml) + "\n", "README.md": "hi\n"},
                   set_head=True)
        self.flow = FlowDir.create(name, 1, "Ticket " + name, self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        base = gitops.head_sha(self.clone)
        self.flow.set_data("worktree", {"base_sha": base})
        triage = {"doing_it": [{"finding_id": f["id"], "fix": "Do " + f["id"], "files": [f["file"]]} for f in findings],
                  "needs_you": [], "needs_measurement": [], "deferred": [], "gut_check": ""}
        self.flow.set_data("review", {"rounds": [{"round": 0, "from": base, "to": base, "findings": findings,
                                                  "triage": triage, "measurements": []}], "phase": "done"})
        self.ctx = context.build(self.flow)
        self._log = self.ctl / "log-none.jsonl"

    def script(self, calls: List[Dict[str, Any]]) -> None:
        _counter["n"] += 1
        path = self.ctl / ("script%d.json" % _counter["n"])
        path.write_text(json.dumps({"calls": calls}))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(path)
        self._log = self.ctl / ("log%d.jsonl" % _counter["n"])
        os.environ["FLOW3_FAKE_LOG"] = str(self._log)

    def launches(self) -> List[Dict[str, Any]]:
        if not self._log.exists():
            return []
        return [json.loads(x) for x in self._log.read_text().splitlines() if x.strip()]

    def roles(self) -> List[str]:
        return [str(x.get("role")) for x in self.launches()]


def question(qid: str, *adds: str, **over: Any) -> Dict[str, Any]:
    """A question whose option `a` adds files and whose option `b` does not. A risk one always becomes a card."""
    named = ", ".join(adds)
    return {"id": qid, "question": "Where should the check go?", "context": "Fixing r0-1.", "kind": "risk",
            "reversible": True, "risk": "The fix stays unproven.", "recommended": "a",
            "options": [{"id": "a", "label": "Add %s and add it to my allowed list" % named,
                         "consequence": "A new file proves it.", "adds_files": list(adds)},
                        {"id": "b", "label": "Fix the code only", "consequence": "No new test."},
                        {"id": "c", "label": "Leave a comment", "consequence": "Nothing proves it."}], **over}


def asks(label: str, *qs: Dict[str, Any]) -> Dict[str, Any]:
    return {"role": "fixer", "label": label,
            "output": {"status": "needs_answers", "summary": "asked", "questions": list(qs)}}


def open_cards(box: Box) -> List[Dict[str, Any]]:
    batch = questions.open_batch(box.flow) or {}
    return [c for c in batch.get("cards", []) if c.get("status") == "open"]


h = Harness("flow3 fix file-grant tests")


NEW = "tests/test_new.py"
DONE = {"status": "done", "summary": "fixed"}
VERIFY = {"role": "fix_verify", "output": {"results": [{"finding_id": "r0-1", "addressed": True, "evidence": "ok"}]}}


def option_ids(card: Dict[str, Any]) -> List[str]:
    return [str(o["id"]) for o in card["options"]]


def run_answered(box: Box, reply: str, *calls: Dict[str, Any]) -> Any:
    questions.apply_reply(box.ctx, reply)
    box.script(list(calls))
    try:
        return fix.run(box.ctx)
    except FlowStop as exc:
        return exc


# -- the acceptance case (#1473): the human picks the option, the worker writes the file, the unit finishes ---
b = Box("grant", [finding("r0-1", "src/a.py")])
b.script([asks("unit-a1-1", question("q1", NEW))])
fix.run(b.ctx)
shown = (b.flow.path / "questions.md").read_text()
res = run_answered(b, "q1: a", {"role": "fixer", "label": "unit-a1-1-answers", "output": DONE,
                                "write_files": {"src/a.py": "fixed\n", NEW: "test\n"}}, VERIFY)
tracked = gitops.git(["ls-files"], b.clone).splitlines()
h.test_result("the chosen option's new file is written, committed and the fix step finishes",
              getattr(res, "kind", "") == "done" and NEW in tracked and "src/a.py" in tracked
              and gitops.changed_files(b.clone) == [] and b.roles() == ["fixer", "fix_verify"], "%s %s" % (res, tracked))
h.test_result("the card shows the file, and the worker is told it was added",
              "Adds to the files the worker may change: %s" % NEW in shown
              and "Added to your allowed files: %s" % NEW in b.launches()[0]["prompt"], shown)
h.test_result("a file the human added is not listed as added without asking", not b.flow.data("fix_widened"))

# -- the other option adds nothing -------------------------------------------------------------------------
b = Box("other", [finding("r0-1", "src/a.py")])
b.script([asks("unit-a1-1", question("q1", NEW))])
fix.run(b.ctx)
bad = {"role": "fixer", "output": DONE, "write_files": {NEW: "test\n"}}
res = run_answered(b, "q1: b", bad, bad)
h.test_result("picking another option leaves the list as it was: the new file is still reverted",
              isinstance(res, FlowStop) and res.cls == "protected" and not (b.clone / NEW).exists(), str(res))

# -- a second attempt and a rebuilt unit keep the file -------------------------------------------------------
b = Box("again", [finding("r0-1", "src/a.py")])
b.script([asks("unit-a1-1", question("q1", NEW))])
fix.run(b.ctx)
not_yet = {"role": "fix_verify", "output": {"results": [{"finding_id": "r0-1", "addressed": False, "evidence": "no"}]}}
res = run_answered(b, "q1: a", {"role": "fixer", "output": DONE, "write_files": {"src/a.py": "one\n"}}, not_yet,
                   {"role": "fixer", "label": "unit-a2-1", "output": DONE, "write_files": {NEW: "test\n"}}, VERIFY)
h.test_result("a second attempt at the finding may still write the added file",
              getattr(res, "kind", "") == "done" and (b.clone / NEW).exists()
              and "- %s" % NEW in b.launches()[2]["prompt"], str(res))

# -- an option the driver cannot honour is not on the card ---------------------------------------------------
b = Box("refuse", [finding("r0-1", "src/a.py")])
b.script([asks("unit-a1-1", question("q1", "golden/x.txt", recommended="b"))])
fix.run(b.ctx)
card = (open_cards(b) or [{"options": []}])[0]
h.test_result("an option that adds a protected file is left out, and the card says why",
              option_ids(card) == ["b", "c"] and "Not offered: " in (b.flow.path / "questions.md").read_text()
              and "protected path" in str(card.get("refused_options")), str(card))

b = Box("restate", [finding("r0-1", "src/a.py")])
b.script([asks("unit-a1-1", question("q1", "golden/x.txt")),
          asks("fix-unit-a1-1-repair", question("q1", NEW))])
fix.run(b.ctx)
card = (open_cards(b) or [{"options": []}])[0]
h.test_result("when the recommended option is the one left out, the worker is told why and restates the question",
              "golden/x.txt: is a protected path" in b.launches()[-1]["prompt"]
              and card["options"][0].get("adds_files") == [NEW], str(card))

promise = question("q1", NEW, kind="behaviour")
del promise["options"][0]["adds_files"]
for name, asked in (("words", promise), ("settled", question("q1", "golden/x.txt", kind="behaviour"))):
    b = Box(name, [finding("r0-1", "src/a.py")])
    b.script([asks("unit-a1-1", asked), {"role": "fixer", "output": DONE, "write_files": {"src/a.py": "x\n"}}, VERIFY])
    res = fix.run(b.ctx)
    h.test_result("%s: a non-risk question whose recommended option cannot be honoured is settled, not shown" % name,
                  getattr(res, "kind", "") == "done" and not open_cards(b)
                  and "Keep to the files you were given" in b.launches()[1]["prompt"], "%s %s" % (res, b.roles()))

# -- which files can be added --------------------------------------------------------------------------------
b = Box("paths", [finding("r0-1", "src/a.py")])
(b.clone / "src").mkdir(exist_ok=True)
(b.clone / ".gitignore").write_text("build/\n")
(b.clone / "out").symlink_to(TMP)
stage = fix._Stage(b.ctx, {"log": [], "units": {}})
for path, why in (("", "plain path"), ("/etc/x", "plain path"), ("../x.py", "plain path"), ("src/../../x", "plain path"),
                  ("tests/*.py", "glob"), ("src", "directory"), ("src/", "plain path"), (".git/config", ".git"),
                  ("golden/x.txt", "protected"), ("Golden/x.txt", "protected"), (".claude/flow.yaml", "protected"),
                  ("build/x.py", "ignored"), ("out/x.py", "outside")):
    h.test_result("cannot add %r" % path, why in stage.cannot_add(path), stage.cannot_add(path))
h.test_result("a new file and an existing one can be added",
              [stage.cannot_add(NEW), stage.cannot_add("README.md")] == ["", ""])

# -- grant ---------------------------------------------------------------------------------------------------
unit: Dict[str, Any] = {"id": "a1-1", "files": ["src/a.py"], "ids": ["r0-1"]}
said = stage.grant(unit, {"q1": Answer("q1", "a", "Add them", "assumed", adds_files=(NEW, "golden/x.txt"))})
h.test_result("a file that became protected is not added, and the worker is told",
              unit["files"] == ["src/a.py", NEW] and said["q1"].adds_files == (NEW,)
              and "could not add golden/x.txt" in said["q1"].reason, str((unit, said)))
h.test_result("a file added by an answer that was not the human's is listed at the merge gate",
              any(NEW in line for line in mergegate._widened(b.ctx)), str(mergegate._widened(b.ctx)))
free: Dict[str, Any] = {"id": "sendback", "files": [], "ids": ["n1"]}
stage.grant(free, {"q1": Answer("q1", "a", "Add it", "human", adds_files=(NEW,))})
h.test_result("a unit with no file limit does not get one", free["files"] == [], str(free))

# -- a card put again on feedback ----------------------------------------------------------------------------
for offered, kept in ((NEW, True), ("src/other.py", False)):
    b = Box("repose-%s" % kept, [finding("r0-1", "src/a.py")])
    b.script([asks("unit-a1-1", question("q1", NEW))])
    fix.run(b.ctx)
    b.script([{"role": "reposer", "output": {"question": question("q1", offered), "what_changed": "Looked again."}}])
    new, why_not = questions._repose(b.ctx, open_cards(b)[0], "look again", "human/x.md")
    h.test_result("a card put again %s" % ("keeps the checked file" if kept else "cannot offer an unchecked file"),
                  (new is not None and new["options"][0].get("adds_files") == [NEW]) if kept
                  else (new is None and "has not checked" in why_not), "%s %s" % (new, why_not))

# -- the human approves an edit to one of the flow's own spec tests (#624) -----------------------------------
SPEC = "tests/spec_test.py"
OLD = "def test_status():\n    assert status() == 200\n\n\ndef test_body():\n    assert body() == 'hi'\n"
EDITED = OLD.replace("200", "404")
DROPPED = "def test_status():\n    assert status() == 404\n"
WITHIN = {"role": "approval_judge", "output": {"verdict": "within_approval"}}
BEYOND = {"role": "approval_judge", "output": {"verdict": "beyond_approval",
                                               "no_longer_proven": "Nothing checks the page text."}}


def spec_box(name: str, protected: str = SPEC) -> Box:
    """A box whose flow has a committed spec test, protected like the ones the spec tests stage writes."""
    box = Box(name, [finding("r0-1", "src/a.py")])
    for rel in (protected, "src/a.py"):
        (box.clone / rel).parent.mkdir(parents=True, exist_ok=True)
        (box.clone / rel).write_text(OLD if rel == protected else "old\n")
    gitops.commit_all(box.clone, "spec test")
    box.flow.set("protected", [protected])
    return box


def spec_question(**over: Any) -> Dict[str, Any]:
    return question("q1", SPEC, question="May I change %s to expect 404?" % SPEC, options=[
        {"id": "a", "label": "Change the test", "consequence": "The status check expects 404 instead of 200.",
         "adds_files": [SPEC]},
        {"id": "b", "label": "Leave the test alone", "consequence": "The finding stays open."}], **over)


def reads(verdict: str, change: str = "Expect 404 instead of 200", label: str = "approval-q1") -> Dict[str, Any]:
    return {"role": "approval_reader", "label": label,
            "output": {"files": [{"file": SPEC, "verdict": verdict, "change": change},
                                 {"file": "golden/x.txt", "verdict": "approved", "change": "Anything"}]}}


def edits(text: str, **more: Any) -> Dict[str, Any]:
    return {"role": "fixer", "label": "unit-a1-1-answers", "output": DONE,
            "write_files": {"src/a.py": "fixed\n", SPEC: text}, **more}


def at_head(box: Box, path: str = SPEC) -> str:
    return gitops.git(["show", "HEAD:" + path], box.clone).strip() + "\n"


def asked_box(name: str, q: Any = None) -> Box:
    box = spec_box(name)
    box.script([asks("unit-a1-1", q or spec_question())])
    fix.run(box.ctx)
    return box


def gate(box: Box) -> str:
    return "\n".join(mergegate._findings(box.ctx))


def round_of(box: Box) -> Dict[str, Any]:
    return dict((box.flow.data("fix").get("rounds") or [{}])[-1])


b = asked_box("spec-pick", spec_question(kind="fact"))
card = (open_cards(b) or [{}])[0]
h.test_result("a question that offers a protected spec test is the human's, and the card says what the option allows",
              card.get("kind") == "risk" and card.get("must_ask") is True
              and "lets the fixer edit the protected test %s" % SPEC in (b.flow.path / "questions.md").read_text(), str(card))
res = run_answered(b, "q1: a", edits(EDITED), WITHIN, VERIFY)
h.test_result("the approved edit to the spec test is in HEAD when the unit ends, with no stop",
              getattr(res, "kind", "") == "done" and at_head(b) == EDITED and at_head(b, "src/a.py") == "fixed\n"
              and round_of(b).get("fixed") == ["r0-1"], "%s %s" % (res, round_of(b)))
told = b.launches()[0]["prompt"]
judged = next(x["prompt"] for x in b.launches() if x["role"] == "approval_judge")
h.test_result("the worker is told the file is now on its list", "Added to your allowed files: %s" % SPEC in told, told)
h.test_result("the judge sees what was approved, without the driver's own release sentence",
              "expects 404 instead of 200" in judged and "lets the fixer edit" not in judged, judged)
h.test_result("the merge gate lists the approved edit with its question and what was approved",
              "Spec test %s edited as you approved at question q1" % SPEC in gate(b) and "404 instead of 200" in gate(b), gate(b))
h.test_result("the release is over once the unit has finished",
              work.released_paths(b.flow) == [] and SPEC in work.protected_paths(b.ctx, role="fixer"))

# -- only the human releases one -----------------------------------------------------------------------------
b = spec_box("spec-sources")
got = {}
for source in [x for x in ANSWER_SOURCES if x != "human"]:
    more: Dict[str, Any] = {"ruling_id": "R1"} if source in ("epic", "reused") else {}
    more = {"consensus_experts": ("x", "y", "z")} if source == "consensus" else more
    stage = fix._Stage(b.ctx, {"log": [], "units": {}})
    unit = {"id": "a1-1", "files": ["src/a.py"], "ids": ["r0-1"]}
    out = stage.grant(unit, {"q1": Answer("q1", "a", "Change the test", source, adds_files=(SPEC,), **more)})
    got[source] = (unit["files"] == ["src/a.py"] and not unit.get("release") and not stage.p.get("answer_release")
                   and out["q1"].adds_files == () and "only the person" in out["q1"].reason
                   and work.released_paths(b.flow) == [])
h.test_result("the same option chosen by anything but the human releases nothing", all(got.values()), str(got))

# -- paths flow.yaml protects, and always-protected ones, are never released ----------------------------------
b = spec_box("spec-golden", "golden/spec_test.py")
b.flow.set("protected", ["golden/spec_test.py", ".claude/flow.yaml"])
stage = fix._Stage(b.ctx, {"log": [], "units": {}})
unit = {"id": "a1-1", "files": ["src/a.py"], "ids": ["r0-1"]}
both = ("golden/spec_test.py", ".claude/flow.yaml")
stage.grant(unit, {"q1": Answer("q1", "a", "Change them", "human", adds_files=both)})
h.test_result("a human answer never releases a flow.yaml-protected or always-protected path",
              unit["files"] == ["src/a.py"] and not unit.get("release") and work.released_paths(b.flow) == []
              and all("protected path" in stage.cannot_add(f) for f in both), str(unit))

# -- answers in the human's own words -------------------------------------------------------------------------
b = asked_box("spec-words")
res = run_answered(b, "q1: yes, the test should say 404 now", reads("approved"), edits(EDITED), WITHIN, VERIFY)
h.test_result("an approval in the human's own words releases the test, and no other file the reader names",
              getattr(res, "kind", "") == "done" and at_head(b) == EDITED
              and [r["file"] for r in round_of(b)["spec_approved_edited"]] == [SPEC], "%s %s" % (res, b.roles()))
b = asked_box("spec-refuse")
res = run_answered(b, "q1: no, the code is what is wrong here", reads("not_approved"), edits(EDITED), edits(EDITED))
h.test_result("a refusal in the human's own words releases nothing: the test is not changed",
              isinstance(res, FlowStop) and res.cls == "protected" and at_head(b) == OLD
              and work.released_paths(b.flow) == [], "%s %s" % (res, b.roles()))
b = asked_box("spec-other-option")
res = run_answered(b, "q1: b", reads("not_approved"), {"role": "fixer", "output": DONE, "write_files": {"src/a.py": "x\n"}}, VERIFY)
h.test_result("the option that leaves the test alone releases nothing",
              getattr(res, "kind", "") == "done" and at_head(b) == OLD and "approval_judge" not in b.roles(), str(res))

# -- an unclear answer asks once ------------------------------------------------------------------------------
for name, first in (("unclear", reads("unclear")), ("broken", {"role": "approval_reader", "mode": "api_error"})):
    b = asked_box("spec-" + name)
    res = run_answered(b, "q1: whatever is right", *([first] * (1 if name == "unclear" else 6)))
    cards = open_cards(b)
    h.test_result("%s: one follow-up card asks about the file, and the flow parks" % name,
                  getattr(res, "kind", "") not in ("", "done") and [c["id"] for c in cards] == ["q1-edit-1"]
                  and "May the fixer edit %s to " % SPEC in str(cards[0]) and option_ids(cards[0]) == ["allow", "leave"]
                  and bool(cards[0].get("recommended")) and "fixer" not in b.roles(), "%s %s" % (res, cards))
    res = fix.run(b.ctx)
    h.test_result("%s: resuming before the card is answered asks nothing more" % name,
                  getattr(res, "kind", "") != "done" and [c["id"] for c in open_cards(b)] == ["q1-edit-1"], str(res))
    res = run_answered(b, "q1-edit-1: allow", edits(EDITED), WITHIN, VERIFY)
    h.test_result("%s: allowing it on the follow-up card releases the test" % name,
                  getattr(res, "kind", "") == "done" and at_head(b) == EDITED
                  and b.roles() == ["fixer", "approval_judge", "fix_verify"], "%s %s" % (res, b.roles()))
b = asked_box("spec-unclear-twice")
run_answered(b, "q1: whatever is right", reads("unclear"))
res = run_answered(b, "q1-edit-1: hmm, up to you", reads("unclear", label="approval-q1-edit-1"),
                   {"role": "fixer", "output": DONE, "write_files": {"src/a.py": "x\n"}}, VERIFY)
h.test_result("a second unclear answer counts as no: nothing more is asked and the unit goes on",
              getattr(res, "kind", "") == "done" and open_cards(b) == [] and at_head(b) == OLD
              and "did not approve an edit to %s" % SPEC in next(x["prompt"] for x in b.launches() if x["role"] == "fixer"),
              "%s %s" % (res, b.roles()))

# -- the edit is compared with the approval --------------------------------------------------------------------
b = asked_box("spec-beyond")
no = {"role": "fix_verify", "output": {"results": [{"finding_id": "r0-1", "addressed": True, "evidence": "ok"}]}}
res = run_answered(b, "q1: a", edits(DROPPED), BEYOND, no)
h.test_result("an edit that drops a check nobody approved is put back, and the other edits stay",
              getattr(res, "kind", "") == "done" and at_head(b) == OLD and at_head(b, "src/a.py") == "fixed\n",
              "%s %s" % (res, at_head(b)))
h.test_result("its finding reaches the merge gate open, with the reason and the question",
              round_of(b)["open"] == ["r0-1"] and round_of(b)["fixed"] == []
              and "Nothing checks the page text." in round_of(b)["reasons"]["r0-1"]
              and "put back: the edit went beyond what you approved at question q1" in gate(b), gate(b))
h.test_result("Tower's merge card lists the same line", any("put back" in x and "question q1" in x for x in mergecard._fixed(b.flow)),
              str(mergecard._fixed(b.flow)))
b = asked_box("spec-removal")
res = run_answered(b, "q1: a and drop the body check, it is obsolete", reads("approved", "Drop the body check"),
                   edits(DROPPED), WITHIN, VERIFY)
h.test_result("a check the human agreed to drop stays dropped",
              getattr(res, "kind", "") == "done" and at_head(b) == DROPPED, "%s %s" % (res, b.roles()))
for name, text, want in (("harmless", EDITED, EDITED), ("dropping", DROPPED, OLD)):
    b = asked_box("spec-nojudge-" + name)
    res = run_answered(b, "q1: a", edits(text), *([{"role": "approval_judge", "mode": "api_error"}] * 6), VERIFY)
    h.test_result("with no ruling from the judge, a %s edit is %s" % (name, "kept" if want == text else "put back"),
                  getattr(res, "kind", "") == "done" and at_head(b) == want, "%s %s" % (res, b.roles()))

# -- the release across a crash, a park, a stop and a second attempt --------------------------------------------
b = asked_box("spec-crash")
real_call, during = heal.write_call, []


def crashing(*_a: Any, **_k: Any) -> Any:
    during.append(work.released_paths(b.ctx.flow))
    raise RuntimeError("crashed")


heal.write_call = crashing  # type: ignore[assignment]
questions.apply_reply(b.ctx, "q1: a")
try:
    fix.run(b.ctx)
except RuntimeError:
    pass
finally:
    heal.write_call = real_call  # type: ignore[assignment]
h.test_result("a crash while the fixer runs ends the release", during == [[SPEC]] and work.released_paths(b.flow) == [], str(during))
b.script([edits(EDITED), WITHIN, VERIFY])
res = fix.run(context.build(b.flow))
h.test_result("the resumed unit still has the approved test, and is told so again",
              getattr(res, "kind", "") == "done" and at_head(b) == EDITED
              and "Added to your allowed files: %s" % SPEC in b.launches()[0]["prompt"],
              "%s %s" % (res, b.roles()))

b = asked_box("spec-park")
res = run_answered(b, "q1: a", asks("unit-a1-1-answers", question("q2", NEW)))
h.test_result("a park keeps the release", getattr(res, "kind", "") != "done" and work.released_paths(b.flow) == [SPEC], str(res))
b.ctx = context.build(b.flow)
res = run_answered(b, "q2: b", {**edits(EDITED), "label": None}, WITHIN, VERIFY)
h.test_result("the unit resumed after the park can still make the approved edit",
              getattr(res, "kind", "") == "done" and at_head(b) == EDITED, "%s %s" % (res, b.roles()))

b = asked_box("spec-attempt2")
res = run_answered(b, "q1: a", {"role": "fixer", "output": DONE, "write_files": {"src/a.py": "one\n"}}, not_yet,
                   {**edits(EDITED), "label": "unit-a2-1"}, WITHIN, VERIFY)
h.test_result("a second attempt at the finding may still make the approved edit",
              getattr(res, "kind", "") == "done" and at_head(b) == EDITED, "%s %s" % (res, b.roles()))
b = asked_box("spec-stop")
res = run_answered(b, "q1: a", {"role": "fixer", "output": DONE, "write_files": {"golden/x.txt": "no\n"}},
                   {"role": "fixer", "output": DONE, "write_files": {"golden/x.txt": "no\n"}})
h.test_result("a stop ends the release", isinstance(res, FlowStop) and work.released_paths(b.flow) == [], str(res))

# -- a stop or a crash part way through asking or checking ------------------------------------------------------
b = asked_box("spec-judge-stop")
questions.apply_reply(b.ctx, "q1: a")
b.script([edits(EDITED)])
real_heal = heal.call


def out_of_budget(ctx: Any, spec: Any, *a: Any, **k: Any) -> Any:
    if spec.role == "approval_judge":
        raise FlowStop("budget", "spent")
    return real_heal(ctx, spec, *a, **k)


heal.call = out_of_budget  # type: ignore[assignment]
try:
    stopped: Any = fix.run(b.ctx)
except FlowStop as exc:
    stopped = exc
finally:
    heal.call = real_heal  # type: ignore[assignment]
b.script([BEYOND])
res = fix.run(context.build(b.flow))
h.test_result("a budget stop at the judge is a stop, and the resume judges the same edit without a new fixer call",
              getattr(stopped, "cls", "") == "budget" and getattr(res, "kind", "") == "done" and at_head(b) == OLD
              and b.roles() == ["approval_judge"], "%s %s %s" % (stopped, res, b.roles()))

b = asked_box("spec-card-crash")
questions.apply_reply(b.ctx, "q1: whatever is right")
b.script([reads("unclear")])
real_save = questions.save_human_cards


def no_save(*_a: Any, **_k: Any) -> Any:
    raise RuntimeError("crashed")


questions.save_human_cards = no_save  # type: ignore[assignment]
try:
    fix.run(b.ctx)
except RuntimeError:
    pass
finally:
    questions.save_human_cards = real_save  # type: ignore[assignment]
b.script([])
b.ctx = context.build(b.flow)
fix.run(b.ctx)
h.test_result("a crash before the follow-up card is saved asks the same card, without reading the answer again",
              [c["id"] for c in open_cards(b)] == ["q1-edit-1"] and b.roles() == [], "%s %s" % (open_cards(b), b.roles()))
res = run_answered(b, "q1-edit-1: leave", {"role": "fixer", "output": DONE, "write_files": {"src/a.py": "x\n"}}, VERIFY)
h.test_result("leaving the test alone on the follow-up card releases nothing",
              getattr(res, "kind", "") == "done" and at_head(b) == OLD and "approval_judge" not in b.roles(), str(res))

# -- a question about no protected test -------------------------------------------------------------------------
b = asked_box("spec-unrelated", question("q1", NEW))
card = (open_cards(b) or [{}])[0]
res = run_answered(b, "q1: put it wherever you like", {"role": "fixer", "output": DONE, "write_files": {"src/a.py": "x\n"}}, VERIFY)
h.test_result("a question that names no protected test makes no extra call and says nothing about protected tests",
              getattr(res, "kind", "") == "done" and b.roles() == ["fixer", "fix_verify"]
              and "protected test" not in json.dumps(card) and round_of(b)["spec_approved_edited"] == [], "%s %s" % (res, b.roles()))

# -- what the human already answered (#1553) -----------------------------------------------------------------
HEAD = "## Already answered"
AGAIN = "Already answered by the person. You asked again:"
FIXED = {"role": "fixer", "output": DONE, "write_files": {"src/a.py": "x\n"}}
MATCH = {"role": "epic_matcher", "output": {"ruling_id": "q1", "option_id": "b", "confidence": "high", "reason": "Same choice."}}


def other(qid: str, text: str, **over: Any) -> Dict[str, Any]:
    """A risk question with plain options and another text than question()'s."""
    return question(qid, question=text, options=[
        {"id": "a", "label": "Rename it", "consequence": "Old callers break."},
        {"id": "b", "label": "Keep the name", "consequence": "Nothing breaks."}], **over)


def repeats_seen(box: Box) -> List[str]:
    return [str(e.get("outcome")) for e in box.flow.events() if e.get("kind") == "repeat_question"]


def attempt_two(name: str, *calls: Dict[str, Any], answers: str = "q1: b") -> Any:
    """The human answers q1 (and q2) in attempt 1; the verifier sends r0-1 back, so `calls` run from attempt 2."""
    box = Box(name, [finding("r0-1", "src/a.py")])
    box.script([asks("unit-a1-1", *[other(line.split(":")[0], "Rename %s?" % line.split(":")[0])
                                    for line in answers.splitlines()])])
    fix.run(box.ctx)
    return box, run_answered(box, answers, FIXED, not_yet, *calls)


# The reported case: two risk questions answered in one unit, then the next unit asks both again as q-q1 and q-q2.
b, res = attempt_two("rep-reported", asks("unit-a2-1", other("q-q1", "Rename q1?"), other("q-q2", "Rename q2?")),
                     {**FIXED, "label": "unit-a2-1-answers", "write_files": {"src/a.py": "y\n"}}, VERIFY,
                     answers="q1: b\nq2: a")
sent = [x["prompt"] for x in b.launches()]
h.test_result("#1553: the next attempt's prompt has both answers, each with its id, option and consequence",
              all(t in sent[2] for t in (HEAD, "Question q1: ", "They chose `b`: Keep the name", "Nothing breaks.",
                                         "Question q2: ", "They chose `a`: Rename it", "Old callers break.")), sent[2])
h.test_result("#1553: two repeated questions get one reminder, and a worker that carries on makes no card",
              getattr(res, "kind", "") == "done" and b.roles() == ["fixer", "fix_verify", "fixer", "fixer", "fix_verify"]
              and AGAIN in sent[3] and "q-q1: they answered this as question q1" in sent[3]
              and "q-q2: they answered this as question q2" in sent[3] and not open_cards(b), "%s %s" % (res, b.roles()))
h.test_result("#1553: the driver stores no answer to the repeated questions",
              [d.name for d in b.flow.path.rglob("q-q*")] == [], str(list(b.flow.path.rglob("q-q*"))))
h.test_result("#1553: each reminder and its outcome is an event and a journal line",
              repeats_seen(b) == ["reminded", "reminded", "carried_out", "carried_out"]
              and (b.flow.path / "journal.md").read_text().count("carried on without asking again") == 2,
              str(repeats_seen(b)))

# A unit about another finding and file has no block; its worker's prompt is the one a unit without answers gets.
b = Box("rep-unrelated", [finding("r0-1", "src/a.py"), finding("r0-2", "src/b.py")])
b.script([asks("unit-a1-1", question("q1", NEW))])
fix.run(b.ctx)
run_answered(b, "q1: a", FIXED, {**FIXED, "label": "unit-a1-2", "write_files": {"src/b.py": "x\n"}}, {
    "role": "fix_verify", "output": {"results": [{"finding_id": i, "addressed": True, "evidence": "ok"}
                                                 for i in ("r0-1", "r0-2")]}})
second = next((x["prompt"] for x in b.launches() if x["label"] == "unit-a1-2"), "")
h.test_result("#1553: a unit about another finding and file is not told the answer", bool(second) and HEAD not in second, second)
stage = fix._Stage(b.ctx, {"log": [], "units": {}, "items": {}})
h.test_result("#1553: a unit that shares only a file gets the answer, and so does a send-back unit",
              all([r["id"] for r in stage._earlier({"id": i, "files": [NEW], "ids": ["n1"]})] == ["q1"]
                  for i in ("a1-9", fix.SENDBACK_UNIT)))

# Asked again after the reminder: one card, with the earlier answer and the reason, and nothing chosen for them.
for name, why, says in (("reason", "The old name is now used twice.", "asks again: The old name is now used twice."),
                        ("none", "", "the worker gave no reason")):
    asked2 = other("q-q1", "Rename q1?", **({"asked_again_because": why} if why else {}))
    b, res = attempt_two("rep-again-" + name, asks("unit-a2-1", asked2), asks("unit-a2-1-answers", asked2))
    cards, page = open_cards(b), (b.flow.path / "questions.md").read_text()
    h.test_result("#1553: asked again (%s), exactly one card says what they answered before" % name,
                  [c["id"] for c in cards] == ["q-q1"] and b.roles() == ["fixer", "fix_verify", "fixer", "fixer"]
                  and '**You answered this before in this ticket** (q1, "' in page and '"Keep the name"' in page
                  and says in page and repeats_seen(b) == ["reminded", "asked_again"], "%s %s" % (cards, page))
    h.test_result("#1553: the card asked again (%s) has no preselected option and keeps the recommendation" % name,
                  cards[0].get("recommended") == "a" and not cards[0].get("answer") and not cards[0].get("earlier")
                  and cards[0].get("human_only") is True, str(cards[0]))
res = run_answered(b, "q-q1: a", {**FIXED, "write_files": {"src/a.py": "z\n"}}, VERIFY)
rows = fix.flow_rulings.relevant(b.ctx.flow, b.ctx.repo, ["r0-1"], [])
h.test_result("#1553: the answer to the question asked again is delivered and is the latest form",
              getattr(res, "kind", "") == "done" and AGAIN not in b.launches()[0]["prompt"]
              and [(r["id"], r["answer"]) for r in rows] == [("q-q1", "a")], "%s %s" % (res, rows))

# A question of a reusable kind, asked again, is still only the human's: no principle, scout or matcher settles it.
soft = other("q-q1", "Rename q1?", kind="behaviour")
b, res = attempt_two("rep-soft", asks("unit-a2-1", soft), asks("unit-a2-1-answers", soft))
h.test_result("#1553: a behaviour question asked again goes to the human without another call",
              [c["id"] for c in open_cards(b)] == ["q-q1"] and b.roles() == ["fixer", "fix_verify", "fixer", "fixer"], str(b.roles()))

# Another id: the matcher says whether it is the same decision. A new decision, or a failed call, goes straight on.
for name, verdict, reminded in (("same", MATCH, True), ("new", {"role": "epic_matcher", "output": {
        "ruling_id": "", "option_id": "", "confidence": "none", "reason": "Another decision."}}, False),
                                ("unsure", {**MATCH, "output": {**MATCH["output"], "confidence": "low"}}, False),
                                ("failed", {"role": "epic_matcher", "mode": "crash"}, False)):
    fresh = other("q9", "Should the old name stay?")
    b, res = attempt_two("rep-match-" + name, asks("unit-a2-1", fresh), *([verdict] * (3 if name == "failed" else 1)),
                         *([FIXED, VERIFY] if reminded else []))
    prompts_sent = "\n".join(x["prompt"] for x in b.launches() if x["role"] == "fixer")
    h.test_result("#1553: a question under another id, matcher says %s" % name,
                  (AGAIN in prompts_sent) is reminded and [c["id"] for c in open_cards(b)] == ([] if reminded else ["q9"])
                  and "epic_matcher" in b.roles() and (reminded or "asked_again" not in open_cards(b)[0]),
                  "%s %s" % (b.roles(), open_cards(b)))

fresh = other("q9", "Should the old name stay?")
b, res = attempt_two("rep-match-again", asks("unit-a2-1", fresh), MATCH, asks("unit-a2-1-answers", fresh))
h.test_result("#1553: a matched question asked again is a card naming the earlier answer, without a second matcher call",
              [(c["id"], c.get("asked_again", {}).get("id")) for c in open_cards(b)] == [("q9", "q1")]
              and b.roles().count("epic_matcher") == 1, "%s %s" % (b.roles(), open_cards(b)))

# A new question beside a repeat is asked as normal; the reminder goes out with its answer, once.
b, res = attempt_two("rep-mixed", asks("unit-a2-1", other("q-q1", "Rename q1?"), other("q9", "Drop the log?")))
h.test_result("#1553: a mixed batch cards only the new question", [c["id"] for c in open_cards(b)] == ["q9"], str(open_cards(b)))
res = run_answered(b, "q9: b", FIXED, VERIFY)
first = b.launches()[0]["prompt"]
h.test_result("#1553: the new answer and the reminder reach the worker together",
              getattr(res, "kind", "") == "done" and AGAIN in first and "q9" in first and "Keep the name" in first
              and repeats_seen(b) == ["reminded", "carried_out"], "%s %s" % (res, first))

# A crash between the reminder and the reply: the question goes to the human, and the worker is not reminded again.
b, res = attempt_two("rep-crash-setup", asks("unit-a2-1", other("q-q1", "Rename q1?"), other("q9", "Drop the log?")))
real_resume = work.resume_worker


def dies(*_a: Any, **_k: Any) -> Any:
    raise RuntimeError("crashed")


work.resume_worker = dies  # type: ignore[assignment]
try:
    run_answered(b, "q9: b")
except RuntimeError:
    pass
finally:
    work.resume_worker = real_resume  # type: ignore[assignment]
b.script([])
b.ctx = context.build(b.flow)
fix.run(b.ctx)
h.test_result("#1553: after a crash the repeated question is on a card, with no second reminder",
              [c["id"] for c in open_cards(b)] == ["q-q1"] and b.roles() == []
              and "the run stopped before the worker replied" in str(open_cards(b)[0].get("asked_again"))
              and repeats_seen(b) == ["reminded", "asked_again"], "%s %s" % (open_cards(b), repeats_seen(b)))
res = run_answered(b, "q-q1: a", FIXED, VERIFY)
first = b.launches()[0]["prompt"]
h.test_result("#1553: the answer held when the run crashed is not lost",
              getattr(res, "kind", "") == "done" and "q9" in first and "q-q1" in first and AGAIN not in first,
              "%s %s" % (res, first))

# An overruled answer is shown in its latest form only; an answer the human did not give is never shown as theirs.
b = Box("rep-latest", [finding("r0-1", "src/a.py")])
about = {"findings": ["r0-1"], "files": ["src/a.py"]}
for qid, source in (("q1", "human"), ("q2", "assumed"), ("q3", "principle"), ("q4", "reused")):
    more = {"ruling_id": "q1"} if source == "reused" else {}
    record.write_decision(b.flow, {**other(qid, "Rename %s?" % qid), "about": about},
                          Answer(qid, "a", "Rename it", source, **more), "fix")
principles.mark_overruled(b.ctx.repo, b.flow.name, "q1", "b", "Callers depend on it")
b.script([FIXED, VERIFY])
fix.run(b.ctx)
first = b.launches()[0]["prompt"]
h.test_result("#1553: the prompt has the overruled answer's latest form only, and only the human's answers",
              "They chose `b`: Keep the name" in first and "Callers depend on it" in first and "`a`" not in first.split(HEAD)[1]
              and not any("Question %s:" % i in first for i in ("q2", "q3", "q4")), first)

# Long answers are capped, and the block says how many were left out.
long_rows = [{"id": "q%d" % i, "question": "Q" * 3000, "options": [], "answer": "", "answer_text": "", "words": "W" * 3000,
              "plan_instead": "", "reason": ""} for i in range(9)]
text = fix.repeats.block(long_rows)
h.test_result("#1553: long answers are cut, the oldest are left out, and the block says so",
              len(text) < 10000 and "Question q0:" in text and "Question q8:" not in text and "older answers left out.)" in text,
              "%d %s" % (len(text), text[-300:]))
h.test_result("#1553: no answers, no block", fix.repeats.block([]) == "")


if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS
    h.summarize_and_exit()
