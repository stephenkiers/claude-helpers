#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/ship.py `_merge_base_in` at the question-round cap: the conflict resolver's open
questions are kept, the stop is resumable and names them, and a resume asks them as cards before the resolver
runs again. Also checks the resolver prompt heal.sync_base builds once the human has answered. A real base
conflict is driven; the local provider and a scripted fake `claude` are used, nothing touches a network.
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
TMP = Path(temp_dir(prefix="flow3-shipcap-")).resolve()
HOME = TMP / "home"
os.environ["FLOW3_HOME"] = str(HOME)
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, gitops, heal, questions, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import ship  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

h = Harness("flow3 ship question cap")
_REAL_SLEEPS = (heal._sleep, runner._sleep)  # restored before the summary
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
_REAL_MAX = ship.MAX_QUESTION_ROUNDS
_n = {"n": 0}
OWN_WORDS = "An answer in the person's own words is the decision. Follow it."
DOUBT = "ask about one again only to doubt an answer in their own words"


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    """A ticket worktree whose README.md conflicts with a newer README.md on origin/main."""

    def __init__(self, name: str) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        yml = ["provider: local", "check:", "  fast: 'true'", "  full: 'true'"]
        self.origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        sh(["git", "init", "--bare", "-q", "-b", "main", str(self.origin)], TMP)
        sh(["git", "clone", "-q", str(self.origin), str(self.clone)], TMP)
        sh(["git", "config", "user.name", "t"], self.clone)
        sh(["git", "config", "user.email", "t@example.invalid"], self.clone)
        (self.clone / ".claude").mkdir()
        (self.clone / ".claude" / "flow.yaml").write_text("\n".join(yml) + "\n")
        (self.clone / "README.md").write_text("hi\n")
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "init"], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        sh(["git", "remote", "set-head", "origin", "main"], self.clone)
        self.flow = FlowDir.create(name, 1, "Add feature X", self.clone)
        self.branch = "flow3/1-add-feature-x"
        self.wt = TMP / (name + "-wt")
        gitops.create_worktree(self.clone, self.wt, self.branch, "origin/main")
        sh(["git", "config", "user.name", "t"], self.wt)
        sh(["git", "config", "user.email", "t@example.invalid"], self.wt)
        self.flow.set("worktree", str(self.wt))
        self.flow.set("branch", self.branch)
        self.flow.set("base", "main")
        self.ctx = context.build(self.flow)
        (self.wt / "README.md").write_text("hello from the branch\n")
        sh(["git", "commit", "-q", "-am", "own work"], self.wt)
        other = TMP / (name + "-other")
        sh(["git", "clone", "-q", str(self.origin), str(other)], TMP)
        sh(["git", "config", "user.name", "o"], other)
        sh(["git", "config", "user.email", "o@example.invalid"], other)
        (other / "README.md").write_text("hello from main\n")
        sh(["git", "commit", "-q", "-am", "upstream work"], other)
        sh(["git", "push", "-q", "origin", "main"], other)
        gitops.fetch(self.wt)
        self._log = self.ctl / "log-none.jsonl"

    def script(self, calls: List[Dict[str, Any]]) -> None:
        _n["n"] += 1
        path = self.ctl / ("script%d.json" % _n["n"])
        path.write_text(json.dumps({"calls": calls}))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(path)
        self._log = self.ctl / ("log%d.jsonl" % _n["n"])
        os.environ["FLOW3_FAKE_LOG"] = str(self._log)

    def launches(self) -> List[Dict[str, Any]]:
        """The step's own model calls; reading a typed answer (`reply_triage`) is not one of them."""
        if not self._log.exists():
            return []
        rows = [json.loads(x) for x in self._log.read_text().splitlines() if x.strip()]
        return [r for r in rows if r["role"] != "reply_triage"]


def question(qid: str, text: str) -> Dict[str, Any]:
    return {"id": qid, "question": text, "context": "README.md changed on both sides.",
            "options": [{"id": "a", "label": "Keep the branch's line", "consequence": "Main's line is lost."},
                        {"id": "b", "label": "Keep main's line", "consequence": "The branch's line is lost."}],
            "recommended": "a", "kind": "risk", "reversible": True,
            "risk": "Picking wrong drops a greeting users see."}


def asks(qid: str, text: str) -> Dict[str, Any]:
    return {"role": "conflict_resolver",
            "output": {"status": "needs_answers", "summary": "the sides disagree", "questions": [question(qid, text)]}}


def open_ids(b: Box) -> List[str]:
    batch = questions.open_batch(b.flow)
    if batch is None:
        return []
    return [str(c["id"]) for c in batch["cards"] if c.get("status") == "open"]


def merge_stop(b: Box) -> Optional[FlowStop]:
    try:
        ship._merge_base_in(b.ctx, "main")
    except FlowStop as exc:
        return exc
    return None


try:
    # Round 1 parks on c-q0; the free-text answer brings round 2's c-q1, past a cap of 1.
    ship.MAX_QUESTION_ROUNDS = 1
    b = Box("cap")
    head = gitops.head_sha(b.wt)
    b.script([asks("c-q0", "Which greeting stays?"), asks("c-q1", "Which  greeting\nwins in the docs?")])
    got = ship._merge_base_in(b.ctx, "main")
    h.test_result("round 1 under the cap parks on a card",
                  got is None and open_ids(b) == ["c-q0"] and b.flow.data("base_ask").get("waiting") is True,
                  "%s %s %s" % (got, open_ids(b), b.flow.data("base_ask")))
    first_prompt = b.launches()[0]["prompt"] if b.launches() else ""
    h.test_result("the first resolver prompt asks to ask, with no decisions block yet",
                  OWN_WORDS in first_prompt and DOUBT not in first_prompt, first_prompt[-600:])

    questions.apply_reply(b.ctx, "c-q0: keep both greetings, branch line first")
    stop = merge_stop(b)
    data = b.flow.data("base_ask")
    second_prompt = b.launches()[1]["prompt"] if len(b.launches()) > 1 else ""
    h.test_result("the resolver prompt with decisions carries the own-words sentence, the doubt rule and the words",
                  OWN_WORDS in second_prompt and DOUBT in second_prompt
                  and "keep both greetings, branch line first" in second_prompt, second_prompt[-900:])
    h.test_result("past the cap the stop is resumable, class conflict, and names the open question by id and text",
                  stop is not None and stop.resumable and stop.cls == "conflict" and "README.md" in stop.reason
                  and "Still open: c-q1 (Which greeting wins in the docs?)" in stop.reason,
                  str(stop and stop.reason))
    h.test_result("the held question, the files and the decisions are saved in base_ask",
                  [q.get("id") for q in data.get("questions") or []] == ["c-q1"]
                  and data.get("files") == ["README.md"] and not data.get("waiting")
                  and any("keep both greetings" in d for d in data.get("decisions") or []), str(data))
    h.test_result("the merge is undone at the stop", gitops.head_sha(b.wt) == head
                  and gitops.changed_files(b.wt) == [], sh(["git", "status", "--short"], b.wt))

    # A resume asks the held question first, with no resolver call.
    ship.MAX_QUESTION_ROUNDS = _REAL_MAX
    b.script([asks("c-q2", "Which greeting goes in the title?"),
              {"role": "conflict_resolver", "write_files": {"README.md": "hello from both\n"},
               "output": {"status": "done", "summary": "kept both"}}])
    got = ship._merge_base_in(b.ctx, "main")
    data = b.flow.data("base_ask")
    h.test_result("a resume returns None and parks on a card for the held question",
                  got is None and open_ids(b) == ["c-q1"], "%s %s" % (got, open_ids(b)))
    h.test_result("the resume made no resolver call before the card", b.launches() == [], str(b.launches()))
    h.test_result("base_ask waits and no longer holds the question",
                  data.get("waiting") is True and "questions" not in data, str(data))

    # A free-text answer, then a fresh question from the resolver: a new card, not a stop.
    questions.apply_reply(b.ctx, "c-q1: the docs should use main's greeting, it is the published one")
    got = ship._merge_base_in(b.ctx, "main")
    prompt = b.launches()[0]["prompt"] if b.launches() else ""
    h.test_result("after the free-text answer the resolver runs with those words as a decision",
                  "it is the published one" in prompt and "keep both greetings" in prompt and DOUBT in prompt,
                  prompt[-900:])
    h.test_result("the resolver's new question becomes a new open card",
                  got is None and open_ids(b) == ["c-q2"] and len(b.launches()) == 1,
                  "%s %s %d" % (got, open_ids(b), len(b.launches())))

    questions.apply_reply(b.ctx, "c-q2: a")
    got = ship._merge_base_in(b.ctx, "main")
    h.test_result("answering the new card lets the resolver merge the base in",
                  got is True and (b.wt / "README.md").read_text() == "hello from both\n"
                  and not gitops.is_behind(b.wt, "origin/main") and b.flow.data("base_ask") == {},
                  "%s %s" % (got, b.flow.data("base_ask")))

    # heal.sync_base on its own: no decisions argument means no asking text.
    c = Box("plain")
    c.script([{"role": "conflict_resolver", "write_files": {"README.md": "merged\n"},
               "output": {"status": "done", "summary": "merged"}}])
    ok = heal.sync_base(c.ctx)
    plain = c.launches()[0]["prompt"] if c.launches() else ""
    h.test_result("a caller that cannot park gets no own-words or asking text in the resolver prompt",
                  ok is True and OWN_WORDS not in plain and "needs_answers" not in plain, plain[-400:])
finally:
    ship.MAX_QUESTION_ROUNDS = _REAL_MAX

h.test_result("the cap is restored", ship.MAX_QUESTION_ROUNDS == _REAL_MAX)

if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS  # type: ignore[assignment]
    h.summarize_and_exit()
