#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/spec_tests.py at the question-round cap: the test author's open questions are
kept, the stop is resumable and names them, and a resume asks them as cards before the author runs again.
No real model is called: FLOW3_CLAUDE_BIN is tests/flow3_fake_claude.py, scripted per scenario.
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

from scripts.flow3 import context, gitops, heal, questions, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import spec_tests  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)  # restored before the summary
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
_REAL_MAX = spec_tests.MAX_QUESTION_ROUNDS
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
        self.flow.set_data("worktree", {"base_sha": gitops.head_sha(self.clone)})
        self.flow.set_data("plan", {"phase": "done", "plan": plan})
        self.ctx = context.build(self.flow)
        self._log = self.ctl / "log-none.jsonl"

    def script(self, calls: List[Dict[str, Any]]) -> None:
        _counter["n"] += 1
        path = self.ctl / ("script%d.json" % _counter["n"])
        path.write_text(json.dumps({"calls": calls}))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(path)
        self._log = self.ctl / ("log%d.jsonl" % _counter["n"])
        os.environ["FLOW3_FAKE_LOG"] = str(self._log)
        limit = HOME / "limit.json"
        if limit.exists():
            limit.unlink()

    def launches(self) -> List[Dict[str, Any]]:
        """The step's own model calls; reading a typed answer (`reply_triage`) is not one of them."""
        if not self._log.exists():
            return []
        rows = [json.loads(x) for x in self._log.read_text().splitlines() if x.strip()]
        return [r for r in rows if r["role"] != "reply_triage"]


def question(qid: str, text: str) -> Dict[str, Any]:
    return {"id": qid, "question": text, "context": "Naming a helper in src/a.py.",
            "options": [{"id": "a", "label": "Name A", "consequence": "Uses A."},
                        {"id": "b", "label": "Name B", "consequence": "Uses B."}],
            "recommended": "a", "kind": "risk", "reversible": True,
            "risk": "Picking wrong renames a public helper."}


def asks(qid: str, text: str, session: str) -> Dict[str, Any]:
    return {"role": "test_author", "session_id": session,
            "output": {"status": "needs_answers", "summary": "unclear", "questions": [question(qid, text)]}}


def open_ids(b: Box) -> List[str]:
    batch = questions.open_batch(b.flow)
    if batch is None:
        return []
    return [str(c["id"]) for c in batch["cards"] if c.get("status") == "open"]


def run_stop(b: Box) -> Optional[FlowStop]:
    try:
        spec_tests.run(b.ctx)
    except FlowStop as exc:
        return exc
    return None


h = Harness("flow3 spec tests question cap")
DONE = {"status": "done", "summary": "wrote the tests"}
PLAN: Dict[str, Any] = {
    "goal": "make doubling work", "non_goals": [],
    "acceptance_criteria": [{"id": "ac1", "text": "it doubles"}],
    "units": [{"id": "u1", "title": "write f", "files": ["src/a.py"], "steps": ["write f"], "acceptance": ["ac1"]}],
    "interfaces": [{"name": "f", "signature": "def f(x: int) -> int", "file": "src/a.py"}],
    "test_spec": [{"id": "t1", "behaviour": "f doubles its input", "test_file": "tests/test_a.py"}],
    "untestable_reason": "", "existing_test_edits": [],
}
TEST_BODY = "from src.a import f\n\n\ndef test_one():\n    assert f(2) == 4\n"

try:
    # Round 1 parks on q0; the answer brings round 2's q1, past a cap of 1.
    spec_tests.MAX_QUESTION_ROUNDS = 1
    b = Box("cap", PLAN)
    b.script([asks("t-q0", "Which name first?", "author-1"),
              asks("t-q1", "Which  name\nfor the helper?", "author-2")])
    res = spec_tests.run(b.ctx)
    h.test_result("round 1 under the cap parks on a card", res.kind == "needs_human" and open_ids(b) == ["t-q0"],
                  str(open_ids(b)))
    questions.apply_reply(b.ctx, "t-q0: a")
    stop = run_stop(b)
    data = b.flow.data("spec_tests")
    capped_launches = len(b.launches())
    h.test_result("past the cap the stop is resumable, class implement, and names the open question by id and text",
                  stop is not None and stop.resumable and stop.cls == "implement"
                  and "Still open: t-q1 (Which name for the helper?)" in stop.reason,
                  str(stop and stop.reason))
    h.test_result("the stop says how many rounds were answered", stop is not None
                  and stop.tried == ["answered 1 rounds of questions"], str(stop and stop.tried))
    h.test_result("the held question, its file and the author's session are saved as phase capped",
                  data.get("phase") == "capped" and data.get("file") == "tests/test_a.py"
                  and data.get("session") == "author-2"
                  and [q.get("id") for q in data.get("questions") or []] == ["t-q1"], str(data))
    h.test_result("no card is open for the held question at the stop", open_ids(b) == [], str(open_ids(b)))

    # A resume asks the held question first, with no author call.
    spec_tests.MAX_QUESTION_ROUNDS = _REAL_MAX
    b.script([asks("t-q2", "Which module should hold it?", "author-3"),
              {"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY}, "output": DONE}])
    res = spec_tests.run(b.ctx)
    data = b.flow.data("spec_tests")
    h.test_result("a resume parks on a card for the held question", res.kind == "needs_human"
                  and open_ids(b) == ["t-q1"], "%s %s" % (res, open_ids(b)))
    h.test_result("the resume made no author call before the card", b.launches() == [], str(b.launches()))
    h.test_result("the resume waits on the held session and no longer holds the question",
                  data.get("phase") == "waiting" and data.get("session") == "author-2"
                  and "questions" not in data, str(data))

    # A free-text answer, then a fresh question from the author: a new card, not a stop.
    questions.apply_reply(b.ctx, "t-q1: call it double_value, the name the docs already use")
    res = spec_tests.run(b.ctx)
    first = b.launches()[0] if b.launches() else {}
    h.test_result("after the free-text answer the author resumes its session with those words",
                  first.get("resume") == "author-2" and "double_value" in str(first.get("prompt")), str(first)[:400])
    h.test_result("the author's new question becomes a new open card",
                  res.kind == "needs_human" and open_ids(b) == ["t-q2"] and len(b.launches()) == 1,
                  "%s %s %d" % (res, open_ids(b), len(b.launches())))

    questions.apply_reply(b.ctx, "t-q2: a")
    res = spec_tests.run(b.ctx)
    h.test_result("answering the new card lets the author finish", res.kind == "done"
                  and (b.clone / "tests" / "test_a.py").read_text() == TEST_BODY, str(res))

    # With the cap still at 1, the follow-up question after the held one stops again and is itself kept.
    spec_tests.MAX_QUESTION_ROUNDS = 1
    b = Box("recap", PLAN)
    b.script([asks("t-q0", "Which name first?", "s-1"), asks("t-q1", "Which name second?", "s-2")])
    spec_tests.run(b.ctx)
    questions.apply_reply(b.ctx, "t-q0: a")
    run_stop(b)
    b.script([asks("t-q2", "Which name third?", "s-3")])
    spec_tests.run(b.ctx)  # asks the held t-q1
    questions.apply_reply(b.ctx, "t-q1: my own words, name B")
    stop = run_stop(b)
    data = b.flow.data("spec_tests")
    h.test_result("a follow-up past a fresh cap of 1 stops again, naming the new question and keeping it",
                  stop is not None and stop.resumable and "t-q2 (Which name third?)" in stop.reason
                  and "t-q1" not in stop.reason and data.get("phase") == "capped"
                  and [q.get("id") for q in data.get("questions") or []] == ["t-q2"]
                  and data.get("session") == "s-3", "%s %s" % (stop and stop.reason, data))
finally:
    spec_tests.MAX_QUESTION_ROUNDS = _REAL_MAX

h.test_result("the cap is restored", spec_tests.MAX_QUESTION_ROUNDS == _REAL_MAX)

if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS  # type: ignore[assignment]
    h.summarize_and_exit()
