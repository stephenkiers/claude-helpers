#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/ship.py (PLAN.md section 7.7). The local provider and a scripted fake
`claude` are used; nothing touches a network.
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
TMP = Path(temp_dir(prefix="flow3-shiptest-")).resolve()
HOME = TMP / "home"
os.environ["FLOW3_HOME"] = str(HOME)
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, gitops, heal, questions, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import ship  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

h = Harness("flow3 ship")
_REAL_SLEEPS = (heal._sleep, runner._sleep)  # restored before the summary
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
_n = {"n": 0}


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


CHECK_PY = '''
import sys, os
d, mode = sys.argv[1], sys.argv[2]
open(d + "/runs", "a").write(mode + "\\n")
lines = []
if os.path.exists(d + "/results"):
    lines = [x for x in open(d + "/results").read().split("\\n") if x]
cur = lines.pop(0) if lines else "pass"
open(d + "/results", "w").write("\\n".join(lines) + "\\n")
if cur != "pass":
    print("FAILED tests/test_a.py::test_one - assert 1 == 2")
    sys.exit(1)
'''


# Judges by file content, so a result belongs to a tree: `fast` is red while lint.txt says bad, `tests` while
# src.txt does. Each run logs its mode and the tree it ran on; `collect` exits with the number in ctl/collect.
JUDGE_PY = '''
import os, subprocess, sys, time
d, mode = sys.argv[1], sys.argv[2]
tree = subprocess.run(["git", "rev-parse", "HEAD^{tree}"], stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()
open(d + "/seen", "a").write(mode + " " + tree + "\\n")
if mode == "collect":
    want = open(d + "/collect").read().strip()
    if want == "hang":
        time.sleep(60)
    sys.exit(int(want))
name = {"fast": "lint.txt", "tests": "src.txt"}.get(mode, "")
if name and os.path.exists(name) and "bad" in open(name).read():
    print("FAILED %s says bad" % name)
    sys.exit(1)
'''


class Box:
    def __init__(self, name: str, judged: bool = False, collect: bool = False, more: str = "") -> None:
        self.name = name
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        yml = ["provider: local", "check:", "  fast: 'python3 %s/check.py %s fast'" % (self.ctl, self.ctl),
               "  full: 'python3 %s/check.py %s full'" % (self.ctl, self.ctl)]
        if judged:  # check.tests is set, and every check judges the tree it runs on
            (self.ctl / "judge.py").write_text(JUDGE_PY)
            call = "'python3 %s/judge.py %s" % (self.ctl, self.ctl)
            yml = ["provider: local", "check:", "  fast: %s fast'" % call, "  full: %s full'" % call,
                   "  tests: %s tests {files}'" % call]
            if collect:
                yml.append("  collect: %s collect {files}'" % call)
            if more:
                yml.append("  " + more)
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
        self.flow.set("worktree", str(self.wt))
        self.flow.set("branch", self.branch)
        self.flow.set("base", "main")
        self.flow.set_data("plan", {"phase": "done", "plan": {
            "goal": "Make X possible.", "units": [{"id": "u1", "title": "Write the X module"}]}})
        self.ctx = context.build(self.flow)

    def write(self, rel: str, text: str) -> None:
        (self.wt / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.wt / rel).write_text(text)

    def script(self, default: Dict[str, Any]) -> None:
        _n["n"] += 1
        path = self.ctl / ("script%d.json" % _n["n"])
        path.write_text(json.dumps({"calls": [], "default": default}))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(path)
        self._log = self.ctl / ("log%d.jsonl" % _n["n"])
        os.environ["FLOW3_FAKE_LOG"] = str(self._log)

    def launches(self) -> int:
        return len(self._log.read_text().splitlines()) if self._log.exists() else 0

    def check_runs(self) -> int:
        p = self.ctl / "runs"
        return len(p.read_text().split()) if p.exists() else 0

    def seen(self, mode: str) -> List[str]:
        """The trees `mode` ran on, in order, from what the check command itself wrote."""
        p = self.ctl / "seen"
        rows = [r.split() for r in p.read_text().splitlines()] if p.exists() else []
        return [r[1] for r in rows if r[0] == mode]

    def commit(self, files: Dict[str, str]) -> None:
        for rel, text in files.items():
            self.write(rel, text)
        sh(["git", "add", "-A"], self.wt)
        sh(["git", "commit", "-q", "-m", "work"], self.wt)

    def base_commit(self, files: Dict[str, str]) -> None:
        for rel, text in files.items():
            (self.clone / rel).write_text(text)
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "base moved"], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)

    def tree(self) -> str:
        return gitops.tree_id(self.wt)

    def stop(self) -> Optional[FlowStop]:
        try:
            ship.run(self.ctx)
        except FlowStop as exc:
            return exc
        return None

    def pr(self, n: int) -> Optional[Dict[str, Any]]:
        p = self.origin / "flow3" / "prs" / ("%d.json" % n)
        return json.loads(p.read_text()) if p.exists() else None

    def origin_has_branch(self) -> bool:
        proc = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "refs/heads/" + self.branch],
                              cwd=str(self.origin), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        return proc.returncode == 0


# -- 1. first ship: commit, check, push, open the PR with the pr_text title and body
b = Box("s1")
b.script({"mode": "ok", "output": {"title": "Add feature X", "body": "This adds X.\n\n- the X module"}})
b.write("x.txt", "x\n")
res = ship.run(b.ctx)
h.test_result("ship returns done", res.kind == "done")
h.test_result("origin has the branch", b.origin_has_branch())
pr = b.pr(1)
h.test_result("PR opened with the pr_text title", pr is not None and pr["title"] == "Add feature X", str(pr))
h.test_result("PR body is the pr_text body plus a Closes line",
              pr is not None and "This adds X." in pr["body"] and "Closes #1" in pr["body"])
ship_data = b.flow.data("ship")
head = gitops.head_sha(b.wt)
h.test_result("data.ship has pr, url, title, head", ship_data == {
    "pr": 1, "url": "local://s1-origin/pr/1", "title": "Add feature X", "head": head}, str(ship_data))
h.test_result("top-level pr is set", b.flow.get("pr") == 1)
h.test_result("branch head on origin equals local head",
              sh(["git", "rev-parse", "refs/heads/" + b.branch], b.origin) == head)
h.test_result("leftover file was committed", sh(["git", "status", "--porcelain"], b.wt) == "")
h.test_result("exactly one pr_text call", b.launches() == 1)
h.test_result("fast check ran once", b.check_runs() == 1)
h.test_result("step record and journal written", any((b.flow.path / "steps").glob("*ship.md"))
              and "Shipped" in (b.flow.path / "journal.md").read_text())

# -- 2. re-ship after a send-back reuses the PR and makes no pr_text call
b.write("y.txt", "y\n")
res = ship.run(b.ctx)
h.test_result("re-ship returns done", res.kind == "done")
h.test_result("no second PR", b.pr(2) is None and b.flow.get("pr") == 1)
h.test_result("no second pr_text call", b.launches() == 1)
h.test_result("re-ship pushed the new commit",
              sh(["git", "rev-parse", "refs/heads/" + b.branch], b.origin) == gitops.head_sha(b.wt))
h.test_result("re-ship keeps the title and updates head", b.flow.data("ship")["title"] == "Add feature X"
              and b.flow.data("ship")["head"] == gitops.head_sha(b.wt))
before = b.check_runs()
ship.run(b.ctx)
h.test_result("a third ship on the same tree does not re-run the check", b.check_runs() == before,
              "%d vs %d" % (b.check_runs(), before))

# -- 3. behind base: base is merged in before the push
b = Box("s3")
b.script({"mode": "ok", "output": {"title": "T", "body": "B"}})
other = TMP / "s3-other"
sh(["git", "clone", "-q", str(b.origin), str(other)], TMP)
sh(["git", "config", "user.name", "t"], other)
sh(["git", "config", "user.email", "t@example.invalid"], other)
(other / "from_base.txt").write_text("base moved\n")
sh(["git", "add", "-A"], other)
sh(["git", "commit", "-q", "-m", "base work"], other)
sh(["git", "push", "-q", "origin", "main"], other)
b.write("mine.txt", "mine\n")
ship.run(b.ctx)
tree_files = sh(["git", "ls-tree", "-r", "--name-only", "refs/heads/" + b.branch], b.origin).split()
h.test_result("pushed branch contains the base's new file and ours", "from_base.txt" in tree_files
              and "mine.txt" in tree_files, str(tree_files))
h.test_result("the base tip is an ancestor of the pushed branch",
              subprocess.run(["git", "merge-base", "--is-ancestor", "origin/main", "HEAD"], cwd=str(b.wt)).returncode == 0)
h.test_result("a base-stale heal was recorded",
              any(e.get("kind") == "heal" and e.get("cls") == "base-stale" for e in b.flow.events()))

# -- 4. pr_text failure falls back to the issue title and a body rendered from the plan
b = Box("s4")
b.script({"mode": "crash"})
b.write("z.txt", "z\n")
res = ship.run(b.ctx)
pr = b.pr(1)
h.test_result("ship still succeeds when pr_text fails", res.kind == "done" and pr is not None)
h.test_result("fallback title is the issue title", pr is not None and pr["title"] == "Add feature X",
              str(pr and pr["title"]))
h.test_result("fallback body renders the plan", pr is not None and "Make X possible." in pr["body"]
              and "Write the X module" in pr["body"] and "Closes #1" in pr["body"])
h.test_result("the fallback is recorded", any(e.get("kind") == "pr_text_fallback" for e in b.flow.events()))

# an empty title from the model is also a fallback
b = Box("s4b")
b.script({"mode": "ok", "output": {"title": "  ", "body": "b"}})
b.write("z.txt", "z\n")
ship.run(b.ctx)
h.test_result("blank pr_text title falls back", (b.pr(1) or {}).get("title") == "Add feature X")

# -- 4c. the PR body lists what the review left unfixed, whatever the model wrote
b = Box("s4c")
b.flow.set_data("review", {"rounds": [{
    "round": 0, "triage": {"doing_it": [], "needs_you": [], "needs_measurement": [],
                           "deferred": [{"finding_id": "r0-2", "reason": "you chose to file it: filed as #9"}]},
    "measurements": [],
    "findings": [{"id": "r0-1", "status": "confirmed", "bucket": "doing_it", "severity": "high", "title": "OPEN-ONE"},
                 {"id": "r0-2", "status": "confirmed", "bucket": "deferred", "severity": "low", "title": "DEFERRED-ONE"},
                 {"id": "r0-3", "status": "confirmed", "bucket": "doing_it", "severity": "low", "title": "FIXED-ONE"}]}]})
b.flow.set_data("fix", {"rounds": [{"review_round": 0, "fixed": ["r0-3"], "open": ["r0-1"], "head": "c"}]})
b.script({"mode": "ok", "output": {"title": "Add feature X", "body": "All review findings were fixed."}})
b.write("z.txt", "z\n")
ship.run(b.ctx)
body = (b.pr(1) or {}).get("body", "")
h.test_result("the driver appends every finding the change does not fix, open and deferred, and not the fixed one",
              "## Review findings not fixed in this change" in body and "OPEN-ONE (r0-1, high): not fixed" in body
              and "DEFERRED-ONE (r0-2): deferred, you chose to file it: filed as #9" in body
              and "FIXED-ONE" not in body and body.rstrip().endswith("Closes #1"), body)
log = b._log.read_text()
h.test_result("the PR text call is told what is left, counted across all rounds",
              "1 are still open and 1 were deferred" in log and "OPEN-ONE" not in log, log[-400:])

b = Box("s4d")
b.script({"mode": "ok", "output": {"title": "Add feature X", "body": "Body."}})
b.write("z.txt", "z\n")
ship.run(b.ctx)
h.test_result("with nothing left unfixed the body gets no such section",
              "not fixed in this change" not in (b.pr(1) or {}).get("body", ""))

# -- 5. a red check stops before any push
b = Box("s5")
b.script({"mode": "ok", "output": {"title": "T", "body": "B"}})
(b.ctl / "results").write_text("fail\nfail\nfail\nfail\n")
b.write("w.txt", "w\n")
stop: Optional[FlowStop] = None
try:
    ship.run(b.ctx)
except FlowStop as exc:
    stop = exc
h.test_result("red check stops with class check", stop is not None and stop.cls == "check", str(stop))
h.test_result("stop carries a reason", stop is not None and bool(stop.reason))
h.test_result("origin has no branch after a red check", not b.origin_has_branch())
h.test_result("no PR and no pr_text call after a red check", b.pr(1) is None and b.launches() == 0)

# -- F34: ship._units test
# Test the _units function that extracts unit titles from a plan dict
plan_dict = {
    "goal": "Add feature X",
    "units": [
        {"id": "u1", "title": "Core module", "files": ["src/a.py"]},
        {"id": "u2", "title": "Test suite", "files": ["tests/test_a.py"], "after": ["u1"]},
        {"id": "u3", "files": ["docs"], "after": ["u2"]}  # No title, should use id
    ]
}
# Call ship._units directly with the plan dict
units_result = ship._units(plan_dict)
h.test_result("F34: _units extracts unit titles from plan",
              units_result is not None and len(units_result) == 3,
              repr(units_result))
h.test_result("F34: _units returns titles or ids in order",
              units_result == ["Core module", "Test suite", "u3"],
              repr(units_result))

# -- update from main: the two sides disagree, so ship asks, then finishes with the answer
ASK = {"status": "needs_answers", "summary": "The greetings disagree.", "questions": [{
    "id": "q1", "question": "Which greeting stays?", "context": "shared.txt was changed on both sides.",
    "options": [{"id": "a", "label": "Ours", "consequence": "The branch text stays."},
                {"id": "b", "label": "Theirs", "consequence": "The main text stays."}],
    "recommended": "a", "kind": "behaviour", "reversible": True}]}
b = Box("s9")
b.write("shared.txt", "mine\n")
sh(["git", "add", "-A"], b.wt)
sh(["git", "commit", "-q", "-m", "mine"], b.wt)
(b.clone / "shared.txt").write_text("theirs\n")
sh(["git", "add", "-A"], b.clone)
sh(["git", "commit", "-q", "-m", "theirs"], b.clone)
sh(["git", "push", "-q", "origin", "main"], b.clone)
pre = gitops.head_sha(b.wt)
b.script({"mode": "ok", "output": ASK})
res = ship.run(b.ctx)
h.test_result("update: a disagreement parks ship on a card", res.kind == "needs_human", res.kind)
h.test_result("update: the merge is undone while it waits",
              gitops.head_sha(b.wt) == pre and gitops.changed_files(b.wt) == [] and not b.origin_has_branch())
batch = questions.open_batch(b.flow)
h.test_result("update: the card is the ship stage's, with both options",
              batch is not None and batch["stage"] == "ship" and len(batch["cards"][0]["options"]) == 2, str(batch))

questions.apply_reply(b.ctx, "q1: b")
b.script({"mode": "ok", "write_files": {"shared.txt": "theirs\n"},
          "output": {"status": "done", "summary": "Kept the main text."}})  # pr_text falls back
res = ship.run(b.ctx)
h.test_result("update: answering finishes the merge and ships", res.kind == "done" and b.origin_has_branch())
h.test_result("update: the answer is followed", (b.wt / "shared.txt").read_text() == "theirs\n")
h.test_result("update: what conflicted is recorded for the gate",
              b.flow.data("base_conflicts").get("merges") ==
              [{"files": ["shared.txt"], "summary": "Kept the main text."}],
              str(b.flow.data("base_conflicts")))

# -- the ticket's own tests at ship (#1166)
TEST_FILE = "tests/test_ticket.py"
CASE = "def test_it():\n    pass\n"
PROSE = {"mode": "ok", "output": {"title": "T", "body": "B"}}


def fixer_writes(b: Box, files: Dict[str, str]) -> None:
    b.script({"mode": "ok", "write_files": files, "output": {"status": "done", "summary": "Changed it."}})


b = Box("t1", judged=True)
b.script(PROSE)
b.commit({TEST_FILE: CASE, "own.txt": "mine\n"})
b.base_commit({"src.txt": "bad\n"})  # the branch alone is green; the merged tree is not
fixer_writes(b, {"own.txt": "a change that repairs nothing\n"})
stop = b.stop()
h.test_result("red ticket tests stop ship with class check, naming the file",
              stop is not None and stop.cls == "check" and TEST_FILE in stop.reason, str(stop))
h.test_result("red ticket tests: nothing is pushed, no PR, no evidence",
              not b.origin_has_branch() and b.pr(1) is None and b.flow.data("gate_checks") == {})
h.test_result("red ticket tests: one fixer round, one more run", len(b.seen("tests")) == 2, str(b.seen("tests")))

b = Box("t2", judged=True)
b.commit({TEST_FILE: CASE, "src.txt": "bad\n"})
before = b.tree()
fixer_writes(b, {"src.txt": "good\n"})
res = ship.run(b.ctx)
ev = b.flow.data("gate_checks")
pushed = sh(["git", "rev-parse", "refs/heads/%s^{tree}" % b.branch], b.origin)
h.test_result("a fixer commit makes the fast check run again on the new tree",
              res.kind == "done" and pushed != before and b.seen("fast") == [before, pushed]
              and b.seen("tests") == [before, pushed], str((b.seen("fast"), b.seen("tests"), pushed)))
h.test_result("the evidence names the pushed tree and head, both checks green on it",
              ev.get("tree") == pushed and ev.get("head") == gitops.head_sha(b.wt)
              and {k: (v["ok"], v["tree"]) for k, v in ev.get("checks", {}).items()}
              == {"fast": (True, pushed), "tests": (True, pushed)}, str(ev))
h.test_result("ship never runs the full check", b.seen("full") == [])
h.test_result("with check.collect unset nothing is recorded about collection",
              "collect" not in ev["checks"] and ev["uncollected"] == [])

res = ship.run(b.ctx)
ev = b.flow.data("gate_checks")
h.test_result("a recorded green for the same tree is not run again, and is marked reused",
              len(b.seen("tests")) == 2 and ev["checks"]["tests"]["reused"] is True and "judge.py" in
              ev["checks"]["tests"]["command"], str(ev))

b = Box("t3", judged=True)
b.commit({TEST_FILE: CASE, "src.txt": "bad\n"})
b.commit({"lint.txt": "ok\n"})
fixer_writes(b, {"src.txt": "good\n", "lint.txt": "bad\n"})
stop = b.stop()
h.test_result("a fixer that breaks the fast check stops the ship before the push",
              stop is not None and stop.cls == "check" and not b.origin_has_branch(), str(stop))

b = Box("t4", judged=True)
b.commit({TEST_FILE: CASE, "src.txt": "bad\n"})
fixer_writes(b, {"src.txt": "good\n"})
_passes, ship.MAX_CHECK_PASSES = ship.MAX_CHECK_PASSES, 1  # no repeat left once the fixer has committed
stop = b.stop()
ship.MAX_CHECK_PASSES = _passes
h.test_result("when the repeats run out, ship stops with class check, names the file and pushes nothing",
              stop is not None and stop.cls == "check" and TEST_FILE in stop.reason
              and not b.origin_has_branch(), str(stop))

b = Box("t5", judged=True)
b.commit({TEST_FILE: CASE, "shared.txt": "mine\n"})
b.base_commit({"shared.txt": "theirs\n"})
b.script({"mode": "ok", "write_files": {"shared.txt": "both\n"},
          "output": {"status": "done", "summary": "Kept both."}})
res = ship.run(b.ctx)
h.test_result("after a conflict merge the ticket tests ran on the merged tree",
              res.kind == "done" and gitops.is_behind(b.wt, "origin/main") is False
              and b.flow.data("base_conflicts").get("merges") and b.seen("tests") == [b.tree()],
              str((res.kind, b.seen("tests"), b.tree())))

b = Box("t6", judged=True, collect=True)
b.commit({"own.txt": "x\n"})
b.script(PROSE)
res = ship.run(b.ctx)
h.test_result("a ticket with no test files runs neither its tests nor check.collect",
              res.kind == "done" and b.seen("tests") == [] and b.seen("collect") == []
              and list(b.flow.data("gate_checks")["checks"]) == ["fast"])

for name, answer, ok, listed, words in (
        ("c0", "0", True, [], "are run by the full suite"),
        ("c1", "1", False, [TEST_FILE], "not run by the full suite"),
        ("c127", "127", None, [], "could not check"),
        ("chang", "hang", None, [], "could not check")):
    b = Box(name, judged=True, collect=True, more="timeout_secs: 5" if answer == "hang" else "")
    b.commit({TEST_FILE: CASE})
    b.script(PROSE)
    (b.ctl / "collect").write_text(answer)
    res = ship.run(b.ctx)
    ev = b.flow.data("gate_checks")
    got = ev["checks"]["collect"]
    h.test_result("check.collect answering %s never stops ship and reads as it should" % answer,
                  res.kind == "done" and b.origin_has_branch() and got["ok"] is ok and got["tree"] == b.tree()
                  and ev["uncollected"] == listed and words in got["summary"], str(ev))
    step = next((b.flow.path / "steps").glob("*ship.md")).read_text()
    h.test_result("check.collect answering %s is in the ship record" % answer, words in step, step)

heal._sleep, runner._sleep = _REAL_SLEEPS
h.summarize_and_exit()
