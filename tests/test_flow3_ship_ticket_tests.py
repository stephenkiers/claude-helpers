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

from scripts.flow3 import context, failing_files, gitops, heal, mainsweep, runner  # noqa: E402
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
             resolved: str = "", script_calls: Optional[List[Dict[str, Any]]] = None
             ) -> Tuple[Optional[FlowStop], int]:
        """
        One ship.run; returns its stop (None when it shipped) and the number of fixer calls it made. `script_calls`
        replaces the scripted fixer and resolver calls. The roles called are kept in `self.roles`.
        """
        self.ships += 1
        script, log = self.ctl / ("s%d.json" % self.ships), self.ctl / ("l%d.jsonl" % self.ships)
        calls = script_calls if script_calls is not None else [
            {"role": "fixer", "output": fixer or DONE, "write_files": writes or {}},
            {"role": "conflict_resolver", "output": DONE, "write_files": {"shared.txt": resolved}}]
        script.write_text(json.dumps({"calls": calls, "default": {"output": {"title": "T", "body": "B"}}}))
        os.environ["FLOW3_FAKE_SCRIPT"], os.environ["FLOW3_FAKE_LOG"] = str(script), str(log)
        stop = None
        try:
            ship.run(self.ctx)
        except FlowStop as exc:
            stop = exc
        lines = log.read_text().splitlines() if log.exists() else []
        self.roles = [str(json.loads(x)["role"]) for x in lines]
        return stop, self.roles.count("fixer")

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


def app_of(box: Box) -> str:
    return (box.wt / "app.txt").read_text()


def fix_record(box: Box) -> Dict[str, Any]:
    return box.flow.data("ship_fix") or {}


# -- two fixer tries on one flow: the record accumulates, and a base move gives no new try
b = Box("twice", same_commands=False)
b.base({"need1.txt": "one\n", "need2.txt": "two\n"})
stop, fixers = b.ship(writes={"app.txt": "x one\n"})
first_before = fix_record(b).get("before")
h.test_result("two tries: the first try commits and stays red",
              stopped_red(b, stop, "") and fixers == 1 and "app.txt" in fix_record(b).get("files", []),
              "fixers=%d stop=%s record=%s" % (fixers, stop, fix_record(b)))
b.base({"unrelated.txt": "base moved\n"})
stop, fixers = b.ship()
h.test_result("a resume after only base moved calls no fixer", stopped_red(b, stop, "") and fixers == 0,
              "fixers=%d stop=%s" % (fixers, stop))
(b.wt / "more.txt").write_text("by hand\n")
stop, fixers = b.ship()
h.test_result("two tries: a hand commit allows a second try, which changes nothing",
              stopped_red(b, stop, "") and fixers == 1, "fixers=%d stop=%s" % (fixers, stop))
(b.wt / "app.txt").write_text("x one two\n")
stop, fixers = b.ship()
shipped_fix = b.evidence().get("ship_fix") or {}
h.test_result("two tries: the gate still lists the first try's file, from its start commit",
              stop is None and "app.txt" in shipped_fix.get("files", []) and shipped_fix.get("before") == first_before,
              "stop=%s ship_fix=%s" % (stop, shipped_fix))

# -- the fixer guts, or deletes, a test the ticket added
EMPTIED = {"role": "fixer", "output": DONE, "write_files": {TICKET: "def helper():\n    pass\n"}}
DELETED = {"role": "fixer", "output": DONE, "run": "rm " + TICKET}
for name, call, extra in (("emptied", EMPTIED, False), ("only-deleted", DELETED, False),
                          ("one-of-two-deleted", DELETED, True)):
    b = Box(name, same_commands=False)
    if extra:
        commit(b.wt, {"tests/test_u.py": "def test_u():\n    pass\n"})
    b.base({"need1.txt": "one\n"})
    stop, fixers = b.ship(script_calls=[call])
    h.test_result("%s ticket test: a resumable check stop, not a green" % name,
                  stopped_red(b, stop, "") and fixers == 1 and TICKET in said(stop),
                  "fixers=%d stop=%s" % (fixers, stop))
    stop, fixers = b.ship()
    h.test_result("%s ticket test: a resume still stops" % name,
                  stopped_red(b, stop, "") and fixers == 0 and TICKET in said(stop),
                  "fixers=%d stop=%s" % (fixers, stop))

# -- the edit judge gives no usable result: a resume judges before any push
b = Box("unjudged", same_commands=False)
b.base({"need1.txt": "one\n"})
weaken = {"role": "fixer", "output": DONE, "write_files": {TICKET: "def test_t():\n    pass\n"}}
stop, fixers = b.ship(script_calls=[weaken] + [{"role": "edit_judge", "mode": "no_output"}] * 4)
h.test_result("unjudged: a judge with no result stops, unpushed",
              stop is not None and stop.cls != "check" and b.pushed() == "" and "edit_judge" in b.roles, str(stop))
verdict = {"edits": [{"file": TICKET, "verdict": "weakens", "reason": "r", "no_longer_proven": "the words"}]}
stop, fixers = b.ship(script_calls=[{"role": "edit_judge", "output": verdict}])
h.test_result("unjudged: the resume judges first, reverts and pushes nothing",
              stop is not None and stop.cls == "protected" and fixers == 0 and b.pushed() == ""
              and (b.wt / TICKET).read_text() == TICKET_PY, "roles=%s stop=%s" % (b.roles, stop))

# -- a blocked fixer's partial edits are not shipped
b = Box("partial", same_commands=False)
b.base({"need1.txt": "one\n"})
stop, fixers = b.ship(fixer=BLOCKED, writes={"app.txt": "x half\n"})
h.test_result("blocked: the partial edit is undone",
              stopped_red(b, stop, "") and fixers == 1 and app_of(b) == "x\n" and not fix_record(b).get("files"),
              "stop=%s app=%r record=%s" % (stop, app_of(b), fix_record(b)))
(b.wt / "app.txt").write_text("x one\n")
stop, fixers = b.ship()
h.test_result("blocked: after a hand fix, ship records no fixer change",
              stop is None and b.shipped_this_tree() and "ship_fix" not in b.evidence(),
              "stop=%s evidence=%s" % (stop, b.evidence()))

# -- a fixer call that never ran does not use up the one try
b = Box("crash", same_commands=False)
b.base({"need1.txt": "one\n"})
stop, fixers = b.ship(script_calls=[{"role": "fixer", "mode": "empty"}] * 4)
h.test_result("failed call: stops unpushed, and the try is not spent",
              stop is not None and stop.cls != "check" and fixers >= 1 and b.pushed() == ""
              and fix_record(b).get("stopped") is False, "stop=%s record=%s" % (stop, fix_record(b)))
stop, fixers = b.ship(writes={"app.txt": "x one\n"})
h.test_result("failed call: the resume calls the fixer and ships", stop is None and fixers == 1,
              "fixers=%d stop=%s" % (fixers, stop))

# -- main is red on the same test: not this ticket's to fix
b = Box("mainred", same_commands=False)
commit(b.wt, {"need1.txt": "one\n"})
red_log = b.ctl / "red.log"
red_log.write_text("FAILED tests/test_t.py::test_t - app lacks ['need1.txt']\n")
named = failing_files.name_files(red_log.read_text(), False, b.wt, b.ctx.cfg)
reported = mainsweep.report_red(b.ctx.repo_root, "main", sh(["git", "rev-parse", "origin/main"], b.wt),
                                named.files, named.names, str(red_log), "test")
stop, fixers = b.ship()
h.test_result("main red: ship stops as base-red and calls no fixer",
              reported and stop is not None and stop.cls == "base-red" and fixers == 0 and b.pushed() == "",
              "reported=%s fixers=%d stop=%s" % (reported, fixers, stop))

# -- a fixer try killed mid-run: its edit is recorded and judged alone, main's test change is not judged or reverted
b = Box("killed", same_commands=False)
V1 = "def test_v():\n    pass\n"
V2 = "def test_v():\n    assert True\n"
b.base({"tests/test_v.py": V1, "need1.txt": "one\n"})
sh(["git", "fetch", "-q"], b.wt)
sh(["git", "merge", "-q", "--no-edit", "origin/main"], b.wt)
start = gitops.head_sha(b.wt)
b.flow.set_data("ship_fix", {"try_before": start, "judged": False, "recorded": False})
(b.wt / "app.txt").write_text("x half\n")
commit(b.wt, {})
edit_sha = gitops.head_sha(b.wt)
b.base({"tests/test_v.py": V2})
stop, fixers = b.ship()
rec = fix_record(b)
h.test_result("killed try: main's test change is merged, not judged and not reverted",
              "edit_judge" not in b.roles and (b.wt / "tests/test_v.py").read_text() == V2,
              "roles=%s roles-file=%s" % (b.roles, (b.wt / "tests/test_v.py").read_text()))
h.test_result("killed try: the fixer's edit is recorded with its files, end commit and stop",
              "app.txt" in rec.get("files", []) and "tests/test_v.py" not in rec.get("files", [])
              and rec.get("after") == edit_sha and rec.get("stopped") is True,
              "record=%s" % rec)
h.test_result("killed try: still red, so no second fixer call and nothing pushed",
              stopped_red(b, stop, "") and fixers == 0, "fixers=%d stop=%s" % (fixers, stop))

# -- a fixer that weakens an allowed test and writes a protected path twice: the weakened test is judged on resume
b = Box("protected-twice", same_commands=False)
b.base({"need1.txt": "one\n"})
weaken_and_protected = {"role": "fixer", "output": DONE,
                        "write_files": {TICKET: "def test_t():\n    pass\n", ".claude/flow.yaml": "provider: x\n"}}
stop, fixers = b.ship(script_calls=[weaken_and_protected, weaken_and_protected])
rec = fix_record(b)
h.test_result("protected write stop: the salvaged edit is recorded unjudged and stopped",
              stop is not None and stop.cls == "protected" and rec.get("judged") is False
              and rec.get("stopped") is True and rec.get("recorded") is True, "stop=%s record=%s" % (stop, rec))
verdict = {"edits": [{"file": TICKET, "verdict": "weakens", "reason": "r", "no_longer_proven": "the words"}]}
stop, fixers = b.ship(script_calls=[{"role": "edit_judge", "output": verdict}])
h.test_result("protected write stop: the resume judges the weakened test first, reverts it, and pushes nothing",
              stop is not None and stop.cls == "protected" and fixers == 0 and b.pushed() == ""
              and b.roles[:1] == ["edit_judge"] and (b.wt / TICKET).read_text() == TICKET_PY,
              "roles=%s stop=%s" % (b.roles, stop))

heal._sleep, runner._sleep = _REAL_SLEEPS
h.summarize_and_exit()
