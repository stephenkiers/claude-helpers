#!/usr/bin/env python3
"""run_all.suite_env marks the child as isolated and drops FLOW3_HOME and TOWER_HOME (#794)."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

import run_all  # noqa: E402

h = Harness("run_all isolation env")

with tempfile.TemporaryDirectory() as ambient, tempfile.TemporaryDirectory() as tmp:
    os.environ["FLOW3_HOME"] = str(Path(ambient) / "flow3")
    os.environ["TOWER_HOME"] = str(Path(ambient) / "tower")
    os.environ["CLAUDE_TESTS_ISOLATED"] = "0"
    env = run_all.suite_env(Path(tmp))
    h.test_result("CLAUDE_TESTS_ISOLATED is forced to '1'",
                  env.get("CLAUDE_TESTS_ISOLATED") == "1", str(env.get("CLAUDE_TESTS_ISOLATED")))
    h.test_result("an ambient FLOW3_HOME is removed", "FLOW3_HOME" not in env, str(env.get("FLOW3_HOME")))
    h.test_result("an ambient TOWER_HOME is removed", "TOWER_HOME" not in env, str(env.get("TOWER_HOME")))

for name in ("FLOW3_HOME", "TOWER_HOME", "CLAUDE_TESTS_ISOLATED"):
    os.environ.pop(name, None)
with tempfile.TemporaryDirectory() as tmp:
    env = run_all.suite_env(Path(tmp))
    h.test_result("with nothing ambient, CLAUDE_TESTS_ISOLATED is still '1'",
                  env.get("CLAUDE_TESTS_ISOLATED") == "1", str(env.get("CLAUDE_TESTS_ISOLATED")))

h.summarize_and_exit()
