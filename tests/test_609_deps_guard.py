#!/usr/bin/env python3
"""
The deps guard's miss details and the recommended deps-ensure command (#609, review r0-7, r0-13, r0-49).

- The absent-stamp miss says to run deps ensure, as the agreed interface requires.
- GATE_SETUP_DEPS_ENSURE, run from a PR worktree that has a decoy scripts/workflow package, runs the installed
  claude-helpers CLI and never the decoy.

Run with: python3 tests/test_609_deps_guard.py
"""

import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from _test_harness import Harness
from workflow import gate_reuse
from workflow.gate_reuse import GATE_SETUP_DEPS_ENSURE, Miss

h = Harness("GATE REUSE DEPS GUARD")

HELPERS_DIR = Path(__file__).resolve().parent.parent
NPM = {"package-lock.json": '{"lockfileVersion": 3}\n'}


def _git(cwd, *args):
    git_env = {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(
        ["git", *args], cwd=str(cwd), env={**os.environ, **git_env},
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _repo(root, lockfiles):
    """A clone on 'feature' with `lockfiles` committed."""
    seed = root / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "README.md").write_text("base\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "init")
    origin = root / "origin.git"
    _git(root, "clone", "-q", "--bare", str(seed), str(origin))
    work = root / "work"
    _git(root, "clone", "-q", str(origin), str(work))
    _git(work, "checkout", "-q", "-b", "feature")
    (work / "feature.txt").write_text("one\n")
    for name, content in lockfiles.items():
        (work / name).write_text(content)
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "feature")
    return work.resolve()


def test_absent_stamp_detail_says_run_deps_ensure():
    with tempfile.TemporaryDirectory() as tmp:
        work = _repo(Path(tmp), NPM)
        result = gate_reuse._deps_guard(work)
        h.test_result("absent stamp: Miss('deps-unstamped')",
                      isinstance(result, Miss) and result.reason == "deps-unstamped", f"result={result}")
        h.test_result("absent stamp: the detail contains 'run deps ensure'",
                      isinstance(result, Miss) and "run deps ensure" in result.detail, f"result={result}")


def test_deps_ensure_ignores_pr_worktree_scripts_package():
    with tempfile.TemporaryDirectory() as tmp:
        work = _repo(Path(tmp), {})
        # A decoy that would write the marker if it were imported in place of the installed package.
        decoy = work / "scripts" / "workflow"
        decoy.mkdir(parents=True)
        (decoy / "__init__.py").write_text("")
        (decoy / "cli.py").write_text(
            "import os, pathlib\n"
            "pathlib.Path(os.environ['DECOY_MARKER']).write_text('decoy ran\\n')\n"
        )
        marker = Path(tmp) / "decoy-marker"
        env = {
            **os.environ,
            "CLAUDE_HELPERS_DIR": str(HELPERS_DIR),
            "MERGE_QUEUE_MAIN_WORKTREE": str(work),
            "DECOY_MARKER": str(marker),
        }
        env.pop("PYTHONPATH", None)
        subprocess.run(["sh", "-c", GATE_SETUP_DEPS_ENSURE], cwd=str(work), env=env,
                       capture_output=True, text=True, timeout=120)
        h.test_result("deps ensure from a PR worktree with a decoy scripts/workflow: the decoy does not run",
                      not marker.exists(), f"marker exists={marker.exists()}")

        # The old form (cwd on sys.path) does run the decoy, so the check above has teeth.
        old_form = ('PYTHONPATH="$CLAUDE_HELPERS_DIR" python3 -m scripts.workflow.cli deps ensure '
                    '--worktree . --main-worktree "$MERGE_QUEUE_MAIN_WORKTREE"')
        subprocess.run(["sh", "-c", old_form], cwd=str(work), env=env, capture_output=True, text=True, timeout=120)
        h.test_result("the old form imports the decoy (the test is sensitive to the cwd on sys.path)",
                      marker.exists(), f"marker exists={marker.exists()}")


for test in (test_absent_stamp_detail_says_run_deps_ensure, test_deps_ensure_ignores_pr_worktree_scripts_package):
    try:
        test()
    except Exception:
        h.test_result(test.__name__, False, traceback.format_exc())

h.summarize_and_exit()
