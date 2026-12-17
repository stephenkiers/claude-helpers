#!/usr/bin/env python3
"""
Tests for scripts/flow3/heal.py: a `protected` stop names the allow-list entries that match no file (#1237).
No real model is called: FLOW3_CLAUDE_BIN is tests/flow3_fake_claude.py, scripted per scenario.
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
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, heal, schemas  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import CallSpec, FlowStop  # noqa: E402

h = Harness("flow3 heal dead entries")

# T10: a prose entry matches no file, so the worker's write to the file it meant is out of bounds twice.
DEAD = "docs/adr (ADR-NNNN file holding the amendment)"

clone = TMP / "dead"
fresh_repo(TMP, TMP / "dead-origin.git", clone, {
    ".claude/flow.yaml": "provider: local\ncheck:\n  fast: 'true'\n  full: 'true'\n",
    "src/keep.py": "k\n",
    "docs/adr/ADR-0001.md": "orig\n",
}, set_head=True)
flow = FlowDir.create("dead", 1, "Heal dead entries", clone)
flow.set("worktree", str(clone))
flow.set("base", "main")

script = TMP / "script.json"
script.write_text(json.dumps({"calls": [], "default": {
    "write_files": {"docs/adr/ADR-0001.md": "amended\n"},
    "output": {"status": "done", "summary": "did it"}}}))
os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
os.environ["FLOW3_FAKE_LOG"] = str(TMP / "log.jsonl")

spec = CallSpec(role="implementer", prompt="implement the unit", schema=schemas.IMPLEMENTER,
                cwd=clone, writes=True, label="unit-1", tools=("Read", "Edit"))

stop: Optional[FlowStop] = None
try:
    heal.write_call(context.build(flow), spec, ["src/", DEAD], [], "unit 1")
except FlowStop as exc:
    stop = exc

h.test_result("T10: writing outside the list twice stops `protected`",
              stop is not None and stop.cls == "protected", repr(stop))
h.test_result("T10: the stop reason names the allowed entry that matches no file",
              stop is not None and 'allowed entry "%s" matches no file' % DEAD in stop.reason,
              stop.reason if stop else "no stop")
h.test_result("T10: an entry that matches a file is not reported as dead",
              stop is not None and 'allowed entry "src/"' not in stop.reason,
              stop.reason if stop else "no stop")


if __name__ == "__main__":
    h.summarize_and_exit()
