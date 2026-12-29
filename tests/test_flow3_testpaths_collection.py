#!/usr/bin/env python3
"""Unit tests for scripts/flow3/testpaths.py: which test files pytest would not collect."""

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.flow3 import testpaths  # noqa: E402

h = _test_harness.Harness("flow3 pytest collection report")

BODY = "def test_one():\n    assert True\n"


def report(config, files):
    """Run collection_report on a throwaway tree holding `config` {name: text} and `files`."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, text in list(config.items()) + [(f, BODY) for f in files]:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        return testpaths.collection_report(root, files)


def uncollected(result):
    return sorted(u.path for u in result.uncollected)


# pytest's defaults: test_*.py and *_test.py, anywhere.
result = report({}, ["tests/check_x.py", "tests/test_x.py", "other/x_test.py"])
h.test_result("defaults: only check_x.py is uncollected",
              uncollected(result) == ["tests/check_x.py"], repr(result))
h.test_result("an uncollected file carries a reason",
              bool(result.uncollected) and all(u.reason.strip() for u in result.uncollected), repr(result))
h.test_result("defaults: nothing is unchecked", result.unchecked == (), repr(result))

INI_KEYS = "python_files = spec_*.py\ntestpaths = specs\n"
CONFIGS = {
    "pytest.ini": "[pytest]\n" + INI_KEYS,
    "tox.ini": "[pytest]\n" + INI_KEYS,
    "setup.cfg": "[tool:pytest]\n" + INI_KEYS,
    "pyproject.toml": '[tool.pytest.ini_options]\npython_files = ["spec_*.py"]\ntestpaths = ["specs"]\n',
}
# Collected; wrong name for python_files; right name but outside testpaths.
FILES = ["specs/spec_a.py", "specs/test_a.py", "other/spec_b.py"]

for name, text in CONFIGS.items():
    result = report({name: text}, FILES)
    h.test_result("%s: python_files and testpaths are applied" % name,
                  uncollected(result) == ["other/spec_b.py", "specs/test_a.py"]
                  and result.unchecked == (), repr(result))

BROKEN = {
    "pytest.ini": "python_files = spec_*.py\n",  # no section header
    "pyproject.toml": "[tool.pytest.ini_options\n",
}
for name, text in BROKEN.items():
    label = "an unparsable %s gives unchecked" % name
    try:
        result = report({name: text}, ["tests/check_x.py"])
        h.test_result(label, result.unchecked == ("tests/check_x.py",) and result.uncollected == (),
                      repr(result))
    except Exception as exc:  # noqa: BLE001
        h.test_result(label, False, repr(exc))

result = report({}, ["web/a.spec.ts"])
h.test_result("a non-Python file is unchecked, not uncollected",
              result.unchecked == ("web/a.spec.ts",) and result.uncollected == (), repr(result))

DEFINES = [
    ("a test function", BODY, True),
    ("a Test class", "class TestThing:\n    def test_one(self):\n        pass\n", True),
    ("a helper", "def build():\n    return 1\n\n\nclass Builder:\n    pass\n", False),
]
for label, text, expected in DEFINES:
    h.test_result("defines_tests is %s for %s" % (expected, label),
                  testpaths.defines_tests(text) is expected)

h.summarize_and_exit()
