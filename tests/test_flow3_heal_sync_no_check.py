#!/usr/bin/env python3
"""
heal.sync_base(check_after=False) keeps a resolved merge without checking it; by default it still checks, and
every `check` event names the command that ran. No real model: FLOW3_CLAUDE_BIN is tests/flow3_fake_claude.py.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, gitops, heal  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

h = Harness("flow3 heal sync_base without a check")


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def conflicted_box(name: str) -> Tuple[Any, Path, str, Path]:
    """A branch that conflicts with its base, a check that is always red (and counts runs), a resolver that fixes."""
    ctl = TMP / (name + "-ctl")
    ctl.mkdir()
    runs = ctl / "runs"
    command = "echo x >> %s; exit 1" % runs
    yml = "provider: local\ncheck:\n  fast: '%s'\n  full: '%s'\n" % (command, command)
    origin, clone, other = TMP / (name + "-origin.git"), TMP / name, TMP / (name + "-other")
    fresh_repo(TMP, origin, clone, {".claude/flow.yaml": yml, "shared.txt": "base\n"}, set_head=True)
    sh(["git", "checkout", "-q", "-b", "flow/x"], clone)
    (clone / "shared.txt").write_text("mine\n")
    sh(["git", "commit", "-q", "-am", "own work"], clone)
    sh(["git", "clone", "-q", str(origin), str(other)], TMP)
    sh(["git", "config", "user.name", "o"], other)
    sh(["git", "config", "user.email", "o@example.invalid"], other)
    (other / "shared.txt").write_text("theirs\n")
    sh(["git", "commit", "-q", "-am", "upstream work"], other)
    sh(["git", "push", "-q", "origin", "main"], other)
    flow = FlowDir.create(name, 1, "Heal " + name, clone)
    flow.set("worktree", str(clone))
    flow.set("base", "main")
    script = ctl / "script.json"
    script.write_text(json.dumps({"calls": [{"role": "conflict_resolver", "write_files": {"shared.txt": "both\n"},
                                             "output": {"status": "done", "summary": "kept both"}}]}))
    os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
    os.environ["FLOW3_FAKE_LOG"] = str(ctl / "log.jsonl")
    return context.build(flow), clone, command, runs


def check_events(ctx: Any) -> List[Dict[str, Any]]:
    return [e for e in ctx.flow.events() if e["kind"] == "check"]


# check_after=False: the check would be red, so keeping the merge proves it was not consulted.
ctx, clone, command, runs = conflicted_box("nocheck")
try:
    merged: Any = heal.sync_base(ctx, check_after=False)
except (TypeError, FlowStop) as exc:
    merged = exc
h.test_result("check_after=False: the resolved merge is kept",
              merged is True and (clone / "shared.txt").read_text() == "both\n"
              and len(sh(["git", "log", "-1", "--format=%p"], clone).split()) == 2
              and gitops.changed_files(clone) == [], repr(merged))
h.test_result("check_after=False: the resolved files are recorded",
              [m["files"] for m in ctx.flow.data("base_conflicts").get("merges") or []] == [["shared.txt"]],
              str(ctx.flow.data("base_conflicts")))
h.test_result("check_after=False: no check runs",
              not runs.exists() and check_events(ctx) == [], str(check_events(ctx)))

# Default: still checked; a red check undoes the merge.
ctx, clone, command, runs = conflicted_box("checked")
pre = gitops.head_sha(clone)
try:
    heal.sync_base(ctx)
    stop = None
except FlowStop as exc:
    stop = exc
h.test_result("default: a red check stops as conflict and undoes the merge",
              stop is not None and stop.cls == "conflict" and runs.exists()
              and gitops.head_sha(clone) == pre and gitops.changed_files(clone) == [], str(stop))
events = check_events(ctx)
h.test_result("every check event names the command that ran",
              bool(events) and all(e.get("command") == command for e in events), str(events))

if __name__ == "__main__":
    h.summarize_and_exit()
