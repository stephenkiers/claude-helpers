#!/usr/bin/env python3
"""
The spec_tests stage needs `check.tests` to run the ticket's own tests: with planned test files and no
command it stops as `config` before any model call, and never offers check.fast in its place.
No real model is called: FLOW3_CLAUDE_BIN is tests/flow3_fake_claude.py.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path
from typing import Optional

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
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, gitops, heal, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import spec_tests, work  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("flow3 spec tests require check.tests")

FAST = "true FASTCHECKMARK"
FILES = ["tests/test_a.py", "web/a.test.ts"]
PLAN = {
    "goal": "g", "non_goals": [], "acceptance_criteria": [{"id": "ac1", "text": "it works"}],
    "units": [{"id": "u1", "title": "first", "files": ["src/a.py"], "steps": ["write"], "acceptance": ["ac1"]}],
    "interfaces": [{"name": "f", "signature": "def f(x: int) -> int", "file": "src/a.py"}],
    "test_spec": [{"id": "t%d" % i, "behaviour": "f doubles its input", "test_file": f}
                  for i, f in enumerate(FILES, 1)],
    "untestable_reason": "", "existing_test_edits": [],
}
YML = ["provider: local", "check:", "  fast: '%s'" % FAST, "  full: 'true'", "  timeout_secs: 60",
       "budget:", "  soft_usd: 15.0", "  hard_usd: 40.0"]

clone = TMP / "repo"
fresh_repo(TMP, TMP / "origin.git", clone,
           {".claude/flow.yaml": "\n".join(YML) + "\n", "README.md": "hi\n"}, set_head=True)
flow = FlowDir.create("require-cmd", 1, "Ticket require-cmd", clone)
flow.set("worktree", str(clone))
flow.set("base", "main")
flow.set_data("worktree", {"base_sha": gitops.head_sha(clone)})
flow.set_data("plan", {"phase": "done", "plan": PLAN})
ctx = context.build(flow)

# An author that would succeed, so a stage that wrongly goes on is seen by its launches and prompts.
log = TMP / "launches.jsonl"
script = TMP / "script.json"
script.write_text(json.dumps({"calls": [], "default": {
    "write_files": {f: "// t\n" if f.endswith(".ts") else "# t\n" for f in FILES},
    "output": {"status": "done", "summary": "wrote the tests"}}}))
os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
os.environ["FLOW3_FAKE_LOG"] = str(log)

stop: Optional[FlowStop] = None
try:
    spec_tests.run(ctx)
except FlowStop as exc:
    stop = exc
launches = [json.loads(x) for x in log.read_text().splitlines() if x.strip()] if log.exists() else []
reason = stop.reason if stop else ""

h.test_result("T9: planned test files and no check.tests stop as config",
              stop is not None and stop.cls == "config", str(stop))
h.test_result("T9: the stop happens before any model call", launches == [], "%d launches" % len(launches))
h.test_result("T9: no author prompt offers check.fast as the way to run the tests",
              not any("FASTCHECKMARK" in x["prompt"] for x in launches))
h.test_result("T9: the stop says what cannot run and names check.tests and every file",
              all(m in reason for m in ["the ticket's own tests", "check.tests"] + FILES), reason)
h.test_result("T9: the stop gives each command that saves the fix",
              all(line in reason for line in work.tests_command_hint(FILES, ctx.repo_root)), reason)

if __name__ == "__main__":
    h.summarize_and_exit()
