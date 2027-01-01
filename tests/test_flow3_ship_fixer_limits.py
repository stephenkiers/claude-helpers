#!/usr/bin/env python3
"""
The fixer ship calls when the ticket's own tests are red is held to the ticket's limits (#1166). One git
sandbox, shipped once. The local provider and tests/flow3_fake_claude.py are used.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-shipfixlimits-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, gitops, heal, questions, record, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import ship, work  # noqa: E402
from scripts.flow3.types import Answer, FlowStop  # noqa: E402

h = Harness("flow3 ship fixer limits")
_REAL_SLEEPS = (heal._sleep, runner._sleep)
heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

# The ticket's spec test: app.txt must hold the word in every need*.txt the base has brought in.
TICKET = "tests/test_t.py"
TICKET_PY = '''import glob, sys
have = open("app.txt").read().split()
if [p for p in glob.glob("need*.txt") if open(p).read().strip() not in have]:
    print("FAILED tests/test_t.py::test_t - app lacks a word")
    sys.exit(1)
def test_t():
    pass
'''
GOAL = "Make the zebra export possible."
CRITERION = "The export keeps every walrus row."
NON_GOAL = "No pelican import is added."
SETTLED = "Use the otter format."
ANSWER = "Never drop the heron column."


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def commit(repo: Path, files: Dict[str, str]) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", "work"], repo)


origin, clone, wt = TMP / "origin.git", TMP / "clone", TMP / "wt"
sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
sh(["git", "config", "user.name", "t"], clone)
sh(["git", "config", "user.email", "t@example.invalid"], clone)
yml = "provider: local\ncheck:\n  fast: 'true'\n  full: 'false'\n  tests: 'python3 {files}'\n"
commit(clone, {".claude/flow.yaml": yml, "app.txt": "start\n", "lib.txt": "shared\n"})
sh(["git", "push", "-q", "origin", "main"], clone)
sh(["git", "remote", "set-head", "origin", "main"], clone)

flow = FlowDir.create("limits", 1, "Add feature X", clone)
gitops.create_worktree(clone, wt, "flow3/1-add-feature-x", "origin/main")
for key, value in (("worktree", str(wt)), ("branch", "flow3/1-add-feature-x"), ("base", "main"),
                   ("protected", [TICKET])):
    flow.set(key, value)
flow.set_data("worktree", {"base_sha": gitops.head_sha(wt)})
flow.set_data("spec_tests", {"files": [TICKET]})
flow.set_data("plan", {"phase": "done", "plan": {
    "goal": GOAL, "non_goals": [NON_GOAL], "acceptance_criteria": [{"id": "A1", "text": CRITERION}],
    "units": [{"id": "u1", "title": "X", "files": ["app.txt"], "steps": ["do it"], "acceptance": ["A1"]}],
    "test_spec": [], "settled": [{"question": "Which format?", "chosen": SETTLED, "basis": "detail"}]}})
commit(wt, {"app.txt": "x\n", TICKET: TICKET_PY})
ctx = context.build(flow)
card = {"id": "Q1", "decision": "What about the columns?", "kind": "behaviour", "recommended": "keep",
        "options": [{"id": "keep", "label": "Keep", "consequence": "Columns stay."},
                    {"id": "drop", "label": "Drop", "consequence": "Columns go."}]}
questions._record(ctx, "implement", card, Answer("Q1", "keep", ANSWER, "human"))
# A decision no person made, answered by an option alone.
record.write_decision(flow, {**card, "id": "Q2", "decision": "What about the rows?"},
                      Answer("Q2", "drop", "", "assumed"), "implement")
commit(clone, {"need1.txt": "one\n"})  # the base moves, so the ticket's test is red at ship
sh(["git", "push", "-q", "origin", "main"], clone)

script, log = TMP / "script.json", TMP / "log.jsonl"
writes = {"app.txt": "x one\n", TICKET: "def test_t():\n    pass\n", "lib.txt": "tampered\n"}
script.write_text(json.dumps({
    "calls": [{"role": "fixer", "output": {"status": "done", "summary": "did it"}, "write_files": writes},
              {"role": "fixer", "output": {"status": "done", "summary": "did it"}}],
    "default": {"output": {"title": "T", "body": "B"}}}))
os.environ["FLOW3_FAKE_SCRIPT"], os.environ["FLOW3_FAKE_LOG"] = str(script), str(log)
stop = None
try:
    ship.run(ctx)
except FlowStop as exc:
    stop = exc

calls = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
prompt = next((c["prompt"] for c in calls if c["role"] == "fixer"), "")
for name, text in (("goal", GOAL), ("acceptance criterion", CRITERION), ("non-goal", NON_GOAL),
                   ("settled choice", SETTLED), ("human's answer", ANSWER)):
    h.test_result("T3: the ship fixer's prompt holds the %s" % name, text in prompt, "stop=%s" % stop)
fixer_limits = getattr(work, "fixer_limits", None)
limits = fixer_limits(ctx) if fixer_limits else ""
h.test_result("T3: the limits say to report blocked, and are in the prompt",
              "blocked" in limits.lower() and limits in prompt, limits)
h.test_result("T3: the human's answer is one line with its question",
              "The human's answers:\n- What about the columns?: %s\n\n" % ANSWER in limits, limits)
h.test_result("T3: a decision no person made is not listed as the human's",
              "Other recorded decisions:\n- What about the rows?: Drop\n\n" in limits, limits)
h.test_result("T3: the in-bounds fix ships", stop is None and (wt / "app.txt").read_text() == "x one\n",
              "stop=%s" % stop)
h.test_result("T3: the edit to the spec test is reverted", prompt != "" and (wt / TICKET).read_text() == TICKET_PY)
h.test_result("T3: the edit to a file the ticket did not change is reverted",
              prompt != "" and (wt / "lib.txt").read_text() == "shared\n")

heal._sleep, runner._sleep = _REAL_SLEEPS
h.summarize_and_exit()
