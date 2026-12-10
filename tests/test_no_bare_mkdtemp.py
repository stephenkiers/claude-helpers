#!/usr/bin/env python3
"""No test file may make a temp folder that nothing is responsible for removing.

Use `temp_dir` from `_tempdirs`, pass `dir=`, or mark the line `# bare-mkdtemp-ok`.

Run with: python3 tests/test_no_bare_mkdtemp.py
"""

import ast
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))

from _test_harness import Harness  # noqa: E402

NAME = "mkdtemp"
CALL_TEXT = NAME + "("
MARKER = "# bare-mkdtemp-ok"
EXCLUDED = {"_tempdirs.py"}


def offending_lines(source):
    """Line numbers in `source` that break the rule."""
    tree = ast.parse(source)
    lines = source.split("\n")
    aliases = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "tempfile"
        for alias in node.names
        if alias.name == NAME
    }
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            named = (isinstance(func, ast.Attribute) and func.attr == NAME) or (
                isinstance(func, ast.Name) and func.id in aliases
            )
            bad = named and not any(kw.arg == "dir" for kw in node.keywords)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            bad = CALL_TEXT in node.value and "dir=" not in node.value
        else:
            continue
        if bad and not any(MARKER in line for line in lines[node.lineno - 1 : node.end_lineno]):
            hits.append(node.lineno)
    return sorted(set(hits))


def test_checker_flags_bare_calls(h):
    cases = {
        "attribute call on a module alias": "import tempfile as t; t.mkd" + "temp()\n",
        "from-import under another name": (
            "from tempfile import mkd" + "temp as m; m(prefix='x')\n"
        ),
        "call inside a string": "x = 'tempfile.mkd" + "temp()'\n",
    }
    for label, source in cases.items():
        got = offending_lines(source)
        h.test_result(f"flags {label}", got == [1], f"got lines {got}")


def test_checker_allows_safe_forms(h):
    cases = {
        "a call with dir=": "import tempfile\ntempfile.mkd" + "temp(dir=d)\n",
        "temp_dir": "from _tempdirs import temp_dir\ntemp_dir()\n",
        "a marked line": "import tempfile\ntempfile.mkd" + "temp()  " + MARKER + "\n",
    }
    for label, source in cases.items():
        got = offending_lines(source)
        h.test_result(f"allows {label}", got == [], f"got lines {got}")


def test_no_test_file_has_a_bare_call(h):
    offenders = [
        f"tests/{path.name}:{line}"
        for path in sorted(TESTS_DIR.glob("*.py"))
        if path.name not in EXCLUDED
        for line in offending_lines(path.read_text(encoding="utf-8"))
    ]
    h.test_result(
        "no test file makes an unowned temp folder",
        not offenders,
        f"{len(offenders)} offending line(s):\n  " + "\n  ".join(offenders),
    )


def main():
    h = Harness("NO BARE TEMP FOLDER TEST SUITE")
    test_checker_flags_bare_calls(h)
    test_checker_allows_safe_forms(h)
    test_no_test_file_has_a_bare_call(h)
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
