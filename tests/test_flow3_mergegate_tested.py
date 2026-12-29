#!/usr/bin/env python3
"""
The merge gate says what was tested on the tree it shows (#1166): the Check rows from recorded events, and the
NOT TESTED banner from a real ship to a new commit. One git sandbox, with the local provider and
tests/flow3_fake_claude.py.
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
TMP = Path(temp_dir(prefix="flow3-mgtested-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, gate_checks, gitops, heal, mergegate, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import ship  # noqa: E402

h = Harness("flow3 mergegate tested")
_REAL_SLEEPS = (heal._sleep, runner._sleep)
heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

A, B = "a" * 40, "b" * 40


# -- T8: the Check rows, from events and records alone
def ev(kind: str, mode: str, tree: str, ok: Any = True) -> Dict[str, Any]:
    out: Dict[str, Any] = {"kind": kind, "mode": mode, "tree": tree}
    if ok is not None:
        out["ok"] = ok
    return out


def record(ok: bool) -> Dict[str, Any]:
    return {"trees": {A: {"ok": ok, "files": ["tests/test_t.py"], "command": "python3 tests/test_t.py"}}}


def rows(lines: List[str], name: str) -> List[str]:
    """The lines below the banner that name this check."""
    others = {"fast", "full", "tests"} - {name}
    body = [ln.lower() for ln in lines if not ln.strip().startswith("NOT TESTED")]
    return [ln for ln in body if name in ln and (name != "tests" or not any(o in ln for o in others))]


GREEN_FAST = {"tree": A, "head": "c" * 40, "base_synced": False, "uncollected": [],
              "checks": {"fast": {"ok": True, "command": "just lint", "skipped": ""}}}

# (name, events, evidence, ticket-test record, row, text the row has, text no such row has)
CASES: List[Any] = [
    ("a reused red is FAILED", [ev("check_reused", "full", A, False)], {}, {}, "full", "failed", "passed"),
    ("a reused event with no ok is not run", [ev("check_reused", "fast", A, None)], {}, {}, "fast", "not run",
     "passed"),
    ("a pass on an older tree is not run on this tree", [ev("check", "full", B)], {}, {}, "full",
     "not run on this tree", "passed"),
    ("green evidence alone reads passed", [], GREEN_FAST, {}, "fast", "passed", "failed"),
    ("a newer red event beats green evidence", [ev("check", "fast", A, False)], GREEN_FAST, {}, "fast", "failed",
     "passed"),
    ("a green tests event with a green record reads passed", [ev("check", "tests", A)], {}, record(True), "tests",
     "passed", "failed"),
    ("a green tests event with a red record is not passed", [ev("check", "tests", A)], {}, record(False), "tests",
     "", "passed"),
    ("a green tests-2 event with no record is not passed", [ev("check", "tests-2", A)], {}, {"trees": {}}, "tests",
     "", "passed"),
]

for name, events, evidence, ticket_tests, row, has, lacks in CASES:
    try:
        lines = gate_checks.check_lines(events, shown_tree=A, evidence=evidence, ticket_tests=ticket_tests,
                                        full_on_record=False, has_spec_files=True, has_tests_command=True,
                                        full_command="just check")
        found = rows(lines, row)
        ok = bool(found) and any(has in ln for ln in found) and not any(lacks in ln for ln in found)
        h.test_result("T8: " + name, ok, "\n".join(lines))
    except Exception as exc:  # noqa: BLE001
        h.test_result("T8: " + name, False, repr(exc))


# -- T7: from a real ship, through a red and a green full check, to a new commit
TICKET_PY = '''import glob, sys
have = open("app.txt").read().split()
if [p for p in glob.glob("need*.txt") if open(p).read().strip() not in have]:
    print("FAILED tests/test_t.py::test_t - app lacks a word")
    sys.exit(1)
def test_t():
    pass
'''


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def commit(repo: Path, files: Dict[str, str]) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", "work"], repo)


origin, clone, other, wt = TMP / "origin.git", TMP / "clone", TMP / "other", TMP / "wt"
sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
for repo in (clone, other):
    sh(["git", "clone", "-q", str(origin), str(repo)], TMP)
    sh(["git", "config", "user.name", "t"], repo)
    sh(["git", "config", "user.email", "t@example.invalid"], repo)
    if repo == clone:
        commit(clone, {".claude/flow.yaml": "provider: local\ncheck:\n  fast: 'python3 tests/test_t.py'\n"
                                            "  full: 'just check'\n  tests: 'python3 {files}'\n",
                       "app.txt": "start\n"})
        sh(["git", "push", "-q", "origin", "main"], clone)
        sh(["git", "remote", "set-head", "origin", "main"], clone)
flow = FlowDir.create("tested", 1, "Add feature X", clone)
branch = "flow3/1-add-feature-x"
gitops.create_worktree(clone, wt, branch, "origin/main")
for key, value in (("worktree", str(wt)), ("branch", branch), ("base", "main")):
    flow.set(key, value)
flow.set_data("worktree", {"base_sha": gitops.head_sha(wt)})
flow.set_data("plan", {"phase": "done", "plan": {
    "goal": "Make X possible.", "units": [{"id": "u1", "title": "X", "files": ["app.txt"]}]}})
commit(wt, {"app.txt": "x\n", "tests/test_t.py": TICKET_PY})
ctx = context.build(flow)
# The base moves, so the ticket's test is red at ship and the one fixer changes app.txt.
sh(["git", "pull", "-q"], other)
commit(other, {"need1.txt": "one\n"})
sh(["git", "push", "-q", "origin", "main"], other)
(TMP / "script.json").write_text(json.dumps({
    "calls": [{"role": "fixer", "output": {"status": "done", "summary": "did it"},
               "write_files": {"app.txt": "x one\n"}}],
    "default": {"output": {"title": "T", "body": "B"}}}))
os.environ["FLOW3_FAKE_SCRIPT"] = str(TMP / "script.json")
os.environ["FLOW3_FAKE_LOG"] = str(TMP / "log.jsonl")


def section() -> List[str]:
    return mergegate.check_section(flow, repo=ctx.repo, has_tests_command=True, full_command="just check")


def banner(lines: List[str]) -> bool:
    return bool(lines) and lines[0].strip().startswith("NOT TESTED")


def full_result(ok: bool) -> None:
    flow.event("check", mode="full", ok=ok, exit_code=0 if ok else 1, timed_out=False, tree=gitops.tree_id(wt),
               output="", command="just check")


try:
    ship.run(ctx)
    lines = section()
    text = "\n".join(lines)
    h.test_result("T7: the shown tree is the shipped tree", mergegate.shown_tree(flow) == gitops.tree_id(wt), text)
    h.test_result("T7: NOT TESTED after ship", banner(lines), text)
    h.test_result("T7: the shipped fix is named as not reviewed",
                  "app.txt" in text and "not reviewed" in text.lower(), text)

    full_result(False)
    lines = section()
    h.test_result("T7: NOT TESTED and FAILED after a red full check",
                  banner(lines) and any("FAILED" in ln for ln in lines), "\n".join(lines))

    full_result(True)
    lines = section()
    h.test_result("T7: no banner after a green full check on the shown tree",
                  bool(lines) and "NOT TESTED" not in "\n".join(lines), "\n".join(lines))

    commit(wt, {"later.txt": "later\n"})
    gitops.push(wt, branch)
    flow.set_data("ship", {**flow.data("ship"), "head": gitops.head_sha(wt)})
    lines = section()
    h.test_result("T7: the banner is back when a new commit changes the tree", banner(lines), "\n".join(lines))
except Exception as exc:  # noqa: BLE001 - includes a FlowStop from ship
    h.test_result("T7: the gate transition runs", False, repr(exc))

heal._sleep, runner._sleep = _REAL_SLEEPS
h.summarize_and_exit()
