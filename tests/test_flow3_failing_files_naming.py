#!/usr/bin/env python3
"""
name_files reads failing test files and test names from a check log, and takes only safe, tracked paths.

One temp git repo. No network.
Run with: python3 tests/test_flow3_failing_files_naming.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-naming-")).resolve()

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import failing_files, repoconfig  # noqa: E402

h = Harness("flow3 naming the failing files")

CFG = repoconfig.parse("provider: local\ncheck: {full: 'true', tests: 'true {files}'}\n")
REPO = TMP / "clone"
seeded_repo(TMP, TMP / "origin.git", REPO, {
    "tests/test_a.py": "# a\n",
    "tests/test_b.py": "# b\n",
    "-x/test_dash.py": "# dash\n",
})
(REPO / "tests" / "test_link.py").symlink_to("test_a.py")
subprocess.run(["git", "add", "tests/test_link.py"], cwd=str(REPO), check=True)
(REPO / "tests" / "test_untracked.py").write_text("# untracked\n")
(TMP / "test_outside.py").write_text("# outside\n")


def failed(test_id: str) -> str:
    return "FAILED %s - assert 1 == 2\n" % test_id


def case(name: str) -> Callable[[Callable[[], None]], None]:
    def deco(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            h.test_result(name, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
        else:
            h.test_result(name, True)
    return deco


@case("T15 failing files and test names are found at both ends of a long log")
def _whole_log() -> None:
    log = (failed("tests/test_a.py::test_first")
           + "some unrelated output line\n" * 20000
           + failed("tests/test_b.py::test_last")
           + failed("tests/test_a.py::test_second"))

    named = failing_files.name_files(log, False, REPO, CFG)

    assert sorted(named.files) == ["tests/test_a.py", "tests/test_b.py"], named.files
    a, b = str(named.names.get("tests/test_a.py")), str(named.names.get("tests/test_b.py"))
    assert "test_first" in a and "test_second" in a and "test_last" not in a, named.names
    assert "test_last" in b and "test_first" not in b, named.names


@case("T15 absolute, dot-dot, leading-dash, symlink and untracked paths are refused")
def _refused() -> None:
    bad = [
        ("absolute, tracked", str(REPO / "tests" / "test_b.py")),
        ("absolute, outside", str(TMP / "test_outside.py")),
        ("dot-dot inside", "tests/../tests/test_b.py"),
        ("dot-dot outside", os.path.join("..", "test_outside.py")),
        ("leading dash", "-x/test_dash.py"),
        ("symlink", "tests/test_link.py"),
        ("untracked", "tests/test_untracked.py"),
        ("missing", "tests/test_missing.py"),
    ]
    wrong = []
    for label, path in bad:
        alone = failing_files.name_files(failed(path + "::test_bad"), False, REPO, CFG)
        if alone.files or alone.names or not alone.reason:
            wrong.append((label, "alone", alone))
        mixed = failing_files.name_files(
            failed(path + "::test_bad") + failed("tests/test_a.py::test_good"), False, REPO, CFG)
        if list(mixed.files) != ["tests/test_a.py"] or list(mixed.names) != ["tests/test_a.py"]:
            wrong.append((label, "beside a good one", mixed))
    assert not wrong, wrong


h.summarize_and_exit()
