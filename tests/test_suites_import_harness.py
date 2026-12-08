#!/usr/bin/env python3
"""Every tests/test_*.py must import _test_harness, so no suite can skip its isolation (#794).

Run with: python3 tests/test_suites_import_harness.py
"""

import ast
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _test_harness import REPO_ROOT, Harness  # noqa: E402


def imports_harness(source: str) -> bool:
    """Whether the source has a real import statement for _test_harness."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""] + [alias.name for alias in node.names]
        else:
            continue
        if any(name.split(".")[-1] == "_test_harness" for name in names):
            return True
    return False


def suites_missing_harness(tests_dir: Path) -> list:
    """Names of the test_*.py files in tests_dir that do not import _test_harness."""
    return sorted(path.name for path in tests_dir.glob("test_*.py")
                  if not imports_harness(path.read_text(encoding="utf-8")))


def main():
    h = Harness("Every suite imports _test_harness")

    missing = suites_missing_harness(REPO_ROOT / "tests")
    h.test_result("every tests/test_*.py imports _test_harness", not missing,
                  f"{len(missing)} without the import: {', '.join(missing)}")

    with tempfile.TemporaryDirectory() as tmp:
        fixtures = Path(tmp)
        (fixtures / "test_plain_import.py").write_text("import _test_harness\n")
        (fixtures / "test_from_import.py").write_text("from _test_harness import Harness\n")
        before = suites_missing_harness(fixtures)
        h.test_result("suites with the import pass the check", before == [], f"got {before}")

        (fixtures / "test_without_import.py").write_text(
            '"""Mentions _test_harness only in text."""\n'
            "# from _test_harness import Harness\n"
            "import sys\n")
        after = suites_missing_harness(fixtures)
        h.test_result("adding a suite without the import fails the check",
                      after == ["test_without_import.py"], f"got {after}")

    h.summarize_and_exit()


if __name__ == "__main__":
    main()
