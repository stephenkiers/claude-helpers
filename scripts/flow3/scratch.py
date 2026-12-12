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


def _key(path: Path) -> str:
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


def _sweep_unmarked(path: Path, repo_root: Optional[Path], now: float, result: SweepResult) -> None:
    size, newest = _tree_stats(path)
    age = max(0.0, now - newest) if newest is not None else 0.0
    entry = Leftover(path=path, size_bytes=size, age_secs=age, deleted=False)
    result.unmarked.append(entry)
    if age < UNMARKED_MAX_AGE_SECS:
        return  # younger than the limit: kept, reported, not deleted
    reason: Optional[str] = None
    try:
        if repo_root is not None:
            run = _repo_git({"repo_root": str(Path(repo_root))})
            if run is not None:
                _deregister_inside(run, path)
        shutil.rmtree(str(path))
    except Exception as e:  # noqa: BLE001 - one folder must not stop the others
        reason = str(e) or type(e).__name__
    if reason is None and not os.path.lexists(str(path)):
        entry.deleted = True
    else:
        result.failed.append((path, reason or "folder still exists"))


def _commands_state(folder: Path, t: float) -> Tuple[str, List[str], List[Dict[str, Any]]]:
    """('idle' | 'busy' | 'expired', warnings, raw dicts of the live records) for the commands recorded in folder.

    Unreadable or half-written records are busy. Liveness is group-wide (agents.live). A live record without a
    recorded start time or timeout is busy. A live record still inside its deadline makes the folder busy; only
    when every live record is past its deadline is the state expired.
    """
    adir = agents_dir(folder)
    entries = agents.read_raw(adir)
    if any(data is None for _path, data in entries):
        return "busy", ["leftover %s: a command record is unreadable or half-written; kept" % folder], []
    raw_by_pid: Dict[int, Dict[str, Any]] = {}
    for _path, data in entries:
        if data is None:
            continue
        pid = data.get("pid")
        if isinstance(pid, int) and not isinstance(pid, bool):
            raw_by_pid[pid] = data
    live_recs = agents.live(adir)
    if not live_recs:
        return "idle", [], []
    raws: List[Dict[str, Any]] = []
    for rec in live_recs:
        raw = raw_by_pid.get(rec.pid)
        if raw is None or not (_is_num(raw.get("started_at")) and _is_num(raw.get("timeout_secs"))):
            return "busy", ["leftover %s: command pid %d has no recorded start time or timeout; kept"
                            % (folder, rec.pid)], []
        raws.append(raw)
    if any(t <= raw["started_at"] + raw["timeout_secs"] for raw in raws):
        return "busy", [], []
    return "expired", [], raws


def _sweep_marked(path: Path, lock_fd: int, repo_root: Optional[Path], now: float, result: SweepResult) -> None:
    """Sweep a folder whose owner.lock is open read-only at lock_fd. Caller closes lock_fd."""
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        result.kept.append(path)  # a live owner holds the lock
        return
    marker = _read_marker(lock_fd)
    state, warnings, raws = _commands_state(path, now)
    result.warnings.extend(warnings)
    if state == "busy":
        result.kept.append(path)
        return
    if state == "expired":
        problems: List[str] = []
        for raw in raws:
            problem = agents.strict_identity_problem(raw)
            if problem is not None:
                problems.append("leftover %s: command pid %s passed its timeout but could not be verified (%s); "
                                "not signalled, kept" % (path, raw.get("pid"), problem))
        if problems:
            result.warnings.extend(problems)
            result.kept.append(path)
            return
        _stopped, failures = agents.stop_all(agents_dir(path))
        if failures:
            result.warnings.extend(failures)
            result.kept.append(path)
            return
    reason = _remove(path, marker)
    if reason is None:
        result.removed.append(path)
    else:
        result.failed.append((path, reason))


def _sweep_one(path: Path, repo_root: Optional[Path], now: float, result: SweepResult) -> None:
    lock = path / LOCK_NAME
    try:
        fd = os.open(str(lock), os.O_RDONLY | _NOFOLLOW | _CLOEXEC)
    except FileNotFoundError:
        _sweep_unmarked(path, repo_root, now, result)
        return
    try:
        _sweep_marked(path, fd, repo_root, now, result)
    finally:
        os.close(fd)


def _forget_missing(folder: Path, wts: List[str], repo_root: Path, result: SweepResult) -> None:
    """A worktree the repo lists under a folder that no longer exists: no live owner can exist without its folder,
    so unlock and force-remove the registrations and drop their admin dirs."""
    run = _repo_git({"repo_root": str(repo_root)})
    if run is None:
        result.failed.append((folder, "recorded repo is gone"))
        return
    for raw in wts:
        run(["worktree", "unlock", raw])
        run(["worktree", "remove", "--force", "--force", raw])
    if _listed_inside(run, folder):
        common = _common_dir(Path(repo_root))
        if common is not None:
            _drop_admin_dirs(Path(common), folder)
    result.removed.append(folder)


def _sweep_candidate(path: Path, repo_root: Optional[Path], wts: List[str], now: float,
                     result: SweepResult) -> None:
    try:
        st = os.lstat(str(path))
    except FileNotFoundError:
        if wts and repo_root is not None:
            _forget_missing(path, wts, Path(repo_root), result)
        return
    if not (stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode) and st.st_uid == os.getuid()):
        result.kept.append(path)
        return
    _sweep_one(path, repo_root, now, result)


def _sweep(repo_root: Optional[Path], root: Optional[Path], now: float, result: SweepResult) -> None:
    base = root if root is not None else Path(tempfile.gettempdir())
    candidates: Dict[str, Path] = {}
    worktrees: Dict[str, List[str]] = {}
    try:
        names = sorted(os.listdir(str(base)))
    except OSError as e:
        result.warnings.append("could not list %s: %s" % (base, e))
        names = []
    for name in names:
        if name.startswith(PREFIXES):
            path = base / name
            candidates.setdefault(_key(path), path)
    if repo_root is not None:
        try:
            run = _repo_git({"repo_root": str(Path(repo_root))})
            out = run(["worktree", "list", "--porcelain"]) if run is not None else None
        except Exception as e:  # noqa: BLE001
            out = None
            result.warnings.append("could not list git worktrees: %s" % e)
        for line in (out or "").splitlines():
            if not line.startswith("worktree "):
                continue
            raw = line[len("worktree "):]
            parent = Path(raw).parent
            if not parent.name.startswith(PREFIXES):
                continue
            key = _key(parent)
            candidates.setdefault(key, parent)
            worktrees.setdefault(key, []).append(raw)
    for key, path in candidates.items():
        try:
            _sweep_candidate(path, repo_root, worktrees.get(key, []), now, result)
        except Exception as e:  # noqa: BLE001 - one folder must not stop the others
            result.failed.append((path, str(e) or type(e).__name__))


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
    """Plain lines (no 'flow3: ' prefix): removals, unmarked leftovers, their deletions, failures and warnings."""
    lines: List[str] = []
    if result.removed:
        lines.append("removed %d temp folder(s) left by killed flow3 runs" % len(result.removed))
    unmarked = result.unmarked
    if unmarked:
        total = sum(u.size_bytes for u in unmarked) / _MB
        oldest = max(u.age_secs for u in unmarked) / _DAY
        lines.append("found %d unmarked leftover temp folder(s) from older flow3 runs, %.1f MB in total, "
                     "oldest untouched for %.1f days; unmarked folders are deleted once untouched for 7 days"
                     % (len(unmarked), total, oldest))
    for u in unmarked:
        if u.deleted:
            lines.append("deleted unmarked leftover %s (%.1f MB, untouched %.1f days)"
                         % (u.path, u.size_bytes / _MB, u.age_secs / _DAY))
    for path, reason in result.failed:
        lines.append("warning: could not remove leftover %s: %s" % (path, reason))
    for warning in result.warnings:
        lines.append("warning: " + warning)
    return lines
