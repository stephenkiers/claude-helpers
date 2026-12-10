#!/usr/bin/env python3
"""Edge cases of tests/_tempdirs.py and of run_all.py's temp HOME handling."""

import contextlib
import io
import os
import stat
import subprocess
import sys
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))

import _tempdirs  # noqa: E402
import run_all  # noqa: E402
from _test_harness import Harness  # noqa: E402

h = Harness("temp folder review fixes")
BASE = Path(_tempdirs.temp_dir(prefix="reviewfixes-"))


def fresh(name):
    path = BASE / name
    path.mkdir()
    return path


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def dead_pid():
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def aged(root, name):
    path = root / name
    path.mkdir()
    old = path.stat().st_mtime - _tempdirs.STALE_SECS - 60
    os.utime(path, (old, old))
    return path


def check_mode_000_subfolder():
    root = fresh("locked")
    (root / "sub").mkdir()
    (root / "sub" / "file.txt").write_text("data")
    os.chmod(root / "sub", 0)
    gone = _tempdirs.remove_tree(str(root))
    h.test_result("remove_tree removes a mode-000 subfolder", gone and not os.path.lexists(root))


def check_forced_failure():
    root = fresh("stuck")
    err = io.StringIO()
    with mock.patch.object(_tempdirs.shutil, "rmtree", lambda *a, **k: None), contextlib.redirect_stderr(err):
        result = _tempdirs.remove_tree(str(root))
    h.test_result("remove_tree returns False when removal fails", result is False, repr(result))
    h.test_result("remove_tree names the path it could not remove",
                  f"[tempdirs] could not remove {root}" in err.getvalue(), repr(err.getvalue()))


def check_root_parent_untouched():
    for label, factory in (("tempdirs", _tempdirs._make_onerror), ("run_all", run_all._fix_perms_and_retry)):
        parent = fresh(f"guard-{label}")
        root = parent / "root"
        root.mkdir()
        os.chmod(parent, 0o750)
        factory(str(root))(os.rmdir, str(root), None)
        h.test_result(f"{label}: failure on the temp root leaves its parent's mode alone",
                      mode(parent) == 0o750, oct(mode(parent)))


def check_dangling_symlink():
    link = BASE / "dangling"
    link.symlink_to(BASE / "no-such-target")
    h.test_result("remove_tree unlinks a dangling symlink",
                  _tempdirs.remove_tree(str(link)) and not os.path.lexists(link))


def check_sweep_owner():
    root = fresh("sweep-owner")
    folder = aged(root, f"flow3-x-tdp{dead_pid()}")
    with mock.patch.object(_tempdirs.os, "getuid", lambda: os.stat(folder).st_uid + 1):
        removed = _tempdirs.sweep_stale(root=str(root))
    h.test_result("sweep skips another user's folder", removed == [] and folder.is_dir(), repr(removed))
    _tempdirs.sweep_stale(root=str(root))
    h.test_result("sweep removes the same folder for its owner", not folder.exists())


def check_sweep_run_all_home():
    root = fresh("sweep-run-all")
    folder = aged(root, f"run_all-abc-tdp{dead_pid()}")
    _tempdirs.sweep_stale(root=str(root))
    h.test_result("sweep removes a dead runner's run_all-* HOME", not folder.exists())


def check_leftover_summary():
    root = fresh("leaky")
    (root / "test_leaky_fixture.py").write_text(
        "import tempfile\ntempfile.mkdtemp(prefix='left-')\n")  # bare-mkdtemp-ok
    out = io.StringIO()
    with mock.patch.object(run_all, "TESTS_DIR", root), \
            mock.patch.object(run_all, "timings_path", lambda: root / "timings.json"), \
            mock.patch.object(sys, "argv", ["run_all.py", "--jobs", "1"]), contextlib.redirect_stdout(out):
        run_all.main()
    h.test_result("run_all summarises suites that left temp entries",
                  "⚠ Suites that left temp entries: test_leaky_fixture.py" in out.getvalue(),
                  repr(out.getvalue()[-600:]))


for check in (check_mode_000_subfolder, check_forced_failure, check_root_parent_untouched,
              check_dangling_symlink, check_sweep_owner, check_sweep_run_all_home, check_leftover_summary):
    check()
h.summarize_and_exit()
