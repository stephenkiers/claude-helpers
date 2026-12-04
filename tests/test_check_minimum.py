#!/usr/bin/env python3
"""
check-minimum parent-import rule: the module name must be a name imported from the parent package.
A trailing comment, an alias, or a comment inside a parenthesised block must not count, and a
backslash continuation or a ')' inside a comment must not hide the name.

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
    ], True)

    # Should not match: the module name appears only in a trailing or block comment
    check_all("P2 trailing and block comments do not match", INTERVALS, [
        "from scripts.bench_sample import x  # intervals",
        "from scripts.bench_sample import (\n    a,\n    # intervals\n)",
    ], False)

    h.summarize_and_exit()


if __name__ == "__main__":
    main()
