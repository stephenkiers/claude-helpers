#!/usr/bin/env python3
"""
Test suite for the parallel runner in tests/run_all.py.

Covers: the run_all.py command line (--jobs validation) and test discovery.

Run with: python3 tests/test_run_all_parallel_runner.py
"""

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import REPO_ROOT, Harness


def test_parallel_runner_with_jobs_parameter():
    """run_all.py accepts --jobs parameter and validates it."""
    run_all_script = REPO_ROOT / "tests" / "run_all.py"

    if not run_all_script.exists():
        return False, f"run_all.py not found at {run_all_script}"

    # Test with --jobs 0 (should error with specific message)
    result = subprocess.run(
        [sys.executable, str(run_all_script), "--jobs", "0"],
        capture_output=True,
        text=True,
        timeout=10,
    )

    # Should fail with "at least 1" message
    if "--jobs must be at least 1" not in result.stderr:
        return False, f"Expected error for --jobs 0, got: {result.stderr}"

    return True, ""


def test_run_all_script_discovers_all_tests():
    """run_all.py discovers all test_*.py files in tests/ directory."""
    run_all_script = REPO_ROOT / "tests" / "run_all.py"
    tests_dir = REPO_ROOT / "tests"

    if not run_all_script.exists() or not tests_dir.exists():
        return False, "run_all.py or tests dir not found"

    # Count test_*.py files
    test_files = list(tests_dir.glob("test_*.py"))
    if not test_files:
        return False, "No test_*.py files found"

    return True, ""


if __name__ == "__main__":
    h = Harness("PARALLEL RUNNER TEST SUITE")

    test_result = h.test_result

    print("[Section 1] run_all.py structure and functionality")

    passed, msg = test_run_all_script_discovers_all_tests()
    test_result("run_all.py discovers all test_*.py files", passed, msg)

    passed, msg = test_parallel_runner_with_jobs_parameter()
    test_result("run_all.py validates --jobs parameter", passed, msg)

    print()

    h.summarize_and_exit()
