#!/usr/bin/env python3
"""
Tests that an interface added to the plan by an answered proposal (an addendum) reaches every later
worker: the check fixer, the fix stage's units, the review stage's reviewers and triage, and the
implement stage's implementers. No real model is called: the fake claude binary answers.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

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
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, gitops, heal, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import fix, implement, review, work  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
_COUNTER = [0]


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


SIGNATURE = "def retry_limit() -> int  # ADDMARK"
MARK = "(added at spec_tests, question Q1)"
ADDENDUM = {"name": "retry_limit", "signature": SIGNATURE, "file": "src/a.py",
            "addendum": {"stage": "spec_tests", "question_id": "Q1", "key": "spec_tests:Q1"}}
PLAN: Dict[str, Any] = {
    "goal": "Add the a module.", "non_goals": ["Rewrite b"],
    "acceptance_criteria": [{"id": "ac1", "text": "it works"}],
    "units": [{"id": "u1", "title": "first", "files": ["src/a.py"], "steps": ["write a"], "acceptance": ["ac1"]}],
    "interfaces": [{"name": "f", "signature": "def f()", "file": "src/a.py"}, ADDENDUM],
    "test_spec": [{"id": "t1", "behaviour": "f works", "test_file": "tests/test_a.py"}],
    "untestable_reason": "", "existing_test_edits": [],
}
SPEC = ["tests/test_a.py"]
DONE = {"status": "done", "summary": "did it"}


class Box:
    """A sandbox repo (the clone is the worktree) whose plan carries an addendum interface."""

    def __init__(self) -> None:
        _COUNTER[0] += 1
        n = _COUNTER[0]
        origin = TMP / ("o%d.git" % n)
        self.clone = TMP / ("c%d" % n)
        sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
        sh(["git", "clone", "-q", str(origin), str(self.clone)], TMP)
        sh(["git", "config", "user.name", "t"], self.clone)
        sh(["git", "config", "user.email", "t@example.invalid"], self.clone)
        files = {".claude/flow.yaml": "provider: local\ncheck:\n  fast: 'true'\n  full: 'true'\n"
                                      "  tests: 'true {files}'\n  timeout_secs: 60\n"
                                      "budget:\n  soft_usd: 15.0\n  hard_usd: 40.0\nprotected_paths: [docs/]\n",
                 "README.md": "hi\n", "docs/spec.md": "spec\n",
                 "tests/test_a.py": "def test_one():\n    assert True\n"}
        for rel, text in files.items():
            p = self.clone / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "init"], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        sh(["git", "remote", "set-head", "origin", "main"], self.clone)
        self.base = gitops.head_sha(self.clone)
        issues = origin / "flow3" / "issues"
        issues.mkdir(parents=True)
        (issues / "1.md").write_text("# Shape ticket\n\nBody.\n")
        self.flow = FlowDir.create("shape%d" % n, 1, "Shape ticket", self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        self.flow.set("protected", list(SPEC))
        self.flow.set_data("worktree", {"base_sha": self.base})
        self.flow.set_data("plan", {"phase": "done", "plan": json.loads(json.dumps(PLAN))})
        self.flow.set_data("spec_tests", {"files": list(SPEC), "commit": None, "skipped": ""})
        self.ctx = context.build(self.flow)

    def commit(self, rel: str, text: str) -> str:
        p = self.clone / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "work"], self.clone)
        return gitops.head_sha(self.clone)


def script(calls: List[Dict[str, Any]]) -> None:
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls}))


def invocations(role: Optional[str] = None) -> List[Dict[str, Any]]:
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if role is None or r["role"] == role]


def carries(prompt: str) -> bool:
    return SIGNATURE in prompt and MARK in prompt


h = Harness("Flow v3 plan addenda reach later workers")

# ---- T15: the check fixer's prompt ---------------------------------------------------------------
box = Box()
prompt = work.fixer_prompt(box.ctx, "Make the check green.", ["src/a.py"], ["docs/"])
h.test_result("T15: fixer_prompt carries the addendum's signature and where it was added", carries(prompt),
              prompt[:800])

# ---- T16: the fix stage's unit prompt ------------------------------------------------------------
box = Box()
found = {"id": "r0-1", "lens": "Uncle Bob", "file": "src/a.py", "line": 3, "severity": "high", "title": "Title r0-1",
         "detail": "Detail r0-1", "suggestion": "Suggest r0-1", "status": "confirmed", "bucket": "doing_it"}
box.flow.set_data("review", {"rounds": [{"round": 0, "from": box.base, "to": box.base, "findings": [found],
                                         "triage": {"doing_it": [{"finding_id": "r0-1", "fix": "Do r0-1",
                                                                  "files": ["src/a.py"]}],
                                                    "needs_you": [], "needs_measurement": [], "deferred": [],
                                                    "gut_check": ""},
                                         "measurements": []}], "phase": "done"})
script([{"role": "fixer", "label": "unit-a1-1", "write_files": {"src/a.py": "x = 1\n"}, "output": DONE},
        {"role": "fix_verify", "output": {"results": [{"finding_id": "r0-1", "addressed": True, "evidence": "ev"}]}}])
fix.run(box.ctx)
units = [r for r in invocations("fixer") if r.get("label") == "unit-a1-1"]
h.test_result("T16: the fix stage's fixer unit prompt carries the addendum",
              len(units) == 1 and carries(units[0]["prompt"]), units[0]["prompt"][:800] if units else "no fixer call")

# ---- T17: the review stage's reviewers and triage ------------------------------------------------
box = Box()
box.commit("src/a.py", "UNIQUE_DIFF_MARK = 1\n")
scout_out = {"lenses": [{"lens": "Uncle Bob", "candidates": [{"file": "src/a.py", "line": 1, "note": "NOTE-UB"}]}]}
script([{"role": "review_scout", "output": scout_out} for _ in range(6)]
       + [{"role": "reviewer", "label": "Uncle Bob", "output": {"findings": [
           {"id": "model-id", "lens": "Uncle Bob", "file": "src/a.py", "line": 1, "severity": "high",
            "title": "T-UB", "detail": "detail", "suggestion": "suggest"}]}},
          {"role": "verifier", "output": {"verdicts": [
              {"finding_id": "r0-1", "verdict": "confirmed", "evidence": "looked", "command": ""}]}},
          {"role": "triage", "output": {"doing_it": [{"finding_id": "r0-1", "fix": "fix it", "files": ["src/a.py"]}],
                                        "needs_you": [], "needs_measurement": [], "deferred": [],
                                        "gut_check": "none"}}])
review.run(box.ctx)
reviewers = invocations("reviewer")
triages = invocations("triage")
h.test_result("T17: every reviewer prompt carries the addendum",
              len(reviewers) >= 1 and all(carries(r["prompt"]) for r in reviewers),
              str([(r.get("label"), carries(r["prompt"])) for r in reviewers]))
h.test_result("T17: the triage prompt carries the addendum",
              len(triages) == 1 and carries(triages[0]["prompt"]),
              triages[0]["prompt"][:800] if triages else "no triage call")

# ---- T18: the implement stage's implementer ------------------------------------------------------
box = Box()
script([{"role": "implementer", "label": "unit-u1", "write_files": {"src/a.py": "x = 1\n"}, "output": DONE}])
implement.run(box.ctx)
impl = [r for r in invocations("implementer") if r.get("label") == "unit-u1"]
h.test_result("T18: the implementer prompt carries the addendum",
              len(impl) >= 1 and carries(impl[0]["prompt"]), impl[0]["prompt"][:800] if impl else "no implementer call")

h.summarize_and_exit()
