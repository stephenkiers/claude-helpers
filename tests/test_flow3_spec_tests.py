#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/spec_tests.py: the spec-blind test author (PLAN.md section 7.3).
No real model is called: FLOW3_CLAUDE_BIN is tests/flow3_fake_claude.py, scripted per scenario.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import copy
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

from scripts.flow3 import context, gitops, heal, questions, runner, voice  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)  # restored before the summary
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
_counter = {"n": 0}


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


CHECK_PY = '''
import sys
d = sys.argv[1]
with open(d + "/runs", "a") as fh:
    fh.write("x\\n")
lines = []
try:
    lines = [x for x in open(d + "/results").read().split("\\n") if x]
except OSError:
    pass
cur = lines.pop(0) if lines else "pass"
open(d + "/results", "w").write("\\n".join(lines) + "\\n")
if cur == "pass":
    sys.exit(0)
print("FAILED tests/test_a.py::test_one - assert 1 == 2")
sys.exit(1)
'''


class Box:
    """One sandbox: bare origin, clone (also the worktree), and a control dir for check and fake claude."""

    def __init__(self, name: str, files: Optional[Dict[str, str]] = None,
                 protected: Optional[List[str]] = None, plan: Optional[Dict[str, Any]] = None) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        check = "python3 %s/check.py %s" % (self.ctl, self.ctl)
        yml = ["provider: local", "check:", "  fast: '%s'" % check, "  full: '%s'" % check,
               "  timeout_secs: 60", "budget:", "  soft_usd: 15.0", "  hard_usd: 40.0"]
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

    def runs(self) -> int:
        p = self.ctl / "runs"
        return len(p.read_text().split()) if p.exists() else 0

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

from scripts.flow3.steps import spec_tests  # noqa: E402

h = Harness("flow3 spec tests")
DONE = {"status": "done", "summary": "wrote the tests"}
PLAN: Dict[str, Any] = {
    "goal": "GOALPROSE make doubling work", "non_goals": ["NONGOAL"],
    "acceptance_criteria": [{"id": "ac1", "text": "ACMARK doubles"}],
    "units": [{"id": "u1", "title": "UNITTITLE", "files": ["src/a.py"], "steps": ["STEPMARK write f"],
               "acceptance": ["ac1"]}],
    "interfaces": [{"name": "f", "signature": "def f(x: int) -> int", "file": "src/a.py"}],
    "test_spec": [{"id": "t1", "behaviour": "f doubles its input", "test_file": "tests/test_a.py"}],
    "untestable_reason": "", "existing_test_edits": [],
}
TEST_BODY = "from src.a import f\n\n\ndef test_one():\n    assert f(2) == 4\n"

# -- the normal path --------------------------------------------------------------------------
b = Box("s-ok", plan=PLAN)
voice.say(b.flow, "DIRMARK keep it small")
b.script([{"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY}, "output": DONE}])
before = gitops.head_sha(b.clone)
res = spec_tests.run(b.ctx)
prompt = b.launches()[0]["prompt"]
h.test_result("the stage is done", res.kind == "done", str(res))
h.test_result("exactly one author call", len(b.launches()) == 1 and b.launches()[0]["role"] == "test_author")
h.test_result("the prompt carries the behaviour, the signature, the check command and the test file",
              "f doubles its input" in prompt and "def f(x: int) -> int" in prompt
              and "check.py" in prompt and "tests/test_a.py" in prompt)
h.test_result("the prompt is spec-blind: no unit, step, goal, criterion or non-goal text",
              all(m not in prompt for m in ("STEPMARK", "UNITTITLE", "GOALPROSE", "ACMARK", "NONGOAL")), prompt[:300])
h.test_result("the human's directions reach the author", "DIRMARK" in prompt)
sha = gitops.head_sha(b.clone)
h.test_result("the tests are committed", sha != before and b.read("tests/test_a.py") == TEST_BODY
              and b.subjects()[0] == "flow3 #1: spec tests", str(b.subjects()))
h.test_result("data.spec_tests records files, commit and no skip",
              b.flow.data("spec_tests") == {"files": ["tests/test_a.py"], "commit": sha, "skipped": "", "untested": [],
                                              "done": {"tests/test_a.py": {"confirmed": True, "summary": "wrote the tests"}}},
              str(b.flow.data("spec_tests")))
h.test_result("the spec tests are recorded as protected", b.flow.get("protected") == ["tests/test_a.py"])
h.test_result("the check is not run", b.runs() == 0)
h.test_result("a step record and a journal entry are written",
              any("spec_tests" in str(p) for p in b.flow.path.rglob("*")) and "Spec tests" in
              "".join(p.read_text() for p in b.flow.path.glob("journal*")))
res = spec_tests.run(b.ctx)
h.test_result("re-entering a finished stage is a no-op", res.kind == "done" and len(b.launches()) == 1)

# -- protected merges with what was there -----------------------------------------------------
b = Box("s-merge", plan=PLAN)
b.flow.set("protected", ["docs/keep.md"])
b.script([{"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY}, "output": DONE}])
spec_tests.run(b.ctx)
h.test_result("the protected list is merged and sorted", b.flow.get("protected") == ["docs/keep.md", "tests/test_a.py"],
              str(b.flow.get("protected")))

# -- an always-protected file is never authored -----------------------------------------------
named = copy.deepcopy(PLAN)
named["test_spec"].append({"id": "t2", "behaviour": "the driver config", "test_file": ".claude/flow.yaml"})
b = Box("s-cfg", plan=named)
config_before = b.read(".claude/flow.yaml")
b.script([{"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY, ".claude/flow.yaml": "x: 1\n"},
           "output": DONE}])
res = spec_tests.run(b.ctx)
h.test_result("a plan naming .claude/flow.yaml as a test file does not author it",
              res.kind == "done" and b.read(".claude/flow.yaml") == config_before
              and ".claude/flow.yaml" not in (b.flow.data("spec_tests").get("files") or []),
              str(b.flow.data("spec_tests")))
h.test_result("the behaviour aimed at the protected file is recorded as left untested",
              any(u.get("question_id") == "t2" and ".claude/flow.yaml" in str(u.get("text"))
                  for u in b.flow.data("spec_tests").get("untested") or []), str(b.flow.data("spec_tests")))

# A protected test file named in a different case is still protected (macOS is case-insensitive).
cased = copy.deepcopy(PLAN)
cased["test_spec"].append({"id": "t3", "behaviour": "the driver config, cased", "test_file": ".Claude/flow.yaml"})
b = Box("s-case", plan=cased)
config_before = b.read(".claude/flow.yaml")
b.script([{"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY}, "output": DONE}])
res = spec_tests.run(b.ctx)
h.test_result("a plan naming .Claude/flow.yaml as a test file does not author it or touch the config",
              res.kind == "done" and b.read(".claude/flow.yaml") == config_before
              and b.flow.data("spec_tests").get("files") == ["tests/test_a.py"]
              and any(u.get("question_id") == "t3" for u in b.flow.data("spec_tests").get("untested") or []),
              str(b.flow.data("spec_tests")))

# A plan whose only test_spec row names a protected file: no author, a stop that names the file.
only = copy.deepcopy(PLAN)
only["test_spec"] = [{"id": "t2", "behaviour": "the driver config", "test_file": ".claude/flow.yaml"}]
b = Box("s-only-protected", plan=only)
b.script([])
stop = None
try:
    spec_tests.run(b.ctx)
except FlowStop as exc:
    stop = exc
h.test_result("a plan whose only test file is protected stops, naming that file, with no author call",
              stop is not None and stop.cls == "implement" and ".claude/flow.yaml" in stop.reason
              and "no spec test file" not in stop.reason and b.launches() == [], str(stop and stop.reason))

# -- untestable --------------------------------------------------------------------------------
untestable = copy.deepcopy(PLAN)
untestable["test_spec"] = []
untestable["untestable_reason"] = "It only changes wording in a doc."
b = Box("s-skip", plan=untestable)
b.script([])
res = spec_tests.run(b.ctx)
h.test_result("an untestable plan is skipped with its reason and no call",
              res.kind == "done" and b.launches() == []
              and b.flow.data("spec_tests") == {"files": [], "commit": None, "skipped": "It only changes wording in a doc.",
                                              "untested": []},
              str(b.flow.data("spec_tests")))
h.test_result("a skipped stage protects nothing", not b.flow.get("protected"))

# -- the author strays -------------------------------------------------------------------------
b = Box("s-stray", plan=PLAN, protected=["docs/"])
b.script([{"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY, "src/a.py": "def f(x):\n    return 2 * x\n",
                                                   "docs/x.md": "x\n"}, "output": DONE},
          {"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY}, "output": DONE}])
res = spec_tests.run(b.ctx)
h.test_result("writing outside the spec's test files is reverted and retried",
              res.kind == "done" and b.read("src/a.py") is None and b.read("docs/x.md") is None
              and b.read("tests/test_a.py") == TEST_BODY and len(b.launches()) == 2)

b = Box("s-stray2", plan=PLAN)
stray = {"tests/test_a.py": TEST_BODY, "src/a.py": "x\n"}
b.script([{"role": "test_author", "write_files": stray, "output": DONE},
          {"role": "test_author", "write_files": stray, "output": DONE}])
stop = expect_stop(lambda: spec_tests.run(b.ctx), "protected")
h.test_result("a second stray write stops protected", stop is not None)

# -- the author writes nothing -----------------------------------------------------------------
b = Box("s-none", plan=PLAN)
b.script([{"role": "test_author", "output": DONE}])
stop = expect_stop(lambda: spec_tests.run(b.ctx), "implement")
h.test_result("an author who writes no test file stops implement", stop is not None and "tests/test_a.py" in stop.reason)

# -- the author asks ---------------------------------------------------------------------------
b = Box("s-ask", plan=PLAN)
ask = {"status": "needs_answers", "summary": "unclear", "questions": [question("t-q1", "risk")]}
b.script([{"role": "test_author", "output": ask, "session_id": "author-1"},
          {"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY}, "output": DONE}])
res = spec_tests.run(b.ctx)
h.test_result("a question for the human parks the stage", res.kind == "needs_human"
              and questions.open_batch(b.flow) is not None and b.flow.data("spec_tests").get("phase") == "waiting")
questions.apply_reply(b.ctx, "t-q1: a")
res = spec_tests.run(b.ctx)
second = b.launches()[1]
h.test_result("on re-entry the author resumes with the answer and finishes",
              res.kind == "done" and second["resume"] == "author-1" and "Name A" in second["prompt"]
              and b.flow.data("spec_tests")["files"] == ["tests/test_a.py"], str(b.flow.data("spec_tests")))

# -- the plan names a test file the base already has ---------------------------------------------
OLD_TEST = "def test_old():\n    assert True\n"
b = Box("s-exists", files={"tests/test_a.py": OLD_TEST}, plan=PLAN)
b.script([{"role": "test_author", "write_files": {"tests/test_a_spec.py": TEST_BODY}, "output": DONE}])
res = spec_tests.run(b.ctx)
prompt = b.launches()[0]["prompt"]
h.test_result("spec tests for an existing test file go in a new sibling file",
              res.kind == "done" and b.flow.data("spec_tests")["files"] == ["tests/test_a_spec.py"]
              and "tests/test_a_spec.py" in prompt, str(b.flow.data("spec_tests")))
h.test_result("the existing test file is untouched and not protected",
              b.read("tests/test_a.py") == OLD_TEST and b.flow.get("protected") == ["tests/test_a_spec.py"])

b = Box("s-exists2", files={"tests/test_a.py": OLD_TEST}, plan=PLAN)
b.script([{"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY}, "output": DONE}],
         default={"output": DONE})
stop = expect_stop(lambda: spec_tests.run(b.ctx), "protected")
h.test_result("an author who edits the existing test file instead is reverted and stopped",
              b.read("tests/test_a.py") == OLD_TEST, str(stop))


# -- the fit check: every spec test file must have a check.tests command -------------------------
def with_tests(bx: Box, pairs: Any, one: Optional[str] = None) -> None:
    bx.ctx.cfg = dataclasses.replace(bx.ctx.cfg, check_tests=one, check_tests_by_pattern=tuple(pairs))


rust = copy.deepcopy(PLAN)
rust["test_spec"] = [{"id": "t1", "behaviour": "f doubles its input", "test_file": "crate/src/doubling_test.rs"},
                     {"id": "t2", "behaviour": "f doubles in the page", "test_file": "web/a.test.ts"}]
RUST_FILES = {"crate/src/doubling_test.rs": "// t\n", "web/a.test.ts": "// t\n"}
b = Box("s-fit-miss", plan=rust)
with_tests(b, [("*.ts", "bun test {files}")])
b.script([])
stop = expect_stop(lambda: spec_tests.run(b.ctx), "config")
h.test_result("a spec test file with no check.tests command stops as config before any model call",
              stop is not None and b.launches() == [] and b.runs() == 0, str(stop))
h.test_result("the stop names the file, its kind and the command that saves the fix",
              stop is not None and "crate/src/doubling_test.rs" in stop.reason and "web/a.test.ts" not in stop.reason
              and "flow3 tests-command '*.rs'" in stop.reason and "{names}" in stop.reason, str(stop and stop.reason))
with_tests(b, [("*.rs", "cargo test -- {names}"), ("*.ts", "bun test {files}")])
b.script([{"role": "test_author", "output": DONE, "write_files": {f: body}} for f, body in RUST_FILES.items()])
res = spec_tests.run(b.ctx)
prompts = [x["prompt"] for x in b.launches()]
h.test_result("once the command is saved the same stage runs, and each file's author call is shown its matching command",
              res.kind == "done" and len(prompts) == 2 and "cargo test -- {names}" in prompts[0]
              and "bun test {files}" in prompts[1], str([x[:400] for x in prompts]))
b = Box("s-fit-one", plan=rust)
with_tests(b, [], one="bun test {files}")
b.script([{"role": "test_author", "output": DONE, "write_files": {f: body}} for f, body in RUST_FILES.items()])
res = spec_tests.run(b.ctx)
h.test_result("the one-command form is taken to run every file, so nothing stops here", res.kind == "done", str(res))

# -- one author call per file: the summary, unconfirmed files, rows without a file, resumed confirms ----
b = Box("s-summary", plan=PLAN)
b.script([{"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY}, "output": DONE}])
spec_tests.run(b.ctx)
journal = "".join(p.read_text() for p in b.flow.path.glob("journal*"))
h.test_result("the author's summary is kept per file and written to the journal",
              b.flow.data("spec_tests")["done"]["tests/test_a.py"].get("summary") == "wrote the tests"
              and "tests/test_a.py: wrote the tests" in journal, journal)

b = Box("s-unconfirmed", plan=PLAN)
b.script([{"role": "test_author", "mode": "max_turns", "write_files": {"tests/test_a.py": TEST_BODY}},
          {"role": "test_author", "mode": "max_turns"}])
res = spec_tests.run(b.ctx)
h.test_result("a confirm call that runs out of turns leaves the file unconfirmed and says so",
              res.kind == "done" and b.flow.data("spec_tests")["done"]["tests/test_a.py"]["confirmed"] is False
              and any(e["kind"] == "spec-tests-unconfirmed" and e.get("files") == ["tests/test_a.py"]
                      for e in b.flow.events()), str(b.flow.data("spec_tests")))

nofile = copy.deepcopy(PLAN)
nofile["test_spec"].append({"id": "t2", "behaviour": "NOFILE-ROW behaves", "test_file": ""})
b = Box("s-nofile", plan=nofile)
b.script([{"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY}, "output": DONE}])
spec_tests.run(b.ctx)
h.test_result("a test spec row with no test file still reaches the author",
              "NOFILE-ROW behaves" in b.launches()[0]["prompt"])

twofile = copy.deepcopy(PLAN)
twofile["test_spec"].append({"id": "t2", "behaviour": "g halves its input", "test_file": "tests/test_b.py"})
twofile["test_spec"].append({"id": "t3", "behaviour": "NOFILE-TWO row behaves", "test_file": ""})
b = Box("s-twofile", plan=twofile)
b.script([{"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY}, "output": DONE},
          {"role": "test_author", "write_files": {"tests/test_b.py": TEST_BODY}, "output": DONE}])
res = spec_tests.run(b.ctx)
two_prompts = [x["prompt"] for x in b.launches()]
h.test_result("a row with no test file reaches the first author only, so it is written once",
              res.kind == "done" and len(two_prompts) == 2 and "NOFILE-TWO row behaves" in two_prompts[0]
              and "NOFILE-TWO row behaves" not in two_prompts[1]
              and "g halves its input" in two_prompts[1] and "g halves its input" not in two_prompts[0],
              str([x[:300] for x in two_prompts]))

# A flow parked under the old single-call layout (no `file` key) resumes its session with the answers.
b = Box("s-legacy", plan=PLAN)
ask = {"status": "needs_answers", "summary": "unclear", "questions": [question("t-q2", "risk")]}
b.script([{"role": "test_author", "output": ask, "session_id": "author-old"},
          {"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY}, "output": DONE}])
spec_tests.run(b.ctx)
legacy = dict(b.flow.data("spec_tests"))
legacy.pop("file", None)  # the shape the previous version saved
b.flow.set_data("spec_tests", legacy)
questions.apply_reply(b.ctx, "t-q2: a")
res = spec_tests.run(b.ctx)
second = b.launches()[1]
h.test_result("legacy parked state: the answers are taken and the session resumed, not relaunched cold",
              res.kind == "done" and second["resume"] == "author-old" and "Name A" in second["prompt"]
              and "phase" not in b.flow.data("spec_tests"), str(b.flow.data("spec_tests")))

# A resumed author call that runs out of turns with its file written goes to the confirm call, not a continuation.
b = Box("s-resume-cap", plan=PLAN)
b.script([{"role": "test_author", "output": ask, "session_id": "author-2"},
          {"role": "test_author", "mode": "max_turns", "write_files": {"tests/test_a.py": TEST_BODY}},
          {"role": "test_author", "output": DONE}])
spec_tests.run(b.ctx)
questions.apply_reply(b.ctx, "t-q2: a")
res = spec_tests.run(b.ctx)
h.test_result("a resumed author that hits its cap with the file written confirms instead of continuing",
              res.kind == "done" and len(b.launches()) == 3 and "ran out of turns" in b.launches()[2]["prompt"],
              str([x["prompt"][-120:] for x in b.launches()]))

# -- api_error resume test: half-written spec test is committed, full re-run on resume ----
# When spec-test authoring is interrupted by an api_error, the half-written spec test should be
# committed as salvage work. On resume, the full author call must be re-run (not resumed from the
# half-written state) to produce the finished spec.
b = Box("s-api-error", plan=PLAN)
b.script([{"role": "test_author", "write_files": {"tests/test_a.py": "# half written\n"}, "mode": "api_error"},
          {"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY}, "output": DONE}])
# First run causes api_error (may stop or retry internally)
try:
    res = spec_tests.run(b.ctx)
    res_kind = res.kind
except FlowStop as stop:
    res_kind = "stopped"
h.test_result("an api_error on the author call causes a stop",
              res_kind == "stopped", "res: %s" % (res_kind,))
h.test_result("the half-written spec test is in HEAD, not only on disk",
              sh(["git", "show", "HEAD:tests/test_a.py"], b.clone) == "# half written",
              sh(["git", "show", "HEAD:tests/test_a.py"], b.clone))
# Resume re-runs the full author call (not the confirm call on the half-written file). The old code treated
# the committed half-written file as finished and launched only the confirm call, whose prompt carries
# CONFIRM_NOTE ("ran out of turns"). Exact prompt equality with the first author call pins that.
FRESH_BODY = "from src.a import f\n\n\ndef test_fresh():\n    assert f(3) == 6\n"
b.script([{"role": "test_author", "write_files": {"tests/test_a.py": FRESH_BODY}, "output": DONE}])
launches_before = len(b.launches())
res = spec_tests.run(b.ctx)
h.test_result("resume after api_error succeeds",
              res.kind == "done", "res: %s" % (res,))
launches_after = len(b.launches())
resumed = b.launches()[launches_before:]
h.test_result("resume launches exactly one call, the full author call again (no resume, not the confirm call)",
              launches_after - launches_before == 1 and resumed[0].get("resume") is None
              and resumed[0]["prompt"] == b.launches()[0]["prompt"]
              and "ran out of turns" not in resumed[0]["prompt"],
              "launches %d->%d, prompt tail: %s" % (launches_before, launches_after,
                                                   resumed[0]["prompt"][-120:] if resumed else ""))
h.test_result("the resumed author's body replaces the half-written file in HEAD",
              sh(["git", "show", "HEAD:tests/test_a.py"], b.clone) == FRESH_BODY.rstrip("\n"),
              sh(["git", "show", "HEAD:tests/test_a.py"], b.clone))

# A non-FlowStop error during authoring (here: the process dies after a half-written file is committed) leaves the
# partial marker, so the next run re-authors the file in full instead of only confirming it.
b = Box("s-crash", plan=PLAN)
_real_write_call = heal.write_call


def _crashing_write_call(ctx: Any, spec: Any, allowed: Any, protected: Any, message: Any, done_when: Any = None) -> Any:
    (b.clone / "tests").mkdir(exist_ok=True)  # the fresh clone has no tests directory yet
    (b.clone / "tests/test_a.py").write_text("# half written\n")
    sh(["git", "add", "-A"], b.clone)
    sh(["git", "commit", "-q", "-m", "half"], b.clone)
    raise RuntimeError("killed mid-call")


heal.write_call = _crashing_write_call  # type: ignore[assignment]
try:
    spec_tests.run(b.ctx)
    crashed = False
except RuntimeError:
    crashed = True
finally:
    heal.write_call = _real_write_call  # type: ignore[assignment]
h.test_result("a non-FlowStop error escapes the stage", crashed)
h.test_result("the partial marker is saved for the file whose call died",
              b.flow.data("spec_tests").get("partial") == "tests/test_a.py", str(b.flow.data("spec_tests")))
b.script([{"role": "test_author", "write_files": {"tests/test_a.py": FRESH_BODY}, "output": DONE}])
res = spec_tests.run(b.ctx)
crash_resume = b.launches()
h.test_result("after the crash the resume re-authors in full, not only the confirm call",
              res.kind == "done" and len(crash_resume) == 1 and "ran out of turns" not in crash_resume[0]["prompt"]
              and crash_resume[0].get("resume") is None
              and sh(["git", "show", "HEAD:tests/test_a.py"], b.clone) == FRESH_BODY.rstrip("\n"),
              str([x["prompt"][-120:] for x in crash_resume]))
h.test_result("the marker is cleared once the file is recorded done", "partial" not in b.flow.data("spec_tests"))

# ---- the test budget: what the author left out is carried into the record, never hidden ----------------------------
from scripts.flow3 import schemas  # noqa: E402
from scripts.flow3.types import CallResult  # noqa: E402
_over = {"status": "partial", "summary": "Wrote t1.", "over_budget_reason": "t2 needs a third sandbox"}
h.test_result("the test author may say what the budget left out, and the record summary carries it",
              schemas.validate(_over, schemas.BY_ROLE["test_author"]) == []
              and spec_tests._summary_of(CallResult(ok=True, role="test_author", model="m", output=_over))
              == "Wrote t1. Over budget: t2 needs a third sandbox")

if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS
    h.summarize_and_exit()
