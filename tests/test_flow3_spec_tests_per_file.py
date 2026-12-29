#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/spec_tests.py when the test author works one file at a time: one author
call per spec test file, then a short confirm call, with progress recorded so a re-entry skips finished
files. No real model is called: FLOW3_CLAUDE_BIN is tests/flow3_fake_claude.py, scripted per scenario.

The fake hands out scripted entries in order, so each scenario scripts, per file: the author call, then
its confirm call. A confirm launch is recognised by `--max-turns config.CONFIRM_TURNS`.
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

from scripts.flow3 import config, context, gitops, heal, questions, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
_counter = {"n": 0}


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    """One sandbox: bare origin, clone (also the worktree), and a control dir for the fake claude."""

    def __init__(self, name: str, plan: Dict[str, Any]) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        yml = ["provider: local", "check:", "  fast: 'true'", "  tests: 'true {files}'", "  full: 'true'",
               "  timeout_secs: 60",
               "budget:", "  soft_usd: 15.0", "  hard_usd: 40.0"]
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
        self.flow = FlowDir.create(name, 1, "Ticket " + name, self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        self.base = gitops.head_sha(self.clone)
        self.flow.set_data("worktree", {"base_sha": self.base})
        self.flow.set_data("plan", {"phase": "done", "plan": plan})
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

    def in_head(self, rel: str) -> Optional[str]:
        try:
            return gitops.git(["show", "HEAD:" + rel], self.clone)
        except gitops.GitError:
            return None


def question(qid: str) -> Dict[str, Any]:
    return {"id": qid, "question": "Which name?", "context": "Naming a helper.",
            "options": [{"id": "a", "label": "Name A", "consequence": "Uses A."},
                        {"id": "b", "label": "Name B", "consequence": "Uses B."}],
            "recommended": "a", "kind": "risk", "reversible": True,
            "risk": "Picking wrong renames a public helper."}


from scripts.flow3.steps import spec_tests  # noqa: E402

h = Harness("flow3 spec tests per file")
DONE = {"status": "done", "summary": "wrote the tests"}
NAMES = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "golf", "hotel"]


def path_of(name: str) -> str:
    return "tests/test_%s.py" % name


def mark(name: str) -> str:
    return "BEHAVIOUR-%s-MARK" % name.upper()


def body(name: str, extra: str = "") -> str:
    return "def test_%s():\n    assert True%s\n" % (name, extra)


def plan_of(names: List[str]) -> Dict[str, Any]:
    return {
        "goal": "g", "non_goals": [], "acceptance_criteria": [{"id": "ac1", "text": "it works"}],
        "units": [{"id": "u1", "title": "first", "files": ["src/a.py"], "steps": ["write"], "acceptance": ["ac1"]}],
        "interfaces": [{"name": "f", "signature": "def f(x: int) -> int", "file": "src/a.py"}],
        "test_spec": [{"id": "t%d" % i, "behaviour": "%s works" % mark(n), "test_file": path_of(n)}
                      for i, n in enumerate(names, 1)],
        "untestable_reason": "", "existing_test_edits": []}


def author(name: str, mode: str = "max_turns") -> Dict[str, Any]:
    entry: Dict[str, Any] = {"write_files": {path_of(name): body(name)}}
    if mode == "max_turns":
        entry["mode"] = "max_turns"
    else:
        entry["output"] = DONE
    return entry


CONFIRM: Dict[str, Any] = {"output": DONE}


def arg(line: Dict[str, Any], flag: str) -> Optional[str]:
    argv = line["argv"]
    return argv[argv.index(flag) + 1] if flag in argv else None


def is_confirm(line: Dict[str, Any]) -> bool:
    return arg(line, "--max-turns") == str(config.CONFIRM_TURNS)


# T11 and T12: eight files, every author runs out of turns after writing its file
b = Box("t11", plan_of(NAMES))
calls: List[Dict[str, Any]] = []
for n in NAMES:
    calls += [author(n), CONFIRM]
b.script(calls)
res = spec_tests.run(b.ctx)
lines = b.launches()
authors = [x for x in lines if not is_confirm(x)]
confirms = [x for x in lines if is_confirm(x)]
files = [path_of(n) for n in NAMES]
data = b.flow.data("spec_tests")
h.test_result("T11: the stage is done", res.kind == "done", str(res))
h.test_result("T11: all 8 files are committed", all(b.in_head(f) == body(n).strip() for f, n in zip(files, NAMES)))
h.test_result("T11: the files are recorded in data and protected",
              sorted(data.get("files") or []) == sorted(files)
              and set(files) <= set(str(p) for p in b.flow.get("protected") or []), str(data))
h.test_result("T11: no launch uses a model other than the first's", len(set(x["model"] for x in lines)) == 1)
h.test_result("T11: 8 author launches and 8 confirm launches", len(authors) == 8 and len(confirms) == 8,
              "%d authors, %d confirms" % (len(authors), len(confirms)))
h.test_result("T12: each author prompt carries only its own file's spec row",
              len(authors) == 8 and all(
                  mark(n) in a["prompt"] and all(mark(o) not in a["prompt"] for o in NAMES if o != n)
                  for n, a in zip(NAMES, authors)))

# T13: re-entry after a stop on file 3 of 4
four = NAMES[:4]
b = Box("t13", plan_of(four))
b.script([author("alpha"), CONFIRM, author("bravo"), CONFIRM, {"mode": "max_turns"}, {"mode": "max_turns"}])
stop: Optional[FlowStop] = None
try:
    spec_tests.run(b.ctx)
except FlowStop as exc:
    stop = exc
first_launches = len(b.launches())
h.test_result("T13: the stage stops on file 3 after two launches for it", stop is not None and first_launches == 6,
              "%s %d" % (stop, first_launches))
b.script([author("charlie"), CONFIRM, author("delta"), CONFIRM])
res = spec_tests.run(b.ctx)
prompts = [x["prompt"] for x in b.launches()]
h.test_result("T13: the second run never launches an author for files 1 or 2",
              not any(mark("alpha") in p or mark("bravo") in p for p in prompts), str(len(prompts)))
h.test_result("T13: the stage finishes with all 4 files",
              res.kind == "done" and sorted(b.flow.data("spec_tests").get("files") or []) == sorted(path_of(n) for n in four),
              str(b.flow.data("spec_tests")))

# T14: a crash after the commit but before the progress record: one confirm, no author
b = Box("t14", plan_of(["alpha"]))
b.flow.set_data("spec_tests", {"start_head": b.base, "done": {}})
(b.clone / path_of("alpha")).parent.mkdir(parents=True, exist_ok=True)
(b.clone / path_of("alpha")).write_text(body("alpha"))
sh(["git", "add", "-A"], b.clone)
sh(["git", "commit", "-q", "-m", "flow3 #1: spec tests"], b.clone)
b.script([CONFIRM])
res = spec_tests.run(b.ctx)
lines = b.launches()
h.test_result("T14: exactly one confirm call and no author call",
              res.kind == "done" and len(lines) == 1 and is_confirm(lines[0]), str(len(lines)))

# T15: a question round on file 2 of 3
three = NAMES[:3]
b = Box("t15", plan_of(three))
ask = {"status": "needs_answers", "summary": "unclear", "questions": [question("t-q1")]}
b.script([author("alpha", "done"), {"output": ask, "session_id": "author-2"},
          author("bravo", "done"), author("charlie", "done")])
res = spec_tests.run(b.ctx)
data = b.flow.data("spec_tests")
h.test_result("T15: the stage parks, waiting, on file 2",
              res.kind == "needs_human" and data.get("phase") == "waiting" and data.get("file") == path_of("bravo"),
              str(data))
parked = len(b.launches())
questions.apply_reply(b.ctx, "t-q1: a")
res = spec_tests.run(b.ctx)
after = b.launches()[parked:]
h.test_result("T15: the resume uses session author-2 and file 1 is not launched again",
              len(after) > 0 and after[0]["resume"] == "author-2"
              and not any(mark("alpha") in x["prompt"] for x in after), str(after[:1]))
h.test_result("T15: the stage goes on to file 3 and finishes",
              res.kind == "done" and any(mark("charlie") in x["prompt"] for x in after)
              and b.in_head(path_of("charlie")) is not None, str(res))

# T16: an author that also writes another spec file is reverted
b = Box("t16", plan_of(["alpha", "bravo"]))
stray = {"write_files": {path_of("bravo"): body("bravo"), path_of("alpha"): body("alpha", "  # clobbered")},
         "output": DONE}
b.script([author("alpha", "done"), stray, author("bravo", "done")])
res = spec_tests.run(b.ctx)
h.test_result("T16: the earlier file's content is unchanged and the stage finishes",
              res.kind == "done" and b.in_head(path_of("alpha")) == body("alpha").strip()
              and (b.clone / path_of("alpha")).read_text() == body("alpha"), str(res))

if __name__ == "__main__":
    h.summarize_and_exit()
