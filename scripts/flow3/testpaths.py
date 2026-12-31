"""
Which paths are test files that hold test cases, and which of those the runner would never collect.

`paths.is_test_path` answers a wider question ("does this belong to the tests?"), so it also accepts helpers,
fixtures and data. The driver needs the narrower answer to run a ticket's own tests on their own. This module
makes no model call and runs nothing; it only reads names, file text and pytest's config files.
"""

import configparser
import fnmatch
import importlib
import re
import shlex
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, List, Optional, Sequence, Tuple

from scripts.flow3.paths import is_test_path

SUPPORT_DIRS = frozenset({"fixtures", "__fixtures__", "testdata", "__snapshots__"})
SUPPORT_STEMS = frozenset({"conftest", "__init__", "helpers", "utils", "factories", "test_helpers", "test_utils",
                           "testutils"})
DATA_SUFFIXES = frozenset({".json", ".yaml", ".yml", ".txt", ".md", ".snap", ".csv", ".toml", ".ini", ".cfg"})

_DEFINES_TESTS = re.compile(r"^(?:[ \t]*(?:async[ \t]+)?def test_|class Test)", re.MULTILINE)
_DEFAULT_PYTHON_FILES = ("test_*.py", "*_test.py")
# The files pytest reads its settings from, in pytest's order, with the section each keeps them in.
_INI_CONFIGS = (("pytest.ini", "pytest"), ("pyproject.toml", ""), ("tox.ini", "pytest"), ("setup.cfg", "tool:pytest"))


@dataclass(frozen=True)
class UncollectedTestFile:
    """A test file the runner would never collect, and the discovery rule that leaves it out."""
    path: str
    reason: str


@dataclass(frozen=True)
class CollectionReport:
    """`uncollected` files are missed by the discovery rules; `unchecked` ones could not be judged."""
    uncollected: Tuple[UncollectedTestFile, ...]
    unchecked: Tuple[str, ...]


@dataclass(frozen=True)
class _Discovery:
    """pytest's discovery settings. `source` is the config file they came from."""
    python_files: Tuple[str, ...]
    testpaths: Tuple[str, ...]
    source: str


class _Unreadable(Exception):
    """A pytest config file exists but cannot be understood."""


def _norm(path: str) -> str:
    """The path with forward slashes and no leading `./`."""
    out = str(path).replace("\\", "/")
    while out.startswith("./"):
        out = out[2:]
    return out


def is_support_path(path: str) -> bool:
    """True for a test helper, a fixture or a data file, going by its name and folder."""
    p = PurePosixPath(_norm(path))
    return bool(SUPPORT_DIRS.intersection(p.parts[:-1])) or p.stem in SUPPORT_STEMS or p.suffix.lower() in DATA_SUFFIXES


def is_test_case_path(path: str) -> bool:
    """
    True when the path names a file that holds test cases, going by its name and place only.

    Being under `tests/` is not enough by itself: helpers live there too. A run given only helper files
    collects nothing, and pytest then exits 5, which the driver would read as a red that no fix can turn green.
    """
    norm = _norm(path)
    if not is_test_path(norm) or is_support_path(norm):
        return False
    p = PurePosixPath(norm)
    return (p.name.startswith("test_") or p.stem.endswith(("_test", "_spec", "Test", "Tests"))
            or ".test." in p.name or ".spec." in p.name or "__tests__" in p.parts[:-1]
            or (p.suffix == ".rs" and p.parent.name == "tests"))


def defines_tests(text: str) -> bool:
    """True when Python source text defines a test function (at any depth) or a top-level `Test...` class."""
    return _DEFINES_TESTS.search(text) is not None


def _words(value: Any) -> Tuple[str, ...]:
    """A setting's entries: a TOML list as it is, a string split the way pytest splits it."""
    if isinstance(value, str):
        try:
            return tuple(shlex.split(value))
        except ValueError as exc:
            raise _Unreadable(str(exc)) from exc
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return tuple(value)
    raise _Unreadable("a setting is neither a string nor a list of strings")


def _ini_section(text: str, section: str) -> Optional[Any]:
    """The pytest section of an ini file, or None when it has none."""
    # Interpolation is off: `%` is ordinary text in these files.
    parser = configparser.ConfigParser(interpolation=None, strict=False, allow_no_value=True)
    try:
        parser.read_string(text)
    except configparser.Error as exc:
        raise _Unreadable(str(exc)) from exc
    return dict(parser.items(section)) if parser.has_section(section) else None


def _toml_section(text: str) -> Optional[Any]:
    """`[tool.pytest.ini_options]` of a pyproject.toml, or None when it has none."""
    try:
        toml: Any = importlib.import_module("tomllib")  # in the standard library from Python 3.11
    except ImportError:
        if re.search(r"^\s*\[\s*tool\s*\.\s*pytest\b", text, re.MULTILINE):
            raise _Unreadable("this Python has no TOML reader")
        return None
    try:
        node: Any = toml.loads(text)
    except ValueError as exc:
        raise _Unreadable(str(exc)) from exc
    for key in ("tool", "pytest", "ini_options"):
        node = node.get(key) if isinstance(node, dict) else None
    if node is not None and not isinstance(node, dict):
        raise _Unreadable("tool.pytest.ini_options is not a table")
    return node


def _pytest_discovery(repo_root: Path) -> Optional[_Discovery]:
    """
    pytest's `python_files` and `testpaths` from the first config file with a pytest section, or pytest's
    defaults when there is none. None when a config file cannot be read: the defaults are not a safe guess then.
    """
    for name, section in _INI_CONFIGS:
        path = Path(repo_root) / name
        try:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            found = _ini_section(text, section) if section else _toml_section(text)
            if found is None:
                continue
            return _Discovery(_words(found.get("python_files") or "") or _DEFAULT_PYTHON_FILES,
                              _words(found.get("testpaths") or ""), name)
        except (OSError, UnicodeDecodeError, _Unreadable):
            return None
    return _Discovery(_DEFAULT_PYTHON_FILES, (), "pytest's defaults")


def _name_matches(path: str, globs: Sequence[str]) -> bool:
    """pytest matches a glob with a slash against the path, and any other against the file name."""
    name = PurePosixPath(path).name
    return any(fnmatch.fnmatchcase(path, "*/" + g) or fnmatch.fnmatchcase(path, g) if "/" in g
               else fnmatch.fnmatchcase(name, g) for g in globs)


def _in_testpaths(path: str, testpaths: Sequence[str]) -> bool:
    """True when the file, or a folder it is in, is a testpaths entry (`.` is the whole repo)."""
    p = PurePosixPath(path)
    places = [str(p)] + [str(parent) for parent in p.parents]
    return any(fnmatch.fnmatchcase(place, _norm(t).rstrip("/") or ".") for t in testpaths for place in places)


def collection_report(repo_root: Path, files: Sequence[str]) -> CollectionReport:
    """
    Which of `files` (repo-relative) pytest's discovery rules would never collect, with the reason. A non-Python
    file is `unchecked`, and so is every file when pytest's config cannot be read. Never raises for file contents.
    """
    found = _pytest_discovery(repo_root)
    uncollected: List[UncollectedTestFile] = []
    unchecked: List[str] = []
    for f in files:
        path = _norm(f)
        if found is None or not path.endswith(".py"):
            unchecked.append(str(f))
        elif not _name_matches(path, found.python_files):
            uncollected.append(UncollectedTestFile(str(f), "its name matches no python_files pattern (%s; from %s)"
                                                   % (", ".join(found.python_files), found.source)))
        elif found.testpaths and not _in_testpaths(path, found.testpaths):
            uncollected.append(UncollectedTestFile(str(f), "it is outside every testpaths entry (%s; from %s)"
                                                   % (", ".join(found.testpaths), found.source)))
    return CollectionReport(tuple(uncollected), tuple(unchecked))
