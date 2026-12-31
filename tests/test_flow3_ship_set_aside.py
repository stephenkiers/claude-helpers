#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/ship.py: held conflict questions and unused answers are recorded as set aside when
the branch is no longer behind base. Real git sandboxes, the local provider and a scripted fake `claude`.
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
TMP = Path(temp_dir(prefix="flow3-shipaside-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, gitops, heal, questions, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import ship, work  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

h = Harness("flow3 ship set aside")
_REAL_SLEEPS = (heal._sleep, runner._sleep)
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
_REAL_MAX, _REAL_CHECK = ship.MAX_QUESTION_ROUNDS, heal.check
KIND, LINE = "base_questions_set_aside", "Held conflict questions set aside"
TEXT, WORDS = "Which greeting wins in the docs?", "keep both greetings, branch line first"
RESOLVES = {"role": "conflict_resolver", "write_files": {"README.md": "both\n"},
            "output": {"status": "done", "summary": "kept both"}}


def sh(cwd: Path, *args: str) -> None:
    subprocess.run(["git"] + list(args), cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def commit_readme(repo: Path, text: str) -> None:
    sh(repo, "config", "user.name", "t")
    sh(repo, "config", "user.email", "t@example.invalid")
    (repo / "README.md").write_text(text)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", text.strip())


class Box:
    """A ticket worktree whose README.md conflicts with a newer README.md on origin/main."""

    def __init__(self, name: str) -> None:
        self.name, self.n = name, 0
        origin, clone, self.wt = TMP / (name + "-origin.git"), TMP / name, TMP / (name + "-wt")
        sh(TMP, "init", "--bare", "-q", "-b", "main", str(origin))
        sh(TMP, "clone", "-q", str(origin), str(clone))
        (clone / ".claude").mkdir()
        (clone / ".claude" / "flow.yaml").write_text("provider: local\ncheck:\n  fast: 'exit 0'\n  full: 'true'\n")
        commit_readme(clone, "hi\n")
        sh(clone, "push", "-q", "origin", "main")
        sh(clone, "remote", "set-head", "origin", "main")
        self.flow = FlowDir.create(name, 1, "Add feature X", clone)
        gitops.create_worktree(clone, self.wt, "flow3/1-x", "origin/main")
        for key, value in (("worktree", str(self.wt)), ("branch", "flow3/1-x"), ("base", "main")):
            self.flow.set(key, value)
        self.ctx = context.build(self.flow)
        commit_readme(self.wt, "from the branch\n")
        commit_readme(clone, "from main\n")
        sh(clone, "push", "-q", "origin", "main")
        gitops.fetch(self.wt)

    def script(self, *calls: Dict[str, Any]) -> None:
        self.n += 1
        path = TMP / ("%s-script%d.json" % (self.name, self.n))
        path.write_text(json.dumps({"calls": list(calls), "default": {"output": {"title": "T", "body": "B"}}}))
        self.log = path.with_suffix(".log")
        os.environ["FLOW3_FAKE_SCRIPT"], os.environ["FLOW3_FAKE_LOG"] = str(path), str(self.log)

    def merge_by_hand(self) -> None:
        sh(self.wt, "merge", "-q", "--no-edit", "-X", "ours", "origin/main")

    def events(self) -> List[Dict[str, Any]]:
        return [e for e in self.flow.events() if e["kind"] == KIND]

    def entries(self, marker: str) -> List[str]:
        return [e for e in (self.flow.path / "journal.md").read_text().split("\n## ") if marker in e]

    def record(self) -> str:
        return "".join(p.read_text() for p in (self.flow.path / "steps").glob("*-ship.md"))


def asks(*qids: str) -> Dict[str, Any]:
    qs = [{"id": q, "question": TEXT, "context": "README.md changed on both sides.",
           "options": [{"id": "a", "label": "Keep the branch's line", "consequence": "Main's line is lost."},
                       {"id": "b", "label": "Keep main's line", "consequence": "The branch's line is lost."}],
           "recommended": "a", "kind": "risk", "reversible": True, "risk": "A greeting users see is lost."}
          for q in qids]
    return {"role": "conflict_resolver", "output": {"status": "needs_answers", "summary": "differ", "questions": qs}}


def raised(call: Any, kind: type) -> Any:
    try:
        call()
    except kind as exc:
        return exc
    return None


try:
    # -- held question at the cap, then base merged by hand
    ship.MAX_QUESTION_ROUNDS = 1
    a = Box("held")
    a.script(asks("c-q0"), asks("c-q1"))
    ship._merge_base_in(a.ctx, "main")
    questions.apply_reply(a.ctx, "c-q0: " + WORDS)
    stop = raised(lambda: ship._merge_base_in(a.ctx, "main"), FlowStop)
    held = a.flow.data("base_ask")
    h.test_result("the cap stop holds c-q1", [q["id"] for q in held.get("questions") or []] == ["c-q1"], str(held))
    want = "A plain resume asks it, unless base has been merged into the branch by then"
    h.test_result("T4 the ship stop says when a resume will not ask", want in str(stop and stop.reason), str(stop))
    for count, tail in ((1, "it"), (2, "them")):
        reason = work.question_cap_stop("conflict", "r", [{"id": "q", "question": "?"}] * count, 1).reason
        h.test_result("T4 without unless the reason ends the same (%d)" % count,
                      reason.endswith("A plain resume asks " + tail), reason)
    a.merge_by_hand()
    h.test_result("the hand merge leaves the branch not behind", not gitops.is_behind(a.wt, "origin/main"))
    ship.MAX_QUESTION_ROUNDS = _REAL_MAX
    a.script(RESOLVES)

    real_event = a.ctx.flow.event

    def failing(kind: str, **fields: Any) -> None:
        if kind == KIND:
            raise RuntimeError("disk full")
        real_event(kind, **fields)

    a.ctx.flow.event = failing  # type: ignore[method-assign]
    err = raised(lambda: ship._merge_base_in(a.ctx, "main"), RuntimeError)
    a.ctx.flow.event = real_event  # type: ignore[method-assign]
    h.test_result("T6 a failed record keeps the held question",
                  err is not None and [q["id"] for q in a.flow.data("base_ask").get("questions") or []] == ["c-q1"],
                  "%s %s" % (err, a.flow.data("base_ask")))

    got = ship._merge_base_in(a.ctx, "main")
    h.test_result("T1 returns False, clears base_ask, no card, no launch",
                  got is False and a.flow.data("base_ask") == {} and questions.open_batch(a.flow) is None
                  and not a.log.exists(), "%s %s" % (got, a.flow.data("base_ask")))
    ev = a.events()
    e = ev[0] if ev else {}
    h.test_result("T1 one event with the held question",
                  len(ev) == 1 and e.get("ids") == ["c-q1"] and any(TEXT in q for q in e.get("questions") or [])
                  and e.get("files") == ["README.md"] and e.get("answer_rounds") == 1
                  and "origin/main" in str(e.get("reason")), str(ev))
    note = "".join(a.entries(LINE))
    h.test_result("T1 the journal names id, text and file",
                  all(s in note for s in ("c-q1", TEXT, "README.md")), note)
    h.test_result("T1 the person's words are in neither", WORDS not in json.dumps(ev) + note, note)

    # -- the same held state, seen by ship.run across a stop and a resume
    a.flow.set_data("base_ask", held)
    a.flow.set_data("base_set_aside", {})
    before = len(a.events())
    a.script()

    def interrupted(*args: Any, **kwargs: Any) -> Any:
        raise FlowStop("environment", "the check was interrupted", resumable=True)

    heal.check = interrupted
    stop = raised(lambda: ship.run(a.ctx), FlowStop)
    heal.check = _REAL_CHECK
    h.test_result("T5 the first run stops after the base step with no step record",
                  stop is not None and a.flow.data("base_ask") == {} and a.record() == "", str(stop))
    res = ship.run(a.ctx)
    line = "- %s: c-q1 (base was already in the branch)." % LINE
    h.test_result("T5 the resume writes the line, with one event",
                  res.kind == "done" and line in a.record() and len(a.events()) == before + 1, a.record())
    ship.run(a.ctx)
    h.test_result("T5 a later ship does not repeat the line", a.record().count(line) == 1, a.record())

    # -- answered cards, not behind
    b = Box("answered")
    head = gitops.head_sha(b.wt)
    b.script(asks("c-q0", "c-q1"))
    ship._merge_base_in(b.ctx, "main")
    questions.apply_reply(b.ctx, "c-q0: %s\nc-q1: a" % WORDS)
    b.merge_by_hand()
    b.script(RESOLVES)
    got = ship._merge_base_in(b.ctx, "main")
    ev = b.events()
    e = ev[0] if ev else {}
    note = "".join(b.entries("Rounds of conflict answers not used: 1"))
    h.test_result("T2 returns False, clears base_ask, no launch",
                  got is False and b.flow.data("base_ask") == {} and not b.log.exists(), str(got))
    h.test_result("T2 one event, one round, no ids",
                  len(ev) == 1 and e.get("ids") == [] and e.get("answer_rounds") == 1
                  and not b.flow.data("base_set_aside").get("ids"), str(ev))
    h.test_result("T2 the journal counts the round without the words",
                  note != "" and WORDS not in json.dumps(ev) + note, note)

    # -- answers used by the flow's own merge, then a stop before the check (case a)
    c = Box("used")
    c.script(asks("c-q0"))
    parked = ship._merge_base_in(c.ctx, "main")
    questions.apply_reply(c.ctx, "c-q0: " + WORDS)
    c.script(RESOLVES)

    real_sync = heal.sync_base

    def stop_after_merge(*args: Any, **kwargs: Any) -> Any:
        real_sync(*args, **kwargs)
        raise FlowStop("environment", "stopped after the base merge", resumable=True)

    heal.sync_base = stop_after_merge
    stop = raised(lambda: ship._merge_base_in(c.ctx, "main"), FlowStop)
    heal.sync_base = real_sync
    merged = gitops.is_behind(c.wt, "origin/main") is False
    h.test_result("a: the merge is committed before the stop", parked is None and stop is not None and merged,
                  "%s %s" % (parked, stop))
    got = ship._merge_base_in(c.ctx, "main")
    note = "".join(c.entries("Rounds of conflict answers not used"))
    h.test_result("a: the resume returns False, clears base_ask, writes no event and no not-used line",
                  got is False and c.flow.data("base_ask") == {} and c.events() == [] and note == "",
                  "%s %s %s" % (got, c.events(), note))

    # -- answers saved, but base merged by hand after the marker (case b)
    d = Box("hand")
    d.flow.set_data("base_ask", {"rounds": 1, "decisions": [WORDS], "merging_from": gitops.head_sha(d.wt)})
    d.merge_by_hand()
    got = ship._merge_base_in(d.ctx, "main")
    ev = d.events()
    h.test_result("b: a hand merge after the marker still writes the event with one round",
                  got is False and len(ev) == 1 and ev[0].get("answer_rounds") == 1 and d.flow.data("base_ask") == {},
                  "%s %s" % (got, ev))

    # -- controls
    for state in ({}, {"decisions": [""]}):
        b.flow.set_data("base_ask", state)
        got = ship._merge_base_in(b.ctx, "main")
        h.test_result("T3 nothing held writes no event %s" % state, got is False and len(b.events()) == len(ev))
    sh(b.wt, "reset", "-q", "--hard", head)
    b.script(RESOLVES)
    got = ship._merge_base_in(b.ctx, "main")
    h.test_result("T3 a behind branch merges and writes no event", got is True and len(b.events()) == len(ev), str(got))
    ship.run(b.ctx)
    h.test_result("T7 nothing held, no set-aside line in the step record",
                  b.record() != "" and LINE not in b.record(), b.record())
finally:
    ship.MAX_QUESTION_ROUNDS, heal.check = _REAL_MAX, _REAL_CHECK

if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS  # type: ignore[assignment]
    h.summarize_and_exit()
