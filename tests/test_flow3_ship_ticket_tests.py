#!/usr/bin/env python3
"""
Ship runs the ticket's own tests on the code it ships (scripts/flow3/steps/ship.py). Two git sandboxes, each
shipped several times while the base moves. The local provider and tests/flow3_fake_claude.py are used.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-shiptickets-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, gitops, heal, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import ship  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

h = Harness("flow3 ship ticket tests")
_REAL_SLEEPS = (heal._sleep, runner._sleep)
heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

# The ticket's test: app.txt must hold the word in every need*.txt the base has brought in.
TICKET = "tests/test_t.py"
TICKET_PY = '''import glob, sys
have = open("app.txt").read().split()
missing = [p for p in glob.glob("need*.txt") if open(p).read().strip() not in have]
if missing:
    print("FAILED tests/test_t.py::test_t - app lacks %s" % sorted(missing))
    sys.exit(1)
def test_t():
    pass
'''
# The fast check: each run takes one queued action; with none it is red exactly while the ticket test is.
FAST_PY = '''import os, subprocess, sys
ctl, other = sys.argv[1], sys.argv[2]
acts = open(ctl + "/queue").read().split() if os.path.exists(ctl + "/queue") else []
act = acts.pop(0) if acts else ""
open(ctl + "/queue", "w").write(" ".join(acts))
if act == "ok":
    sys.exit(0)
if act == "break":
    name, text = ("need5.txt", "five")
    open(ctl + "/moves", "a").write(act + "\\n")
    subprocess.check_call(["git", "pull", "-q"], cwd=other)
    open(other + "/" + name, "w").write(text + "\\n")
    for args in (["add", "-A"], ["commit", "-q", "-m", "base moved"], ["push", "-q", "origin", "main"]):
        subprocess.check_call(["git"] + args, cwd=other)
    print("the branch is stale")
    sys.exit(1)
if act == "commit":
    open("extra%d.txt" % len(acts), "w").write("x\\n")
    subprocess.check_call(["git", "add", "-A"])
    subprocess.check_call(["git", "commit", "-q", "-m", "code moved"])
    open(ctl + "/moves", "a").write("commit\\n")
    sys.exit(0)
sys.exit(subprocess.call([sys.executable, "tests/test_t.py"]))
'''
DONE = {"status": "done", "summary": "did it"}
BLOCKED = {"status": "blocked", "summary": "could not",
           "blocked": {"reason": "only a person can choose the word", "needs": "human"}}


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def commit(repo: Path, files: Dict[str, str]) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", "work"], repo)


class Box:
    def __init__(self, name: str, same_commands: bool) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        self.marker = self.ctl / "full-ran"  # outside the worktree; only check.full writes it
        self.origin, clone = TMP / (name + "-origin.git"), TMP / name
        self.other, self.wt = TMP / (name + "-other"), TMP / (name + "-wt")
        (self.ctl / "fast.py").write_text(FAST_PY)
        full = "touch %s" % self.marker
        fast = full if same_commands else "python3 %s/fast.py %s %s" % (self.ctl, self.ctl, self.other)
        yml = "provider: local\ncheck:\n  fast: '%s'\n  full: '%s'\n  tests: 'python3 {files}'\n" % (fast, full)
        sh(["git", "init", "--bare", "-q", "-b", "main", str(self.origin)], TMP)
        for repo in (clone, self.other):
            sh(["git", "clone", "-q", str(self.origin), str(repo)], TMP)
            sh(["git", "config", "user.name", "t"], repo)
            sh(["git", "config", "user.email", "t@example.invalid"], repo)
            if repo == clone:
                commit(clone, {".claude/flow.yaml": yml, "app.txt": "start\n"})
                sh(["git", "push", "-q", "origin", "main"], clone)
                sh(["git", "remote", "set-head", "origin", "main"], clone)
        self.flow = FlowDir.create(name, 1, "Add feature X", clone)
        self.branch = "flow3/1-add-feature-x"
        gitops.create_worktree(clone, self.wt, self.branch, "origin/main")
        for key, value in (("worktree", str(self.wt)), ("branch", self.branch), ("base", "main")):
            self.flow.set(key, value)
        self.flow.set_data("worktree", {"base_sha": gitops.head_sha(self.wt)})
        self.flow.set_data("plan", {"phase": "done", "plan": {
            "goal": "Make X possible.", "units": [{"id": "u1", "title": "X", "files": ["app.txt"]}]}})
        commit(self.wt, {"app.txt": "x\n", TICKET: TICKET_PY})
        self.ctx = context.build(self.flow)
        self.ships = 0

    def base(self, files: Dict[str, str]) -> None:
        sh(["git", "pull", "-q"], self.other)
        commit(self.other, files)
        sh(["git", "push", "-q", "origin", "main"], self.other)

    def ship(self, fixer: Optional[Dict[str, Any]] = None, writes: Optional[Dict[str, str]] = None,
             resolved: str = "") -> Tuple[Optional[FlowStop], int]:
        """One ship.run; returns its stop (None when it shipped) and the number of fixer calls it made."""
        self.ships += 1
        script, log = self.ctl / ("s%d.json" % self.ships), self.ctl / ("l%d.jsonl" % self.ships)
        calls = [{"role": "fixer", "output": fixer or DONE, "write_files": writes or {}},
                 {"role": "conflict_resolver", "output": DONE, "write_files": {"shared.txt": resolved}}]
        script.write_text(json.dumps({"calls": calls, "default": {"output": {"title": "T", "body": "B"}}}))
        os.environ["FLOW3_FAKE_SCRIPT"], os.environ["FLOW3_FAKE_LOG"] = str(script), str(log)
        stop = None
        try:
            ship.run(self.ctx)
        except FlowStop as exc:
            stop = exc
        lines = log.read_text().splitlines() if log.exists() else []
        return stop, sum(1 for x in lines if json.loads(x)["role"] == "fixer")

    def pushed(self) -> str:
        return sh(["git", "for-each-ref", "--format=%(objectname)", "refs/heads/" + self.branch], self.origin)

    def evidence(self) -> Dict[str, Any]:
        return self.flow.data("gate_checks") or {}

    def shipped_this_tree(self) -> bool:
        ev, head = self.evidence(), gitops.head_sha(self.wt)
        return (self.pushed() == head and ev.get("head") == head and ev.get("tree") == gitops.tree_id(self.wt))


def check_of(box: Box, name: str) -> Dict[str, Any]:
    return (box.evidence().get("checks") or {}).get(name) or {}


def said(stop: Optional[FlowStop]) -> str:
    if stop is None:
        return ""
    path = Path(stop.evidence) if stop.evidence else None
    return stop.reason + "\n" + (path.read_text() if path and path.is_file() else "")


def stopped_red(box: Box, stop: Optional[FlowStop], before: str) -> bool:
    return (stop is not None and stop.cls == "check" and stop.resumable and box.pushed() == before
            and not box.evidence())


# -- sandbox 1: check.fast differs from check.full
b = Box("distinct", same_commands=False)
b.base({"need1.txt": "one\n"})
stop, fixers = b.ship(writes={"app.txt": "x one\n"})
h.test_result("T1: red after the base merge gets one fixer call, then ships", stop is None and fixers == 1,
              "fixers=%d stop=%s" % (fixers, stop))
h.test_result("T1/T5: pushed, and the evidence names that head and tree", b.shipped_this_tree(), str(b.evidence()))
h.test_result("T1: ship_fix lists the changed file",
              "app.txt" in (b.evidence().get("ship_fix") or {}).get("files", []), str(b.evidence()))
h.test_result("T1: the fast check passed on the fixed tree",
              check_of(b, "fast").get("ok") is True and check_of(b, "tests").get("ok") is True, str(b.evidence()))
body = (b.origin / "flow3" / "prs" / "1.json")
body_text = json.loads(body.read_text())["body"] if body.exists() else ""
h.test_result("T5: the PR body mentions the pending full suite and still ends with Closes",
              "full" in body_text.lower() and body_text.rstrip().endswith("Closes #1"), body_text)
h.test_result("T5: data.ship keeps its four keys", set(b.flow.data("ship")) == {"pr", "url", "title", "head"})
first_head = b.evidence().get("head")

commit(b.wt, {"shared.txt": "mine\n"})
b.base({"shared.txt": "theirs\n", "need2.txt": "two\n"})
stop, fixers = b.ship(writes={"app.txt": "x one two\n"}, resolved="mine theirs\n")
h.test_result("T1: the same after a resolved conflict", stop is None and fixers == 1 and b.shipped_this_tree(),
              "fixers=%d stop=%s" % (fixers, stop))
h.test_result("T5: a second ship replaces the record", b.evidence().get("head") not in (None, first_head))

b.base({"need3.txt": "three\n"})
before = b.pushed()
stop, fixers = b.ship()
h.test_result("T2: still red after the fixer stops as check, resumable, unpushed, with no old record",
              stopped_red(b, stop, before) and fixers == 1, "fixers=%d stop=%s" % (fixers, stop))
h.test_result("T2: the stop names the test file and the output", TICKET in said(stop) and "app lacks" in said(stop),
              said(stop))
stop, fixers = b.ship()
h.test_result("T2: a resume on unchanged code calls no fixer", stopped_red(b, stop, before) and fixers == 0,
              "fixers=%d stop=%s" % (fixers, stop))
(b.wt / "app.txt").write_text("x one two three\n")
stop, fixers = b.ship()
h.test_result("T2: after a person fixes the cause, a resume ships",
              stop is None and fixers == 0 and b.shipped_this_tree(), str(stop))

b.base({"need4.txt": "four\n"})
before = b.pushed()
stop, fixers = b.ship(fixer=BLOCKED)
h.test_result("T2: a fixer blocked on a human stops with its reason",
              stopped_red(b, stop, before) and fixers == 1 and "only a person can choose the word" in said(stop),
              "fixers=%d stop=%s" % (fixers, stop))
(b.wt / "app.txt").write_text("x one two three four\n")
b.ship()

(b.wt / "more.txt").write_text("more\n")
(b.ctl / "queue").write_text("break")
stop, fixers = b.ship(writes={"app.txt": "x one two three four five\n"})
h.test_result("T17: a base the fast check merged in is proved again and the fixer try is still there",
              stop is None and fixers == 1 and (b.wt / "need5.txt").exists() and b.shipped_this_tree(),
              "fixers=%d stop=%s" % (fixers, stop))

(b.wt / "more.txt").write_text("again\n")
(b.ctl / "queue").write_text("commit " * 5)
(b.ctl / "moves").write_text("")
before = b.pushed()
stop, fixers = b.ship()
moves = len((b.ctl / "moves").read_text().split())
h.test_result("T17: code that keeps changing stops after three passes, unpushed",
              stop is not None and moves == 3 and b.pushed() == before, "moves=%d stop=%s" % (moves, stop))
h.test_result("T4: check.full never ran (distinct commands)", not b.marker.exists())

# -- sandbox 2: check.fast is the same command as check.full
b = Box("same", same_commands=True)
b.base({"other.txt": "base\n"})
stop, _ = b.ship()
fast = check_of(b, "fast")
h.test_result("T4: equal commands ship, with the ticket tests run on the merged code",
              stop is None and b.shipped_this_tree() and check_of(b, "tests").get("ok") is True
              and (b.wt / "other.txt").exists(), "stop=%s evidence=%s" % (stop, b.evidence()))
h.test_result("T4: the evidence says the fast check was skipped",
              "ok" in fast and fast["ok"] is None and bool(fast.get("skipped")), str(fast))

commit(b.wt, {"shared.txt": "mine\n"})
b.base({"shared.txt": "theirs\n"})
stop, _ = b.ship(resolved="mine theirs\n")
merges = b.flow.data("base_conflicts").get("merges") or [{}]
steps = sorted((b.flow.path / "steps").glob("*ship.md"))
step = steps[-1].read_text() if steps else ""
h.test_result("T4: a resolved conflict ships and its files are recorded for the gate",
              stop is None and b.shipped_this_tree() and merges[-1].get("files") == ["shared.txt"],
              "stop=%s merges=%s" % (stop, merges))
h.test_result("T4: the step record says the ticket tests judged the merge", "ticket" in step.lower(), step)
h.test_result("T4: check.full never ran (equal commands)", not b.marker.exists())

heal._sleep, runner._sleep = _REAL_SLEEPS
h.summarize_and_exit()
