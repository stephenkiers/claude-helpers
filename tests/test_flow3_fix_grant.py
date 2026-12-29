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

from scripts.flow3 import context, gitops, heal, mergegate, questions, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import fix  # noqa: E402
from scripts.flow3.types import Answer, FlowStop  # noqa: E402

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

if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS
    h.summarize_and_exit()
