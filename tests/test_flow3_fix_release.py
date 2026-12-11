#!/usr/bin/env python3
"""
Tests for the spec-test release in scripts/flow3/steps/fix.py: a crashing fixer still clears the release,
a fixer that parks for the human keeps it. Fake claude binary only.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, gitops, heal, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import fix, work  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

SPEC = "tests/spec_test.py"


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    """A repo with one review finding on the spec test, protected, with a human `fix` answer recorded."""

    def __init__(self, name: str) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text("import sys\nsys.exit(0)\n")
        check = "python3 %s/check.py" % self.ctl
        yml = ["provider: local", "check:", "  fast: '%s'" % check, "  full: '%s'" % check, "  timeout_secs: 60",
               "budget:", "  soft_usd: 15.0", "  hard_usd: 40.0", "protected_paths: [docs/]"]
        origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
        sh(["git", "clone", "-q", str(origin), str(self.clone)], TMP)
        sh(["git", "config", "user.name", "t"], self.clone)
        sh(["git", "config", "user.email", "t@example.invalid"], self.clone)
        for rel, text in {".claude/flow.yaml": "\n".join(yml) + "\n", "README.md": "hi\n", "docs/spec.md": "spec\n"}.items():
            p = self.clone / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "init"], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        sh(["git", "remote", "set-head", "origin", "main"], self.clone)
        self.flow = FlowDir.create(name, 1, "Ticket " + name, self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        base = gitops.head_sha(self.clone)
        self.flow.set_data("worktree", {"base_sha": base})
        fnd = {"id": "r0-1", "lens": "Uncle Bob", "file": SPEC, "line": 3, "severity": "high", "title": "Title",
               "detail": "Detail", "suggestion": "Suggest", "status": "confirmed", "bucket": "doing_it"}
        triage = {"doing_it": [{"finding_id": "r0-1", "fix": "Do it", "files": [SPEC]}],
                  "needs_you": [], "needs_measurement": [], "deferred": [], "gut_check": ""}
        answers = {"r0-1": {"option_id": "fix", "source": "human", "text": "Let a fixer edit the test"}}
        self.flow.set_data("review", {"rounds": [{"round": 0, "from": base, "to": base, "findings": [fnd],
                                                  "triage": triage, "measurements": [], "answers": answers}],
                                      "phase": "done"})
        self.flow.set("protected", [SPEC])
        self.ctx = context.build(self.flow)

    def script(self, calls: List[Dict[str, Any]]) -> None:
        path = self.ctl / "script.json"
        path.write_text(json.dumps({"calls": calls}))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(path)
        os.environ["FLOW3_FAKE_LOG"] = str(self.ctl / "log.jsonl")


h = Harness("flow3 fix release tests")

# -- a fixer that crashes with a non-FlowStop error still clears the release ----------------------
b = Box("crash")
seen: List[List[str]] = []
real_write_call = heal.write_call


def crashing_write_call(*args: Any, **kwargs: Any) -> Any:
    seen.append(list(work.released_paths(b.ctx.flow)))
    raise RuntimeError("fixer crashed")


heal.write_call = crashing_write_call  # type: ignore[assignment]
raised = False
try:
    fix.run(b.ctx)
except RuntimeError:
    raised = True
finally:
    heal.write_call = real_write_call  # type: ignore[assignment]
h.test_result("the release was set while the fixer ran", bool(seen) and SPEC in seen[0], str(seen))
h.test_result("a fixer that crashes still clears the release: the spec test is protected again",
              raised and work.released_paths(b.flow) == [] and SPEC in work.protected_paths(b.ctx),
              "raised=%s released=%s" % (raised, work.released_paths(b.flow)))

# -- a fixer that parks for the human keeps the release -------------------------------------------
b = Box("park")
q = {"id": "q1", "question": "Which name?", "context": "Naming a helper.", "kind": "risk", "reversible": True,
     "risk": "Wrong name renames a public helper.", "recommended": "a",
     "options": [{"id": "a", "label": "A", "consequence": "Uses A."},
                 {"id": "b", "label": "B", "consequence": "Uses B."}]}
b.script([{"role": "fixer", "label": "unit-a1-1",
           "output": {"status": "needs_answers", "summary": "asked", "questions": [q]}}])
res = fix.run(b.ctx)
h.test_result("a fix unit that parks returns a park, not done", res.kind != "done", str(res))
h.test_result("the parked unit keeps its release, so the resumed unit can still edit the spec test",
              SPEC in work.released_paths(b.flow), str(work.released_paths(b.flow)))

h.summarize_and_exit()
