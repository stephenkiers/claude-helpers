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
# Upper bound, not a measured runtime: the spec-blind child has not been timed here,
# so 120s is a generous ceiling chosen to avoid flaky "timed out" on slow CI machines.
# A hung child is killed and reported as a failed check.
CHILD_TIMEOUT = 120  # seconds
GIT_INIT_TIMEOUT = 30  # seconds; git init is local and should finish almost instantly


def _tail(data, limit=500):
    """Return the last `limit` characters of subprocess output, decoding bytes if needed."""
    if not data:
        return ""
    if isinstance(data, bytes):
        data = data.decode(errors="replace")
    return data[-limit:]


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
            f"timed out; stdout tail: {_tail(exc.stdout)!r}; stderr tail: {_tail(exc.stderr)!r}",
        )
        return None


h = Harness("_locked_flow layout independence")

# T1: flat repo (not under worktrees/)
with tempfile.TemporaryDirectory() as tmp:
    tmp_real = os.path.realpath(tmp)
    try:
        init = subprocess.run(
            ["git", "init"],
            cwd=tmp_real,
            capture_output=True,
            text=True,
            timeout=GIT_INIT_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        h.test_result(
            "T1 git init in temp dir",
            False,
            f"timed out after {GIT_INIT_TIMEOUT}s; stderr tail: {_tail(exc.stderr)!r}",
        )
        init = None
    if init is not None:
        h.test_result("T1 git init in temp dir", init.returncode == 0, init.stderr)
        result = run_spec_blind(tmp_real, h, "T1 flat layout")
        if result is not None:
            lines = result.stdout.splitlines()
            bad = [line for line in lines if line.startswith(FAIL_PREFIX)]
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
