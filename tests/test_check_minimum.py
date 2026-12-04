#!/usr/bin/env python3
"""
check-minimum parent-import rule: the module name must be a name imported from the parent package.
A trailing comment or a comment inside a parenthesised block must not count, and a name bound by `as`
(an alias target) must not count; the module imported under an alias does. A backslash continuation or
a ')' inside a comment must not hide the name.

Run with: python3 tests/test_check_minimum.py
"""
import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _test_harness import Harness

REPO = Path(__file__).resolve().parent.parent


def _load_selector():
    spec = importlib.util.spec_from_file_location("check_minimum_parent", REPO / "scripts" / "check-minimum.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


selector = _load_selector()

INTERVALS = "scripts/bench_sample/intervals.py"


def matches(path, text):
    return any(p.search(text) for p in selector._reference_patterns(path))


def main():
    h = Harness("check minimum parent imports")

    def check_all(name, path, texts, expected):
        bad = [t for t in texts if matches(path, t) is not expected]
        h.test_result(name, not bad, f"unexpected result for {bad!r}")

    # Should match: the parent import names the module
    check_all("P1 parent import forms match", INTERVALS, [
        "from scripts.bench_sample import intervals",
        "from scripts.bench_sample import x, intervals",
        "from scripts.bench_sample import intervals  # merge helpers",
        "from scripts.bench_sample import \\\n    intervals",
        "from scripts.bench_sample import (\n    a,  # (see x)\n    intervals,\n)",
        "from scripts.bench_sample import intervals as iv",
        "from scripts.bench_sample import (\n    intervals as iv,\n)",
        "from scripts.bench_sample import \\\r\n    intervals",
        "from scripts.bench_sample import (\n    intervals,\n    # trailing note\n)",
    ], True)

    # Should not match: the module name appears only in a trailing or block comment
    check_all("P2 trailing and block comments do not match", INTERVALS, [
        "from scripts.bench_sample import x  # intervals",
        "from scripts.bench_sample import (\n    a,\n    # intervals\n)",
    ], False)

    # Should not match: 'intervals' is only an alias target (bound by 'as'), not the module
    check_all("P3 aliases do not match", INTERVALS, [
        "from scripts.bench_sample import x as intervals",
        "from scripts.bench_sample import a, x as intervals",
        "from scripts.bench_sample import (\n    x as intervals,\n)",
        "from scripts.bench_sample import (x as intervals)",
    ], False)

    # Package __init__.py with a single-name parent ('scripts')
    check_all("P4 package __init__ parent imports", "scripts/bench_sample/__init__.py", [
        "from scripts import bench_sample",
        "from scripts import (\n    bench_sample,\n)",
    ], True)
    check_all("P4b package __init__ alias does not match", "scripts/bench_sample/__init__.py", [
        "from scripts import x as bench_sample",
    ], False)

    # Nested package: parent is 'scripts.bench_sample.sub' (or without the 'scripts.' prefix)
    check_all("P5 nested parent imports match", "scripts/bench_sample/sub/leaf.py", [
        "from scripts.bench_sample.sub import leaf",
        "from bench_sample.sub import a, leaf",
    ], True)

    h.summarize_and_exit()


if __name__ == "__main__":
    main()
