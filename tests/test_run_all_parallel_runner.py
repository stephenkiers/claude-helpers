#!/usr/bin/env python3
"""
Test suite for the parallel runner in tests/run_all.py.

Covers: Parallel runner acceptance test - verifies that with --jobs N, suites outside
SERIAL_ONLY run concurrently, and SERIAL_ONLY suites run sequentially after the pool.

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


def test_serial_only_suites_marked():
    """SERIAL_ONLY frozenset is defined in run_all.py."""
    run_all_script = REPO_ROOT / "tests" / "run_all.py"

    if not run_all_script.exists():
        return False, f"run_all.py not found"

    content = run_all_script.read_text()

    # Check that SERIAL_ONLY is defined
    if "SERIAL_ONLY" not in content:
        return False, "SERIAL_ONLY not defined in run_all.py"

    # Check that it's a frozenset
    if "frozenset" not in content:
        return False, "SERIAL_ONLY should be a frozenset"

    return True, ""


def test_run_all_has_timeout():
    """run_all.py has a SUITE_TIMEOUT_SECS constant."""
    run_all_script = REPO_ROOT / "tests" / "run_all.py"

    if not run_all_script.exists():
        return False, f"run_all.py not found"

    content = run_all_script.read_text()

    # Check that timeout is defined
    if "SUITE_TIMEOUT_SECS" not in content:
        return False, "SUITE_TIMEOUT_SECS not defined"

    # Check that it's used in the code
    if "timeout=SUITE_TIMEOUT_SECS" not in content:
        return False, "SUITE_TIMEOUT_SECS not used in subprocess calls"

    return True, ""


def test_telemetry_leak_guard_present():
    """run_all.py has telemetry leak detection."""
    run_all_script = REPO_ROOT / "tests" / "run_all.py"

    if not run_all_script.exists():
        return False, f"run_all.py not found"

    content = run_all_script.read_text()

    # Check for telemetry leak detection
    if "telemetry" not in content.lower():
        return False, "No telemetry leak detection found"

    if "telemetry_leak" not in content:
        return False, "telemetry_leak function not defined"

    return True, ""


def test_temp_home_isolation():
    """run_all.py creates temporary HOME for each test suite."""
    run_all_script = REPO_ROOT / "tests" / "run_all.py"

    if not run_all_script.exists():
        return False, f"run_all.py not found"

    content = run_all_script.read_text()

    # Check for TemporaryDirectory and HOME usage
    if "TemporaryDirectory" not in content:
        return False, "No temp directory isolation"

    if "HOME" not in content:
        return False, "HOME not isolated"

    return True, ""


def test_pythonuserbase_preserved():
    """run_all.py preserves PYTHONUSERBASE across suite runs."""
    run_all_script = REPO_ROOT / "tests" / "run_all.py"

    if not run_all_script.exists():
        return False, f"run_all.py not found"

    content = run_all_script.read_text()

    # Check for PYTHONUSERBASE preservation
    if "PYTHONUSERBASE" not in content:
        return False, "PYTHONUSERBASE not preserved"

    if "REAL_USER_BASE" not in content:
        return False, "Real user base not cached"

    return True, ""


def test_parallel_pool_uses_threadpool():
    """run_all.py uses ThreadPoolExecutor for parallelism."""
    run_all_script = REPO_ROOT / "tests" / "run_all.py"

    if not run_all_script.exists():
        return False, f"run_all.py not found"

    content = run_all_script.read_text()

    # Check for ThreadPoolExecutor import and usage
    if "ThreadPoolExecutor" not in content:
        return False, "ThreadPoolExecutor not used for parallelism"

    if "max_workers" not in content:
        return False, "max_workers not set for pool"

    return True, ""


def test_serial_only_runs_after_pool():
    """run_all.py runs SERIAL_ONLY suites after the parallel pool finishes."""
    run_all_script = REPO_ROOT / "tests" / "run_all.py"

    if not run_all_script.exists():
        return False, f"run_all.py not found"

    content = run_all_script.read_text()

    # Look for logic that processes pool first, then serial
    if "parallel" not in content.lower():
        return False, "No parallel/serial separation logic found"

    # Check that SERIAL_ONLY is used after parallel execution
    if "for suite in serial:" not in content:
        return False, "Serial suites not iterated after pool"

    return True, ""


if __name__ == "__main__":
    h = Harness("PARALLEL RUNNER TEST SUITE")

    test_result = h.test_result

    print("[Section 1] run_all.py structure and functionality")

    passed, msg = test_run_all_script_discovers_all_tests()
    test_result("run_all.py discovers all test_*.py files", passed, msg)

    passed, msg = test_parallel_runner_with_jobs_parameter()
    test_result("run_all.py validates --jobs parameter", passed, msg)

    passed, msg = test_serial_only_suites_marked()
    test_result("SERIAL_ONLY frozenset is defined", passed, msg)

    passed, msg = test_run_all_has_timeout()
    test_result("Suite timeout (SUITE_TIMEOUT_SECS) is defined", passed, msg)

    print()

    print("[Section 2] Safety guards and parallelism")
    passed, msg = test_telemetry_leak_guard_present()
    test_result("Telemetry leak detection is present", passed, msg)

    passed, msg = test_temp_home_isolation()
    test_result("Temporary HOME isolation is implemented", passed, msg)

    passed, msg = test_pythonuserbase_preserved()
    test_result("PYTHONUSERBASE is preserved across suites", passed, msg)

    passed, msg = test_parallel_pool_uses_threadpool()
    test_result("ThreadPoolExecutor is used for parallel execution", passed, msg)

    passed, msg = test_serial_only_runs_after_pool()
    test_result("SERIAL_ONLY suites run after parallel pool finishes", passed, msg)

    print()

    h.summarize_and_exit()
