"""Scratch folders under the temp directory: owner-locked creation, teardown, and a sweep of leftovers.

scratch_dir() makes a folder and holds an exclusive flock on <folder>/owner.lock for its whole life. The sweep
removes a marked folder only when its lock can be taken (no live owner), it is a real directory owned by this
uid, and no agent recorded in <folder>/agents is still in use. Unmarked leftovers (no owner.lock) are deleted once
untouched for UNMARKED_MAX_AGE_SECS, and are always reported. Nothing here raises into the command that calls it,
and sweep output goes to stderr only.
"""
import contextlib
import fcntl
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, TextIO, Tuple

from . import agents

PREFIXES: Tuple[str, ...] = ("flow3-merge-", "flow3-doctor-", "flow3-testscheck-", "flow3-main-check-")
LOCK_NAME = "owner.lock"
AGENTS_SUBDIR = "agents"
UNMARKED_MAX_AGE_SECS = 7 * 86400  # human direction 1: delete unmarked leftovers once untouched for 7 days (never longer than 10)

_DAY = 86400
_MB = 1024 * 1024
_TMP_LOCK = "owner.lock.tmp"
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)

_GitRun = Callable[[List[str]], Optional[str]]


def agents_dir(folder: Path) -> Path:
    return folder / AGENTS_SUBDIR


@dataclass
class Leftover:
    path: Path
    size_bytes: int
    age_secs: float
    deleted: bool  # True only when the folder is actually gone


@dataclass
class SweepResult:
    removed: List[Path] = field(default_factory=list)
    kept: List[Path] = field(default_factory=list)
    failed: List[Tuple[Path, str]] = field(default_factory=list)
    unmarked: List[Leftover] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def _warn(err: Optional[TextIO], msg: str) -> None:
    try:
        stream = err if err is not None else sys.stderr
        stream.write(msg + "\n")
        stream.flush()
    except Exception:  # noqa: BLE001 - printing must never fail the caller
        pass


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _common_dir(repo_root: Path) -> Optional[str]:
    """The absolute git common dir of repo_root, or None on any git failure."""
    try:
        out = subprocess.run(["git", "-C", str(repo_root), "rev-parse", "--git-common-dir"],
                             stdin=subprocess.DEVNULL, capture_output=True, text=True)
    except Exception:  # noqa: BLE001
        return None
    text = out.stdout.strip() if out.returncode == 0 else ""
    if not text:
        return None
    path = Path(text)
    if not path.is_absolute():
        path = Path(repo_root) / path
    try:
        return str(path.resolve())
    except OSError:
        return None


def _new_marker(repo_root: Optional[Path]) -> Dict[str, Any]:
    if repo_root is None:
        return {"version": 1, "pid": os.getpid(), "repo_root": None, "common_dir": None}
    return {
        "version": 1,
        "pid": os.getpid(),
        "repo_root": str(Path(repo_root).resolve()),
        "common_dir": _common_dir(Path(repo_root)),
    }


def _read_marker(fd: int) -> Dict[str, Any]:
    """The owner marker JSON read through an open fd, or {} when it cannot be read."""
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        chunks = []
        while True:
            block = os.read(fd, 65536)
            if not block:
                break
            chunks.append(block)
        data = json.loads(b"".join(chunks).decode())
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def _repo_git(marker: Mapping[str, Any]) -> Optional[_GitRun]:
    """A runner for git commands in the recorded repo, or None when the repo is gone.

    The runner returns stdout on success and None on any failure; it never raises.
    """
    try:
        repo = marker.get("repo_root")
        common = marker.get("common_dir")
        if repo and Path(repo).is_dir():
            argv = ["git", "-C", str(repo)]
        elif common and Path(common).exists():
            argv = ["git", "--git-dir=" + str(common)]
        else:
            return None
    except Exception:  # noqa: BLE001
        return None

    def run(args: List[str]) -> Optional[str]:
        try:
            out = subprocess.run(argv + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        except Exception:  # noqa: BLE001
            return None
        return out.stdout if out.returncode == 0 else None

    return run


def _listed_inside(run: _GitRun, folder: Path) -> List[str]:
    """Raw paths of worktrees the repo lists at, or under, folder."""
    out = run(["worktree", "list", "--porcelain"])
    if out is None:
        return []
    target = folder.resolve()
    inside = []
    for line in out.splitlines():
        if not line.startswith("worktree "):
            continue
        raw = line[len("worktree "):]
        path = Path(raw).resolve()
        if path == target or target in path.parents:
            inside.append(raw)
    return inside


def _deregister_inside(run: _GitRun, folder: Path) -> None:
    """Unlock and force-remove every worktree registration at or under folder. Never prunes the whole repo."""
    for raw in _listed_inside(run, folder):
        run(["worktree", "unlock", raw])
        run(["worktree", "remove", "--force", "--force", raw])


def _drop_admin_dirs(common_dir: Path, folder: Path) -> None:
    """Delete the worktree admin dirs whose gitdir points at or under folder."""
    admin_root = common_dir / "worktrees"
    try:
        entries = list(admin_root.iterdir())
    except OSError:
        return
    target = folder.resolve()
    for entry in entries:
        try:
            if not entry.is_dir():
                continue
            text = (entry / "gitdir").read_text().strip()
            if not text:
                continue
            path = Path(text).resolve()
            if path == target or target in path.parents:
                shutil.rmtree(str(entry))
        except OSError:
            continue


def _remove(folder: Path, marker: Mapping[str, Any]) -> Optional[str]:
    """Deregister worktrees inside folder, then remove its contents and the folder. Returns None on success, or
    the error text. Never raises. owner.lock is removed last, so a failed removal leaves the marker for a retry."""
    try:
        run = _repo_git(marker)
        common = marker.get("common_dir")
        if run is not None:
            _deregister_inside(run, folder)
        for child in list(folder.iterdir()):
            if child.name == LOCK_NAME:
                continue
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(str(child))
            else:
                child.unlink()
        if run is not None and common and Path(common).exists() and _listed_inside(run, folder):
            _drop_admin_dirs(Path(common), folder)
        with contextlib.suppress(FileNotFoundError):
            (folder / LOCK_NAME).unlink()
        folder.rmdir()
        return None
    except Exception as e:  # noqa: BLE001 - teardown must never raise
        return str(e) or type(e).__name__


@contextlib.contextmanager
def scratch_dir(prefix: str, repo_root: Optional[Path] = None, *, root: Optional[Path] = None,
                sweep_first: bool = True, err: Optional[TextIO] = None) -> Iterator[Path]:
    if sweep_first:
        sweep(repo_root, root=root, err=err)
    base = root if root is not None else Path(tempfile.gettempdir())
    folder = Path(tempfile.mkdtemp(prefix=prefix, dir=str(base)))
    marker = _new_marker(repo_root)
    fd: Optional[int] = None
    try:
        tmp = folder / _TMP_LOCK
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | _CLOEXEC | _NOFOLLOW, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        view = memoryview((json.dumps(marker) + "\n").encode())
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
        os.rename(str(tmp), str(folder / LOCK_NAME))
        yield folder
    finally:
        reason = _remove(folder, marker)
        if reason is not None:
            _warn(err, "warning: could not remove scratch folder %s: %s" % (folder, reason))
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)


def _tree_stats(path: Path) -> Tuple[int, Optional[float]]:
    """(total size of non-directory entries, newest mtime in the tree), using lstat. The mtime is None when the
    folder itself cannot be stat'd."""
    size = 0
    try:
        newest: Optional[float] = os.lstat(str(path)).st_mtime
    except OSError:
        newest = None
    for dirpath, dirnames, filenames in os.walk(str(path)):
        for name in dirnames + filenames:
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            newest = st.st_mtime if newest is None else max(newest, st.st_mtime)
            if not stat.S_ISDIR(st.st_mode):
                size += st.st_size
    return size, newest


def _sweep_unmarked(path: Path, repo_root: Optional[Path], now: float, result: SweepResult) -> None:
    size, newest = _tree_stats(path)
    age = max(0.0, now - newest) if newest is not None else 0.0
    entry = Leftover(path=path, size_bytes=size, age_secs=age, deleted=False)
    result.unmarked.append(entry)
    if age < UNMARKED_MAX_AGE_SECS:
        return
    marker = {"repo_root": str(Path(repo_root).resolve()) if repo_root is not None else None, "common_dir": None}
    reason = _remove(path, marker)
    if reason is None and not os.path.lexists(str(path)):
        entry.deleted = True
        result.removed.append(path)
    else:
        result.failed.append((path, reason or "folder still exists"))


def _agents_clear(folder: Path, now: float, result: SweepResult) -> bool:
    """True when no agent recorded in folder is in use and every agent past its deadline was stopped.

    Unreadable or unverifiable records keep the folder and add a warning. Nothing is signalled unless every live
    record past its deadline passes the strict re-check.
    """
    adir = agents_dir(folder)
    busy = False
    blocked = False
    overdue = False
    for path, data in agents.read_raw(adir):
        if data is None:
            result.warnings.append("agent record %s is unreadable; keeping %s" % (path, folder))
            blocked = True
            continue
        try:
            pid = int(data.get("pid"))
            group = int(data.get("pgid", pid))
        except (TypeError, ValueError):
            result.warnings.append("agent record %s has no usable pid; keeping %s" % (path, folder))
            blocked = True
            continue
        if not agents._members_live(group):
            continue
        started_at = data.get("started_at")
        timeout = data.get("timeout_secs")
        if not (_is_num(started_at) and _is_num(timeout)):
            result.warnings.append("could not verify agent pid %d (group %d): no start time or timeout recorded; "
                                   "not signalled, keeping %s" % (pid, group, folder))
            blocked = True
            continue
        if now <= started_at + timeout:
            busy = True
            continue
        problem = agents.strict_identity_problem(data)
        if problem is not None:
            result.warnings.append("could not verify agent pid %d (group %d): %s; not signalled, keeping %s"
                                   % (pid, group, problem, folder))
            blocked = True
            continue
        overdue = True
    if busy or blocked:
        return False
    if not overdue:
        return True
    _stopped, failures = agents.stop_all(adir)
    result.warnings.extend(failures)
    return not failures


def _sweep_marked(path: Path, lock: Path, now: float, result: SweepResult) -> None:
    try:
        fd = os.open(str(lock), os.O_RDONLY | _NOFOLLOW | _CLOEXEC)
    except FileNotFoundError:
        return  # the owner finished between the listing and now
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            result.kept.append(path)  # a live owner holds the lock
            return
        st = os.lstat(str(path))
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
            result.kept.append(path)
            result.warnings.append("%s is not a directory owned by the current user; keeping it" % path)
            return
        marker = _read_marker(fd)
        if not _agents_clear(path, now, result):
            result.kept.append(path)
            return
        reason = _remove(path, marker)
        if reason is None:
            result.removed.append(path)
        else:
            result.failed.append((path, reason))
    finally:
        os.close(fd)


def _sweep_one(path: Path, repo_root: Optional[Path], now: float, result: SweepResult) -> None:
    lock = path / LOCK_NAME
    try:
        lst = os.lstat(str(lock))
    except FileNotFoundError:
        _sweep_unmarked(path, repo_root, now, result)
        return
    if not stat.S_ISREG(lst.st_mode):
        result.kept.append(path)
        result.warnings.append("%s has an owner marker that is not a regular file; keeping it" % path)
        return
    _sweep_marked(path, lock, now, result)


def _sweep_stale(repo_root: Path, result: SweepResult) -> None:
    """Deregister worktrees the repo still lists under a flow3 prefix whose directory is gone (a folder removed
    by hand or by a crash). Only those named entries are touched; the repo is never pruned."""
    run = _repo_git({"repo_root": str(repo_root)})
    if run is None:
        return
    out = run(["worktree", "list", "--porcelain"])
    if out is None:
        return
    stale = []
    for line in out.splitlines():
        if not line.startswith("worktree "):
            continue
        raw = line[len("worktree "):]
        if Path(raw).name.startswith(PREFIXES) and not os.path.lexists(raw):
            stale.append(Path(raw))
    if not stale:
        return
    common = _common_dir(repo_root)
    for path in stale:
        _deregister_inside(run, path)
        if common is not None and _listed_inside(run, path):
            _drop_admin_dirs(Path(common), path)


def _sweep(repo_root: Optional[Path], root: Optional[Path], now: float, result: SweepResult) -> None:
    base = root if root is not None else Path(tempfile.gettempdir())
    try:
        names = sorted(os.listdir(str(base)))
    except OSError as e:
        result.warnings.append("could not list %s: %s" % (base, e))
        names = []
    for name in names:
        if not name.startswith(PREFIXES):
            continue
        path = base / name
        try:
            st = os.lstat(str(path))
        except OSError:
            continue
        if not stat.S_ISDIR(st.st_mode):
            continue  # symlinks and files are never touched
        try:
            _sweep_one(path, repo_root, now, result)
        except Exception as e:  # noqa: BLE001 - one folder must not stop the others
            result.failed.append((path, str(e) or type(e).__name__))
    if repo_root is not None:
        try:
            _sweep_stale(Path(repo_root), result)
        except Exception as e:  # noqa: BLE001
            result.warnings.append("could not check stale worktrees: %s" % e)


def sweep(repo_root: Optional[Path] = None, *, root: Optional[Path] = None, now: Optional[float] = None,
          report: bool = True, err: Optional[TextIO] = None) -> SweepResult:
    """Remove stale flow3 scratch folders. Never raises. Report lines go to err (default stderr), prefixed
    'flow3: '; nothing goes to stdout."""
    result = SweepResult()
    try:
        _sweep(repo_root, root, time.time() if now is None else now, result)
    except Exception as e:  # noqa: BLE001
        result.warnings.append("sweep stopped early: %s" % e)
    if report:
        try:
            for line in report_lines(result):
                _warn(err, "flow3: " + line)
        except Exception:  # noqa: BLE001
            pass
    return result


def report_lines(result: SweepResult) -> List[str]:
    """Plain lines describing unmarked leftovers, deletions, failures and warnings (no 'flow3: ' prefix)."""
    lines: List[str] = []
    unmarked = result.unmarked
    if unmarked:
        total = sum(u.size_bytes for u in unmarked) / _MB
        oldest = max(u.age_secs for u in unmarked) / _DAY
        deleted = sum(1 for u in unmarked if u.deleted)
        lines.append("found %d unmarked leftover temp folder(s) from older flow3 runs, %.1f MB in total, "
                     "oldest untouched for %.1f days; %d deleted, %d kept"
                     % (len(unmarked), total, oldest, deleted, len(unmarked) - deleted))
    for u in unmarked:
        if u.deleted:
            lines.append("deleted unmarked leftover %s (%.1f MB, untouched %.1f days)"
                         % (u.path, u.size_bytes / _MB, u.age_secs / _DAY))
    unmarked_paths = {u.path for u in unmarked}
    for path, reason in result.failed:
        if path in unmarked_paths:
            lines.append("warning: could not remove leftover %s: %s" % (path, reason))
        else:
            lines.append("warning: could not remove scratch folder %s: %s" % (path, reason))
    for warning in result.warnings:
        lines.append("warning: " + warning)
    return lines
