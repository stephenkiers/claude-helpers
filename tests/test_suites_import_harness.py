#!/usr/bin/env python3
"""Every tests/test_*.py must import _test_harness, so no suite can skip its isolation (#794).

The import must be a module-level statement that comes before any side effect. Isolation happens
when the import executes, so code above it (anything other than imports, a docstring, sys.path
setup or simple path constants) runs unisolated in the parent against the real HOME.

Run with: python3 tests/test_suites_import_harness.py
"""

import ast
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _test_harness import REPO_ROOT, Harness  # noqa: E402

_PATH_CALLS = {"Path", "resolve", "parent", "joinpath"}


def _is_harness_import(node: ast.stmt) -> bool:
    if isinstance(node, ast.Import):
        names = [alias.name for alias in node.names]
    elif isinstance(node, ast.ImportFrom):
        names = [node.module or ""] + [alias.name for alias in node.names]
    else:
        return False
    return any(name.split(".")[-1] == "_test_harness" for name in names)


def _is_path_constant(value: ast.expr) -> bool:
    """A simple path expression such as Path(__file__).resolve().parent / "x"."""
    for node in ast.walk(value):
        if isinstance(node, ast.Call):
            func = node.func
            callee = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
            if callee not in _PATH_CALLS:
                return False
        elif not isinstance(node, (ast.Constant, ast.Name, ast.Attribute, ast.BinOp,
                                   ast.Div, ast.Load)):
            return False
    return True


def _is_setup_statement(node: ast.stmt) -> bool:
    """Statements allowed above the harness import: imports, a docstring, sys.path setup, path constants."""
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        return True
    if isinstance(node, ast.Expr):
        value = node.value
        if isinstance(value, ast.Constant):
            return True
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute):
            target = value.func.value
            return (isinstance(target, ast.Attribute) and target.attr == "path"
                    and isinstance(target.value, ast.Name) and target.value.id == "sys"
                    and value.func.attr in {"insert", "append"})
        return False
    if isinstance(node, ast.Assign):
        return all(isinstance(t, ast.Name) for t in node.targets) and _is_path_constant(node.value)
    if isinstance(node, ast.AnnAssign) and node.value is not None:
        return isinstance(node.target, ast.Name) and _is_path_constant(node.value)
    return False


def imports_harness(source: str) -> bool:
    """Whether a module-level _test_harness import comes before any other side effect."""
    for node in ast.parse(source).body:
        if _is_harness_import(node):
            return True
        if not _is_setup_statement(node):
            return False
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
        (fixtures / "test_without_import.py").write_text(
            '"""Mentions _test_harness only in text."""\n'
            "# from _test_harness import Harness\n"
            "import sys\n")
        (fixtures / "test_function_local_import.py").write_text(
            "def main():\n"
            "    import _test_harness\n")
        (fixtures / "test_import_after_side_effect.py").write_text(
            "import tempfile\n"
            "SCRATCH = tempfile.mkdtemp()\n"
            "import _test_harness\n")
        (fixtures / "test_conditional_import.py").write_text(
            "if False:\n"
            "    import _test_harness\n")
        after = suites_missing_harness(fixtures)
        expected = ["test_conditional_import.py", "test_function_local_import.py",
                    "test_import_after_side_effect.py", "test_without_import.py"]
        h.test_result("suites whose harness import is not a top-level import before side effects fail the check",
                      after == expected, f"got {after}")

    h.summarize_and_exit()


if __name__ == "__main__":
    main()
