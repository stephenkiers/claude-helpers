#!/usr/bin/env python3
"""_locked_flow's happy-path check must not depend on the repo layout of the cwd.

Runs tests/test_workflow_merge_queue_spec_blind.py as a subprocess, once from a flat
`git init` repo and once from the real checkout.
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from _test_harness import REPO_ROOT, Harness

SPEC_BLIND = REPO_ROOT / "tests" / "test_workflow_merge_queue_spec_blind.py"
PASS_LINE = "✓ _locked_flow happy path returns MERGED"
FAIL_PREFIX = "✗ _locked_flow happy path"
CHILD_TIMEOUT = 120  # seconds; a hung child is killed and reported as a failed check


def run_spec_blind(cwd, h, check):
    env = {k: v for k, v in os.environ.items() if k != "MERGE_QUEUE_CONFIG"}
    try:
        return subprocess.run(
            [sys.executable, str(SPEC_BLIND)],
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=CHILD_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        h.test_result(
            f"{check}: child test finishes within {CHILD_TIMEOUT}s",
            False,
            f"timed out; stdout tail: {exc.stdout[-500:]!r}" if exc.stdout else "timed out",
        )
        return None


h = Harness("_locked_flow layout independence")

# T1: flat repo (not under worktrees/)
with tempfile.TemporaryDirectory() as tmp:
    tmp_real = os.path.realpath(tmp)
    init = subprocess.run(
        ["git", "init"], cwd=tmp_real, capture_output=True, text=True, timeout=CHILD_TIMEOUT
    )
    h.test_result("T1 git init in temp dir", init.returncode == 0, init.stderr)
    result = run_spec_blind(tmp_real, h, "T1 flat layout")
    if result is not None:
        lines = result.stdout.splitlines()
        bad = [l for l in lines if l.startswith(FAIL_PREFIX)]
        h.test_result(
            "T1 flat layout: happy path returns MERGED",
            PASS_LINE in lines,
            f"stdout tail: {result.stdout[-500:]!r} stderr tail: {result.stderr[-500:]!r}",
        )
        h.test_result(
            "T1 flat layout: no happy path failure line",
            not bad,
            f"failing lines: {bad!r}; stderr tail: {result.stderr[-500:]!r}",
        )

# T2: the repo checkout itself
result = run_spec_blind(REPO_ROOT, h, "T2 repo checkout")
if result is not None:
    h.test_result(
        "T2 repo checkout: happy path returns MERGED",
        PASS_LINE in result.stdout.splitlines(),
        f"stdout tail: {result.stdout[-500:]!r}",
    )
    h.test_result(
        "T2 repo checkout: exit code 0",
        result.returncode == 0,
        f"exit {result.returncode}; stderr tail: {result.stderr[-500:]!r}",
    )

h.summarize_and_exit()
