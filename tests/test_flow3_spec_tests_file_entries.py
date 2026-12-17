#!/usr/bin/env python3
"""
The spec_tests stage rejects a test_spec `test_file` that is not one plain path (a comma or a space, and
not a tracked file) before the test author's write call. No real model is called: FLOW3_CLAUDE_BIN is
tests/flow3_fake_claude.py, and its log shows every launch.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, gitops, heal, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import spec_tests  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
h = Harness("flow3 spec tests file entries")


def sh(args: List[str], cwd: Path) -> None:
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def run_stage(name: str, test_file: str) -> None:
    """Run the stage on a sandbox whose plan names `test_file`, and check it stops with no model launch."""
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / ".claude").mkdir()
    (clone / ".claude" / "flow.yaml").write_text(
        "provider: local\ncheck:\n  fast: 'true'\n  full: 'true'\n  timeout_secs: 60\n"
        "budget:\n  soft_usd: 15.0\n  hard_usd: 40.0\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    flow = FlowDir.create(name, 1, "Ticket " + name, clone)
    flow.set("worktree", str(clone))
    flow.set("base", "main")
    flow.set_data("worktree", {"base_sha": gitops.head_sha(clone)})
    flow.set_data("plan", {"phase": "done", "plan": {
        "goal": "g", "non_goals": [], "acceptance_criteria": [{"id": "ac1", "text": "it works"}],
        "units": [{"id": "u1", "title": "first", "files": ["src/a.py"], "steps": ["write"], "acceptance": ["ac1"]}],
        "interfaces": [{"name": "f", "signature": "def f(x: int) -> int", "file": "src/a.py"}],
        "test_spec": [{"id": "t1", "behaviour": "it works", "test_file": test_file}],
        "untestable_reason": "", "existing_test_edits": []}})

    script = TMP / (name + "-script.json")
    script.write_text(json.dumps({"calls": [], "default": {"output": {"status": "done", "summary": "done"}}}))
    log = TMP / (name + "-log.jsonl")
    os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
    os.environ["FLOW3_FAKE_LOG"] = str(log)

    stop: Optional[FlowStop] = None
    try:
        spec_tests.run(context.build(flow))
    except FlowStop as exc:
        stop = exc
    launches = log.read_text().splitlines() if log.exists() else []
    h.test_result("T11 %s: the stage stops" % name, stop is not None)
    h.test_result("T11 %s: no test author call is made" % name, launches == [], "%d launches" % len(launches))
    said = "%s %s" % (stop, stop.evidence) if stop is not None else ""
    h.test_result("T11 %s: the stop names the value" % name, test_file in said, said)


run_stage("comma", "tests/test_alpha.py, tests/test_bravo.py")
run_stage("space", "tests/test_alpha.py (new file)")

h.summarize_and_exit()
