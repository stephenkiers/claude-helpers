#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/work.py: what a run of the ticket's own tests records per git tree, and how
that record is read back. One real git sandbox, walked through dirty, green, red, a new commit and a bad record.
"""
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-ticket-record-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from scripts.flow3 import context, gitops  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import work  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

# While this file exists the ticket tests are red. It is outside the repo, so the tree does not change.
RED = TMP / "red"
FLOW_YML = ("provider: local\ncheck:\n  fast: 'true'\n  full: 'true'\n"
            "  tests: \"test ! -e '%s' && true {files}\"\n" % RED)
BODY = "def test_one():\n    assert True\n"
MISNAMED = "tests/check_x.py"


def sh(args, cwd: Path) -> None:
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def commit(repo: Path, files: Dict[str, str], message: str) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", message], repo)


def sandbox():
    """A clone of a bare origin, and a flow that added two test files and one misnamed spec test."""
    origin, clone = TMP / "origin.git", TMP / "clone"
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    commit(clone, {".claude/flow.yaml": FLOW_YML, "src/a.py": "A = 1\n"}, "init")
    sh(["git", "push", "-q", "origin", "main"], clone)
    flow = FlowDir.create("ticket-record", 1, "Ticket record", clone)
    flow.set("worktree", str(clone))
    flow.set("base", "main")
    flow.set_data("worktree", {"base_sha": gitops.head_sha(clone)})
    commit(clone, {"tests/test_a.py": BODY, "tests/test_b.py": BODY, MISNAMED: BODY}, "flow work")
    flow.set("protected", [MISNAMED])
    flow.set_data("spec_tests", {"files": [MISNAMED]})
    return clone, flow, context.build(flow)


def stop_of(ctx) -> Optional[FlowStop]:
    try:
        work.require_ticket_tests_green(ctx)
    except FlowStop as exc:
        return exc
    return None


h = Harness("flow3 ticket tests record")
clone, flow, ctx = sandbox()
files = work.ticket_test_files(ctx)
h.test_result("the sandbox has ticket test files", {"tests/test_a.py", "tests/test_b.py"} <= set(files), str(files))

# -- green on a dirty worktree is not recorded -------------------------------------------------
(clone / "src" / "a.py").write_text("A = 2\n")
run, _ = work.run_ticket_tests(ctx, files)
h.test_result("dirty: the run is green and carries HEAD's tree id",
              run.ok and run.tree == gitops.tree_id(clone), repr(run))
h.test_result("dirty: every file has never passed", work.never_passed(ctx) == files, str(work.never_passed(ctx)))
h.test_result("dirty: the state is not_run", work.ticket_tests_state(ctx) == "not_run")
stop = stop_of(ctx)
said = " ".join([stop.reason, str(stop.evidence)] + [str(t) for t in stop.tried]) if stop else ""
h.test_result("dirty: the gate stops with 'check'", stop is not None and stop.cls == "check", str(stop))
h.test_result("dirty: the stop mentions uncommitted files", "uncommitted" in said, said)
sh(["git", "checkout", "--", "src/a.py"], clone)

# -- green on a clean tree, with a misnamed test file ------------------------------------------
run, _ = work.run_ticket_tests(ctx, files)
h.test_result("clean green: recorded", run.ok and work.ticket_tests_state(ctx) == "green", repr(run))
h.test_result("clean green: nothing has never passed", work.never_passed(ctx) == [], str(work.never_passed(ctx)))
work.check_ticket_tests(ctx, [])
stop = stop_of(ctx)
h.test_result("a misnamed test file does not stop the flow", stop is None, str(stop))
collection = flow.data("ticket_tests").get("collection") or {}
listed = {u["path"]: u["reason"] for u in collection.get("uncollected") or []}
h.test_result("the misnamed test file is in the collection record, with a reason",
              bool(str(listed.get(MISNAMED) or "").strip()) and collection.get("tree") == gitops.tree_id(clone),
              str(collection))

# -- the latest run on a tree wins -------------------------------------------------------------
RED.write_text("")
run, _ = work.run_ticket_tests(ctx, files)
h.test_result("green then red on the same tree reads red",
              not run.ok and work.ticket_tests_state(ctx) == "red", repr(run))
h.test_result("red: every file has never passed", work.never_passed(ctx) == files, str(work.never_passed(ctx)))
RED.unlink()
run, _ = work.run_ticket_tests(ctx, files)
h.test_result("red then green on the same tree reads green",
              run.ok and work.ticket_tests_state(ctx) == "green", repr(run))

# -- a new commit ------------------------------------------------------------------------------
commit(clone, {"src/a.py": "A = 3\n"}, "more work")
h.test_result("a new commit gives not_run", work.ticket_tests_state(ctx) == "not_run")
h.test_result("a new commit: every file has never passed", work.never_passed(ctx) == files)

# -- a malformed record ------------------------------------------------------------------------
tree = gitops.tree_id(clone)
BAD = [
    ("trees is not a mapping", "garbage"),
    ("the entry is not a mapping", {tree: "green"}),
    ("the entry is empty", {tree: {}}),
    ("ok is not a bool", {tree: {"ok": "false", "files": files, "command": "true"}}),
    ("files is not a list", {tree: {"ok": True, "files": None, "command": "true"}}),
]
for label, trees in BAD:
    flow.set_data("ticket_tests", {"trees": trees})
    try:
        state, never = work.ticket_tests_state(ctx), work.never_passed(ctx)
        h.test_result("malformed record, %s: reads as not passed" % label,
                      state != "green" and never == files, "%s %s" % (state, never))
    except Exception as exc:  # noqa: BLE001
        h.test_result("malformed record, %s: reads as not passed" % label, False, repr(exc))

if __name__ == "__main__":
    h.summarize_and_exit()
