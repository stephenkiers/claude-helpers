#!/usr/bin/env python3
"""Unit tests for scripts/flow3/testpaths.py: which paths name a file that holds test cases."""

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.flow3 import paths, testpaths  # noqa: E402

h = _test_harness.Harness("flow3 test-case path rule")

ACCEPTED = [
    "tests/test_x.py",
    "pkg/x_test.go",
    "a.spec.ts",
    "src/__tests__/a.js",
    "FooTests.swift",
    "tests/it.rs",
    "./tests/test_x.py",
    "tests\\test_x.py",
]

REJECTED = [
    "tests/flow3_implement_common.py",
    "tests/run_all.py",
    "tests/_test_harness.py",
    "tests/conftest.py",
    "tests/__init__.py",
    "tests/fixtures/test_x.py",
    "tests/data.json",
    "src/a.py",
]

for path in ACCEPTED:
    h.test_result("is_test_case_path accepts %r" % path, testpaths.is_test_case_path(path) is True)
    # paths.is_test_path takes git's forward-slash paths; is_test_case_path normalises before it asks.
    h.test_result("paths.is_test_path also accepts %r" % path, paths.is_test_path(path.replace("\\", "/")))

for path in REJECTED:
    h.test_result("is_test_case_path rejects %r" % path, testpaths.is_test_case_path(path) is False)

h.summarize_and_exit()
