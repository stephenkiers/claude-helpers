#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/work.py ticket_test_files: the spec files plus the test files the flow
added or modified, read from a real git sandbox.
"""
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="flow3-ticket-tests-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")

from scripts.flow3 import context, gitops  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import work  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

FLOW_YML = "provider: local\ncheck:\n  fast: 'true'\n  full: 'true'\n"


def sh(args, cwd: Path) -> None:
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def write(repo: Path, files: Dict[str, str]) -> None:
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def commit(repo: Path, message: str) -> None:
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", message], repo)


def sandbox(name: str, base: Dict[str, str]):
    """A clone of a bare origin holding `base` on main, and a flow whose base is that commit."""
    origin, clone = TMP / (name + "-origin.git"), TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    write(clone, dict(base, **{".claude/flow.yaml": FLOW_YML}))
    commit(clone, "init")
    sh(["git", "push", "-q", "origin", "main"], clone)
    flow = FlowDir.create(name, 1, "Ticket " + name, clone)
    flow.set("worktree", str(clone))
    flow.set("base", "main")
    flow.set_data("worktree", {"base_sha": gitops.head_sha(clone)})
    return clone, flow


def body(tag: str) -> str:
    """Enough distinct lines that git still sees a rename after one line is edited."""
    return "".join("def test_%s_%d():\n    assert %d\n" % (tag, i, i + 1) for i in range(8))


h = Harness("flow3 ticket test files")

# -- spec files plus added, modified and renamed test files ------------------------------------
clone, flow = sandbox("tt-mixed", {"tests/test_mod.py": body("mod"), "tests/test_old.py": body("old"),
                                   "tests/test_gone.py": body("gone"), "tests/test_same.py": body("same"),
                                   "src/a.py": "A = 1\n"})
sh(["git", "mv", "tests/test_old.py", "tests/test_renamed.py"], clone)
sh(["git", "rm", "-q", "tests/test_gone.py"], clone)
write(clone, {"tests/test_renamed.py": body("old") + "# edited\n",
              "tests/test_mod.py": body("mod") + "# edited\n",
              "tests/test_added.py": body("added"),
              "tests/test_z_spec.py": body("spec"),
              "src/a.py": "A = 2\n"})
commit(clone, "flow work")
# Unsorted, and one of them is also an added file, so it must appear once.
SPEC = ["tests/test_z_spec.py", "tests/test_added.py"]
flow.set("protected", SPEC)
flow.set_data("spec_tests", {"files": SPEC})
got = work.ticket_test_files(context.build(flow))
want = ["tests/test_added.py", "tests/test_mod.py", "tests/test_renamed.py", "tests/test_z_spec.py"]
h.test_result("spec, added, modified and renamed test files: sorted, once each, no deleted file",
              got == want, str(got))

# -- only a helper changed under tests/, then an unreadable base -------------------------------
clone, flow = sandbox("tt-helper", {"tests/_helpers.py": "X = 1\n"})
write(clone, {"tests/_helpers.py": "X = 2\n"})
commit(clone, "flow work")
got = work.ticket_test_files(context.build(flow))
h.test_result("a changed helper under tests/ with no spec files gives an empty list", got == [], str(got))

flow.set("base", "no-such-branch")
flow.set_data("worktree", {"base_sha": "0" * 40})
ctx = context.build(flow)
try:
    result = "returned %r" % (work.ticket_test_files(ctx),)
    raised = False
except (gitops.GitError, FlowStop) as exc:
    result, raised = str(exc), True
h.test_result("an unreadable base raises", raised, result)

if __name__ == "__main__":
    h.summarize_and_exit()
