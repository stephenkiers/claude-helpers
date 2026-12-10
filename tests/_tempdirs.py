"""Temp folders for test suites, with cleanup at exit and a stale-folder sweep.

1. This module creates temp folders for test suites and removes them at
   interpreter exit, but only in the process that created them.
2. ``atexit`` does not run on SIGKILL, unhandled SIGTERM or ``os._exit``.
   Under tests/run_all.py the runner's per-suite TMPDIR covers killed suites;
   on direct runs, the next import of this module sweeps stale folders left
   by dead owners.
3. Import this module before registering any other atexit hook. atexit runs
   hooks last-in first-out, so suite hooks that kill child processes will then
   run before the folders are removed.
"""

import atexit
import os
import re
import shutil
import sys
import tempfile
import time

_MARK = "-tdp"
_MARK_RE = re.compile(r"-tdp(\d+)(?![0-9])")
STALE_SECS = 600

_CREATED: list = []  # (pid, path) tuples


def temp_dir(prefix: str = "tmp", suffix: str | None = None) -> str:
    path = tempfile.mkdtemp(prefix=prefix, suffix=f"{_MARK}{os.getpid()}" + (suffix or ""))  # bare-mkdtemp-ok
    _CREATED.append((os.getpid(), path))
    return path


def _onerror(func, p, exc_info):
    try:
        os.chmod(os.path.dirname(p), 0o700)
        if os.path.exists(p) and not os.path.islink(p):
            os.chmod(p, 0o700)
        func(p)
    except OSError:
        pass


def remove_tree(path) -> bool:
    if not os.path.exists(path):
        return True
    try:
        shutil.rmtree(path, onerror=_onerror)
    except OSError:
        pass
    if os.path.exists(path):
        print(f"[tempdirs] could not remove {path}", file=sys.stderr)
        return False
    return True


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def sweep_stale(root: str | None = None, now: float | None = None) -> list[str]:
    removed: list[str] = []
    try:
        root = root or tempfile.gettempdir()
        now = time.time() if now is None else now
        for entry in os.scandir(root):
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                match = _MARK_RE.search(entry.name)
                if not match:
                    continue
                pid = int(match.group(1))
                if pid == os.getpid() or _pid_alive(pid):
                    continue
                try:
                    mtime = entry.stat(follow_symlinks=False).st_mtime
                except OSError:
                    continue
                if now - mtime < STALE_SECS:
                    continue
                if remove_tree(entry.path):
                    removed.append(entry.path)
            except Exception:
                continue
    except Exception:
        pass
    return removed


def _cleanup() -> None:
    me = os.getpid()
    for pid, path in reversed(_CREATED):
        if pid == me:
            try:
                remove_tree(path)
            except Exception:
                pass


atexit.register(_cleanup)
try:
    sweep_stale()
except Exception:
    pass
