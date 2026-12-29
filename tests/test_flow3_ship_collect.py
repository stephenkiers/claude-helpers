#!/usr/bin/env python3
"""
Ship asks check.collect whether the full suite runs the ticket's test files (scripts/flow3/steps/ship.py). One git
sandbox, shipped once per way check.collect can answer. The local provider and tests/flow3_fake_claude.py are used.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import dataclasses
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-shipcollect-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, gitops, heal, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import ship  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

h = Harness("flow3 ship collect")
_REAL_SLEEPS = (heal._sleep, runner._sleep)
heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

TICKET = "tests/test_t.py"
BRANCH = "flow3/1-add-feature-x"


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def commit(repo: Path, files: Dict[str, str]) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", "work"], repo)


# The sandbox. check.collect runs a script outside the worktree, which each case below rewrites.
collect_sh = TMP / "collect.sh"
origin, clone, wt = TMP / "origin.git", TMP / "clone", TMP / "wt"
yml = ("provider: local\ncheck:\n  fast: 'true'\n  full: 'exit 0'\n  tests: 'python3 {files}'\n"
       "  collect: 'sh %s {files}'\n" % collect_sh)
sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
sh(["git", "config", "user.name", "t"], clone)
sh(["git", "config", "user.email", "t@example.invalid"], clone)
commit(clone, {".claude/flow.yaml": yml, "app.txt": "start\n"})
sh(["git", "push", "-q", "origin", "main"], clone)
sh(["git", "remote", "set-head", "origin", "main"], clone)
flow = FlowDir.create("collect", 1, "Add feature X", clone)
gitops.create_worktree(clone, wt, BRANCH, "origin/main")
for key, value in (("worktree", str(wt)), ("branch", BRANCH), ("base", "main")):
    flow.set(key, value)
flow.set_data("worktree", {"base_sha": gitops.head_sha(wt)})
flow.set_data("plan", {"phase": "done", "plan": {
    "goal": "Make X possible.", "units": [{"id": "u1", "title": "X", "files": ["app.txt"]}]}})
commit(wt, {TICKET: "def test_t():\n    pass\n"})
ctx = context.build(flow)

script = TMP / "fake.json"
script.write_text(json.dumps({"calls": [], "default": {"output": {"title": "T", "body": "B"}}}))
os.environ["FLOW3_FAKE_SCRIPT"], os.environ["FLOW3_FAKE_LOG"] = str(script), str(TMP / "fake.jsonl")

# name, the check.collect script, where the ticket's test file must be listed
CASES = [
    ("a failing command", "exit 1\n", "uncollected"),
    ("a missing program", "exec /no/such/collect-program\n", "unknown"),
    ("a crashing command", "kill -KILL $$\n", "unknown"),
    ("a command that writes into the worktree", "echo junk > collect-leftover.txt\nexit 0\n", None),
]
for name, body, listed in CASES:
    collect_sh.write_text(body)
    commit(wt, {"app.txt": name + "\n"})  # new code each time, so no earlier answer applies
    stop: Optional[Exception] = None
    try:
        ship.run(ctx)
    except FlowStop as exc:
        stop = exc
    head = gitops.head_sha(wt)
    pushed = sh(["git", "for-each-ref", "--format=%(objectname)", "refs/heads/" + BRANCH], origin)
    evidence = flow.data("gate_checks") or {}
    h.test_result("T6: %s does not stop the ship" % name,
                  stop is None and pushed == head and evidence.get("head") == head,
                  "stop=%s evidence=%s" % (stop, evidence))
    collect = (evidence.get("checks") or {}).get("collect") or {}
    if listed == "uncollected":
        h.test_result("T6: %s records the file as uncollected" % name,
                      evidence.get("uncollected") == [TICKET] and collect.get("ok") is not True
                      and bool(collect.get("summary")), str(evidence))
    elif listed == "unknown":
        h.test_result("T6: %s records the file as unknown, not uncollected" % name,
                      collect.get("unknown") == [TICKET] and evidence.get("uncollected") == []
                      and collect.get("ok") is not True, str(evidence))

# A slow check.collect cannot hold the ship for files x timeout: the whole pass is bounded.
collect_sh.write_text("sleep 30\n")
commit(wt, {"tests/test_u.py": "def test_u():\n    pass\n"})
short = dataclasses.replace(ctx, cfg=dataclasses.replace(ctx.cfg, check_timeout_secs=3))
began = time.monotonic()
slow_stop: Optional[Exception] = None
try:
    ship.run(short)
except FlowStop as exc:
    slow_stop = exc
took = time.monotonic() - began
collect = ((flow.data("gate_checks") or {}).get("checks") or {}).get("collect") or {}
h.test_result("T6: a slow check.collect is cut off, and the files are unknown",
              slow_stop is None and collect.get("unknown") == [TICKET, "tests/test_u.py"]
              and "ran out of time" in str(collect.get("summary")).lower() and took < 25,
              "stop=%s took=%.1f collect=%s" % (slow_stop, took, collect))

heal._sleep, runner._sleep = _REAL_SLEEPS
h.summarize_and_exit()
