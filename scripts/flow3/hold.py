"""
Holds: a human's instruction to park in-flight flows at a scope (one ticket, an epic's members, or the whole repo).

A hold is one JSON file per scope and target under $FLOW3_HOME/<repo>/holds/: ticket-<n>.json, epic-<n>.json or
repo.json. Only a human command places a hold; nothing in the driver creates one. Membership is resolved every time
a hold is checked, never cached. An unreadable hold file still counts as a hold (fail closed).

A graceful shutdown is a hold too, with no file here: while the shutdown record is draining or unreadable,
holds_for adds a synthetic hold of scope 'shutdown' to every ticket. It is lifted by cancelling the shutdown,
never by a release.
"""

import json
import logging
import os
import re
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Mapping, Optional, Sequence, Tuple, TypeGuard

from scripts.flow3 import paths, shutdown, state, tickets

Scope = Literal["ticket", "epic", "repo", "shutdown"]
SCOPES: Tuple[str, ...] = ("ticket", "epic", "repo")  # the scopes a hold file can have; 'shutdown' has no file
SHUTDOWN_SCOPE: Scope = "shutdown"
_DRAINING_REASON = ("a shutdown is draining; nothing starts until `flow3 startup` (after the restart) or "
                    "`flow3 shutdown --cancel`, and starting Tower live alone does not end it")

_FILE_RE = re.compile(r"^(ticket|epic)-(\d+)\.json$")
_REPO_FILE = "repo.json"

log = logging.getLogger("flow3")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check_repo(repo: str) -> None:
    """The repo-name rule of paths.repo_dir, without creating anything."""
    if not repo or "/" in repo or repo in (".", ".."):
        raise ValueError("bad repo name: %r" % (repo,))


def _is_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class Hold:
    id: str
    repo: str
    scope: Scope
    target: Optional[int]
    reason: str
    placed_at: str
    placed_by: str

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "repo": self.repo,
            "scope": self.scope,
            "target": self.target,
            "reason": self.reason,
            "placed_at": self.placed_at,
            "placed_by": self.placed_by,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "Hold":
        if not isinstance(d, Mapping):
            raise ValueError("a hold must be an object")
        for key in ("id", "repo", "reason", "placed_at", "placed_by"):
            if key not in d or not isinstance(d[key], str):
                raise ValueError("hold field %r is missing or not a string" % key)
        if "scope" not in d or d["scope"] not in SCOPES:
            raise ValueError("hold scope is missing or unknown: %r" % (d.get("scope"),))
        if "target" not in d:
            raise ValueError("hold target is missing")
        if d["scope"] == "repo":
            if d["target"] is not None:
                raise ValueError("a repo hold takes no target")
        elif not _is_int(d["target"]) or d["target"] <= 0:
            raise ValueError("a %s hold needs a positive issue number" % d["scope"])
        return cls(
            id=d["id"],
            repo=d["repo"],
            scope=d["scope"],
            target=d["target"],
            reason=d["reason"],
            placed_at=d["placed_at"],
            placed_by=d["placed_by"],
        )


def holds_dir(repo: str) -> Path:
    """$FLOW3_HOME/<repo>/holds. Not created here: reading must not make it."""
    _check_repo(repo)
    return paths.flow_home() / repo / "holds"


def _file(repo: str, scope: str, target: Optional[int]) -> Path:
    """The hold file for one scope and target. ValueError when the target does not fit the scope."""
    if scope == "ticket" or scope == "epic":
        if not _is_int(target) or target <= 0:
            raise ValueError("a %s hold needs a positive issue number, got %r" % (scope, target))
        name = "%s-%d.json" % (scope, target)
    elif scope == "repo":
        if target is not None:
            raise ValueError("a repo hold takes no target, got %r" % (target,))
        name = _REPO_FILE
    else:
        raise ValueError("unknown hold scope: %r" % (scope,))
    return holds_dir(repo) / name


def _publish(path: Path, hold: Hold) -> Optional[Hold]:
    """Create `path` holding `hold`, never overwriting a readable hold another process put there first.

    Returns that existing hold, or None when `hold` was written. An unreadable file is replaced.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".hold-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(hold.to_dict(), indent=2, sort_keys=True) + "\n")
        try:
            os.link(tmp, path)
        except FileExistsError:
            try:
                return _read_hold(path, hold.repo)
            except (OSError, ValueError):
                os.replace(tmp, path)
        return None
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def _read_hold(path: Path, repo: str) -> Hold:
    """The parsed hold in `path`. Raises ValueError or OSError when it cannot be read, or when its contents
    name another scope, target or repo than its file name and directory do."""
    hold = Hold.from_dict(json.loads(path.read_text(encoding="utf-8")))
    if hold.repo != repo or _file(repo, hold.scope, hold.target).name != path.name:
        raise ValueError("hold contents do not match the file %s" % (path,))
    return hold


def place(repo: str, scope: str, target: Optional[int], reason: str = "",
          placed_by: str = "human") -> Tuple[Hold, bool]:
    """Place a hold. Returns (hold, True) when new, or (existing, False) when a readable hold is already there."""
    path = _file(repo, scope, target)
    hold = Hold(
        id=uuid.uuid4().hex[:12],
        repo=repo,
        scope=scope,  # type: ignore[arg-type]
        target=target,
        reason=reason,
        placed_at=_now_iso(),
        placed_by=placed_by,
    )
    existing = _publish(path, hold)
    if existing is not None:
        return existing, False
    return hold, True


def lift(repo: str, scope: str, target: Optional[int]) -> Optional[Hold]:
    """Remove a hold's file. None when there was no file; an unreadable file is removed and reported as a hold."""
    path = _file(repo, scope, target)
    if not path.exists():
        return None
    try:
        hold: Optional[Hold] = _read_hold(path, repo)
    except (OSError, ValueError):
        hold = Hold(
            id="",
            repo=repo,
            scope=scope,  # type: ignore[arg-type]
            target=target,
            reason="unreadable hold file",
            placed_at="",
            placed_by="unknown",
        )
    try:
        path.unlink()
    except FileNotFoundError:
        return None
    return hold


def _unreadable_from_name(repo: str, path: Path) -> Hold:
    m = _FILE_RE.match(path.name)
    if m is None:
        scope: Scope = "repo"
        target: Optional[int] = None
    else:
        scope = m.group(1)  # type: ignore[assignment]
        target = int(m.group(2))
    return Hold(
        id="",
        repo=repo,
        scope=scope,
        target=target,
        reason="unreadable hold file: %s" % (path,),
        placed_at="",
        placed_by="unknown",
    )


def active(repo: str) -> List[Hold]:
    """Every hold in the repo's holds directory, readable or not. Files whose name fits no scope are ignored."""
    base = holds_dir(repo)
    try:
        names = sorted(os.listdir(base))
    except FileNotFoundError:
        return []
    out: List[Hold] = []
    for name in names:
        if not (name == _REPO_FILE or _FILE_RE.match(name)):
            continue
        path = base / name
        try:
            out.append(_read_hold(path, repo))
        except (OSError, ValueError):
            out.append(_unreadable_from_name(repo, path))
    return out


def _epic_row(repo: str, epic: int) -> Optional[tickets.Ticket]:
    """The epic's registry row, or None. tickets.RegistryCorrupt when the registry cannot be read cleanly."""
    for row in tickets._load_strict(repo):
        if row.get("issue") == epic and row.get("kind") == "epic":
            return row
    return None


def epic_members(repo: str, epic: int) -> List[int]:
    """The issues the epic ticket's registry row requires, sorted. [] when there is no such epic row.

    tickets.RegistryCorrupt when the registry cannot be read cleanly: the members are then unknown, not empty.
    """
    row = _epic_row(repo, epic)
    return [] if row is None else sorted(tickets.requires_of(dict(row)))


def _epic_covers(hold: Hold, issue: int) -> bool:
    try:
        row = _epic_row(hold.repo, hold.target)  # type: ignore[arg-type]
    except tickets.RegistryCorrupt as exc:
        log.warning("flow3: cannot resolve the members of the hold on epic #%s, treating #%s as held: %s",
                    hold.target, issue, exc)
        return True
    if row is None:
        log.warning("flow3: the hold on epic #%s (%s) covers nothing: the registry has no such epic",
                    hold.target, hold.repo)
        return False
    return issue in tickets.requires_of(dict(row))


def _shutdown_hold(repo: str, issue: int) -> Optional[Hold]:
    """The synthetic hold of a shutdown that is draining, or whose record cannot be read (fail closed)."""
    try:
        record = shutdown.load()
    except shutdown.ShutdownError as exc:
        return Hold(id="", repo=repo, scope=SHUTDOWN_SCOPE, target=issue, reason=str(exc), placed_at="",
                    placed_by="unknown")
    if record is None or record.phase != "draining":
        return None
    return Hold(id=record.id, repo=repo, scope=SHUTDOWN_SCOPE, target=issue, reason=_DRAINING_REASON,
                placed_at=record.created, placed_by="shutdown")


def shutdown_cover(repo: str, issue: int) -> Optional[Tuple[str, Dict[str, Any]]]:
    """What a shutdown holds `issue` for, as (state, hold dict), or None. The state is 'draining' (also for an
    unreadable record) or 'waiting' (to be resumed after the shutdown); branch on it, not on the reason text."""
    stopping = _shutdown_hold(repo, issue)
    if stopping is not None:
        return "draining", stopping.to_dict()
    waiting = shutdown.waiting_entry(repo, issue)
    if waiting is not None:
        return "waiting", waiting
    return None


def holds_for(repo: str, issue: int) -> List[Hold]:
    """Every active hold that covers `issue`. Epic membership is resolved on each call.

    An epic hold whose members cannot be read counts as covering (fail closed). A draining or unreadable
    shutdown record covers every issue of every repo.
    """
    out: List[Hold] = []
    for hold in active(repo):
        if hold.scope == "repo":
            covers = True
        elif hold.scope == "ticket":
            covers = hold.target == issue
        else:
            covers = _epic_covers(hold, issue)
        if covers:
            out.append(hold)
    stopping = _shutdown_hold(repo, issue)
    if stopping is not None:
        out.append(stopping)
    return out


def covered(repo: str, scope: str, target: Optional[int]) -> List[int]:
    """The issues a hold at this scope and target would park. ValueError 'not an epic' for an epic with no row."""
    _file(repo, scope, target)  # validates scope and target
    if scope == "ticket":
        return [target]  # type: ignore[list-item]
    if scope == "epic":
        row = _epic_row(repo, target)  # type: ignore[arg-type]
        if row is None:
            raise ValueError("not an epic: #%s" % (target,))
        return sorted(tickets.requires_of(dict(row)))
    issues = {row["issue"] for row in tickets.load(repo)
              if row.get("state") == "queued" and row.get("kind") != "epic"}
    done = set()
    for flow in state.FlowDir.all(repo):
        try:
            issue = flow.load().get("issue")
            status = flow.flow_state().status
        except Exception as exc:  # one broken flow must not stop a hold, release or preview
            log.warning("flow3: flow %s is unreadable, counted as covered: %s", flow.name, exc)
            number = flow.name.split("-", 1)[0]
            if number.isdigit():
                issues.add(int(number))
            continue
        if not _is_int(issue):
            continue
        if status == "done":
            done.add(issue)
        else:
            issues.add(issue)
    return sorted(issues - done)


def reason_text(holds: Sequence[Hold]) -> str:
    """One line naming each hold, with the command that lifts it."""
    parts: List[str] = []
    for hold in holds:
        if hold.scope == SHUTDOWN_SCOPE:
            since = " since %s" % (hold.placed_at,) if hold.placed_at else ""
            parts.append("held for a shutdown%s: %s; cancel with: flow3 shutdown --cancel" % (since, hold.reason))
            continue
        if hold.scope == "repo":
            where = "repo"
            release = "flow3 release --whole-repo"
        elif hold.scope == "epic":
            where = "epic #%s" % (hold.target,)
            release = "flow3 release --epic %s" % (hold.target,)
        else:
            where = "#%s" % (hold.target,)
            release = "flow3 release %s" % (hold.target,)
        text = "held at %s by %s since %s" % (where, hold.placed_by, hold.placed_at)
        if hold.reason:
            text += ": %s" % (hold.reason,)
        parts.append("%s; release with: %s" % (text, release))
    return " | ".join(parts)
