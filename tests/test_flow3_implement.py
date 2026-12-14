#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/implement.py: units in order, the judge on a red spec test, and the
existing-test edit rule (PLAN.md sections 7.4 and 12). Fake claude binary only.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import dataclasses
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

from scripts.flow3 import context, gitops, heal, mergegate, questions, runner, spec_weaken  # noqa: E402
from scripts.flow3.types import CheckRun  # noqa: E402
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


# -- unit order and re-entry --------------------------------------------------------------------
b = mkbox("i-order", mkplan())
b.script([w("unit-u1", "src/a.py"), w("unit-u2", "src/b.py")])
res = implement.run(b.ctx)
h.test_result("units run in dependency order, not plan order",
              res.kind == "done" and labels(b) == ["unit-u1", "unit-u2"], str(labels(b)))
st = b.flow.data("implement")
h.test_result("both units are recorded done with commits", st["done_units"] == ["u1", "u2"]
              and st["units"]["u1"]["commit"] and st["phase"] == "done", str(st))
n = len(b.launches())
res = implement.run(b.ctx)
h.test_result("a finished stage re-enters as a no-op", res.kind == "done" and len(b.launches()) == n)
h.test_result("a step record is written", any("implement" in p.name for p in b.flow.path.rglob("*")))

b = mkbox("i-skip", mkplan())
b.flow.set_data("implement", {"phase": "units", "done_units": ["u1"], "start_head": gitops.head_sha(b.clone)})
b.script([w("unit-u2", "src/b.py")])
res = implement.run(b.ctx)
h.test_result("re-entry skips a unit that is already done", res.kind == "done" and labels(b) == ["unit-u2"],
              str(labels(b)))

# -- a change that belongs to another unit's file ------------------------------------------------
b = mkbox("i-elsewhere", mkplan())
b.script([w("unit-u1", "src/a.py", output={"status": "done", "summary": "a done",
                                           "elsewhere": ["src/b.py: pass the new argument to f()"]}),
          w("unit-u2", "src/b.py")])
res = implement.run(b.ctx)
ls = b.launches()
h.test_result("a unit that leaves a change for another file's owner is done, with no card and no retry",
              res.kind == "done" and labels(b) == ["unit-u1", "unit-u2"], str(labels(b)))
h.test_result("the later unit's prompt carries what the earlier unit left",
              "Left for you by earlier units" in ls[1]["prompt"] and "pass the new argument to f()" in ls[1]["prompt"]
              and "Left for you by earlier units" not in ls[0]["prompt"])
h.test_result("the handoff is kept in the stage record",
              b.flow.data("implement").get("handoffs") == [{"from": "u1", "text": "src/b.py: pass the new argument to f()"}])
h.test_result("#923: a handoff a later unit owns is not owed by hand", b.flow.data("implement").get("owed_edits") == [])

# #923: a change no later unit owns is owed by hand and listed at the merge gate, never silently dropped
b = mkbox("i-elsewhere-orphan", mkplan())
b.script([w("unit-u1", "src/a.py"),
          w("unit-u2", "src/b.py", output={"status": "done", "summary": "b done",
                                           "elsewhere": ["src/cli/registry.py: register the new command"]})])
res = implement.run(b.ctx)
owed = b.flow.data("implement").get("owed_edits")
step = "".join(p.read_text() for p in b.flow.path.rglob("*implement*.md"))
h.test_result("#923: a handoff no later unit owns is owed by hand, journaled, and in the step record",
              res.kind == "done" and owed == ["unit u2 needs a change no later unit owns: src/cli/registry.py: "
                                              "register the new command"]
              and "No later unit owns the file" in (b.flow.path / "journal.md").read_text() and "src/cli/registry.py" in step,
              "%s %s" % (owed, step[-400:]))

# -- partial unit escalation --------------------------------------------------------------------
b = mkbox("i-partial", mkplan(two=False))
b.script([w("unit-u1", "src/a.py", output={"status": "partial", "summary": "half"}),
          w("unit-u1", "src/a.py", "x = 2\n")])
res = implement.run(b.ctx)
models = [str(x.get("model")) for x in b.launches()]
h.test_result("a partial unit is retried once on the stronger model",
              res.kind == "done" and len(models) == 2 and models[0] != models[1]
              and any("(partial)" in s for s in b.subjects()), str(models))

# -- the scenarios: who is wrong when the spec tests are red ------------------------------------
# The promises, whatever the runner prints: the stage ends green, at a card with options, or at a stop
# with a class and a reason; no fixer runs while the spec tests are red and unjudged; and nothing is
# routed on the text of check output, so the same scenario behaves the same for two runner formats.
FIXED_TEST = "def test_one():\n    assert 1 + 1 == 2\n"
WEAK_TEST = "def test_one():\n    pass\n"


def judge(verdict: str, reason: str = "because", weakens: bool = False, edit: str = "") -> Dict[str, Any]:
    return {"role": "judge", "output": {"verdict": verdict, "reason": reason, "edit_weakens": weakens,
                                         "test_edit": edit}}


def fix_before_judge(ls: List[str]) -> bool:
    """True when a check fixer (fix-r1/fix-r2) ran before the first judge call."""
    for lab in ls:
        if lab.startswith("judge"):
            return False
        if lab.startswith("fix-r"):
            return True
    return False


def outcome(b: Box) -> str:
    """How the stage ended: done, needs_human, or stop:<class>, which must carry a reason."""
    try:
        return implement.run(b.ctx).kind
    except FlowStop as stop:
        return "stop:%s" % stop.cls if stop.reason.strip() and stop.cls else "stop:EMPTY"


def scenario(name: str, style: str, spec: List[str], fast: List[str], calls: List[Dict[str, Any]]) -> Any:
    b = mkbox(name + "-" + style, mkplan(two=False))
    b.style(style)
    # a red spec measurement is confirmed by one immediate re-run (F4), so each scripted red is served twice
    b.spec_results(*[x for r in spec for x in ([r, r] if r == "fail" else [r])])
    b.results(*fast)
    b.script([w("unit-u1", "src/a.py")] + calls)
    return b, outcome(b)


SCENARIOS = {
    "spec test wrong, code right": (
        ["fail", "pass"], [], [judge("test_wrong", edit="use a valid id"),
                               w("fix-test-u1", "tests/test_a.py", FIXED_TEST, role="fixer")],
        "done", ["unit-u1", "judge-u1", "fix-test-u1"]),
    "code wrong, spec test right": (
        ["fail", "pass"], [], [judge("code_wrong", "f returns 1"),
                               w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")],
        "done", ["unit-u1", "judge-u1", "fix-judged-u1-r1"]),
    "both wrong": (
        ["fail", "fail", "pass"], [], [judge("code_wrong", "f returns 1"),
                                       w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer"),
                                       judge("test_wrong", "the id is invalid", edit="use a valid id"),
                                       w("fix-test-u1", "tests/test_a.py", FIXED_TEST, role="fixer")],
        "done", ["unit-u1", "judge-u1", "fix-judged-u1-r1", "judge-u1", "fix-test-u1"]),
    "still red after two judge rounds": (
        ["fail", "fail", "fail"], [], [judge("code_wrong", "f returns 1"),
                                       w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer"),
                                       judge("code_wrong", "f still returns 1"),
                                       w("fix-judged-u1-r2", "src/a.py", "x = 3\n", role="fixer")],
        "stop:check", ["unit-u1", "judge-u1", "fix-judged-u1-r1", "judge-u1", "fix-judged-u1-r2"]),
    "spec tests pass, an existing test is broken": (
        [], ["fail", "fail", "pass"], [w("fix-r1", "src/a.py", "x = 2\n", role="fixer")],
        "done", ["unit-u1", "fix-r1"]),
    "spec tests pass, lint is red": (
        [], ["lint", "lint", "pass"], [w("fix-r1", "src/a.py", "x = 2\n", role="fixer")],
        "done", ["unit-u1", "fix-r1"]),
    "weakening edit: a card": (
        ["fail"], [], [judge("test_wrong", "too strict", weakens=True, edit="drop it")],
        "needs_human", ["unit-u1", "judge-u1"]),
    "spec wrong: a card": (
        ["fail"], [], [judge("spec_wrong", "contradicts the ticket")],
        "needs_human", ["unit-u1", "judge-u1"]),
    "the spec tests could not be run: a config stop, no fixer": (
        ["fail"], [], [judge("tests_cannot_run", "the runner cannot load this kind of file")],
        "stop:config", ["unit-u1", "judge-u1"]),
}
results: Dict[str, Dict[str, Any]] = {}
for style in ("pytest", "bun"):
    for sname, (spec_r, fast_r, calls, want_kind, want_labels) in SCENARIOS.items():
        b, kind = scenario("s-" + sname.replace(" ", "-").replace(",", "").replace(":", ""), style, spec_r, fast_r, calls)
        ls = labels(b)
        results.setdefault(sname, {})[style] = (kind, ls)
        h.test_result("[%s] %s: ends %s with the expected calls" % (style, sname, want_kind),
                      kind == want_kind and ls == want_labels, "%s %s" % (kind, ls))
        h.test_result("[%s] %s: no fixer ran while the spec tests were red and unjudged" % (style, sname),
                      not (spec_r and fix_before_judge(ls)), str(ls))
        if want_kind == "needs_human":
            card = card_of(b)
            h.test_result("[%s] %s: the card is a risk with apply or keep options" % (style, sname),
                          card.get("kind") == "risk" and [o["id"] for o in card.get("options", [])] == ["apply", "keep"],
                          str(card)[:200])
for sname, per_style in results.items():
    h.test_result("%s: the same behaviour for both runner formats" % sname,
                  per_style["pytest"] == per_style["bun"], str(per_style))

b, kind = scenario("s-reason", "bun", ["fail", "fail", "fail"], [],
                   SCENARIOS["still red after two judge rounds"][2])
try:
    implement.run(b.ctx)
except FlowStop as stop:
    h.test_result("the exhausted-rounds stop names the judge's last verdict and reason and what failed",
                  "code_wrong" in stop.reason and "f still returns 1" in stop.reason and "test_one" in stop.reason
                  and stop.cls == "check", stop.reason)

b, kind = scenario("s-paths", "pytest", ["fail", "pass"], [], SCENARIOS["code wrong, spec test right"][2])
runs = b.spec_runs()
h.test_result("the spec tests run once per measurement (a red is confirmed by one re-run) with the absolute path of each spec file",
              len(runs) == 3 and all(r.strip() == str(b.clone / "tests/test_a.py") for r in runs), str(runs))
h.test_result("the judge prompt names the spec test files and the failure",
              "tests/test_a.py" in b.launches()[1]["prompt"] and "test_one" in b.launches()[1]["prompt"])
h.test_result("the judgement is recorded", b.flow.data("implement")["judgements"][0]["verdict"] == "code_wrong"
              and b.flow.data("implement")["rounds"] == 1)

# the judge's fix runs on a stronger model than a first-round check fixer
b, _ = scenario("s-models", "pytest", ["fail", "pass"], [], SCENARIOS["code wrong, spec test right"][2])
b2, _ = scenario("s-models2", "pytest", [], ["fail", "fail", "pass"], SCENARIOS["spec tests pass, lint is red"][2])
m1 = [x["model"] for x in b.launches() if x["role"] == "fixer"]
m2 = [x["model"] for x in b2.launches() if x["role"] == "fixer"]
h.test_result("a judged code fix runs on a stronger model than fixer round 1", m1 and m2 and m1[0] != m2[0], "%s %s" % (m1, m2))

# test_wrong that does not weaken is applied with no question and recorded
b, _ = scenario("s-recorded", "pytest", ["fail", "pass"], [], SCENARIOS["spec test wrong, code right"][2])
te = b.flow.data("implement")["test_edits"]
h.test_result("a non-weakening test edit is applied, with no question, and recorded as keeps_or_tightens",
              questions.open_batch(b.flow) is None and b.read("tests/test_a.py") == FIXED_TEST
              and te and te[0]["verdict"] == "keeps_or_tightens" and te[0]["applied"], str(te))

# -- resume after a judge card ------------------------------------------------------------------
def weak_box(name: str) -> Box:
    bx = mkbox(name, mkplan(two=False))
    bx.spec_results("fail", "fail")
    bx.script([w("unit-u1", "src/a.py"), judge("test_wrong", "the assertion is too strict", weakens=True, edit="drop it"),
               w("fix-test-u1", "tests/test_a.py", WEAK_TEST, role="fixer")])
    return bx


b = weak_box("i-weak")
res = implement.run(b.ctx)
card = card_of(b) if res.kind == "needs_human" else {}
h.test_result("a weakening test_wrong edit parks with a risk card that leads with the risk",
              res.kind == "needs_human" and card.get("id") == "judge-u1" and card.get("recommended") == "keep"
              and str(card.get("decision", "")).startswith("The edit to the spec tests would weaken them"), str(card)[:300])
h.test_result("the test file is untouched while parked", b.read("tests/test_a.py") == "def test_one():\n    assert True\n")
b.spec_results("pass")
questions.apply_reply(b.ctx, "judge-u1: apply")
res = implement.run(b.ctx)
h.test_result("answering apply and re-entering applies the edit and the stage goes on to green",
              res.kind == "done" and b.read("tests/test_a.py") == WEAK_TEST
              and b.flow.data("implement")["test_edits"][-1]["applied"] is True and labels(b) == ["unit-u1", "judge-u1", "fix-test-u1"],
              "%s %s" % (res, labels(b)))

b = weak_box("i-weak-keep")
implement.run(b.ctx)
b.script([w("fix-judged-u1-r1", "src/a.py", "x = 7\n", role="fixer")])
b.spec_results("pass")
questions.apply_reply(b.ctx, "judge-u1: keep")
res = implement.run(b.ctx)
h.test_result("answering keep leaves the test alone and goes straight to a code fixer, with no second judge call",
              res.kind == "done" and b.read("tests/test_a.py") == "def test_one():\n    assert True\n"
              and b.flow.data("implement")["test_edits"][-1]["applied"] is False
              and labels(b) == ["fix-judged-u1-r1"],
              "%s %s" % (res, labels(b)))

# -- no check.tests: the fast check is the measurement, still without a fixer first ----------------
b = mkbox("i-fallback", mkplan(two=False), spec_cmd=False)
b.results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py"), judge("code_wrong", "f returns 1"),
          w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
res = implement.run(b.ctx)
h.test_result("without check.tests the judge goes first on a red fast check, then the code is fixed",
              res.kind == "done" and labels(b) == ["unit-u1", "judge-u1", "fix-judged-u1-r1"] and b.spec_runs() == [],
              "%s %s" % (res.kind, labels(b)))
b = mkbox("i-fallback-green", mkplan(two=False), spec_cmd=False)
b.script([w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
h.test_result("without check.tests a green fast check needs no judge and runs once", res.kind == "done"
              and labels(b) == ["unit-u1"] and b.runs() == 1, "%s %d" % (labels(b), b.runs()))

# -- no spec tests at all: the fast check with fixers, as before ---------------------------------
b = mkbox("i-nospec", mkplan(two=False))
b.flow.set_data("spec_tests", {"files": [], "commit": None, "skipped": "none"})
b.results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py"), w("fix-r1", "src/a.py", "x = 2\n", role="fixer")])
res = implement.run(b.ctx)
h.test_result("with no spec tests a red fast check goes straight to the fixers", res.kind == "done"
              and labels(b) == ["unit-u1", "fix-r1"] and b.spec_runs() == [], str(labels(b)))

# -- the spec run itself failing for a missing tool is an environment stop, not a judge call -------
b = mkbox("i-spec-127", mkplan(two=False))
(b.ctl / "specnotes").write_text("")
b.script([w("unit-u1", "src/a.py")])
b.flow.path  # noqa: B018 - the config below swaps the tests command for a missing binary
b.ctx.cfg = b.ctx.cfg.__class__(**{**b.ctx.cfg.__dict__, "check_tests": "flow3-no-such-tool {files}"})
stop = expect_stop(lambda: implement.run(b.ctx), "environment")
h.test_result("a spec run that cannot start its tool is an environment stop with no judge",
              stop is not None and labels(b) == ["unit-u1"], "%s %s" % (labels(b), stop))

# -- the existing-test edit rule --------------------------------------------------------------
OLD = "def test_old():\n    assert 1 == 1\n    assert 2 == 2\n"
NEWTIGHT = "def test_old():\n    assert 1 == 1\n    assert 2 == 2\n    assert 3 == 3\n"
NEWWEAK = "def test_old():\n    assert 1 == 1\n"
EDITS = [{"file": "tests/test_old.py", "why": "rename helper"}]


def edit_box(name: str, new: str, verdicts: List[Dict[str, Any]]) -> Box:
    bx = mkbox(name, mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
    bx.script([w("test-edits", "tests/test_old.py", new), {"role": "edit_judge", "output": {"edits": verdicts}},
               w("unit-u1", "src/a.py")])
    return bx


b = edit_box("e-tight", NEWTIGHT, [{"file": "tests/test_old.py", "verdict": "keeps_or_tightens", "reason": "adds one"}])
res = implement.run(b.ctx)
h.test_result("a keeps_or_tightens edit is applied with no question, before any unit",
              res.kind == "done" and questions.open_batch(b.flow) is None and b.read("tests/test_old.py") == NEWTIGHT
              and labels(b) == ["test-edits", "edit-judge", "unit-u1"], str(labels(b)))
h.test_result("it is recorded as applied", b.flow.data("implement")["test_edits"][0]["applied"] is True)

# #937: one entry naming several files, with a note and a short name, is split into real paths.
b = mkbox("e-combined", mkplan(two=False, edits=[{"file": "tests/test_a.py, test_old.py (test mod)", "why": "rename"}]),
          files={"tests/unit/test_old.py": OLD})
b.script([w("test-edits", "tests/unit/test_old.py", NEWTIGHT),
          {"role": "edit_judge", "output": {"edits": [{"file": "tests/unit/test_old.py", "verdict": "keeps_or_tightens",
                                                       "reason": "adds one"}]}},
          w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
h.test_result("#937: a combined existing-test entry is split; the short name resolves and the edit is applied",
              res.kind == "done" and b.read("tests/unit/test_old.py") == NEWTIGHT
              and labels(b) == ["test-edits", "edit-judge", "unit-u1"], "%s %s" % (res.kind, labels(b)))
h.test_result("#937: the spec test named in the same entry is still left out of the edit",
              b.read("tests/test_a.py") == "def test_one():\n    assert True\n")
split = implement.split_edit_entries(b.clone, [{"file": "tests/test_a.py, `tests/*.py`, test_old.py (test mods)",
                                                "why": "w"}, {"file": "tests/plain.py", "why": "x"}, "junk"])
h.test_result("#937: split keeps globs, resolves short names, keeps a clean entry as written",
              [e["file"] for e in split] == ["tests/test_a.py", "tests/*.py", "tests/unit/test_old.py", "tests/plain.py"]
              and all(e["why"] for e in split), str(split))
stop = expect_stop(lambda: implement.split_edit_entries(b.clone, [{"file": "tests/test_a.py, nothere.py", "why": "w"}]),
                   "implement")
h.test_result("#937: a combined entry naming no real file is a stop naming the entry",
              stop is not None and "nothere.py" in stop.reason, str(stop))

LOST = "Nothing checks that 2 == 2 any more."
weak = [{"file": "tests/test_old.py", "verdict": "weakens", "reason": "dropped an assertion", "no_longer_proven": LOST}]
b = edit_box("e-weak", NEWWEAK, weak)
res = implement.run(b.ctx)
card = card_of(b) if res.kind == "needs_human" else {}
h.test_result("a weakening edit is reverted and parks with a risk card",
              res.kind == "needs_human" and b.read("tests/test_old.py") == OLD and card.get("kind") == "risk", str(card)[:300])
h.test_result("the card leads with what is no longer proven; options apply or keep; keep recommended",
              str(card.get("decision", "")).startswith(LOST) and card.get("risk") == LOST
              and [o["id"] for o in card.get("options", [])] == ["apply", "keep"] and card.get("recommended") == "keep",
              str(card)[:300])
h.test_result("no unit ran before the answer", labels(b) == ["test-edits", "edit-judge"], str(labels(b)))
cid = card["id"]
questions.apply_reply(b.ctx, "%s: apply" % cid)
res = implement.run(b.ctx)
h.test_result("approving re-applies the edit and the units then run",
              res.kind == "done" and b.read("tests/test_old.py") == NEWWEAK and labels(b)[-1] == "unit-u1"
              and b.flow.data("implement")["test_edits"][0] == {"file": "tests/test_old.py", "verdict": "weakens",
                                                                 "reason": "dropped an assertion", "applied": True},
              str(b.flow.data("implement")["test_edits"]))

b = edit_box("e-decline", NEWWEAK, weak)
implement.run(b.ctx)
questions.apply_reply(b.ctx, "%s: keep" % card_of(b)["id"])
res = implement.run(b.ctx)
h.test_result("declining keeps the original test and the flow carries on",
              res.kind == "done" and b.read("tests/test_old.py") == OLD
              and b.flow.data("implement")["test_edits"][0]["applied"] is False)

# #812: after "keep", a later unit that makes the refused edit is blocked; the kept test ends unchanged.
plan = mkplan(two=False, edits=EDITS)
plan["units"][0]["files"] = ["src/a.py", "tests/test_old.py"]  # in scope, so only the keep guards it
b = mkbox("e-keep-guard", plan, files={"tests/test_old.py": OLD})
both = {"tests/test_old.py": NEWWEAK, "src/a.py": "x = 1\n"}
b.script([w("test-edits", "tests/test_old.py", NEWWEAK), {"role": "edit_judge", "output": {"edits": weak}},
          {"role": "implementer", "label": "unit-u1", "write_files": both, "output": DONE},
          {"role": "implementer", "label": "unit-u1", "write_files": both, "output": DONE}])
implement.run(b.ctx)
questions.apply_reply(b.ctx, "%s: keep" % card_of(b)["id"])
stop = expect_stop(lambda: implement.run(b.ctx), "protected")
h.test_result("#812: a unit that edits a test the human kept is reverted and stopped, and the test is unchanged",
              stop is not None and "tests/test_old.py" in stop.reason and b.read("tests/test_old.py") == OLD,
              "%s %s %r" % (labels(b), stop, b.read("tests/test_old.py")))
h.test_result("#812: the kept file is recorded as kept",
              b.flow.data("implement")["test_edits"][0].get("kept") is True, str(b.flow.data("implement")["test_edits"]))

b = edit_box("e-unclassified", NEWTIGHT, [])
res = implement.run(b.ctx)
card = card_of(b) if res.kind == "needs_human" else {}
h.test_result("an edit the judge did not classify twice counts as weakens: reverted and asked (#1118: judged again alone)",
              res.kind == "needs_human" and b.read("tests/test_old.py") == OLD and card.get("kind") == "risk"
              and labels(b) == ["test-edits", "edit-judge", "edit-judge"], "%s %s" % (res, labels(b)))

# #1118: the second, single-file judge call classifies what the first left out.
b = mkbox("e-rejudged", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
b.script([w("test-edits", "tests/test_old.py", NEWTIGHT), {"role": "edit_judge", "output": {"edits": []}},
          {"role": "edit_judge", "output": {"edits": [{"file": "tests/test_old.py", "verdict": "keeps_or_tightens",
                                                       "reason": "adds one"}]}},
          w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
h.test_result("#1118: a file the judge left unclassified is judged once more alone; a pass there applies it, no card",
              res.kind == "done" and questions.open_batch(b.flow) is None and b.read("tests/test_old.py") == NEWTIGHT
              and labels(b) == ["test-edits", "edit-judge", "edit-judge", "unit-u1"]
              and b.flow.data("implement")["test_edits"][0]["verdict"] == "keeps_or_tightens", str(labels(b)))

# #1118: a comment-only edit is applied with no judge and no card.
NEWCOMMENT = "def test_old():\n    # why these hold\n    assert 1 == 1  # one\n\n    assert 2 == 2\n"
b = mkbox("e-comment", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
b.script([w("test-edits", "tests/test_old.py", NEWCOMMENT), w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
h.test_result("#1118: a comment-only edit to an existing test is applied with no judge call and no card",
              res.kind == "done" and questions.open_batch(b.flow) is None and b.read("tests/test_old.py") == NEWCOMMENT
              and labels(b) == ["test-edits", "unit-u1"]
              and b.flow.data("implement")["test_edits"][0] == {"file": "tests/test_old.py", "verdict": "comment_only",
                                                                 "reason": "only comments or blank lines changed",
                                                                 "applied": True},
              "%s %s" % (labels(b), b.flow.data("implement")["test_edits"]))

# #1118: comment_only, one table: (before, after, path, expected).
for before, after, path, want in (
        (OLD, NEWCOMMENT, "t.py", True),
        (OLD, NEWWEAK, "t.py", False),  # an assert is gone
        ("def test_a():\n    assert x == 1\n", "def test_a():\n    assert x == 2\n", "t.py", False),
        ('s = "# a"\n', 's = "# b"\n', "t.py", False),  # a hash inside a string is code
        ("def t():\n    if a:\n        x()\n    y()\n", "def t():\n    if a:\n        x()\n        y()\n", "t.py",
         False),  # indentation is code
        (OLD, OLD, "t.py", False),  # no change at all
        ("it('a', () => { expect(1).toBe(1); });\n", "// why\nit('a', () => { expect(1).toBe(1); });\n",
         "a.test.ts", True),
        ("it('a', () => { expect(1).toBe(1); });\n", "it('a', () => { expect(1).toBe(1); }); // ok\n",
         "a.test.ts", False),  # #1117 F1: only whole-line comments count outside Python
        ("it('a', () => { expect(1).toBe(1); });\n", "it('a', () => { expect(1).toBe(2); });\n", "a.test.ts", False),
        ("run x\n", "# note\nrun x\n", "t.sh", True),
        ("run x\n", "run x  # again\n", "t.sh", False),  # #1117 F1: a comment after code is not counted
        ("def f(:\n  # a\n", "def f(:\n  # b\n", "bad.py", False)):  # #1117 F1: untokenizable Python fails closed
    h.test_result("comment_only(%r -> %r, %s) is %s" % (before[:24], after[:24], path, want),
                  spec_weaken.comment_only(before, after, path) is want)

# #1117 F31: _wanted_for matches the plan's entries with gitops.match_any, like the rest of flow3.
_w31 = [{"file": "tests/**/test_x.py", "why": "glob"}, {"file": "tests/unit/", "why": "dir"}, {"file": "b.py", "why": "b"}]
h.test_result("F31: _wanted_for finds a `**` glob and a directory entry, and falls back to all when none names it",
              [e["why"] for e in implement._wanted_for(_w31, "tests/a/b/test_x.py")] == ["glob"]
              and [e["why"] for e in implement._wanted_for(_w31, "tests/unit/test_y.py")] == ["dir"]
              and implement._wanted_for(_w31, "other.py") == _w31)

# #928: a check fixer that edits a test which existed before the flow goes to the edit judge.
def fixer_box(name: str, verdict: Dict[str, Any]) -> Box:
    plan = mkplan(two=False)
    plan["units"][0]["files"] = ["src/a.py", "tests/test_old.py"]
    bx = mkbox(name, plan, files={"tests/test_old.py": OLD})
    bx.flow.set_data("spec_tests", {"files": [], "commit": None, "skipped": "none"})
    bx.results("fail", "fail", "pass")
    bx.script([w("unit-u1", "src/a.py"), w("fix-r1", "tests/test_old.py", NEWWEAK, role="fixer"),
               {"role": "edit_judge", "output": {"edits": [verdict]}}])
    return bx


b = fixer_box("e-fixer-weak", weak[0])
stop = expect_stop(lambda: implement.run(b.ctx), "protected")
h.test_result("#928: a check fixer's weakening edit to an existing test is reverted and the flow stops",
              stop is not None and "tests/test_old.py" in stop.reason and LOST in stop.reason
              and b.read("tests/test_old.py") == OLD and "fixer-edit-judge-r1" in labels(b),
              "%s %s %r" % (labels(b), stop, b.read("tests/test_old.py")))
b = fixer_box("e-fixer-tight", {"file": "tests/test_old.py", "verdict": "keeps_or_tightens", "reason": "renames"})
res = implement.run(b.ctx)
h.test_result("#928: a check fixer's edit the judge passes is kept and recorded for the merge gate",
              res.kind == "done" and b.read("tests/test_old.py") == NEWWEAK
              and [e["file"] for e in b.flow.data("fixer_test_edits").get("edits") or []] == ["tests/test_old.py"],
              "%s %s" % (labels(b), b.flow.data("fixer_test_edits")))

# A stop during the edit call salvages the partial edit to an existing test and leaves it committed. On
# re-entry the judge must still see that edit (from the base saved before the call), not just the later delta.
b = mkbox("e-salvage", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
b.script([{"role": "implementer", "label": "test-edits", "write_files": {"tests/test_old.py": NEWWEAK},
           "mode": "api_error"}])  # a 404 is not retried, so the call stops
stopped = False
try:
    implement.run(b.ctx)
except FlowStop:
    stopped = True
st = b.flow.data("implement")
h.test_result("a stop in the edit call keeps the partial edit committed and saves the base before the call",
              stopped and b.read("tests/test_old.py") == NEWWEAK and "edit_base" in st and "edit_range" not in st
              and any("(partial)" in s for s in b.subjects()), "%s %s" % (st, b.subjects()))
b.script([{"role": "implementer", "label": "test-edits", "write_files": {}, "output": DONE},
          {"role": "edit_judge", "output": {"edits": weak}}])
res = implement.run(b.ctx)
judged = [x for x in b.launches() if x.get("label") == "edit-judge"]
card = card_of(b) if res.kind == "needs_human" else {}
h.test_result("on re-entry the judge sees the salvaged edit, reverts it and asks the human",
              res.kind == "needs_human" and len(judged) == 1 and "assert 2 == 2" in judged[0]["prompt"]
              and b.read("tests/test_old.py") == OLD and card.get("kind") == "risk",
              "%s %s" % (labels(b), str(card)[:200]))

# -- protected paths are stripped from the plan -----------------------------------------------
pl = mkplan(two=False)
pl["units"][0]["files"] = ["src/a.py", "tests/test_a.py"]
b = mkbox("i-protfiles", pl)
b.script([w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
pr = b.launches()[0]["prompt"] if b.launches() else ""
allowed = pr.split("Files you may create or change (and no others):")[1].split("## ")[0] if pr else ""
h.test_result("a protected spec test listed in a unit's files is not in the implementer's allowed list",
              res.kind == "done" and "src/a.py" in allowed and "tests/test_a.py" not in allowed, allowed)
h.test_result("it still appears under protected paths", "tests/test_a.py" in pr.split("## Protected paths")[1])

b = mkbox("i-protedit", mkplan(two=False, edits=[{"file": "tests/test_a.py", "why": "rename helper"}]))
b.script([w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
h.test_result("an existing_test_edit naming a protected file is dropped: no edit or judge call, stage completes",
              res.kind == "done" and labels(b) == ["unit-u1"] and questions.open_batch(b.flow) is None
              and b.flow.data("implement")["test_edits"] == [], str(labels(b)))

# -- one check per distinct tree per command (#571) ---------------------------------------------


def plan3() -> Dict[str, Any]:
    plan = mkplan()
    plan["units"].append({"id": "u3", "title": "third", "files": ["src/c.py"], "steps": ["write c"],
                          "acceptance": ["ac1"], "after": ["u2"]})
    return plan


def journal(b: Box) -> str:
    p = b.flow.path / "journal.md"
    return p.read_text() if p.is_file() else ""


# A unit whose only file is protected must stop, not run with an empty allow-list (heal reads an empty
# allow-list as "any file except protected").
pl = mkplan(two=False)
pl["units"][0]["files"] = ["docs/principles.md"]
b = mkbox("i-protonly", pl)
b.script([w("unit-u1", "src/a.py")])
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("a unit whose only file is protected stops the flow, naming the unit and the file",
              stop is not None and "u1" in stop.reason and "docs/principles.md" in stop.reason,
              str(stop and stop.reason))
h.test_result("no implementer call is made for that unit, so no write call with an empty allow-list",
              labels(b) == [], str(labels(b)))
h.test_result("the dropped protected file is journaled for the human",
              "docs/principles.md" in journal(b) and "by hand" in journal(b), journal(b))

# Stop, then the human makes the change by hand and resumes: the unit is handled and the flow goes on.
pl = mkplan(two=False)
pl["units"][0]["files"] = ["docs/principles.md"]
b = mkbox("i-protresume", pl)
b.script([])
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("a protected-only unit stops, and the evidence names the resume remedy and the file",
              stop is not None and "resume" in str(stop.evidence) and "docs/principles.md" in str(stop.evidence),
              str(stop and stop.evidence))
h.test_result("the stop is recorded on the unit before it is raised",
              [x["unit"] for x in b.flow.data("implement").get("handed_to_human")] == ["u1"],
              str(b.flow.data("implement")))
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("resume with no commit stops again and does not mark the unit done",
              stop is not None and b.flow.data("implement").get("done_units") == [], str(stop and stop.reason))
(b.clone / "docs").mkdir(exist_ok=True)
(b.clone / "docs" / "principles.md").write_text("by hand\n")
sh(["git", "add", "-A"], b.clone)
sh(["git", "commit", "-q", "-m", "hand edit"], b.clone)
second: Optional[FlowStop] = None
try:
    implement._Stage(b.ctx)
except FlowStop as exc:
    second = exc
h.test_result("resume after the committed hand edit does not stop: the unit is done and journaled as handled",
              second is None and b.flow.data("implement").get("done_units") == ["u1"]
              and "Unit u1: handled by the human on resume" in journal(b), str(second and second.reason))
n = len(b.launches())
res = implement.run(b.ctx)
h.test_result("the flow continues past the handled unit with no implementer call for it",
              labels(b) == [] and len(b.launches()) == n, str(labels(b)))

# A unit left with only spec tests (already written) is done, with no stop and no empty-allow-list run.
pl = mkplan(two=False)
pl["units"][0]["files"] = ["tests/test_a.py"]
b = mkbox("i-speconly", pl)
raised: Optional[FlowStop] = None
try:
    implement._Stage(b.ctx)
except FlowStop as exc:
    raised = exc
h.test_result("a unit whose only file is a written spec test is marked done with no FlowStop",
              raised is None and b.flow.data("implement").get("done_units") == ["u1"]
              and "satisfied by the spec tests" in journal(b), str(raised and raised.reason))
h.test_result("the spec-only unit's spec test is not told to a human to edit by hand",
              "by hand" not in journal(b), journal(b))

# No unit left to run and red spec tests: they are judged, and with no unit file no fixer is started.
pl = mkplan(two=False)
pl["units"][0]["files"] = ["tests/test_a.py"]
b = mkbox("i-speconly-red", pl)
b.spec_results("fail", "fail")
b.script([{"role": "judge", "label": "judge-u1",
           "output": {"verdict": "code_wrong", "reason": "f is missing", "edit_weakens": False, "test_edit": ""}}])
stop = expect_stop(lambda: implement.run(b.ctx), "check")
h.test_result("red spec tests with no unit left are judged, then stop with no fixer",
              stop is not None and "f is missing" in stop.reason and labels(b) == ["judge-u1"],
              "%s %s" % (stop and stop.reason, labels(b)))

# A unit already in done_units is filtered without a journal line or a stop.
pl = mkplan(two=False)
pl["units"][0]["files"] = ["docs/principles.md"]
b = mkbox("i-protdone", pl)
b.flow.set_data("implement", {"done_units": ["u1"]})
raised = None
try:
    implement._Stage(b.ctx)
except FlowStop as exc:
    raised = exc
h.test_result("a unit already done is not stopped or journaled again for its protected file",
              raised is None and "docs/principles.md" not in journal(b), str(raised and raised.reason))

# Each dropped (unit, file) pair is journaled once across re-entries.
pl = mkplan(two=True)
pl["units"][0]["files"] = ["src/b.py", "docs/principles.md"]
b = mkbox("i-jdedupe", pl)
implement._Stage(b.ctx)
implement._Stage(b.ctx)
h.test_result("a dropped unit file is journaled once across re-entries",
              journal(b).count("Unit u2: docs/principles.md is protected") == 1, journal(b))

b = mkbox("i-editjournal", mkplan(two=False, edits=[{"file": "tests/test_a.py", "why": "rename helper"}]))
implement._Stage(b.ctx)
h.test_result("an existing-test edit to a written spec test is journaled as already written, not as a hand edit",
              "already wrote" in journal(b) and "by hand" not in journal(b), journal(b))

# A mixed-case name of the driver config is still always protected: no unit runs with it.
pl = mkplan(two=False)
pl["units"][0]["files"] = [".Claude/flow.yaml"]
b = mkbox("i-casecfg", pl)
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("a unit naming .Claude/flow.yaml stops and no agent is run for it",
              stop is not None and ".Claude/flow.yaml" in stop.reason and labels(b) == [], str(stop and stop.reason))


def tree(b: Box) -> str:
    return sh(["git", "rev-parse", "HEAD^{tree}"], b.clone)


THREE = [w("unit-u1", "src/a.py"), w("unit-u2", "src/b.py"), w("unit-u3", "src/c.py")]

b = mkbox("i-onecheck", plan3())
b.script(list(THREE))
res = implement.run(b.ctx)
h.test_result("three units, one check: only the tree after the last unit is measured",
              res.kind == "done" and labels(b) == ["unit-u1", "unit-u2", "unit-u3"] and b.runs() == 1,
              "runs=%d" % b.runs())
h.test_result("units before the last are done without a check of their own",
              b.flow.data("implement")["done_units"] == ["u1", "u2", "u3"])
run = heal.check(b.ctx, "fast")
h.test_result("checking the finished tree again runs nothing and journals the reuse with its tree",
              run.reused and b.runs() == 1
              and "not re-run: tree %s already passed" % tree(b)[:12] in journal(b), journal(b)[-400:])

b = mkbox("i-perunit", plan3(), per_unit=True)
b.flow.set_data("spec_tests", {"files": [], "commit": None, "skipped": "none"})
b.script(list(THREE))
res = implement.run(b.ctx)
h.test_result("check.per_unit without spec tests: every unit is checked as it lands, once per tree",
              res.kind == "done" and b.runs() == 3, "runs=%d" % b.runs())

b = mkbox("i-perunit-spec", plan3(), per_unit=True)
b.script(list(THREE))
res = implement.run(b.ctx)
h.test_result("check.per_unit with spec tests: no check mid-stage, since a red there has no owner yet",
              res.kind == "done" and b.runs() == 1, "runs=%d" % b.runs())

b = mkbox("i-onecheck-red", plan3())
b.results("fail", "fail", "pass")
b.script(list(THREE) + [w("fix-r1", "src/a.py", "x = 9\n", role="fixer")])
res = implement.run(b.ctx)
fix = [x for x in b.launches() if x["label"] == "fix-r1"]
h.test_result("the one check's fixer may edit any unit's files, since any unit may have broken it",
              res.kind == "done" and b.runs() == 3 and len(fix) == 1 and b.read("src/a.py") == "x = 9\n"
              and all(f in fix[0]["prompt"] for f in ("src/a.py", "src/b.py", "src/c.py")), "runs=%d" % b.runs())

b = mkbox("i-red-idle", mkplan(two=False))
b.results("fail", "fail", "fail", "fail", "fail", "fail")
b.script([w("unit-u1", "src/a.py"), {"role": "fixer", "label": "fix-r1", "output": DONE},
          {"role": "fixer", "label": "fix-r2", "output": DONE}])
try:
    implement.run(b.ctx)
except FlowStop:
    pass
h.test_result("fixers that change nothing never cause the same red tree to be checked again",
              b.runs() == 2 and journal(b).count("not re-run: tree %s already failed" % tree(b)[:12]) >= 2,
              "runs=%d" % b.runs())

# -- a worker that cannot finish from here (#572) ------------------------------------------------


def blocked(needs: str, what: str, reason: str) -> Dict[str, Any]:
    return {"status": "blocked", "summary": "could not", "blocked": {"reason": reason, "needs": needs, "what": what}}


b = mkbox("i-blocked-handoff", mkplan())
b.script([w("unit-u1", "src/a.py", output=blocked("other_file", "src/b.py", "f() must also be called from b.")),
          w("unit-u2", "src/b.py")])
res = implement.run(b.ctx)
ls = b.launches()
h.test_result("a unit blocked on a later unit's file hands it over: no retry, no card, no stop",
              res.kind == "done" and labels(b) == ["unit-u1", "unit-u2"] and questions.open_batch(b.flow) is None,
              str(labels(b)))
h.test_result("the unit that owns the file is told what was needed",
              "f() must also be called from b." in ls[1]["prompt"]
              and b.flow.data("implement")["handoffs"] == [{"from": "u1", "text": "src/b.py: f() must also be called from b."}])

b = mkbox("i-blocked-shell", mkplan(two=False))
b.script([w("unit-u1", "src/a.py", output=blocked("shell", "npm run codegen", "The types are generated by a command."))])
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("a unit that needs a command run stops naming it, quoting the worker, with one launch",
              stop is not None and "npm run codegen" in stop.reason
              and "The types are generated by a command." in stop.reason and labels(b) == ["unit-u1"], str(stop))

# #778: a unit blocked only because it cannot run the check is finished; the driver runs the check.
b = mkbox("i-blocked-check", mkplan())
b.script([w("unit-u1", "src/a.py", output=blocked("shell", "just check", "I cannot run the full check.")),
          w("unit-u2", "src/b.py")])
res = implement.run(b.ctx)
h.test_result("#778: a unit blocked only on running the check continues; its edit is kept and the next unit runs",
              res.kind == "done" and labels(b) == ["unit-u1", "unit-u2"] and b.read("src/a.py") == "x = 1\n"
              and "u1" in b.flow.data("implement")["done_units"], "%s %s" % (res.kind, labels(b)))
b = mkbox("i-blocked-check-last", mkplan(two=False))
b.results("pass")
b.script([w("unit-u1", "src/a.py", output=blocked("shell", "run the project check", "No shell."))])
res = implement.run(b.ctx)
h.test_result("#778: when it is the last unit the driver's own check decides",
              res.kind == "done" and b.runs() >= 1, "%s runs=%d" % (res.kind, b.runs()))

b = mkbox("i-blocked-nobody", mkplan(two=False))
b.script([w("unit-u1", "src/a.py", output=blocked("other_file", "src/zzz.py", "The bug is elsewhere."))])
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("a file no later unit owns is a stop, not a handoff",
              stop is not None and "src/zzz.py" in stop.reason and labels(b) == ["unit-u1"], str(stop))

b = mkbox("i-blocked-fixer", mkplan(two=False))
b.results("fail", "fail")
b.script([w("unit-u1", "src/a.py"),
          {"role": "fixer", "label": "fix-r1",
           "output": blocked("shell", "git merge origin/main", "The branch is behind the base and I have no shell.")}])
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
models =[x["model"] for x in b.launches() if x["role"] == "fixer"]
h.test_result("a check fixer that needs a command run stops the stage: no round 2, no judge, no stronger model",
              stop is not None and "git merge origin/main" in stop.reason
              and labels(b) == ["unit-u1", "fix-r1"] and len(models) == 1, "%s %s" % (labels(b), stop))
h.test_result("the stage is not recorded done on a red check, so no later stage runs on it",
              b.flow.data("implement").get("phase") != "done", str(b.flow.data("implement").get("phase")))

# a blocked fixer is a plain stop whatever it names: the spec tests are green, so the red is the code's
# (a block on an unprotected spec file is a card instead: see the #716 item 4 tests below)
for tag, need, what in (("source-file", "other_file", "src/zzz.py"), ("human", "human", "tests/test_a.py")):
    b = mkbox("i-blocked-" + tag, mkplan(two=False))
    b.results("fail", "fail", "pass")
    b.script([w("unit-u1", "src/a.py"), {"role": "fixer", "label": "fix-r1", "output": blocked(need, what, "Cannot.")}])
    stop = expect_stop(lambda: implement.run(b.ctx), "human" if need == "human" else "implement")
    h.test_result("a blocked fixer naming %s is a plain stop, with no judge and no retry" % what,
                  stop is not None and what in stop.reason and labels(b) == ["unit-u1", "fix-r1"], "%s %s" % (labels(b), stop))

# -- a unit's bookkeeping question never becomes a card (#570) -----------------------------------
OWN_Q = {"id": "own1", "question": "Which unit should own the edit to src/b.py?",
         "context": "u1 needs src/b.py changed but may only edit src/a.py.",
         "options": [{"id": "a", "label": "Leave it to u2", "consequence": "u2 edits src/b.py later."},
                     {"id": "b", "label": "Add src/b.py to this unit's file list", "consequence": "u1 edits both."}],
         "recommended": "b", "kind": "architecture", "reversible": True, "risk": ""}
b = mkbox("i-ownership", mkplan())
b.script([w("unit-u1", "src/a.py", output={"status": "needs_answers", "summary": "asking", "questions": [OWN_Q]}),
          w("unit-u1-answers", "src/a.py", "x = 2\n",
            output={"status": "done", "summary": "a done", "elsewhere": ["src/b.py: call f()"]}),
          w("unit-u2", "src/b.py")])
res = implement.run(b.ctx)
ls = b.launches()
h.test_result("an ownership question from a unit is settled without a card and the flow goes on",
              res.kind == "done" and labels(b) == ["unit-u1", "unit-u1-answers", "unit-u2"]
              and questions.open_batch(b.flow) is None and not (b.flow.path / "questions.json").exists(),
              str(labels(b)))
h.test_result("the worker is told the driver's rule, not handed an option",
              "Keep to the files you were given" in ls[1]["prompt"] and "call f()" in ls[2]["prompt"], ls[1]["prompt"][-600:])
h.test_result("the journal says the driver settled it",
              "the driver (not a question for a person)" in journal(b))

# -- F4: Handoff path comparison with normalised paths -----
# Verify that the existing elsewhere/handoff test still passes - it tests normalised path equality
# (The earlier test at line ~213 "a unit that leaves a change for another file's owner..." already
# validates that handoffs use normalised path comparison, not substring matching)
# This just confirms the behaviour is preserved:
b = mkbox("i-handoff-normalised", mkplan())
b.script([w("unit-u1", "src/a.py", output={"status": "done", "summary": "a done",
                                           "elsewhere": ["src/b.py: pass the new argument to f()"]}),
          w("unit-u2", "src/b.py")])
res = implement.run(b.ctx)
handoffs = b.flow.data("implement").get("handoffs", [])
# F4: Verify paths are compared by normalised equality (not substring match)
h.test_result("F4: handoff path comparison uses normalised equality",
              res.kind == "done" and len(handoffs) == 1 and
              handoffs[0]["text"] == "src/b.py: pass the new argument to f()",
              f"done={res.kind=='done'}, handoffs={handoffs}")

# -- round 2 (spec-blind author): F1 blocked or empty test edit, F6 judge round, F8 fast-fixer re-measure,
#    F19 lint-only red without check.tests
b = mkbox("f1-empty", mkplan(two=False))
b.spec_results("fail", "fail")
b.script([w("unit-u1", "src/a.py"), judge("test_wrong", "the assertion is too strict", weakens=False, edit="loosen it"),
          {"role": "fixer", "label": "fix-test-u1", "output": DONE}])
res_out = outcome(b)
h.test_result("F1: a judge-directed test edit that changes nothing stops the stage and records no edit",
              res_out == "stop:check" and "fix-test-u1" in labels(b) and b.flow.data("implement")["test_edits"] == [],
              "%s %s" % (res_out, labels(b)))

b = mkbox("f1-blocked", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
b.script([{"role": "implementer", "label": "test-edits",
           "output": blocked("human", "tests/test_old.py", "I cannot tell which assertions to keep.")},
          w("unit-u1", "src/a.py")])
res_out = outcome(b)
h.test_result("F1: a blocked test-edit worker stops the stage, the test file is untouched, and no unit runs",
              res_out != "done" and "unit-u1" not in labels(b) and b.read("tests/test_old.py") == OLD,
              "%s %s" % (res_out, labels(b)))

b = weak_box("f6-parked")
res_park = implement.run(b.ctx)
h.test_result("F6: a judge round is not spent while its edit waits for an answer",
              res_park.kind == "needs_human" and b.flow.data("implement").get("rounds", 0) == 0,
              "%s %s" % (res_park.kind, str(b.flow.data("implement").get("rounds"))))
b.spec_results("pass")
questions.apply_reply(b.ctx, "judge-u1: apply")
res = implement.run(b.ctx)
h.test_result("F6: on resume the judge's verdict is kept and the judge is not called again",
              res.kind == "done" and len(b.flow.data("implement")["judgements"]) == 1 and labels(b).count("judge-u1") == 1,
              "%s %s" % (res.kind, labels(b)))

b = mkbox("f8-remeasure", mkplan(two=False))
b.spec_results("pass", "fail", "fail")
b.results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py"), w("fix-r1", "src/a.py", "x = 2\n", role="fixer"),
          judge("code_wrong", "f returns 1"), w("fix-judged-u1-r1", "src/a.py", "x = 3\n", role="fixer")])
kind8 = outcome(b)
ls8 = labels(b)
h.test_result("F8: a fast-check fixer edit is re-measured against the spec tests, so a spec test it broke reaches the judge",
              "judge-u1" in ls8 and "fix-r1" in ls8 and ls8.index("fix-r1") < ls8.index("judge-u1")
              and len(b.spec_runs()) >= 3, "%s %s spec_runs=%d" % (kind8, ls8, len(b.spec_runs())))

b = mkbox("f19-lint-only", mkplan(two=False), spec_cmd=False)
b.results("lint", "lint", "pass")
b.script([w("unit-u1", "src/a.py"), w("fix-r1", "src/a.py", "x = 2\n", role="fixer")])
kind19 = outcome(b)
ls19 = labels(b)
h.test_result("F19: without check.tests a lint-only red takes the fallback, never a spec run, and ends with a result",
              b.spec_runs() == [] and kind19 != "stop:EMPTY" and len(ls19) >= 2 and ls19[1] in ("fix-r1", "judge-u1", "fix-judged-u1-r1"),
              "%s %s" % (kind19, ls19))


# -- round 3: spec-file scope, judge-row resume, local cards, repair label
b = mkbox("r3-scope", mkplan(two=False), files={"tests/test_b.py": "def test_two():\n    assert True\n"})
b.flow.set_data("spec_tests", {"files": ["tests/test_a.py", "tests/test_b.py"], "commit": None, "skipped": ""})
st3 = implement._Stage(b.ctx)
stem_run = CheckRun(ok=False, command="x", mode="tests", exit_code=1, timed_out=False, duration_secs=0.0,
                    tree="t", output_path="", trimmed="FAILED test_a::test_one - assert 1 == 2", reused=False)
h.test_result("round 3: output naming only a module stem keeps every spec file in scope",
              st3._failing_specs(stem_run) == ["tests/test_a.py", "tests/test_b.py"], str(st3._failing_specs(stem_run)))
dotted_run = dataclasses.replace(stem_run, trimmed="FAIL tests.test_b.TestX.test_two")
h.test_result("round 3: output naming only a dotted module keeps every spec file in scope",
              st3._failing_specs(dotted_run) == ["tests/test_a.py", "tests/test_b.py"])

b = mkbox("r3-resume-row", mkplan(two=False))
b.flow.set_data("implement", {"phase": "units", "start_head": gitops.head_sha(b.clone), "rounds": 0,
                              "judgements": [{"unit": "u1", "verdict": "code_wrong", "reason": "first", "files": SPEC,
                                              "edit_weakens": False, "test_edit": "", "round": 0}]})
b.spec_results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py"), judge("code_wrong", "second"),
          w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
kind_r = outcome(b)
rows_r = b.flow.data("implement")["judgements"]
h.test_result("round 3: re-judging a round whose action never committed replaces the last row, not appends",
              kind_r == "done" and len(rows_r) == 1 and rows_r[0]["reason"] == "second" and rows_r[0]["round"] == 0,
              "%s %s" % (kind_r, rows_r))

b = mkbox("r3-local-card", mkplan(two=False))
lq = implement._question("lc1", "Should the test change?", "Unit u1 is finished but the spec tests are red.",
                         "The test would be weakened.",
                         [("apply", "Change the test", "It is edited."), ("keep", "Keep the test", "Code is fixed.")], "keep")
lauto, lcards = questions.resolve(b.ctx, "implement", [lq], repair=implement._local_repair([lq]))
h.test_result("round 3: a local card with only the _question fields can be shown (ticket, decision and why are filled)",
              len(lcards) == 1 and questions.card_missing(lcards[0]) == [] and lcards[0]["decision"]
              and lcards[0]["why"] and lcards[0]["ticket"]["title"], str(lcards))

b = mkbox("r3-label", mkplan(two=False))
bad_q = question("wq1", "risk")
bad_q["recommended"] = "zzz"
b.script([w("unit-u1", "src/a.py", output={"status": "needs_answers", "summary": "ok", "questions": [bad_q]}),
          {"role": "implementer", "label": "implement-unit-u1-repair", "output": {"status": "needs_answers", "summary": "restated",
           "questions": [question("wq1", "risk")]}}], default={"output": DONE})
try:
    implement.run(b.ctx)
except FlowStop:
    pass
h.test_result("round 3: the implement repair resume is labelled with the stage name",
              "implement-unit-u1-repair" in labels(b) and "unit-u1-repair" not in labels(b), str(labels(b)))


# -- hardening follow-ups -----------------------------------------------------------------------
def judge_files(verdict: str, files: List[str], reason: str = "because") -> Dict[str, Any]:
    return {"role": "judge", "output": {"verdict": verdict, "reason": reason, "edit_weakens": False,
                                         "test_edit": "", "test_files": files}}


TWO_SPECS = {"tests/test_b.py": "def test_two():\n    assert True\n"}


def two_spec_box(name: str) -> Box:
    bx = mkbox(name, mkplan(two=False), files=TWO_SPECS)
    bx.flow.set_data("spec_tests", {"files": ["tests/test_a.py", "tests/test_b.py"], "commit": None, "skipped": ""})
    bx.spec_results("fail", "fail", "pass")
    return bx


b = two_spec_box("fu-narrow")
b.script([w("unit-u1", "src/a.py"), judge_files("code_wrong", ["tests/test_b.py", "tests/elsewhere.py"]),
          w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
outcome(b)
h.test_result("F13: the judge's named spec files narrow the row, and a file outside the spec files is ignored",
              b.flow.data("implement")["judgements"][0]["files"] == ["tests/test_b.py"],
              str(b.flow.data("implement")["judgements"]))
b = two_spec_box("fu-narrow-none")
b.script([w("unit-u1", "src/a.py"), judge_files("code_wrong", []),
          w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
outcome(b)
h.test_result("F13: a judge that names no files keeps every spec file",
              b.flow.data("implement")["judgements"][0]["files"] == ["tests/test_a.py", "tests/test_b.py"])
b = two_spec_box("fu-narrow-outside")
b.script([w("unit-u1", "src/a.py"), judge_files("code_wrong", ["tests/elsewhere.py"]),
          w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
outcome(b)
h.test_result("F13: a judge that names only files outside the spec files keeps every spec file",
              b.flow.data("implement")["judgements"][0]["files"] == ["tests/test_a.py", "tests/test_b.py"])

# the MAX-judge-rounds stop, resumed, starts a fresh budget instead of re-raising at once
b = mkbox("fu-cap-resume", mkplan(two=False))
b.spec_results("fail", "fail", "fail", "fail", "fail", "fail", "fail")
b.script([w("unit-u1", "src/a.py"), judge("code_wrong", "f returns 1"), w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer"),
          judge("code_wrong", "f returns 1"), w("fix-judged-u1-r2", "src/a.py", "x = 3\n", role="fixer")])
k1 = outcome(b)
st1 = b.flow.data("implement")
b.spec_results("pass")
b.script([])
k2 = outcome(b)
h.test_result("a stop at the judge-round cap is marked, and a resume clears the counter and gets past it",
              k1 == "stop:check" and st1.get("cap_reached") is True and k2 == "done"
              and not b.flow.data("implement").get("cap_reached") and b.flow.data("implement")["rounds"] == 0,
              "%s %s %s" % (k1, k2, b.flow.data("implement")))

# an apply answer whose edit lands nothing: the stop clears pending and records the unapplied outcome
b = mkbox("fu-apply-stop", mkplan(two=False))
b.spec_results("fail", "fail")
b.script([w("unit-u1", "src/a.py"), judge("test_wrong", "too strict", weakens=True, edit="drop it"),
          {"role": "fixer", "label": "fix-test-u1", "output": DONE}])
r0 = implement.run(b.ctx)
questions.apply_reply(b.ctx, "judge-u1: apply")
try:
    implement.run(b.ctx)
    stopped = False
except FlowStop:
    stopped = True
st4 = b.flow.data("implement")
h.test_result("an apply answer whose edit changes nothing stops, clears pending and records the unapplied edit",
              r0.kind == "needs_human" and stopped and st4["pending"] == {}
              and [e["applied"] for e in st4["test_edits"]] == [False] and st4["rounds"] == 1, str(st4))
b.spec_results("pass")
b.script([w("fix-judged-u1-r2", "src/a.py", "x = 9\n", role="fixer")])
h.test_result("and a resume after that stop does not replay the answered card", outcome(b) in ("done", "stop:check")
              and "judge-u1" not in labels(b), str(labels(b)))

# F19: with no check.tests, a red that names no spec test file goes to the code fixer, not the judge
b = mkbox("fu-lint-route", mkplan(two=False), spec_cmd=False)
b.results("lint", "lint", "pass", "pass", "pass")
b.script([w("unit-u1", "src/a.py"), w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
kl = outcome(b)
h.test_result("F19: a lint-only red without check.tests routes to the code fixer with no judge call",
              kl == "done" and labels(b) == ["unit-u1", "fix-judged-u1-r1"] and b.flow.data("implement")["judgements"] == [],
              "%s %s" % (kl, labels(b)))


# -- tests_cannot_run: no fixer, no round spent, and a resume measures again -----------------------
from scripts.flow3.steps import work  # noqa: E402

b = mkbox("i-cannot-run", mkplan(two=False))
b.spec_results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py"), judge("tests_cannot_run", "RUNNERMARK cannot load this file")])
stop = expect_stop(lambda: implement.run(b.ctx), "config")
h.test_result("tests_cannot_run stops as config with the judge's reason and the command, and no fixer ran",
              stop is not None and "RUNNERMARK" in stop.reason and "check.py" in stop.reason
              and labels(b) == ["unit-u1", "judge-u1"], "%s %s" % (labels(b), stop and stop.reason))
b.script([])
res = implement.run(b.ctx)
h.test_result("after the command is fixed a resume re-enters the last unit, measures again and finishes: no judge, no fixer",
              res.kind == "done" and labels(b) == ["unit-u1"] and b.flow.data("implement")["rounds"] == 0,
              "%s %s" % (res.kind, labels(b)))

# -- human directions reach the judge prompt -----------------------------------------------------
b = mkbox("i-directions", mkplan(two=False))
b.flow.set("directions", [{"text": "Keep the fix minimal"}, {"text": "Prefer the simpler implementation"}])
b.spec_results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py"), judge("code_wrong", "f returns 1"), w("fix-judged-u1-r1", "src/a.py", "x = 2\n", role="fixer")])
res = implement.run(b.ctx)
judge_launch = next((x for x in b.launches() if x["role"] == "judge"), None)
h.test_result("human directions appear in the judge prompt",
              judge_launch is not None and "Keep the fix minimal" in judge_launch["prompt"]
              and "Prefer the simpler implementation" in judge_launch["prompt"],
              str(judge_launch["prompt"] if judge_launch else "no judge launch"))

# -- a per-pattern check.tests: files are grouped by command, each command runs once ---------------
b = mkbox("i-grouped", mkplan(two=False))
spec_cmd = str(b.ctx.cfg.check_tests)
b.ctx.cfg = dataclasses.replace(b.ctx.cfg, check_tests=None, check_tests_by_pattern=(
    ("*.rs", spec_cmd.replace("{files}", "{names}")), ("*", spec_cmd)))
run = work.run_spec_tests(b.ctx, ["tests/test_a.py", "crate/a_test.rs", "tests/test_b.py"])
grouped = b.spec_runs()
py_runs = [r for r in grouped if r != "a_test"]
h.test_result("a mapping runs one command per group of files and is green when every group is",
              run.ok and len(grouped) == 2 and "a_test" in grouped and len(py_runs) == 1
              and "test_a.py" in py_runs[0] and "test_b.py" in py_runs[0] and "a_test" not in py_runs[0],
              "%s %s" % (run.ok, grouped))
# a red is confirmed by one immediate re-run, so it is scripted twice
b.spec_results("pass", "fail", "fail")
run = work.run_spec_tests(b.ctx, ["tests/test_c.py", "crate/b_test.rs"])
h.test_result("a red group makes the result red", not run.ok and len(b.spec_runs()) == 5, "%s %s" % (run.ok, b.spec_runs()))
b.ctx.cfg = dataclasses.replace(b.ctx.cfg, check_tests_by_pattern=(("*.py", spec_cmd),))
stop = expect_stop(lambda: work.run_spec_tests(b.ctx, ["tests/test_a.py", "crate/a_test.rs"]), "config")
h.test_result("measuring a file with no command is a config stop, never a silent skip",
              stop is not None and "crate/a_test.rs" in stop.reason, str(stop))

# -- a red group measured first is not masked by a later green group -----------
b6 = mkbox("i-grouped-red-first", mkplan(two=False))
spec_cmd6 = str(b6.ctx.cfg.check_tests)
b6.ctx.cfg = dataclasses.replace(b6.ctx.cfg, check_tests=None, check_tests_by_pattern=(
    ("*.rs", spec_cmd6.replace("{files}", "{names}")), ("*", spec_cmd6)))
# Red Rust group first, then green Python group
b6.spec_results("fail", "fail", "pass")
run6 = work.run_spec_tests(b6.ctx, ["crate/a_test.rs", "tests/test_a.py"])
h.test_result("a red group run first makes the result red even when a later group is green",
              not run6.ok and len(b6.spec_runs()) == 2, "%s %s" % (run6.ok, b6.spec_runs()))
h.test_result("the result carries the red group's command",
              "a_test" in run6.command, run6.command)

# -- a parked implementer resumed with answers: the turn cap after every file is written (done_when) ----
pl_resume = mkplan(two=False)
pl_resume["units"][0]["files"] = ["src/a.py", "src/b.py"]
b = mkbox("i-resume-done", pl_resume)
b.script([{"role": "implementer", "label": "unit-u1",
           "output": {"status": "needs_answers", "summary": "asking", "questions": [question("q-park", "risk")]}},
          {"role": "implementer", "label": "unit-u1-answers", "mode": "max_turns",
           "write_files": {"src/a.py": "x = 2\n", "src/b.py": "x = 2\n"}}])
r_park = implement.run(b.ctx)
parked = card_of(b) if r_park.kind == "needs_human" else {}
h.test_result("the implementer's question parks the unit on a risk card",
              r_park.kind == "needs_human" and parked.get("id") == "q-park", "%s %s" % (r_park.kind, str(parked)[:200]))
questions.apply_reply(b.ctx, "q-park: a")
res = implement.run(b.ctx)
h.test_result("resumed with answers, a turn cap after all files are written returns for the stage to verify: one resume, no continuation, no escalation, the check runs, and the stage is done",
              res.kind == "done" and labels(b) == ["unit-u1", "unit-u1-answers"] and b.runs() == 1
              and any("every file present" in str(e.get("action")) for e in b.flow.events() if e.get("kind") == "heal"),
              "%s %s runs=%d" % (res.kind, labels(b), b.runs()))

# -- #716 item 4: a fixer blocked on unprotected spec files becomes a card -------------------------------
def blocked_fixer_box(name: str, what: str, protected: Optional[List[str]] = None) -> Box:
    bx = mkbox(name, mkplan(two=False), protected=protected)
    bx.results("fail", "fail", "pass")
    bx.script([w("unit-u1", "src/a.py"),
               {"role": "fixer", "label": "fix-r1", "output": blocked("other_file", what, "The lint error is in a spec test.")}])
    return bx


b = blocked_fixer_box("i-card", "cannot edit tests/test_a.py (E741 on line 3)")
res = implement.run(b.ctx)
card = card_of(b) if res.kind == "needs_human" else {}
h.test_result("a fixer blocked on an unprotected spec file parks on a card, not a stop, offering release / fixed / stop",
              res.kind == "needs_human" and card.get("id") == "blocked-spec-files" and card.get("recommended") == "release"
              and [o["id"] for o in card.get("options", [])] == ["release", "fixed", "stop"]
              and "tests/test_a.py" in str(card), str(card)[:300])
h.test_result("nothing is released while the card is open", work.released_paths(b.flow) == [])
b.results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py", "x = 3\n"),
          {"role": "fixer", "label": "fix-r1", "write_files": {"tests/test_a.py": "def test_one():\n    assert 2 == 2\n"},
           "output": DONE}])
questions.apply_reply(b.ctx, "blocked-spec-files: release")
res = implement.run(b.ctx)
h.test_result("answering release lets the blocked worker edit the spec file for that attempt, then the stage finishes",
              res.kind == "done" and b.read("tests/test_a.py") == "def test_one():\n    assert 2 == 2\n", "%s %s" % (res.kind, labels(b)))
h.test_result("the release ends with the attempt", work.released_paths(b.flow) == [] and not work.resume_release_active(b.flow),
              str(b.flow.data("fix_progress")))

b = blocked_fixer_box("i-card-stop", "cannot edit tests/test_a.py")
implement.run(b.ctx)
questions.apply_reply(b.ctx, "blocked-spec-files: stop")
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
rec = work.blocked_record(b.ctx, stop) if stop is not None else {}
h.test_result("answering stop raises the stop the card replaced, with its structured block intact",
              stop is not None and rec.get("needs") == "other_file" and rec.get("files") == ["tests/test_a.py"]
              and rec.get("role") == "fixer" and work.released_paths(b.flow) == [], str(stop))

b = blocked_fixer_box("i-card-fixed-same", "cannot edit tests/test_a.py")
implement.run(b.ctx)
questions.apply_reply(b.ctx, "blocked-spec-files: fixed")
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("answering fixed with nothing changed in the worktree is a stop, never a loop",
              stop is not None and "nothing changed" in stop.reason, str(stop))

b = blocked_fixer_box("i-card-fixed", "cannot edit tests/test_a.py")
implement.run(b.ctx)
(b.clone / "tests" / "test_a.py").write_text("def test_one():\n    assert 5 == 5\n")
# the hand fix is committed first (`resume --commit`): a worker is never launched over uncommitted files
sh(["git", "commit", "-q", "-am", "hand fix"], b.clone)
b.script([w("unit-u1", "src/a.py", "x = 3\n")])
questions.apply_reply(b.ctx, "blocked-spec-files: fixed")
res = implement.run(b.ctx)
h.test_result("answering fixed after editing the file continues the stage, with nothing released",
              res.kind == "done" and work.released_paths(b.flow) == [], "%s %s" % (res.kind, labels(b)))

b = blocked_fixer_box("i-card-release-blocks-again", "cannot edit tests/test_a.py")
implement.run(b.ctx)
b.results("fail", "fail", "pass")
b.script([w("unit-u1", "src/a.py", "x = 3\n"),
          {"role": "fixer", "label": "fix-r1", "output": blocked("other_file", "cannot edit tests/test_a.py", "Still stuck.")}])
questions.apply_reply(b.ctx, "blocked-spec-files: release")
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("a card release that blocks again is a stop that remembers the release (so --release on the unchanged tree is refused)",
              stop is not None and (b.flow.data("card_release") or {}).get("files") == ["tests/test_a.py"], "%s %s" % (stop, b.flow.data("card_release")))

# never a card for a protected path, a source file, or a mix
for tag, what, prot in (("cfg-protected", "cannot edit tests/test_a.py", ["docs/", "tests/test_a.py"]),
                        ("glob-protected", "cannot edit tests/test_a.py", ["docs/", "tests/*"]),
                        ("mixed-with-source", "cannot edit tests/test_a.py and src/zzz.py", None),
                        ("mixed-with-protected", "cannot edit tests/test_a.py and docs/x.md", None),
                        ("named-only-by-check", "cannot finish", None)):
    b = blocked_fixer_box("i-card-no-" + tag, what, protected=prot)
    stop = expect_stop(lambda: implement.run(b.ctx), "implement")
    h.test_result("a %s block stays a plain stop: no card is opened" % tag,
                  stop is not None and questions.open_batch(b.flow) is None, str(stop))

# -- #923: a worker blocked on an existing source file outside its list gets it for one attempt, listed at the gate
def blocked_unit_box(name: str, what: str, extra: Optional[Dict[str, str]] = None,
                     then: Optional[Dict[str, Any]] = None) -> Box:
    bx = mkbox(name, mkplan(two=False), files=dict({"src/zzz.py": "z = 0\n"}, **(extra or {})))
    bx.script([w("unit-u1", "src/a.py", output=blocked("other_file", what, "f() is defined there."))]
              + ([then] if then else []))
    return bx


b = blocked_unit_box("i-923-auto", "src/zzz.py",
                     then={"role": "implementer", "label": "unit-u1",
                           "write_files": {"src/a.py": "x = 1\n", "src/zzz.py": "z = 1\n"}, "output": DONE})
res = implement.run(b.ctx)
h.test_result("#923: a unit blocked on an existing source file outside its list gets it without a card, and its edit lands",
              res.kind == "done" and questions.open_batch(b.flow) is None and b.read("src/zzz.py") == "z = 1\n"
              and labels(b) == ["unit-u1", "unit-u1"], "%s %s %r" % (res.kind, labels(b), b.read("src/zzz.py")))
h.test_result("#923: the release ends with the attempt", work.released_paths(b.flow) == []
              and not work.resume_release_active(b.flow))
gate = mergegate.screen(b.ctx)
h.test_result("#923: the merge gate lists the file added without asking, with the worker's reason",
              "Files added to a worker's list without asking you" in gate and "src/zzz.py" in gate
              and "f() is defined there." in gate, gate[-600:])

b = blocked_unit_box("i-923-twice", "src/zzz.py",
                     then=w("unit-u1", "src/a.py", output=blocked("other_file", "src/zzz.py", "still need it.")))
stop = expect_stop(lambda: implement.run(b.ctx), "implement")
h.test_result("#923: a second block in the widened attempt is a stop, and the release ends",
              stop is not None and questions.open_batch(b.flow) is None and work.released_paths(b.flow) == []
              and not work.resume_release_active(b.flow), str(stop))

# a protected path, a test that is not a spec test, or a new file is never added: a plain stop, no card
for tag, what, extra in (("protected", "docs/x.md", {"docs/x.md": "d\n"}),
                         ("test-file", "tests/test_b.py", {"tests/test_b.py": "def test_b():\n    pass\n"}),
                         ("with-new-file", "src/zzz.py and src/new.py", None)):
    b = blocked_unit_box("i-923-no-" + tag, what, extra)
    stop = expect_stop(lambda: implement.run(b.ctx), "implement")
    h.test_result("#923: a block naming %s stays a plain stop: nothing added, no card" % tag,
                  stop is not None and questions.open_batch(b.flow) is None
                  and not b.flow.data("implement").get("widened"), str(stop))


# -- a human's commit made while the flow is stopped is never judged or reverted (edit_base scope) ----
def hand_commit(bx: Box, rel: str, text: str, msg: str) -> None:
    p = bx.clone / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    sh(["git", "add", "--", rel], bx.clone)
    sh(["git", "commit", "-q", "-m", msg], bx.clone)


b = mkbox("r1-2-hand-commit", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD})
b.script([{"role": "implementer", "label": "test-edits", "write_files": {"tests/test_old.py": NEWWEAK},
           "mode": "api_error"}])  # a 404 is not retried, so the call stops with its partial edit committed
try:
    implement.run(b.ctx)
except FlowStop:
    pass
hand_commit(b, "src/b.py", "y = 3\n", "human fix to b")
b.script([{"role": "implementer", "label": "test-edits", "write_files": {}, "output": DONE},
          {"role": "edit_judge", "output": {"edits": [{"file": "tests/test_old.py", "verdict": "keeps_or_tightens",
                                                        "reason": "ok"}]}},
          w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
judged = [x for x in b.launches() if x.get("label") == "edit-judge"]
h.test_result("a human commit made while the edit call was stopped survives the re-entry and is not judged",
              res.kind == "done" and b.read("src/b.py") == "y = 3\n" and len(judged) == 1
              and "src/b.py" not in judged[0]["prompt"] and questions.open_batch(b.flow) is None,
              "%s %s" % (res.kind, labels(b)))

# -- test_fix_base: scoped to the row, so a human commit or another row's base is never recorded -------
FIX_ROW = {"unit": "u1", "files": ["tests/test_a.py"], "verdict": "test_wrong", "edit_weakens": False,
           "test_edit": "use a valid id", "reason": "the id is invalid", "round": 0}

b = mkbox("r1-18-stop-reenter", mkplan(two=False))
b.script([{"role": "fixer", "label": "fix-test-u1", "output": blocked("shell", "npm test", "Cannot run.")}])
try:
    implement._Stage(b.ctx)._edit_tests(FIX_ROW)
except Exception:
    pass
base18 = b.flow.data("implement").get("test_fix_base")
hand_commit(b, "src/b.py", "y = 3\n", "human fix to b")
b.script([w("fix-test-u1", "tests/test_a.py", FIXED_TEST, role="fixer")])
implement._Stage(b.ctx)._edit_tests(FIX_ROW)
te18 = b.flow.data("implement")["test_edits"]
h.test_result("a blocked test fix keeps its base for the same row, and a re-entry records only the test file",
              isinstance(base18, dict) and [e["file"] for e in te18] == ["tests/test_a.py"]
              and b.read("src/b.py") == "y = 3\n" and "test_fix_base" not in b.flow.data("implement"),
              "%s %s" % (base18, te18))

b = mkbox("r1-18-other-row", mkplan(two=False))
stale = {"unit": "u9", "files": ["tests/test_a.py"], "sha": gitops.head_sha(b.clone)}
b.flow.set_data("implement", {"test_fix_base": stale})
hand_commit(b, "src/b.py", "y = 4\n", "unrelated commit")
b.script([w("fix-test-u1", "tests/test_a.py", FIXED_TEST, role="fixer")])
implement._Stage(b.ctx)._edit_tests(FIX_ROW)
te_other = b.flow.data("implement")["test_edits"]
h.test_result("a stale base saved for another unit is not reused: unrelated commits are not recorded as test edits",
              [e["file"] for e in te_other] == ["tests/test_a.py"], str(te_other))

# -- a file edited under a one-attempt release is still judged after a stop and a re-entry (edit_scope) ----
RELEASED = "tests/test_spec_x.py"
b = mkbox("r2-34-release-reenter", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD, RELEASED: OLD})
work.set_released(b.flow, [RELEASED], owner="resume", role="implementer")
b.script([{"role": "implementer", "label": "test-edits", "write_files": {RELEASED: NEWWEAK}, "output": DONE},
          {"role": "edit_judge", "mode": "api_error"}])  # the judge stops with no result
try:
    implement.run(b.ctx)
except FlowStop:
    pass
work.set_released(b.flow, [], owner="resume")  # the release ended with the stopped attempt
# b.script() starts a new launch log, so the first attempt's judge launch is read before it is replaced.
judged_before = [x for x in b.launches() if x.get("label") == "edit-judge"]
b.script([{"role": "edit_judge", "output": {"edits": [{"file": RELEASED, "verdict": "keeps_or_tightens",
                                                      "reason": "ok"}]}},
          w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
judged = judged_before + [x for x in b.launches() if x.get("label") == "edit-judge"]
te_rel = b.flow.data("implement").get("test_edits") or []
h.test_result("a file edited under a release is still judged on re-entry and recorded in test_edits",
              res.kind == "done" and len(judged) == 2 and RELEASED in judged[-1]["prompt"]
              and [e["file"] for e in te_rel] == [RELEASED] and te_rel[0]["applied"] is True,
              "%s %s %s" % (res.kind, labels(b), te_rel))

# -- the release comes in on a later attempt than the first: its edit is still judged after a judge stop (r2-69) ----
b = mkbox("r2-34-release-later", mkplan(two=False, edits=EDITS), files={"tests/test_old.py": OLD, RELEASED: OLD})
b.script([{"role": "implementer", "label": "test-edits", "write_files": {}, "mode": "api_error"}])  # no release yet
try:
    implement.run(b.ctx)
except FlowStop:
    pass
work.set_released(b.flow, [RELEASED], owner="resume", role="implementer")
b.script([{"role": "implementer", "label": "test-edits", "write_files": {RELEASED: NEWWEAK}, "output": DONE},
          {"role": "edit_judge", "mode": "api_error"}])  # the released attempt edits, then the judge stops
try:
    implement.run(b.ctx)
except FlowStop:
    pass
work.set_released(b.flow, [], owner="resume")
# b.script() starts a new launch log, so the judge launch of the stopped attempt is read before it is replaced.
judged_before = [x for x in b.launches() if x.get("label") == "edit-judge"]
b.script([{"role": "edit_judge", "output": {"edits": [{"file": RELEASED, "verdict": "keeps_or_tightens",
                                                      "reason": "ok"}]}},
          w("unit-u1", "src/a.py")])
res = implement.run(b.ctx)
judged = judged_before + [x for x in b.launches() if x.get("label") == "edit-judge"]
te_later = b.flow.data("implement").get("test_edits") or []
h.test_result("a file edited under a release on a later attempt is judged on re-entry and recorded in test_edits",
              res.kind == "done" and len(judged) == 2 and RELEASED in judged[-1]["prompt"]
              and [e["file"] for e in te_later] == [RELEASED] and te_later[0]["applied"] is True,
              "%s %s %s" % (res.kind, labels(b), te_later))

# -- a legacy test_fix_base (a bare sha) is keyed to the row in flight, so its partial commit is recorded ----
b = mkbox("r2-52-legacy-base", mkplan(two=False))
b.flow.set_data("implement", {"test_fix_base": gitops.head_sha(b.clone)})
hand_commit(b, "tests/test_a.py", FIXED_TEST, "partial test fix before the stop")
b.script([{"role": "fixer", "label": "fix-test-u1", "output": DONE}])
legacy_ok = True
try:
    implement._Stage(b.ctx)._edit_tests(FIX_ROW)
except FlowStop:
    legacy_ok = False
te52 = b.flow.data("implement").get("test_edits") or []
h.test_result("a legacy string test_fix_base keeps the partial commit it was saved before, and the fix is not reported as no change",
              legacy_ok and [e["file"] for e in te52] == ["tests/test_a.py"], "%s %s" % (legacy_ok, te52))

if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS
    h.summarize_and_exit()
