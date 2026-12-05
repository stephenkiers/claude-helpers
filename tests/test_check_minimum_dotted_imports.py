#!/usr/bin/env python3
"""
check-minimum reference patterns: dotted imports, parent-package imports and mock.patch targets
count as references to a scripts/ module, while look-alike names do not.

Run with: python3 tests/test_check_minimum_dotted_imports.py
"""
import importlib.util
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _test_harness import Harness

REPO = Path(__file__).resolve().parent.parent


def _load_selector():
    spec = importlib.util.spec_from_file_location("check_minimum_dotted", REPO / "scripts" / "check-minimum.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


selector = _load_selector()

INTERVALS = "scripts/bench_sample/intervals.py"
INIT = "scripts/bench_sample/__init__.py"


def matches(path, text):
    return any(p.search(text) for p in selector._reference_patterns(path))


def main():
    h = Harness("check minimum dotted imports")

    def check_all(name, path, texts, expected):
        bad = [t for t in texts if matches(path, t) is not expected]
        h.test_result(name, not bad, f"unexpected result for {bad!r}")

    # T1
    check_all("T1 dotted forms match", INTERVALS, [
        "from scripts.bench_sample.intervals import merge_intervals",
        "from bench_sample.intervals import x",
        "import scripts.bench_sample.intervals",
        "import scripts.bench_sample.intervals as m",
        "mock.patch('scripts.bench_sample.intervals.fn')",
    ], True)

    # T2
    check_all("T2 parent-import forms match", INTERVALS, [
        "from scripts.bench_sample import intervals",
        "from bench_sample import a, intervals",
        "from scripts.bench_sample import (\n    a,\n    intervals,\n)",
    ], True)
    check_all("T2 scripts/foo.py forms match", "scripts/foo.py", [
        "from scripts import foo",
        "mock.patch('scripts.foo.bar')",
    ], True)

    # T3
    check_all("T3 look-alikes do not match", INTERVALS, [
        "scripts.bench_sample.intervals_extra",
        "scripts.bench_sample.intervals2",
        "scripts.other.intervals",
        "other.bench_sample.intervals",
        "myscripts.bench_sample.intervals",
        "from scripts.bench_sample import intervalsx",
        "from scripts.bench_sample.version import x",
        "from scripts import intervals",
        "# intervals helpers",
    ], False)
    check_all("T3 foo look-alikes do not match", "scripts/foo.py", [
        "from scripts import foobar",
        "scripts.foobar",
        "foo_bar = 1",
    ], False)

    # T4
    check_all("T4 deep path matches", "scripts/a/b/c.py", [
        "from scripts.a.b.c import x",
        "from a.b import c",
        "from scripts.a.b import c",
    ], True)
    check_all("T4 deep path non-matches", "scripts/a/b/c.py", [
        "from scripts.a import c",
        "from scripts.a.c import x",
    ], False)

    # T5
    check_all("T5 package __init__ matches", INIT, [
        "from scripts.bench_sample import x",
        "import scripts.bench_sample",
        "from scripts.bench_sample.intervals import merge_intervals",
        "from bench_sample.intervals import x",
        "import bench_sample",
        "from scripts import bench_sample",
    ], True)
    check_all("T5 package __init__ non-matches", INIT, [
        "from scripts.bench_sample2 import x",
        "scripts.bench_sample_extra",
        "other.bench_sample.x",
    ], False)
    check_all("T5 nested __init__ matches", "scripts/a/b/__init__.py", [
        "from scripts.a.b.c import x",
        "from scripts.a import b",
    ], True)
    check_all("T5 nested __init__ non-match", "scripts/a/b/__init__.py", [
        "from scripts.a import bb",
    ], False)

    # T6
    try:
        selector._reference_patterns("scripts/check-minimum.py")
        selector._reference_patterns("scripts/__init__.py")
        raised = None
    except Exception as exc:  # noqa: BLE001
        raised = exc
    h.test_result("T6 hyphenated and top-level __init__ do not raise", raised is None, repr(raised))
    h.test_result("T6 hyphenated name still matches file name",
                  matches("scripts/check-minimum.py", "see check-minimum.py"))
    h.test_result("T6 hyphenated name does not match scripts.check",
                  not matches("scripts/check-minimum.py", "scripts.check"))

    # T7
    saved = (selector.REPO_ROOT, selector.TESTS_DIR)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pkg = root / "scripts" / "bench_sample"
            pkg.mkdir(parents=True)
            (pkg / "__init__.py").write_text("")
            (pkg / "intervals.py").write_text("def merge_intervals():\n    pass\n")
            tests = root / "tests"
            tests.mkdir()
            (tests / "test_merge_logic.py").write_text("from scripts.bench_sample.intervals import merge_intervals\n")
            selector.REPO_ROOT = root
            selector.TESTS_DIR = tests
            for rel in (INTERVALS, INIT):
                mods, unmapped = selector.map_files_to_tests([rel])
                h.test_result(f"T7 end to end maps {rel}",
                              list(mods) == ["test_merge_logic.py"] and list(unmapped) == [],
                              f"got {(mods, unmapped)!r}")
    finally:
        selector.REPO_ROOT, selector.TESTS_DIR = saved

    h.summarize_and_exit()


if __name__ == "__main__":
    main()
