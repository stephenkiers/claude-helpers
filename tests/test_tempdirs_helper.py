#!/usr/bin/env python3
"""Tests for tests/_tempdirs.py: temp folders that clean themselves up, and the stale sweep."""

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))

from _test_harness import Harness  # noqa: E402

PREAMBLE = f"import os, sys\nsys.path.insert(0, {str(TESTS_DIR)!r})\nimport _tempdirs\n"


def run_script(body, tmpdir):
    """Run PREAMBLE + body as a script file (kept outside tmpdir) with TMPDIR=tmpdir."""
    with tempfile.TemporaryDirectory() as script_dir:
        script = Path(script_dir) / "script.py"
        script.write_text(PREAMBLE + body)
        return subprocess.run(
            [sys.executable, str(script)],
            env={**os.environ, "TMPDIR": str(tmpdir)},
            capture_output=True,
            text=True,
            timeout=60,
        )


def describe(result):
    return f"exit {result.returncode}, stdout={result.stdout!r}, stderr={result.stderr[-800:]!r}"


def make_writable(root):
    """So a failed run can still be cleaned up."""
    for current, dirs, _files in os.walk(root):
        for name in dirs:
            path = os.path.join(current, name)
            if not os.path.islink(path):
                os.chmod(path, 0o700)


# T5
def check_removed_on_every_kind_of_exit():
    body = """
path = _tempdirs.temp_dir(prefix='flow3-x-')
assert isinstance(path, str), type(path)
assert os.path.isdir(path), path
name = os.path.basename(path)
assert name.startswith('flow3-x-'), name
assert f'-tdp{os.getpid()}' in name, name
assert os.path.realpath(os.path.dirname(path)) == os.path.realpath(os.environ['TMPDIR']), path
with open(os.path.join(path, 'file.txt'), 'w') as handle:
    handle.write('data')
print('CHECKED', flush=True)
"""
    endings = (
        ("normal exit", "", 0),
        ("sys.exit(1)", "sys.exit(1)\n", 1),
        ("uncaught exception", "raise RuntimeError('boom')\n", 1),
    )
    for label, ending, expected_rc in endings:
        with tempfile.TemporaryDirectory() as scratch:
            result = run_script(body + ending, scratch)
            assert "CHECKED" in result.stdout, f"{label}: {describe(result)}"
            assert result.returncode == expected_rc, f"{label}: {describe(result)}"
            if label == "uncaught exception":
                assert "boom" in result.stderr, f"{label}: {describe(result)}"
            left = os.listdir(scratch)
            assert left == [], f"{label}: left behind {left}"


# T6
def check_forked_child_does_not_remove_parents_folder():
    body = """
path = _tempdirs.temp_dir()
sys.stdout.flush()
pid = os.fork()
if pid == 0:
    sys.exit(0)
_, status = os.waitpid(pid, 0)
print(f'child={status} present={os.path.isdir(path)}')
"""
    with tempfile.TemporaryDirectory() as scratch:
        result = run_script(body, scratch)
        assert result.returncode == 0, describe(result)
        assert "child=0 present=True" in result.stdout, describe(result)
        left = os.listdir(scratch)
        assert left == [], f"left behind {left}"


# T7
def check_read_only_subfolder_is_removed():
    body = """
path = _tempdirs.temp_dir()
sub = os.path.join(path, 'sub')
os.mkdir(sub)
with open(os.path.join(sub, 'file.txt'), 'w') as handle:
    handle.write('data')
os.chmod(sub, 0o500)
print('CHECKED', flush=True)
"""
    with tempfile.TemporaryDirectory() as scratch:
        try:
            result = run_script(body, scratch)
            assert result.returncode == 0 and "CHECKED" in result.stdout, describe(result)
            left = os.listdir(scratch)
            assert left == [], f"left behind {left}"
        finally:
            make_writable(scratch)


def check_remove_tree_of_missing_path():
    body = """
missing = os.path.join(os.environ['TMPDIR'], 'never-existed')
print('result', _tempdirs.remove_tree(missing) is True)
"""
    with tempfile.TemporaryDirectory() as scratch:
        result = run_script(body, scratch)
        assert result.returncode == 0, describe(result)
        assert "result True" in result.stdout, describe(result)


# T9
def dead_pid():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def make_folder(parent, name, age_secs=0):
    path = os.path.join(parent, name)
    os.mkdir(path)
    Path(path, "file.txt").write_text("data")
    if age_secs:
        then = time.time() - age_secs
        os.utime(path, (then, then))
    return path


def check_sweep_removes_only_stale_dead_owner_folders():
    import _tempdirs

    with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as outside:
        gone_pid = dead_pid()
        stale = make_folder(root, f"x-abc-tdp{gone_pid}", 3600)
        fresh = make_folder(root, f"x-def-tdp{gone_pid}")
        own = make_folder(root, f"x-ghi-tdp{os.getpid()}", 3600)
        unmarked = make_folder(root, "flow3-old", 3600)

        removed = _tempdirs.sweep_stale(root)

        assert [os.path.realpath(p) for p in removed] == [os.path.realpath(stale)], removed
        assert not os.path.exists(stale), "stale dead-owner folder still there"
        for kept in (fresh, own, unmarked):
            assert os.path.isdir(kept), f"{os.path.basename(kept)} was removed"

        target = make_folder(outside, "target", 3600)
        link = os.path.join(root, f"y-tdp{gone_pid}")
        os.symlink(target, link)
        then = time.time() - 3600
        os.utime(link, (then, then), follow_symlinks=False)

        _tempdirs.sweep_stale(root)

        assert os.path.isfile(os.path.join(target, "file.txt")), "symlink target was touched"


def check_import_sweeps_the_temp_dir():
    with tempfile.TemporaryDirectory() as root:
        stale = make_folder(root, f"x-abc-tdp{dead_pid()}", 3600)
        result = run_script("", root)
        assert result.returncode == 0, describe(result)
        assert not os.path.exists(stale), "importing _tempdirs left the stale folder"


def main():
    harness = Harness("tests/_tempdirs.py")
    checks = (
        ("T5 temp_dir is removed on normal exit, sys.exit(1) and exception",
         check_removed_on_every_kind_of_exit),
        ("T6 a forked child's exit keeps the parent's folder",
         check_forked_child_does_not_remove_parents_folder),
        ("T7 a read-only subfolder does not stop removal", check_read_only_subfolder_is_removed),
        ("T7 remove_tree of a missing path returns True", check_remove_tree_of_missing_path),
        ("T9 sweep_stale removes only old folders of dead processes",
         check_sweep_removes_only_stale_dead_owner_folders),
        ("T9 importing _tempdirs sweeps the temp dir", check_import_sweeps_the_temp_dir),
    )
    for name, check in checks:
        try:
            check()
        except Exception as exc:
            harness.test_result(name, False, f"{type(exc).__name__}: {exc}")
        else:
            harness.test_result(name, True)
    harness.summarize_and_exit()


if __name__ == "__main__":
    main()
