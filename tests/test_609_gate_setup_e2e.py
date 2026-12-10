#!/usr/bin/env python3
"""
End to end (#609): in a repo that is not claude-helpers, a PR worktree installed through
GATE_SETUP_DEPS_ENSURE and checked by `checks validate` reuses the gate with no setup run; after a
tree change, setup and the gate both run. The reuse decision is not patched.

Run with: python3 tests/test_609_gate_setup_e2e.py
"""

import os
import shlex
import subprocess
import sys
import tempfile
import traceback
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from _test_harness import Harness

# Drop ambient check-queue settings; this test wants no queueing.
for _key in [k for k in os.environ if k.startswith("CLAUDE_CHECK_")]:
    del os.environ[_key]
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"

h = Harness("MERGE QUEUE GATE SETUP END TO END")


def _git(cwd, *args):
    git_env = {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(
        ["git", *args], cwd=str(cwd), env={**os.environ, **git_env},
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _setup_repo(root, check_cmd):
    """
    A bare origin, its main checkout at repo/worktrees/main (holding the untracked project.yaml),
    and a PR worktree beside it on branch 'feature', one commit ahead.
    """
    seed = root / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / ".gitignore").write_text(".claude/\nnode_modules/\n")
    (seed / "package.json").write_text('{"name": "demo", "version": "1.0.0"}\n')
    (seed / "package-lock.json").write_text(
        '{"name": "demo", "version": "1.0.0", "lockfileVersion": 3, "packages": {}}\n'
    )
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "init")
    origin = root / "origin.git"
    _git(root, "clone", "-q", "--bare", str(seed), str(origin))

    parent = root / "repo" / "worktrees"
    parent.mkdir(parents=True)
    main = parent / "main"
    _git(root, "clone", "-q", str(origin), str(main))
    (main / ".claude").mkdir()
    # Single-quoted YAML scalars: a quote inside is written twice.
    quoted_check = check_cmd.replace("'", "''")
    (main / ".claude" / "project.yaml").write_text(
        f"commands:\n  install: 'mkdir -p node_modules'\n  check: '{quoted_check}'\n"
    )

    pr = parent / "pr"
    _git(main, "worktree", "add", "-q", "-b", "feature", str(pr))
    (pr / "feature.txt").write_text("one\n")
    _git(pr, "add", "-A")
    _git(pr, "commit", "-q", "-m", "feature")
    return main, pr


def test_t6_end_to_end():
    # Imported here so a missing interface is reported as a test failure.
    from workflow import merge_queue
    from workflow.checks import validate
    from workflow.gate_reuse import GATE_SETUP_DEPS_ENSURE
    from workflow.merge_queue import MergeQueueConfig, Step, gate_setup_env, run_step

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        gate_ran = root / "gate-ran"
        setup_ran = root / "setup-ran"
        state = root / "state"
        check_cmd = f"touch {shlex.quote(str(gate_ran))}"
        main, pr = _setup_repo(root, check_cmd)

        install = run_step(
            GATE_SETUP_DEPS_ENSURE, pr, root / "install.log",
            timeout_secs=120, env=gate_setup_env(os.environ, main),
        )
        install_log = (root / "install.log").read_text()
        h.test_result("T6: deps ensure under gate_setup_env succeeds and installs",
                      install.success and (pr / "node_modules").is_dir(),
                      f"outcome={install} log={install_log}")
        stamp = Path(_git(pr, "rev-parse", "--absolute-git-dir")) / "claude-helpers" / "deps-stamp.json"
        h.test_result("T6: a deps stamp is written", stamp.is_file(), f"stamp={stamp}")

        report = validate(pr, mode="full", main_worktree=main)
        h.test_result("T6: checks validate passes and writes a full record",
                      report.get("status") == "passed" and report.get("mode_executed") == "full"
                      and report.get("satisfied_by") is not None and gate_ran.exists(),
                      f"report={report}")
        gate_ran.unlink(missing_ok=True)

        config = MergeQueueConfig(
            base="main",
            steps=[Step(cmd=check_cmd)],
            gate_setup=[GATE_SETUP_DEPS_ENSURE, f"touch {shlex.quote(str(setup_ran))}"],
        )

        def _phase7():
            with ExitStack() as stack:
                stack.enter_context(patch.object(merge_queue, "ensure_state_dir", return_value=state))
                stack.enter_context(patch.object(merge_queue, "append_queue_log", MagicMock()))
                return merge_queue._phase_run_gate_and_assertions(
                    pr=1, branch="feature", worktree=str(pr),
                    orig_head=_git(pr, "rev-parse", "HEAD"), config=config,
                    lock_fd_to_inherit=None, cwd=pr,
                    base_sha=_git(main, "rev-parse", "origin/main"), main_worktree=main,
                )

        kick, _sha, fields = _phase7()
        h.test_result("T6 unchanged tree: the gate is reused",
                      kick is None and fields.get("gate_reuse") == "reused",
                      f"kick={kick} fields={fields}")
        h.test_result("T6 unchanged tree: neither setup nor the gate runs",
                      not setup_ran.exists() and not gate_ran.exists(),
                      f"setup_ran={setup_ran.exists()} gate_ran={gate_ran.exists()}")

        (pr / "feature.txt").write_text("two\n")
        _git(pr, "commit", "-q", "-am", "change")
        setup_ran.unlink(missing_ok=True)
        gate_ran.unlink(missing_ok=True)

        kick, _sha, fields = _phase7()
        h.test_result("T6 changed tree: reuse misses",
                      fields.get("gate_reuse") == "miss:no-record",
                      f"fields={fields}")
        # No kickback means every setup command, deps ensure included, exited 0.
        h.test_result("T6 changed tree: deps ensure and the gate pass",
                      kick is None and (state / "logs" / "1-setup-0.log").is_file(),
                      f"kick={kick}")
        h.test_result("T6 changed tree: the sentinel setup and the gate both run",
                      setup_ran.exists() and gate_ran.exists(),
                      f"setup_ran={setup_ran.exists()} gate_ran={gate_ran.exists()}")


try:
    test_t6_end_to_end()
except Exception:
    h.test_result("test_t6_end_to_end", False, traceback.format_exc())

h.summarize_and_exit()
