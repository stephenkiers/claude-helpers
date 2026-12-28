"""
The flow directory: state.json (atomic, flock-guarded), events.jsonl, and numbered call directories.

A flow lives at repo_dir(repo)/<issue>-<slug>/. Every mutation of state.json, every event append, and
every call-directory allocation takes an exclusive flock on <flow>/.lock, so threads and processes
cannot lose each other's writes. Callbacks given to `update` must not call back into this FlowDir.

FlowDir.create takes repo_dir(repo)/.create-<issue>.lock across find + mkdir + state.json write (#678),
so two starts for one issue cannot both create a flow. The registry upsert runs after the lock is
released, so the registry stays a leaf lock (#675 Q3, ADR-0027).
"""

import dataclasses
import fcntl
import fnmatch
import json
import os
import re
import shutil
import sys
import time
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional

from scripts.flow3 import awake, tickets
from scripts.flow3.paths import flow_home, repo_dir
from scripts.flow3.types import FlowState, StopInfo, epoch_or_none
from scripts.workflow.fsutil import LockHeld, atomic_write_text, nonblocking_flock

__all__ = ["flow_home", "repo_dir", "slugify", "FlowDir"]

STATE_VERSION = 1
SUBDIRS = ("calls", "steps", "human", "decisions", "checks")
CREATE_LOCK_WAIT_SECS = 10.0
CREATE_LOCK_POLL_SECS = 0.05


@contextmanager
def _create_lock(repo: str, issue: int) -> Iterator[None]:
    """Exclusive per-issue lock held while a flow directory is created. Raises RuntimeError on timeout."""
    base = repo_dir(repo)
    base.mkdir(parents=True, exist_ok=True)
    lockpath = base / f".create-{issue}.lock"
    deadline = time.monotonic() + CREATE_LOCK_WAIT_SECS
    with ExitStack() as stack:
        while True:
            try:
                # LockHeld can only come from entering the lock, never from the with-body.
                stack.enter_context(nonblocking_flock(lockpath))
                break
            except LockHeld:
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        f"another flow3 start for issue {issue} is in progress (lock held: {lockpath}); "
                        "try again shortly"
                    )
                time.sleep(CREATE_LOCK_POLL_SECS)
        yield


def _is_killed_skeleton(path: Path) -> bool:
    """True when path is a real directory holding only what a killed start leaves behind.

    That is: empty SUBDIRS entries and .state.json.*.tmp files, and no symlinks, no state.json, and
    nothing else. Anything else, or a path that is not a real directory, gives False.
    """
    if path.is_symlink() or not path.is_dir():
        return False
    for entry in path.iterdir():
        if entry.is_symlink():
            return False
        if entry.is_dir() and entry.name in SUBDIRS and not any(entry.iterdir()):
            continue
        if entry.is_file() and fnmatch.fnmatchcase(entry.name, ".state.json.*.tmp"):
            continue
        return False
    return True


def _clear_killed_skeleton(path: Path, issue: int) -> None:
    """Remove a directory a killed start left without state.json, if it holds only the skeleton.

    Caller holds the create lock, so no other create for this issue is building it. Anything else
    inside raises FileExistsError and nothing is removed.
    """
    if not path.exists() and not path.is_symlink():
        return
    if not _is_killed_skeleton(path):
        raise FileExistsError(
            f"leftover flow directory without state.json for issue {issue}: {path}. "
            "It is not a resumable flow; inspect and remove it, then start again"
        )
    # _is_killed_skeleton has checked every entry: each is an empty SUBDIRS dir or a tmp file.
    for entry in list(path.iterdir()):
        if entry.is_dir():
            entry.rmdir()
        else:
            entry.unlink()
    path.rmdir()


def slugify(title: str, max_len: int = 40) -> str:
    """Lowercase, hyphen-separated ASCII slug of title, at most max_len characters; "flow" when empty."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    slug = slug[:max_len].strip("-")
    return slug or "flow"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _stop_from_dict(raw: Dict[str, Any]) -> StopInfo:
    # Fields added after stop.json was first written read with their defaults, so old files still load.
    blocked = raw.get("blocked")
    released = raw.get("released")
    failing = raw.get("failing_tests")
    return StopInfo(
        cls=str(raw["cls"]), reason=str(raw["reason"]), stage=str(raw["stage"]),
        evidence=raw.get("evidence"), tried=tuple(str(t) for t in raw.get("tried") or ()),
        resume_command=str(raw["resume_command"]),
        blocked=dict(blocked) if isinstance(blocked, dict) else None,
        worktree=str(raw.get("worktree") or ""),
        head=str(raw.get("head") or ""),
        tree=str(raw.get("tree") or ""),
        released=tuple(str(p) for p in released) if isinstance(released, list) else (),
        resets_at=epoch_or_none(raw.get("resets_at")),
        failing_tests=tuple(t for t in failing if isinstance(t, str)) if isinstance(failing, list) else (),
    )


def cost_of(events: List[Dict[str, Any]]) -> float:
    """Sum of cost_usd over "call" events in an already-read events list; unrounded.

    Values that cannot be read as a float are skipped. Does not touch the disk.
    """
    total = 0.0
    for row in events:
        if row.get("kind") == "call":
            try:
                total += float(row.get("cost_usd") or 0.0)
            except (TypeError, ValueError):
                continue
    return total


def flow_state_of(doc: Dict[str, Any]) -> FlowState:
    """The FlowState held in a state.json document that is already loaded (its "flow" block)."""
    raw = doc["flow"]
    stop = raw.get("stop")
    return FlowState(
        stage=str(raw["stage"]), status=str(raw["status"]),
        review_round=int(raw.get("review_round", 0)), sendbacks=int(raw.get("sendbacks", 0)),
        stop=_stop_from_dict(stop) if isinstance(stop, dict) else None,
    )


class FlowDir:
    """One flow's directory and everything stored in it."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    # -- construction and lookup ------------------------------------------------------------

    @classmethod
    def create(cls, repo: str, issue: int, title: str, repo_root: Path,
               data: Optional[Mapping[str, Any]] = None) -> "FlowDir":
        """Make a new flow directory. Raises FileExistsError when the issue already has one.

        `data` (optional) is the initial stage data, written in the same atomic state.json write as the flow, so
        a flow never exists without it. Without it the flow starts with no stage data.

        Raises RuntimeError when the create lock is not acquired within CREATE_LOCK_WAIT_SECS (another
        start for this issue is in progress); nothing is created.

        Takes repo_dir(repo)/.create-<issue>.lock across find + mkdir + state.json write (#678), so two
        concurrent starts for one issue cannot both create a flow. The registry upsert runs after the
        lock is released. A half-made directory is removed if a step after mkdir fails. A skeleton left
        by a killed start (no state.json, only SUBDIRS and .state.json.*.tmp) is cleared under any slug
        for this issue, so a retry with a different title does not leave it behind. Non-skeleton
        leftovers at the new path raise FileExistsError and are kept. Non-skeleton leftovers under other
        slugs are left in place and do not block the start.
        """
        with _create_lock(repo, issue):
            existing = cls.find(repo, issue)
            if existing is not None:
                try:
                    etitle = str(existing.load().get("title", ""))
                except Exception:
                    etitle = ""
                raise FileExistsError(
                    f"flow already exists for issue {issue}: {existing.path} (title: {etitle!r}). "
                    f"Another start may have just created it. Resume it with: "
                    f"python3 -m scripts.flow3 resume {repo} {issue}"
                )
            slug = slugify(title)
            path = repo_dir(repo) / f"{issue}-{slug}"
            # Sweep skeletons a killed start left under another slug; leave anything else alone.
            for other in sorted(repo_dir(repo).glob(f"{issue}-*")):
                if other.name == path.name or other.is_symlink() or not other.is_dir():
                    continue
                if (other / "state.json").exists():
                    continue
                if _is_killed_skeleton(other):
                    _clear_killed_skeleton(other, issue)
            _clear_killed_skeleton(path, issue)
            created = False
            try:
                path.mkdir(parents=True, exist_ok=False)
                created = True
                for sub in SUBDIRS:
                    (path / sub).mkdir()
                doc: Dict[str, Any] = {
                    "version": STATE_VERSION,
                    "repo": repo,
                    "issue": issue,
                    "title": title,
                    "slug": slug,
                    "repo_root": str(repo_root),
                    "worktree": "",
                    "branch": "",
                    "base": "",
                    "pr": None,
                    "flow": dataclasses.asdict(FlowState()),
                    "data": dict(data or {}),
                    "directions": [],
                    "protected": [],
                    "created": _now_iso(),
                }
                atomic_write_text(path / "state.json", json.dumps(doc, indent=2, sort_keys=True) + "\n")
            except BaseException:
                if created:
                    shutil.rmtree(path, ignore_errors=True)
                raise
        flow = cls(path)
        try:
            tickets.ensure(repo, issue, title, state="launched", source="flow3", lock_retries=tickets.CREATE_LOCK_RETRIES)
        except Exception as exc:
            print(f"flow3: warning: #{issue} was not added to the ticket registry: {exc}", file=sys.stderr)
        return flow

    @classmethod
    def find(cls, repo: str, issue: int) -> Optional["FlowDir"]:
        """The flow directory for an issue, or None."""
        base = repo_dir(repo)
        for child in sorted(base.glob(f"{issue}-*")):
            if child.is_dir() and (child / "state.json").exists():
                return cls(child)
        return None

    @classmethod
    def all(cls, repo: Optional[str] = None) -> List["FlowDir"]:
        """Every flow directory (one that holds state.json) for one repo, or for all repos."""
        if repo is not None:
            repos = [repo_dir(repo)]
        else:
            repos = sorted(p for p in flow_home().iterdir() if p.is_dir())
        found: List[FlowDir] = []
        for rdir in repos:
            for child in sorted(rdir.iterdir()):
                if child.is_dir() and (child / "state.json").exists():
                    found.append(cls(child))
        return found

    @property
    def name(self) -> str:
        return self.path.name

    # -- locking ------------------------------------------------------------------------------

    @contextmanager
    def _locked(self) -> Iterator[None]:
        fd = os.open(str(self.path / ".lock"), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    # -- state.json ---------------------------------------------------------------------------

    def _read(self) -> Dict[str, Any]:
        doc = json.loads((self.path / "state.json").read_text())
        if not isinstance(doc, dict):
            raise ValueError(f"state.json is not an object: {self.path}")
        return doc

    def load(self) -> Dict[str, Any]:
        """The whole state.json document."""
        return self._read()

    def update(self, fn: Callable[[Dict[str, Any]], None], *, mode: Optional[int] = None) -> Dict[str, Any]:
        """Under the flow lock: load state.json, apply fn to it in place, save atomically. Returns it.
        With mode, the file is written with exactly those permission bits (0o600 keeps a result private)."""
        with self._locked():
            doc = self._read()
            fn(doc)
            atomic_write_text(self.path / "state.json", json.dumps(doc, indent=2, sort_keys=True) + "\n", mode=mode)
            return doc

    def get(self, key: str, default: Any = None) -> Any:
        return self._read().get(key, default)

    def set(self, key: str, value: Any) -> None:
        def apply(doc: Dict[str, Any]) -> None:
            doc[key] = value
        self.update(apply)

    def flow_state(self) -> FlowState:
        """The flow's current FlowState, read from state.json."""
        return flow_state_of(self._read())

    def set_flow_state(self, st: FlowState) -> None:
        self.set("flow", dataclasses.asdict(st))

    def data(self, stage: str) -> Dict[str, Any]:
        """A stage's working data; {} when none."""
        value = self._read().get("data", {}).get(stage)
        return dict(value) if isinstance(value, dict) else {}

    def set_data(self, stage: str, value: Dict[str, Any]) -> None:
        def apply(doc: Dict[str, Any]) -> None:
            doc.setdefault("data", {})[stage] = value
        self.update(apply)

    # -- events -------------------------------------------------------------------------------

    def event(self, kind: str, **fields: Any) -> None:
        """Append one line to events.jsonl: ts (UTC ISO-8601), kind, then the fields."""
        row: Dict[str, Any] = {"ts": _now_iso(), "kind": kind}
        row.update(fields)
        slept_ms = awake.slept_since_last_event()
        if slept_ms:
            row["slept_before_ms"] = slept_ms
            print("flow3: the machine slept about %d s before this %s event" % (slept_ms // 1000, kind),
                  file=sys.stderr)
        line = (json.dumps(row, sort_keys=False, default=str) + "\n").encode("utf-8")
        with self._locked():
            fd = os.open(str(self.path / "events.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)
        # The shared watcher file must never break a flow, so any failure here is ignored.
        try:
            from scripts.flow3 import watch

            doc = self._read()
            st = self.flow_state()
            watch.touch(str(doc.get("repo", "")), self.name, int(doc.get("issue", 0)), kind, st.stage, st.status)
        except Exception:
            pass

    def events(self) -> List[Dict[str, Any]]:
        """Every event row in events.jsonl, oldest first; [] when the file does not exist.

        Raises json.JSONDecodeError (a ValueError) on any malformed line, such as a half-written last
        line after a crash, and UnicodeDecodeError on bytes that are not UTF-8. It does not skip bad
        lines; callers that must survive a torn file (the inbox, `status`) catch it per flow.
        """
        path = self.path / "events.jsonl"
        if not path.exists():
            return []
        rows: List[Dict[str, Any]] = []
        for line in path.read_text().splitlines():
            if line.strip():
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(row)
        return rows

    def total_cost(self) -> float:
        """Sum of cost_usd over "call" events."""
        return cost_of(self.events())

    # -- calls --------------------------------------------------------------------------------

    def next_call_dir(self, role: str) -> Path:
        """Create and return calls/<nnn>-<role>/ with the next free number. Safe across threads."""
        safe_role = re.sub(r"[^A-Za-z0-9_.-]+", "-", role).strip("-") or "call"
        calls = self.path / "calls"
        with self._locked():
            calls.mkdir(exist_ok=True)
            highest = 0
            for child in calls.iterdir():
                match = re.match(r"^(\d+)-", child.name)
                if match:
                    highest = max(highest, int(match.group(1)))
            target = calls / f"{highest + 1:03d}-{safe_role}"
            target.mkdir()
            return target
