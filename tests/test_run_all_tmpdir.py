#!/usr/bin/env python3
"""run_all gives each suite its own TMPDIR inside the temp HOME, so temp folders do not outlive it.

Run with: python3 tests/test_run_all_tmpdir.py
"""

import contextlib
import io
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import run_all  # noqa: E402
from _test_harness import Harness  # noqa: E402


def _fixture(scratch, name, record, prefix, ending=""):
    """A suite that makes a temp folder, writes in it, records (folder, HOME), then runs `ending`."""
    source = (
        "import os, sys, tempfile, time\n"
        "from pathlib import Path\n"
        f"d = tempfile.mkdtemp(prefix={prefix!r})\n"  # bare-mkdtemp-ok
        "(Path(d) / 'file.txt').write_text('x')\n"
        f"Path({str(record)!r}).write_text(d + '\\n' + os.environ['HOME'])\n"
        f"{ending}\n"
    )
    path = Path(scratch) / name
    path.write_text(source)
    return path


def _recorded(record):
    """(temp folder, HOME) as the fixture saw them, or None when it never recorded."""
    if not record.exists():
        return None
    folder, home = record.read_text().split("\n")
    return Path(folder), Path(home)


def _remove_recorded(record, prefix):
    """Do not leave the fixture's folder behind when the behaviour under test is missing."""
    seen = _recorded(record)
    if seen and seen[0].name.startswith(prefix):
        shutil.rmtree(seen[0], ignore_errors=True)


def _run(suites):
    """run_suites with its stdout captured: (failure labels, output)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        failures = run_all.run_suites(suites)
    return failures, out.getvalue()


# T1
def test_suite_env_points_tmpdir_inside_temp_home():
    with tempfile.TemporaryDirectory() as home:
        env = run_all.suite_env(home)
        expected = str(run_all.suite_tmpdir(home))
        if env.get("TMPDIR") != expected:
            return False, f"TMPDIR is {env.get('TMPDIR')}, expected {expected}"
        tmpdir = Path(env["TMPDIR"])
        if not tmpdir.is_dir():
            return False, f"{tmpdir} does not exist"
        if Path(home).resolve() not in tmpdir.resolve().parents:
            return False, f"{tmpdir} is not under {home}"
        child = subprocess.run(
            [sys.executable, "-c", "import tempfile; print(tempfile.gettempdir())"],
            env=env, capture_output=True, text=True,
        )
        got = child.stdout.strip()
        if not got or Path(got).resolve() != tmpdir.resolve():
            return False, f"child temp dir is {got!r}, expected {tmpdir}: {child.stderr}"
        return True, ""


# T2
def _folder_removed_after_suite(exit_code):
    with tempfile.TemporaryDirectory() as scratch:
        record = Path(scratch) / "record.txt"
        name = f"exit{exit_code}_case.py"
        suite = _fixture(scratch, name, record, "flow3-x-", f"sys.exit({exit_code})")
        try:
            failures, output = _run([suite])
            seen = _recorded(record)
            if seen is None:
                return False, f"fixture did not record its folder: {output}"
            if exit_code == 0 and failures:
                return False, f"passing suite reported as failed: {failures}"
            if exit_code != 0 and (len(failures) != 1 or name not in failures[0]):
                return False, f"expected one failure naming {name}, got {failures}"
            if seen[0].exists():
                return False, f"temp folder survived the suite: {seen[0]}"
            return True, ""
        finally:
            _remove_recorded(record, "flow3-x-")


def test_temp_folder_removed_after_passing_suite():
    return _folder_removed_after_suite(0)


def test_temp_folder_removed_after_failing_suite():
    return _folder_removed_after_suite(1)


# T3
def test_temp_folder_and_home_removed_after_timeout():
    with tempfile.TemporaryDirectory() as scratch:
        record = Path(scratch) / "record.txt"
        suite = _fixture(scratch, "hang_case.py", record, "flow3-x-", "time.sleep(60)")
        saved = run_all.SUITE_TIMEOUT_SECS
        run_all.SUITE_TIMEOUT_SECS = 2
        try:
            failures, output = _run([suite])
            seen = _recorded(record)
            if len(failures) != 1 or "hang_case.py" not in failures[0]:
                return False, f"expected one failure naming hang_case.py, got {failures}"
            if seen is None:
                return False, f"fixture did not record its folder before the timeout: {output}"
            folder, home = seen
            if home.resolve() not in folder.resolve().parents:
                return False, f"temp folder {folder} was not inside the temp HOME {home}"
            if folder.exists() or home.exists():
                return False, f"left behind: folder={folder.exists()} home={home.exists()}"
            return True, ""
        finally:
            run_all.SUITE_TIMEOUT_SECS = saved
            _remove_recorded(record, "flow3-x-")


# T4
def test_leftover_entries_are_warned_about_without_failing():
    with tempfile.TemporaryDirectory() as scratch:
        record = Path(scratch) / "record.txt"
        suite = _fixture(scratch, "leftover_case.py", record, "flow3-leftover-")
        try:
            failures, output = _run([suite])
            seen = _recorded(record)
            if seen is None:
                return False, f"fixture did not record its folder: {output}"
            if failures:
                return False, f"leftovers must not fail the run: {failures}"
            wanted = ("⚠", "leftover_case.py", "left temp entries", seen[0].name)
            if not any(all(part in line for part in wanted) for line in output.splitlines()):
                return False, f"no warning line with {wanted} in: {output}"
            return True, ""
        finally:
            _remove_recorded(record, "flow3-leftover-")


def test_clean_suite_prints_no_leftover_warning():
    with tempfile.TemporaryDirectory() as scratch:
        suite = Path(scratch) / "clean_case.py"
        suite.write_text("pass\n")
        failures, output = _run([suite])
        if failures:
            return False, f"clean suite should not fail: {failures}"
        if "left temp entries" in output:
            return False, f"unexpected leftover warning: {output}"
        return True, ""


def test_temp_leftovers_empty_when_folder_missing():
    with tempfile.TemporaryDirectory() as home:
        got = run_all.temp_leftovers(home)
        return got == [], f"expected [], got {got}"


def test_temp_leftovers_lists_sorted_entry_names():
    with tempfile.TemporaryDirectory() as home:
        tmpdir = Path(home) / "t"
        (tmpdir / "flow3-b").mkdir(parents=True)
        (tmpdir / "flow3-b" / "nested.txt").write_text("x")
        (tmpdir / "c.txt").write_text("x")
        (tmpdir / "a-dir").mkdir()
        got = run_all.temp_leftovers(home)
        return got == ["a-dir", "c.txt", "flow3-b"], f"got {got}"


def main():
    h = Harness("RUN_ALL TMPDIR TEST SUITE")
    for test in (
        test_suite_env_points_tmpdir_inside_temp_home,
        test_temp_folder_removed_after_passing_suite,
        test_temp_folder_removed_after_failing_suite,
        test_temp_folder_and_home_removed_after_timeout,
        test_leftover_entries_are_warned_about_without_failing,
        test_clean_suite_prints_no_leftover_warning,
        test_temp_leftovers_empty_when_folder_missing,
        test_temp_leftovers_lists_sorted_entry_names,
    ):
        try:
            passed, message = test()
        except Exception as exc:  # a missing function must fail its own test only
            passed, message = False, f"{type(exc).__name__}: {exc}"
        h.test_result(test.__name__, passed, message)
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
