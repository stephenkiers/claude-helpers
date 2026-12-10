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
import stat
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


def _chmod_dir(p) -> None:
    """chmod p to 0700 when it is a real directory (never a symlink). Never raises."""
    try:
        if stat.S_ISDIR(os.lstat(p).st_mode):
            os.chmod(p, 0o700)
    except OSError:
        pass


def _make_onerror(root):
    """rmtree onerror that only resets permissions. It never calls func again: rmtree may pass
    os.open or os.scandir, which need extra arguments. It chmods the parent only when p is inside
    the tree (p != root), so the temp root itself is never touched."""
    def _reset(func, p, exc_info):
        _chmod_dir(p)
        if os.path.abspath(p) != root:
            _chmod_dir(os.path.dirname(p))
    return _reset


def _reset_tree(root) -> None:
    """Make root and every real directory under it 0700, top-down, without following symlinks."""
    _chmod_dir(root)
    try:
        for dirpath, dirnames, _files in os.walk(root, followlinks=False):
            for d in dirnames:
                _chmod_dir(os.path.join(dirpath, d))
    except Exception:
        pass


def _gone(path) -> bool:
    """True only when nothing (not even a dangling symlink) is at path."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _rmtree_quiet(path) -> None:
    try:
        shutil.rmtree(path, onerror=_make_onerror(os.path.abspath(path)))
    except Exception:
        pass


def remove_tree(path) -> bool:
    """Remove path, resetting permissions and retrying once. Never raises.

    Returns True when path is gone (or never existed). Otherwise prints
    '[tempdirs] could not remove <path>' to stderr and returns False."""
    try:
        if not _gone(path):
            if os.path.islink(path):
                os.unlink(path)
            else:
                _rmtree_quiet(path)
                if not _gone(path):
                    _reset_tree(path)
                    _rmtree_quiet(path)
    except Exception:
        pass
    if _gone(path):
        return True
    print(f"[tempdirs] could not remove {path}", file=sys.stderr)
    return False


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
    """Remove stale temp folders directly in root (default: tempfile.gettempdir()).

    A folder is stale when its name has '-tdp<pid>' with pid not this process and not running, and its
    mtime is at least STALE_SECS before now. Folders owned by another user are skipped (where os.getuid
    exists), so a shared temp dir's folders of other users are never removed. Returns the removed paths.
    Never raises."""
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
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if hasattr(os, "getuid") and st.st_uid != os.getuid():
                    continue
                if now - st.st_mtime < STALE_SECS:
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
