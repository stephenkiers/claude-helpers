#!/usr/bin/env python3
"""run_all.suite_env pins the check queue's env so the developer's shell cannot leak into suites (#605)."""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

import run_all  # noqa: E402

h = Harness("run_all check-queue env")


def under(path, root):
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


real_home = Path.home()
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "5"
os.environ["CLAUDE_CHECK_QUEUE_HELD"] = "x"
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(real_home / ".claude" / "claude-helpers" / "check-queue")
os.environ["FLOW3_CONFIG_HOME"] = str(real_home / ".claude" / "claude-helpers")
os.environ["FLOW3_HOME"] = str(real_home / ".claude" / "flow3")
os.environ["TOWER_HOME"] = str(real_home / ".claude" / "tower")

with tempfile.TemporaryDirectory() as tmp_home:
    env = run_all.suite_env(tmp_home)
    h.test_result("an ambient CLAUDE_CHECK_MAX_CONCURRENT is forced to '0'",
                  env.get("CLAUDE_CHECK_MAX_CONCURRENT") == "0", str(env.get("CLAUDE_CHECK_MAX_CONCURRENT")))
    h.test_result("CLAUDE_CHECK_QUEUE_HELD is removed", "CLAUDE_CHECK_QUEUE_HELD" not in env)
    h.test_result("CLAUDE_CHECK_QUEUE_DIR is under the temp HOME",
                  under(env.get("CLAUDE_CHECK_QUEUE_DIR", "/"), tmp_home), str(env.get("CLAUDE_CHECK_QUEUE_DIR")))
    h.test_result("FLOW3_CONFIG_HOME is under the temp HOME",
                  under(env.get("FLOW3_CONFIG_HOME", "/"), tmp_home), str(env.get("FLOW3_CONFIG_HOME")))
    h.test_result("HOME is still the temp HOME", env.get("HOME") == str(tmp_home))
    h.test_result("CLAUDE_TESTS_ISOLATED is set to '1'", env.get("CLAUDE_TESTS_ISOLATED") == "1",
                  str(env.get("CLAUDE_TESTS_ISOLATED")))
    h.test_result("an ambient FLOW3_HOME is dropped", "FLOW3_HOME" not in env)
    h.test_result("an ambient TOWER_HOME is dropped", "TOWER_HOME" not in env)

for name in ("CLAUDE_CHECK_MAX_CONCURRENT", "CLAUDE_CHECK_QUEUE_HELD", "CLAUDE_CHECK_QUEUE_DIR", "FLOW3_CONFIG_HOME",
             "FLOW3_HOME", "TOWER_HOME"):
    os.environ.pop(name, None)
with tempfile.TemporaryDirectory() as tmp_home:
    env = run_all.suite_env(tmp_home)
    h.test_result("with nothing ambient, CLAUDE_CHECK_MAX_CONCURRENT is still '0'",
                  env.get("CLAUDE_CHECK_MAX_CONCURRENT") == "0", str(env.get("CLAUDE_CHECK_MAX_CONCURRENT")))
    h.test_result("with nothing ambient, both directories are still under the temp HOME",
                  under(env.get("CLAUDE_CHECK_QUEUE_DIR", "/"), tmp_home)
                  and under(env.get("FLOW3_CONFIG_HOME", "/"), tmp_home))
    h.test_result("with nothing ambient, CLAUDE_TESTS_ISOLATED is still '1'",
                  env.get("CLAUDE_TESTS_ISOLATED") == "1")
    h.test_result("with nothing ambient, FLOW3_HOME and TOWER_HOME are still absent",
                  "FLOW3_HOME" not in env and "TOWER_HOME" not in env)

h.summarize_and_exit()
