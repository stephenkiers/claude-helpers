"""Scratch folders under the temp directory: owner-locked creation, teardown, and a sweep of leftovers.

scratch_dir() makes a folder and holds an exclusive flock on <folder>/owner.lock for its whole life. The sweep
removes a marked folder only when its lock can be taken (no live owner), it is a real directory owned by this
uid, and no agent recorded in <folder>/agents is still in use. Unmarked leftovers (no owner.lock) are deleted once
untouched for UNMARKED_MAX_AGE_SECS, and are always reported. Worktree-derived candidates are accepted only in
flow3's own layout. Nothing here raises into the command that calls it, and sweep output goes to stderr only.
"""
import contextlib
import fcntl
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Literal, Mapping, Optional, TextIO, Tuple

from scripts.workflow import repo_identity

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
# The checkout folder the main-check sweep creates. The name looks like a ticket worktree and holds words tests
# search for, so it is kept distinct. It uses only lowercase letters, digits and hyphens, and is kept short because
# of the 104-byte socket path limit on macOS. The resolved macOS path (through /private/var) can already exceed that
# limit, so a check must not bind a socket by absolute path under this folder.
SWEEP_CHECKOUT = "0000-driver-merge-test"
# The old main-check checkout name. It stays so folders left by older versions are still cleaned up.
LEGACY_SWEEP_CHECKOUT = "tip"
# The worktree basenames each prefix's site creates. flow3-merge- uses a clone, so it has no worktree shape.
_LEAF_FOR_PREFIX = {
    "flow3-main-check-": frozenset({SWEEP_CHECKOUT, LEGACY_SWEEP_CHECKOUT}),
    "flow3-doctor-": frozenset({"base"}),
    "flow3-testscheck-": frozenset({"base"}),
}
# Entries a flow3 folder may hold. Anything else in an unmarked folder outside the sweep root is not deleted.
_KNOWN_ENTRIES = frozenset({"base", SWEEP_CHECKOUT, LEGACY_SWEEP_CHECKOUT, "clone", "logs", "agents", LOCK_NAME,
                            _TMP_LOCK})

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


class _DroppedRegistration(type(Path())):  # type: ignore[misc]
    """A SweepResult.removed entry whose folder was already gone: only its worktree registrations were dropped."""


def _warn(err: Optional[TextIO], msg: str) -> None:
    try:
        stream = err if err is not None else sys.stderr
        stream.write(msg + "\n")
        stream.flush()
    except Exception:  # noqa: BLE001 - printing must never fail the caller
        pass


def _is_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _group_problem(data: Mapping[str, Any]) -> Optional[str]:
    """None only when pid is an int above 1 and pgid equals it: each agent leads its own group (record() writes it
    that way), so any other pgid is a group that was never verified. A reason otherwise."""
    pid = data.get("pid")
    pgid = data.get("pgid")
    if not (_is_int(pid) and _is_int(pgid) and pid is not None and pid > 1 and pgid == pid):
        return "pgid %r is not pid %r (above 1)" % (pgid, pid)
    return None


def _identity_problem(raw: Mapping[str, Any]) -> Optional[str]:
    """Why a record cannot be signalled right now: its group is not its own, or the leader's identity does not verify."""
    return _group_problem(raw) or agents.strict_identity_problem(raw)


def _valid_record(data: Mapping[str, Any]) -> bool:
    """The fields agents._read needs, with the types it needs: pid and pgid are ints (not bool), pgid == pid > 1, and
    role, label and started are strings. A record that fails this is unreadable, so it counts as in use."""
    return _group_problem(data) is None and all(isinstance(data.get(k), str) for k in ("role", "label", "started"))


def _remedy(folder: Path, pgid: Any = None) -> str:
    if _is_int(pgid):
        return "check with `ps -g %d`; if nothing there is a flow3 command, delete %s" % (pgid, folder)
    return "if no flow3 install/check command is still running for this repo, delete %s" % folder


def _common_dir(repo_root: Path) -> Optional[str]:
    """The absolute git common dir of repo_root, or None on any git failure.

    A checkout whose `.git` is a directory, or a linked worktree's `.git` file, is answered by reading it (no git
    process); anything else, and any repo without a HEAD file, is left to `git rev-parse`.
    """
    fast = repo_identity.common_dir_from_files(Path(repo_root))
    if fast is not None:
        return fast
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


def _repo_marker(repo_root: Path) -> Dict[str, Any]:
    """The repo identity used for git runs: its path and its common dir (None when git cannot say)."""
    return {"repo_root": str(Path(repo_root)), "common_dir": _common_dir(Path(repo_root))}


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


def _git_works(argv: List[str], args: List[str]) -> bool:
    try:
        out = subprocess.run(argv + args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE)
    except Exception:  # noqa: BLE001
        return False
    return out.returncode == 0


def _repo_git(marker: Mapping[str, Any]) -> Optional[_GitRun]:
    """A runner for git commands in the recorded repo, or None when there is no repo to talk to.

    repo_root is used only when git works there; otherwise the recorded common dir, when git works there. Neither
    working means there are no registrations to drop, so the caller goes ahead with deletion. The runner returns
    stdout on success and None on any failure; it never raises.
    """
    try:
        repo: str = marker.get("repo_root") or ""
        common = marker.get("common_dir")
        argv: Optional[List[str]] = None
        # git walks up from a plain directory into any enclosing repo, so repo_root is accepted only when its common
        # dir is the recorded one (when the marker recorded one).
        same_repo = bool(repo) and Path(repo).is_dir() and _git_works(["git", "-C", str(repo)],
                                                                     ["rev-parse", "--git-common-dir"])
        if same_repo and (not common or _common_dir(Path(repo)) == common):
            argv = ["git", "-C", str(repo)]
        elif common and Path(common).exists() and _git_works(["git", "--git-dir=" + str(common)],
                                                             ["rev-parse", "--git-dir"]):
            argv = ["git", "--git-dir=" + str(common)]
        if argv is None:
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


def _listed_inside(run: _GitRun, folder: Path) -> Optional[List[str]]:
    """Raw paths of worktrees the repo lists at, or under, folder. None when `git worktree list` fails."""
    out = run(["worktree", "list", "--porcelain"])
    if out is None:
        return None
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


def _deregister_inside(run: _GitRun, folder: Path, common: Optional[str]) -> Optional[str]:
    """Unlock and force-remove every worktree registration at or under folder, then check that none is left.
    Never prunes the whole repo. Returns None when the registrations are verifiably gone, or the reason."""
    wts = _listed_inside(run, folder)
    if wts is None:
        return "could not list worktrees"
    for raw in wts:
        run(["worktree", "unlock", raw])
        run(["worktree", "remove", "--force", "--force", raw])
    left = _listed_inside(run, folder)
    if left:
        if common is not None:
            _drop_admin_dirs(Path(common), folder)
        left = _listed_inside(run, folder)
    if left is None:
        return "could not list worktrees"
    if left:
        return "worktree registration still listed"
    return None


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
    the error text. Never raises. owner.lock is removed last, so a failed removal leaves the marker for a retry.
    A child that cannot be removed does not stop the others; the first error is returned."""
    try:
        run = _repo_git(marker)
        if run is not None:
            err = _deregister_inside(run, folder, marker.get("common_dir"))
            if err is not None:
                return err
        first: Optional[str] = None
        for child in list(folder.iterdir()):
            if child.name == LOCK_NAME:
                continue
            try:
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(str(child))
                else:
                    child.unlink()
            except Exception as e:  # noqa: BLE001 - keep going with the other children
                if first is None:
                    first = str(e) or type(e).__name__
        if first is not None:
            return first
        with contextlib.suppress(FileNotFoundError):
            (folder / LOCK_NAME).unlink()
        folder.rmdir()
        return None
    except Exception as e:  # noqa: BLE001 - teardown must never raise
        return str(e) or type(e).__name__


@contextlib.contextmanager
def scratch_dir(prefix: str, repo_root: Optional[Path] = None, *, root: Optional[Path] = None,
                sweep_first: bool = True, err: Optional[TextIO] = None) -> Iterator[Path]:
    """Make a scratch folder under root (default: the temp dir) and hold its owner.lock for the folder's life.

    With sweep_first=True (the default) a sweep runs first. That sweep can delete other folders and can stop
    expired orphaned commands, so pass sweep_first=False to skip it. The flocked owner.lock is held until exit.
    OSError is raised if the folder or its lock cannot be created. On exit, worktree registrations under the folder
    are dropped and everything inside it is deleted, so callers must copy anything they want to keep elsewhere.
    Teardown never raises: a failure is printed to err as a warning and the folder is left for a later sweep.
    Commands run inside must be recorded in agents_dir(folder) (checks.run(agents_dir=...)); otherwise a later
    sweep may delete the folder under them after the owner dies.
    """
    if sweep_first:
        sweep(repo_root, root=root, err=err)
    base = root if root is not None else Path(tempfile.gettempdir())
    marker = _new_marker(repo_root)
    folder = Path(tempfile.mkdtemp(prefix=prefix, dir=str(base)))
    fd: Optional[int] = None
    try:
        tmp = folder / _TMP_LOCK
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | _CLOEXEC | _NOFOLLOW, 0o600)
        # Blocking: a sweeper's setup probe may hold this file for a moment, and must not make us fail.
        fcntl.flock(fd, fcntl.LOCK_EX)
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


def _inside(path: Path, parent: Path) -> bool:
    return path == parent or parent in path.parents


def _outside(path: Path, base: Path) -> bool:
    """True when path is not a direct child of the sweep root base."""
    return _key(path.parent) != _key(base)


def _unknown_entries(path: Path) -> List[str]:
    try:
        return sorted(c.name for c in path.iterdir() if c.name not in _KNOWN_ENTRIES)
    except OSError:
        return ["<unreadable>"]


def _lock_problem(raw: str, lines: List[str]) -> Tuple[Optional[str], bool]:
    """(why a registered worktree's lock keeps its folder or None, whether its lock is git's own 'initializing' lock).
    An 'initializing' lock does not block, but is reported so the caller can skip the checkout's status: a killed
    add leaves a partial checkout that git status would call dirty forever. The porcelain line is checked first; the
    admin dir's `locked` file is read too, so a git that does not print locks is still covered."""
    initializing = False
    for ln in lines:
        if ln == "locked" or ln.startswith("locked "):
            if ln[len("locked"):].strip() == "initializing":
                initializing = True
            else:
                return "has a locked worktree %s (git worktree unlock %s)" % (raw, raw), False
    if not os.path.isdir(raw):
        return None, initializing
    try:
        probe = subprocess.run(["git", "-C", raw, "rev-parse", "--absolute-git-dir"], stdin=subprocess.DEVNULL,
                               capture_output=True, text=True)
    except Exception:  # noqa: BLE001
        return None, initializing
    if probe.returncode != 0 or not probe.stdout.strip():
        return None, initializing  # the status check reports a broken checkout
    try:
        reason = (Path(probe.stdout.strip()) / "locked").read_text().strip()
    except FileNotFoundError:
        return None, initializing
    except OSError:
        return "has a worktree whose lock cannot be read: %s" % raw, False
    if reason == "initializing":
        return None, True
    return "has a locked worktree %s (git worktree unlock %s)" % (raw, raw), False


def _outside_risk(folder: Path, repo_root: Optional[Path]) -> Optional[str]:
    """Why an aged unmarked folder outside the sweep root must be kept: a worktree registered in it is locked or has
    uncommitted changes, or git cannot say. None when every registration is unlocked and clean, or there is none.
    Untracked files always count (--untracked-files=normal), whatever status.showUntrackedFiles says."""
    if repo_root is None:
        return "has no repo to check its worktrees"
    run = _repo_git(_repo_marker(Path(repo_root)))
    if run is None:
        return "could not check its worktrees"
    listed = _listed_inside(run, folder)
    if listed is None:
        return "could not list its worktrees"
    if not listed:
        return None
    porcelain = run(["worktree", "list", "--porcelain"])
    if porcelain is None:
        return "could not list its worktrees"
    for block in porcelain.split("\n\n"):
        lines = block.splitlines()
        raw = next((ln[len("worktree "):] for ln in lines if ln.startswith("worktree ")), None)
        if raw is None or raw not in listed:
            continue
        problem, initializing = _lock_problem(raw, lines)
        if problem is not None:
            return problem
        if initializing:
            continue  # git's interrupted add: its partial checkout is not user work; _deregister_inside unlocks and removes it
        if not os.path.isdir(raw):
            continue  # the checkout is gone, so no uncommitted work can be in it; _deregister_inside prunes it
        if not os.path.lexists(os.path.join(raw, ".git")):
            continue  # the checkout has no .git, so git status would answer for another repo; _deregister_inside prunes it
        try:
            st = subprocess.run(["git", "-C", raw, "status", "--porcelain", "--untracked-files=normal"],
                                stdin=subprocess.DEVNULL, capture_output=True, text=True)
        except Exception:  # noqa: BLE001
            return "could not check worktree %s" % raw
        if st.returncode != 0:
            return "could not check worktree %s" % raw
        if st.stdout.strip():
            return "has uncommitted changes in worktree %s" % raw
    return None


def _note_unmarked(path: Path, result: SweepResult, now: float) -> Leftover:
    """Measure an unmarked folder and record it in the report, whether or not it is later deleted."""
    size, newest = _tree_stats(path)
    age = max(0.0, now - newest) if newest is not None else 0.0
    entry = Leftover(path=path, size_bytes=size, age_secs=age, deleted=False)
    result.unmarked.append(entry)
    return entry


def _sweep_unmarked(path: Path, repo_root: Optional[Path], now: float, result: SweepResult, base: Path,
                    hold: bool) -> None:
    entry = _note_unmarked(path, result, now)
    if hold:
        result.kept.append(path)  # the repo's worktrees could not be listed, so this folder's registrations are unknown
        return
    if entry.age_secs < UNMARKED_MAX_AGE_SECS:
        return  # younger than the limit: kept, reported, not deleted
    if _outside(path, base):
        extra = _unknown_entries(path)
        if extra:
            result.kept.append(path)
            result.warnings.append("leftover %s is outside %s and holds entries flow3 does not make (%s); "
                                   "not deleted" % (path, base, ", ".join(extra)))
            return
        risk = _outside_risk(path, repo_root)
        if risk is not None:
            result.kept.append(path)
            result.warnings.append("leftover %s is outside %s and %s; not deleted; %s"
                                   % (path, base, risk, _remedy(path)))
            return
    reason: Optional[str] = None
    vanished = False  # a FileNotFoundError means an entry vanished during removal, from another sweeper or process
    try:
        common = _common_dir(Path(repo_root)) if repo_root is not None else None
        if common is not None and repo_root is not None:
            run = _repo_git(_repo_marker(Path(repo_root)))
            if run is not None:
                reason = _deregister_inside(run, path, common)
        if reason is None:
            shutil.rmtree(str(path))
    except FileNotFoundError:
        vanished = True
    except Exception as e:  # noqa: BLE001 - one folder must not stop the others
        reason = str(e) or type(e).__name__
    gone = not os.path.lexists(str(path))
    if gone and reason is None:
        entry.deleted = True
    elif gone:
        result.unmarked.remove(entry)  # another sweeper removed it: not a failure, not reported
    elif vanished:
        result.failed.append((path, "deletion interrupted: an entry vanished during removal; will retry on a later sweep"))
    else:
        result.failed.append((path, reason or "folder still exists"))


# An unreadable placeholder counts as busy until its mtime plus this many seconds (checks.py's no-timeout fallback
# plus its grace), then is ignored.
PLACEHOLDER_UNREADABLE_SECS = 3600 + 60


def _placeholder_busy(adir: Path, t: float) -> bool:
    """True when adir holds a placeholder that still covers a starting command: its expires_at is after t, or it
    cannot be read and its mtime is within PLACEHOLDER_UNREADABLE_SECS of t. Expired ones are ignored. Never raises."""
    try:
        paths = sorted(adir.glob(agents.PLACEHOLDER_PREFIX + "*.json")) if adir.is_dir() else []
    except OSError:
        return False
    for path in paths:
        try:
            data = json.loads(path.read_text())
            if not isinstance(data, dict) or not _is_num(data.get("expires_at")):
                raise ValueError("no expires_at")
            expires = float(data["expires_at"])
        except FileNotFoundError:
            continue  # its command was recorded or ended while we looked
        except (OSError, ValueError):
            try:
                mtime = os.lstat(str(path)).st_mtime
            except OSError:
                continue
            if t < mtime + PLACEHOLDER_UNREADABLE_SECS:
                return True
            continue
        if expires > t:
            return True
    return False


def _commands_state(folder: Path, t: float) -> Tuple[str, List[str], List[Dict[str, Any]]]:
    """('idle' | 'busy' | 'expired', warnings, raw dicts of the live records) for the commands recorded in folder.

    Unreadable, half-written or incomplete records are busy, and agents.live is not called while one is present, so
    nothing is dropped. Liveness is group-wide (agents.live). A live record without a recorded start time or timeout
    is busy. A live record still inside its deadline makes the folder busy; only when every live record is past its
    deadline is the state expired.
    A placeholder (agents.is_placeholder) not yet past its expires_at makes the folder busy before anything else is
    read; see _placeholder_busy. Nothing is ever signalled on account of a placeholder.
    """
    adir = agents_dir(folder)
    if _placeholder_busy(adir, t):
        return "busy", [], []
    entries = agents.read_raw(adir)
    for _path, data in entries:
        if data is None or not _valid_record(data):
            pgid = data.get("pgid") if data is not None else None
            return "busy", ["leftover %s: a command record is unreadable, half-written or incomplete; kept; %s"
                            % (folder, _remedy(folder, pgid))], []
    raw_by_pid: Dict[int, Dict[str, Any]] = {}
    for _path, data in entries:
        if data is not None:
            raw_by_pid[data["pid"]] = data
    live_recs = agents.live(adir)
    if not live_recs:
        return "idle", [], []
    raws: List[Dict[str, Any]] = []
    for rec in live_recs:
        raw = raw_by_pid.get(rec.pid)
        if raw is None or not (_is_num(raw.get("started_at")) and _is_num(raw.get("timeout_secs"))):
            return "busy", ["leftover %s: command pid %d has no recorded start time or timeout; kept; %s"
                            % (folder, rec.pid, _remedy(folder, rec.pgid))], []
        raws.append(raw)
    if any(t <= raw["started_at"] + raw["timeout_secs"] for raw in raws):
        return "busy", [], []
    return "expired", [], raws


def _verify_record(path: Path) -> Optional[str]:
    """Re-read one command record and check its identity right now. None only when it verifies; otherwise a reason."""
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return "record is unreadable"
    if not isinstance(raw, dict):
        return "record is not an object"
    return _identity_problem(raw)


def _sweep_marked(path: Path, lock_fd: int, now: float, result: SweepResult) -> None:
    """Sweep a folder whose owner.lock is open read-only at lock_fd. Caller closes lock_fd."""
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        result.kept.append(path)  # a live owner holds the lock
        return
    if os.fstat(lock_fd).st_nlink == 0 or not os.path.lexists(str(path)):
        return  # another sweeper removed it while we waited for the lock
    marker = _read_marker(lock_fd)
    state, warnings, raws = _commands_state(path, now)
    result.warnings.extend(warnings)
    if state == "busy":
        result.kept.append(path)
        return
    if state == "expired":
        problems: List[str] = []
        for raw in raws:
            problem = _identity_problem(raw)
            if problem is not None:
                problems.append("leftover %s: command pid %s passed its timeout but could not be verified (%s); "
                                "not signalled, kept; %s"
                                % (path, raw.get("pid"), problem, _remedy(path, raw.get("pgid"))))
        if problems:
            result.warnings.extend(problems)
            result.kept.append(path)
            return
        _stopped, failures = agents.stop_all(agents_dir(path), verify=_verify_record)
        if failures:
            result.warnings.extend(failures)
            result.kept.append(path)
            return
    reason = _remove(path, marker)
    if reason is None:
        result.removed.append(path)
    elif os.path.lexists(str(path)):
        result.failed.append((path, reason))


def _setup_state(path: Path) -> Tuple[Literal["busy", "free", "error"], Optional[OSError]]:
    """Probe owner.lock.tmp: 'busy' when another process holds its flock (the folder is being created), 'free' when
    nothing holds it or there is no such file, and 'error' with the cause when the probe itself fails (the open or
    the flock). A probe that fails is never read as 'free'."""
    try:
        fd = os.open(str(path / _TMP_LOCK), os.O_RDONLY | _NOFOLLOW | _CLOEXEC)
    except FileNotFoundError:
        return "free", None
    except OSError as e:
        return "error", e
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "busy", None
        except OSError as e:
            return "error", e
        return "free", None
    finally:
        os.close(fd)


def _sweep_one(path: Path, repo_root: Optional[Path], now: float, result: SweepResult, base: Path,
               hold: bool) -> None:
    lock = path / LOCK_NAME
    try:
        fd = os.open(str(lock), os.O_RDONLY | _NOFOLLOW | _CLOEXEC)
    except FileNotFoundError:
        if not os.path.lexists(str(path)):
            return  # the folder vanished during the sweep
        state, probe_err = _setup_state(path)
        if state == "busy":
            return  # a new folder whose owner is still creating it
        if state == "error":
            _note_unmarked(path, result, now)  # counted in the unmarked report, with its size and age
            result.kept.append(path)
            result.warnings.append("%s: could not probe its setup lock (%s); kept; %s"
                                   % (path, probe_err, _remedy(path)))
            return
        _sweep_unmarked(path, repo_root, now, result, base, hold)
        return
    try:
        _sweep_marked(path, fd, now, result)
    finally:
        os.close(fd)


def _forget_missing(folder: Path, repo_root: Path, result: SweepResult) -> None:
    """A worktree the repo lists under a folder that no longer exists: no live owner can exist without its folder,
    so unlock and force-remove the registrations and drop their admin dirs. The folder is reported as removed only
    when its registrations are verifiably gone; otherwise it is a failure."""
    run = _repo_git(_repo_marker(repo_root))
    if run is None:
        result.failed.append((folder, "recorded repo is gone"))
        return
    err = _deregister_inside(run, folder, _common_dir(repo_root))
    if err is not None:
        result.failed.append((folder, err))
        return
    result.removed.append(_DroppedRegistration(folder))


_SHAPE_TAIL = r"[A-Za-z0-9_]{8}"  # the suffix mkdtemp adds


def _worktree_candidate(raw: str, repo_root: Path, common: Optional[str], result: SweepResult) -> Optional[Path]:
    """The parent folder of a non-main worktree, if it has flow3's own layout: the worktree basename matches what the
    prefix's site creates, the parent is exactly the prefix plus mkdtemp's suffix, and the parent does not contain
    the repo or its common dir. Otherwise None, and nothing is touched. A name that matches a prefix but not the
    layout is warned about."""
    parent = Path(raw).parent
    prefix = next((p for p in PREFIXES if parent.name.startswith(p)), None)
    if prefix is None:
        return None
    shape = (Path(raw).name in _LEAF_FOR_PREFIX.get(prefix, frozenset())
             and re.fullmatch(re.escape(prefix) + _SHAPE_TAIL, parent.name) is not None)
    if not shape:
        result.warnings.append("%s has a flow3 name but not the flow3 layout; not touched; %s"
                               % (parent, _remedy(parent)))
        return None
    parent_r = parent.resolve()
    if _inside(repo_root.resolve(), parent_r) or (common is not None and _inside(Path(common), parent_r)):
        return None
    return parent


def _sweep_candidate(path: Path, repo_root: Optional[Path], wts: List[str], now: float, result: SweepResult,
                     base: Path, hold: bool) -> None:
    try:
        st = os.lstat(str(path))
    except FileNotFoundError:
        if wts and repo_root is not None:
            # wts only holds registrations whose parent passed the flow3 layout check in _worktree_candidate, so
            # the folder is ours wherever it sits; no live owner can exist without it.
            _forget_missing(path, Path(repo_root), result)
        return
    if not (stat.S_ISDIR(st.st_mode) and not stat.S_ISLNK(st.st_mode) and st.st_uid == os.getuid()):
        result.kept.append(path)
        return
    _sweep_one(path, repo_root, now, result, base, hold)


def _has_marker(path: Path) -> bool:
    return os.path.lexists(str(path / LOCK_NAME)) or os.path.lexists(str(path / _TMP_LOCK))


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
    hold = False  # set when the repo's worktrees cannot be listed: unmarked leftovers are kept this sweep
    if repo_root is not None:
        repo = Path(repo_root)
        marker = _repo_marker(repo)
        common = marker["common_dir"]
        run: Optional[_GitRun] = None
        out: Optional[str] = None
        try:
            run = _repo_git(marker)
            out = run(["worktree", "list", "--porcelain"]) if run is not None else None
        except Exception as e:  # noqa: BLE001
            out = None
            result.warnings.append("could not list git worktrees: %s" % e)
        # A failed listing holds unmarked leftovers. run is None with git working at repo_root is a real failure too;
        # with no git at repo_root (a non-git repo_root) there are no registrations, so nothing is held.
        if out is None and (run is not None or common is not None):
            hold = True
            result.warnings.append("could not list worktrees for %s; unmarked leftovers kept this sweep" % repo)
        seen_main = False
        rejected: List[Path] = []  # resolved paths of worktrees judged not ours
        for line in (out or "").splitlines():
            if not line.startswith("worktree "):
                continue
            raw = line[len("worktree "):]
            if not seen_main:
                seen_main = True  # the first entry is the main worktree, which is never a candidate
                continue
            parent = _worktree_candidate(raw, repo, common, result)
            if parent is None:
                rejected.append(Path(_key(Path(raw))))
                continue
            key = _key(parent)
            candidates.setdefault(key, parent)
            worktrees.setdefault(key, []).append(raw)
        # A folder that holds the repo or its common dir is never swept. A folder that holds a rejected worktree (the
        # worktree itself, or anything under it) is left out only when unmarked: owner.lock proves flow3 made a marked
        # folder, and _sweep_marked checks its lock and commands before removing it.
        repo_r = Path(_key(repo))
        common_p = Path(common) if common else None
        for key, path in list(candidates.items()):
            holder = Path(key)
            holds_repo = _inside(repo_r, holder) or (common_p is not None and _inside(common_p, holder))
            holds_rejected = any(_inside(p, holder) for p in rejected)
            if holds_repo or (holds_rejected and not _has_marker(path)):
                candidates.pop(key, None)
    for key, path in candidates.items():
        try:
            _sweep_candidate(path, repo_root, worktrees.get(key, []), now, result, base, hold)
        except Exception as e:  # noqa: BLE001 - one folder must not stop the others
            if os.path.lexists(str(path)):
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
    """Plain lines (no 'flow3: ' prefix): removals, registration-only drops, unmarked leftovers, their deletions,
    failures and warnings."""
    lines: List[str] = []
    removed = [p for p in result.removed if not isinstance(p, _DroppedRegistration)]
    dropped = [p for p in result.removed if isinstance(p, _DroppedRegistration)]
    if removed:
        lines.append("removed %d temp folder(s) left by killed flow3 runs" % len(removed))
    if dropped:
        lines.append("dropped %d stale worktree registration(s) for missing temp folders" % len(dropped))
    unmarked = result.unmarked
    if unmarked:
        total = sum(u.size_bytes for u in unmarked) / _MB
        oldest = max(u.age_secs for u in unmarked) / _DAY
        lines.append("found %d unmarked leftover temp folder(s) from older flow3 runs, %.1f MB in total, "
                     "oldest untouched for %.1f days; unmarked folders are deleted once untouched for 7 days "
                     "unless kept with a warning"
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
