#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/work.py require_tests_command: ticket test files that `check.tests` cannot
run stop the flow with a `config` stop that names them and the command that fixes it.
"""
import dataclasses
import os
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-ticket-config-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from scripts.flow3 import context, gitops  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import work  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

FLOW_YML = "provider: local\ncheck:\n  fast: 'true'\n  full: 'true'\n"


def sh(args, cwd: Path) -> None:
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def sandbox_ctx():
    """A one-commit repo with no check.tests, and the context of a flow on it."""
    repo = TMP / "repo"
    sh(["git", "init", "--bare", "-q", "-b", "main", str(TMP / "origin.git")], TMP)
    sh(["git", "clone", "-q", str(TMP / "origin.git"), str(repo)], TMP)
    sh(["git", "config", "user.name", "t"], repo)
    sh(["git", "config", "user.email", "t@example.invalid"], repo)
    (repo / ".claude").mkdir()
    (repo / ".claude" / "flow.yaml").write_text(FLOW_YML)
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", "init"], repo)
    flow = FlowDir.create("ticket-config", 1, "Ticket config", repo)
    flow.set("worktree", str(repo))
    flow.set("base", "main")
    flow.set_data("worktree", {"base_sha": gitops.head_sha(repo)})
    return context.build(flow)


def stop_of(ctx, files: List[str]) -> Optional[FlowStop]:
    try:
        work.require_tests_command(ctx, files)
    except FlowStop as exc:
        return exc
    return None


h = Harness("flow3 ticket tests config stop")
ctx = sandbox_ctx()

# -- no check.tests at all ---------------------------------------------------------------------
FILES = ["tests/test_alpha.py", "tests/test_beta.py"]
stop = stop_of(ctx, FILES)
reason = stop.reason if stop else ""
h.test_result("no check.tests: the stop is class config", stop is not None and stop.cls == "config",
              str(stop))
h.test_result("no check.tests: says it is about the ticket's own tests and check.tests",
              "the ticket's own tests" in reason and "check.tests" in reason, reason)
h.test_result("no check.tests: lists every file", all(f in reason for f in FILES), reason)
hints = work.tests_command_hint(FILES, ctx.repo_root)
h.test_result("no check.tests: contains the tests-command line", all(line in reason for line in hints), reason)
h.test_result("no check.tests: does not claim nothing has been spent",
              stop is not None and "nothing has been spent" not in reason.lower(), reason)
h.test_result("no check.tests and no files: no stop", stop_of(ctx, []) is None)

# -- a per-pattern check.tests that misses one file --------------------------------------------
ctx.cfg = dataclasses.replace(ctx.cfg, check_tests=None, check_tests_by_pattern=(("*.py", "true {files}"),))
MISSED = "crate/alpha_test.rs"
stop = stop_of(ctx, ["tests/test_alpha.py", MISSED])
reason = stop.reason if stop else ""
h.test_result("per-pattern miss: config stop naming the missed file",
              stop is not None and stop.cls == "config" and MISSED in reason, str(stop))
hints = work.tests_command_hint([MISSED], ctx.repo_root)
h.test_result("per-pattern miss: contains the tests-command line for it",
              all(line in reason for line in hints), reason)
h.test_result("per-pattern miss: does not claim nothing has been spent",
              stop is not None and "nothing has been spent" not in reason.lower(), reason)
h.test_result("per-pattern covering every file: no stop", stop_of(ctx, ["tests/test_alpha.py"]) is None)

if __name__ == "__main__":
    h.summarize_and_exit()
