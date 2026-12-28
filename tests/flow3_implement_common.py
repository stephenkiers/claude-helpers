"""
Shared fixtures for the test_flow3_implement*.py suites (not a suite itself).
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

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

from scripts.flow3 import context, gitops, heal, questions, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)  # restored before the summary
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
_counter = {"n": 0}


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


RUNNER_PY = '''
import os, sys
d = sys.argv[1]
which = sys.argv[2]
extra = sys.argv[3:]
with open(d + "/" + which + "runs", "a") as fh:
    fh.write(" ".join(extra) + "\\n")
lines = []
try:
    lines = [x for x in open(d + "/" + which + "results").read().split("\\n") if x]
except OSError:
    pass
cur = lines.pop(0) if lines else "pass"
open(d + "/" + which + "results", "w").write("\\n".join(lines) + "\\n")
if cur == "pass":
    sys.exit(0)
style = open(d + "/style").read().strip() if os.path.exists(d + "/style") else "pytest"
if cur == "lint":
    print("src/a.py:1:1: error E999 lint complaint")
elif style == "bun":
    print("\\x1b[0mpkg/tests/test_a.py:\\x1b[0m")
    print("\\x1b[31m(fail) test_one\\x1b[0m [0.40ms]")
    print("\\x1b[31merror\\x1b[0m: expect(received).toBe(expected)")
else:
    print("FAILED tests/test_a.py::test_one - assert 1 == 2")
sys.exit(1)
'''


class Box:
    """One sandbox: bare origin, clone (also the worktree), and a control dir for check and fake claude."""

    def __init__(self, name: str, files: Optional[Dict[str, str]] = None,
                 protected: Optional[List[str]] = None, plan: Optional[Dict[str, Any]] = None,
                 per_unit: bool = False, spec_cmd: bool = True) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(RUNNER_PY)
        check = "python3 %s/check.py %s " % (self.ctl, self.ctl)
        # `check.py <ctl> <which>`: `which` names the result queue ("" for the fast check, "spec" for spec tests).
        fast = check + "''"
        # The scripted results count check runs, including the confirm re-run, so it is pinned on (#983).
        yml = ["provider: local", "check:", "  fast: \"%s\"" % fast, "  full: \"%s\"" % fast,
               "  timeout_secs: 60", "  confirm_red: true"] + (["  per_unit: true"] if per_unit else []) + [
               "  tests: \"%sspec {files}\"" % check] * spec_cmd + [
               "budget:", "  soft_usd: 15.0", "  hard_usd: 40.0"]
        if protected:
            yml.append("protected_paths: [%s]" % ", ".join(protected))
        base = {".claude/flow.yaml": "\n".join(yml) + "\n", "README.md": "hi\n"}
        base.update(files or {})
        origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
        sh(["git", "clone", "-q", str(origin), str(self.clone)], TMP)
        sh(["git", "config", "user.name", "t"], self.clone)
        sh(["git", "config", "user.email", "t@example.invalid"], self.clone)
        for rel, text in base.items():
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
        self.flow.set_data("worktree", {"base_sha": gitops.head_sha(self.clone)})
        if plan is not None:
            self.flow.set_data("plan", {"phase": "done", "plan": plan})
        self.ctx = context.build(self.flow)
        self._log = self.ctl / "log-none.jsonl"

    def results(self, *lines: str) -> None:
        (self.ctl / "results").write_text("\n".join(lines) + "\n")

    def spec_results(self, *lines: str) -> None:
        (self.ctl / "specresults").write_text("\n".join(lines) + "\n")

    def style(self, name: str) -> None:
        (self.ctl / "style").write_text(name)

    def runs(self) -> int:
        p = self.ctl / "runs"
        return len(p.read_text().splitlines()) if p.exists() else 0

    def spec_runs(self) -> List[str]:
        p = self.ctl / "specruns"
        return p.read_text().splitlines() if p.exists() else []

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

    def subjects(self) -> List[str]:
        return sh(["git", "log", "--format=%s"], self.clone).splitlines()

    def read(self, rel: str) -> Optional[str]:
        p = self.clone / rel
        return p.read_text() if p.is_file() else None


def expect_stop(fn: Callable[[], Any], cls: str) -> Optional[FlowStop]:
    try:
        fn()
    except FlowStop as stop:
        return stop if stop.cls == cls and stop.reason.strip() else None
    return None


def question(qid: str, kind: str = "detail") -> Dict[str, Any]:
    return {"id": qid, "question": "Which name?", "context": "Naming a helper in src/a.py.",
            "options": [{"id": "a", "label": "Name A", "consequence": "Uses A."},
                        {"id": "b", "label": "Name B", "consequence": "Uses B."}],
            "recommended": "a", "kind": kind, "reversible": True,
            "risk": "Picking wrong renames a public helper." if kind == "risk" else ""}

from scripts.flow3.steps import implement  # noqa: E402

h = Harness("flow3 implement tests")
DONE = {"status": "done", "summary": "did it"}
SPEC = ["tests/test_a.py"]


def mkplan(two: bool = True, edits: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
    units = [{"id": "u2", "title": "second", "files": ["src/b.py"], "steps": ["write b"], "acceptance": ["ac1"],
              "after": ["u1"]},
             {"id": "u1", "title": "first", "files": ["src/a.py"], "steps": ["write a"], "acceptance": ["ac1"]}]
    if not two:
        units = [units[1]]
    return {"goal": "g", "non_goals": [], "acceptance_criteria": [{"id": "ac1", "text": "it works"}],
            "units": units, "interfaces": [{"name": "f", "signature": "def f()", "file": "src/a.py"}],
            "test_spec": [{"id": "t1", "behaviour": "f works", "test_file": "tests/test_a.py"}],
            "untestable_reason": "", "existing_test_edits": edits or []}


def mkbox(name: str, plan: Dict[str, Any], files: Optional[Dict[str, str]] = None, per_unit: bool = False,
          spec_cmd: bool = True, protected: Optional[List[str]] = None) -> Box:
    base = {"tests/test_a.py": "def test_one():\n    assert True\n"}
    base.update(files or {})
    b = Box(name, files=base, protected=protected or ["docs/"], plan=plan, per_unit=per_unit, spec_cmd=spec_cmd)
    b.flow.set("protected", list(SPEC))
    b.flow.set_data("spec_tests", {"files": list(SPEC), "commit": None, "skipped": ""})
    return b


def w(label: str, rel: str, text: str = "x = 1\n", output: Optional[Dict[str, Any]] = None,
      role: str = "implementer") -> Dict[str, Any]:
    return {"role": role, "label": label, "write_files": {rel: text}, "output": output or DONE}


def labels(b: Box) -> List[str]:
    return [str(x.get("label")) for x in b.launches()]


def card_of(b: Box) -> Dict[str, Any]:
    batch = questions.open_batch(b.flow)
    assert batch is not None
    return batch["cards"][0]


# -- the scenarios: who is wrong when the spec tests are red ------------------------------------
# The promises, whatever the runner prints: the stage ends green, at a card with options, or at a stop
# with a class and a reason; no fixer runs while the spec tests are red and unjudged; and nothing is
# routed on the text of check output, so the same scenario behaves the same for two runner formats.
FIXED_TEST = "def test_one():\n    assert 1 + 1 == 2\n"

WEAK_TEST = "def test_one():\n    pass\n"

def judge(verdict: str, reason: str = "because", weakens: bool = False, edit: str = "",
          **card: str) -> Dict[str, Any]:
    return {"role": "judge", "output": {"verdict": verdict, "reason": reason, "edit_weakens": weakens,
                                         "test_edit": edit, **card}}

def outcome(b: Box) -> str:
    """How the stage ended: done, needs_human, or stop:<class>, which must carry a reason."""
    try:
        return implement.run(b.ctx).kind
    except FlowStop as stop:
        return "stop:%s" % stop.cls if stop.reason.strip() and stop.cls else "stop:EMPTY"

# -- resume after a judge card ------------------------------------------------------------------
def weak_box(name: str, **card: str) -> Box:
    bx = mkbox(name, mkplan(two=False))
    bx.spec_results("fail", "fail")
    bx.script([w("unit-u1", "src/a.py"), judge("test_wrong", "the assertion is too strict", weakens=True, edit="drop it", **card),
               w("fix-test-u1", "tests/test_a.py", WEAK_TEST, role="fixer")])
    return bx

# -- the existing-test edit rule --------------------------------------------------------------
OLD = "def test_old():\n    assert 1 == 1\n    assert 2 == 2\n"

NEWWEAK = "def test_old():\n    assert 1 == 1\n"

EDITS = [{"file": "tests/test_old.py", "why": "rename helper"}]

def blocked(needs: str, what: str, reason: str) -> Dict[str, Any]:
    return {"status": "blocked", "summary": "could not", "blocked": {"reason": reason, "needs": needs, "what": what}}
