#!/usr/bin/env python3
"""
The changed lines the flow3 ship stage records for ticket metrics. Local provider with a temp bare origin and
a scripted fake `claude`. No network.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-shipmetrics-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "check-queue")

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, gitops, heal, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import ship  # noqa: E402

h = Harness("flow3 ship metrics")
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]


def _ship_records_changed_lines() -> None:
    script = TMP / "script.json"
    script.write_text(json.dumps({"calls": [], "default": {"mode": "ok", "output": {"title": "T", "body": "B"}}}))
    os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
    os.environ["FLOW3_FAKE_LOG"] = str(TMP / "log.jsonl")

    yml = "provider: local\ncheck:\n  fast: 'true'\n  full: 'true'\n"
    clone = TMP / "repo"
    fresh_repo(TMP, TMP / "origin.git", clone, {".claude/flow.yaml": yml, "README.md": "hi\n"}, set_head=True)
    flow = FlowDir.create("sm1", 1, "Add feature X", clone)
    branch = "flow3/1-add-feature-x"
    wt = TMP / "wt"
    gitops.create_worktree(clone, wt, branch, "origin/main")
    flow.set("worktree", str(wt))
    flow.set("branch", branch)
    flow.set("base", "main")
    (wt / "x.py").write_text("a = 1\nb = 2\n")  # left uncommitted: ship commits it

    assert ship.run(context.build(flow)).kind == "done"

    head = gitops.head_sha(wt)
    assert flow.data("ship")["head"] == head
    changed = [e for e in flow.events() if e.get("kind") == "changed_lines"]
    assert len(changed) == 1, changed
    assert changed[0]["at"] == "ship" and changed[0]["head"] == head, changed
    assert "error" not in changed[0], changed
    assert changed[0]["code_added"] == 2 and changed[0]["test_added"] == 0, changed


NAME = "T16 ship records a changed_lines event at 'ship' for the shipped head"
try:
    _ship_records_changed_lines()
except Exception:  # noqa: BLE001
    h.test_result(NAME, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
else:
    h.test_result(NAME, True)

h.summarize_and_exit()
