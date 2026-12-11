#!/usr/bin/env python3
"""
Tests for an implementer unit run through work.run_unit_checked when the worker runs out of turns
having made progress: it continues on the same model, and a unit whose files are all written is not
launched again. Fake claude binary only.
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

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, heal, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import work  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
_counter = {"n": 0}

CHECK_PY = '''
import sys
with open(sys.argv[1] + "/runs", "a") as fh:
    fh.write("x\\n")
sys.exit(0)
'''


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    def __init__(self, name: str) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        check = "python3 %s/check.py %s" % (self.ctl, self.ctl)
        yml = ["provider: local", "check:", "  fast: '%s'" % check, "  full: '%s'" % check,
               "  timeout_secs: 60", "budget:", "  soft_usd: 15.0", "  hard_usd: 40.0"]
        origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
        sh(["git", "clone", "-q", str(origin), str(self.clone)], TMP)
        sh(["git", "config", "user.name", "t"], self.clone)
        sh(["git", "config", "user.email", "t@example.invalid"], self.clone)
        for rel, text in {".claude/flow.yaml": "\n".join(yml) + "\n", "README.md": "hi\n"}.items():
            p = self.clone / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "init"], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        sh(["git", "remote", "set-head", "origin", "main"], self.clone)
        self.flow = FlowDir.create(name, 1, "Impl " + name, self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        self.ctx = context.build(self.flow)
        self._log = self.ctl / "log-none.jsonl"

    def script(self, calls: List[Dict[str, Any]], default: Optional[Dict[str, Any]] = None) -> None:
        _counter["n"] += 1
        path = self.ctl / ("script%d.json" % _counter["n"])
        doc: Dict[str, Any] = {"calls": calls}
        if default is not None:
            doc["default"] = default
        path.write_text(json.dumps(doc))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(path)
        self._log = self.ctl / ("log%d.jsonl" % _counter["n"])
        os.environ["FLOW3_FAKE_LOG"] = str(self._log)
        limit = HOME / "limit.json"
        if limit.exists():
            limit.unlink()

    def launches(self) -> List[Dict[str, Any]]:
        if not self._log.exists():
            return []
        return [json.loads(x) for x in self._log.read_text().splitlines() if x.strip()]

    def runs(self) -> int:
        p = self.ctl / "runs"
        return len(p.read_text().split()) if p.exists() else 0

    def heal_actions(self) -> List[str]:
        return [str(e.get("action")) for e in self.flow.events() if e["kind"] == "heal"]


h = Harness("flow3 implement progress")
DONE = {"status": "done", "summary": "did it"}
UNIT = {"id": "u1", "title": "first", "files": ["src/a.py", "src/b.py"], "steps": ["write both"]}


def writes(*paths: str) -> Dict[str, Any]:
    return {p: "x = 1\n" for p in paths}


# T17: progress on launch 1, the rest on launch 2, same model
b = Box("t17")
b.script([{"mode": "max_turns", "write_files": writes("src/a.py")},
          {"output": DONE, "write_files": writes("src/b.py")}])
result, run = work.run_unit_checked(b.ctx, UNIT, "implementer", "implement the unit", "unit u1")
models = [x["model"] for x in b.launches()]
h.test_result("T17: two launches on the same model and a green check",
              result.ok and run is not None and run.ok and len(models) == 2 and len(set(models)) == 1, str(models))
h.test_result("T17: the heal events say it continued on the same model",
              any("continuing on the same model" in a for a in b.heal_actions()), str(b.heal_actions()))

# T18: everything written when the turns ran out: the unit is finished, no second launch
b = Box("t18")
b.script([{"mode": "max_turns", "write_files": writes("src/a.py", "src/b.py")}, {"mode": "crash"}])
result, run = work.run_unit_checked(b.ctx, UNIT, "implementer", "implement the unit", "unit u1")
h.test_result("T18: one launch, the fast check ran once, and it is green",
              len(b.launches()) == 1 and b.runs() == 1 and run is not None and run.ok,
              "%d launches, %d runs" % (len(b.launches()), b.runs()))

if __name__ == "__main__":
    h.summarize_and_exit()
