"""
Holds: a human's instruction to park in-flight flows at a scope (one ticket, an epic's members, or the whole repo).

A hold is one JSON file per scope and target under $FLOW3_HOME/<repo>/holds/: ticket-<n>.json, epic-<n>.json or
repo.json. Only a human command places a hold; nothing in the driver creates one. Membership is resolved every time
a hold is checked, never cached. An unreadable hold file still counts as a hold (fail closed).
"""

import json
import os
import re
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Mapping, Optional, Sequence, Tuple

from scripts.flow3 import paths, state, tickets

Scope = Literal["ticket", "epic", "repo"]
SCOPES: Tuple[str, ...] = ("ticket", "epic", "repo")

_FILE_RE = re.compile(r"^(ticket|epic)-(\d+)\.json$")
_REPO_FILE = "repo.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _check_repo(repo: str) -> None:
    """The repo-name rule of paths.repo_dir, without creating anything."""
    if not repo or "/" in repo or repo in (".", ".."):
        raise ValueError("bad repo name: %r" % (repo,))


def _is_int(value: Any) -> bool:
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
        if "target" not in d or (d["target"] is not None and not _is_int(d["target"])):
            raise ValueError("hold target is missing or not an int or null")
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


def _write_atomic(path: Path, doc: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".hold-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(doc, indent=2, sort_keys=True) + "\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_hold(path: Path, repo: str) -> Hold:
    """The parsed hold in `path`. Raises ValueError or OSError when it cannot be read."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    return Hold.from_dict(doc)


def place(repo: str, scope: str, target: Optional[int], reason: str = "",
          placed_by: str = "human") -> Tuple[Hold, bool]:
    """Place a hold. Returns (hold, True) when new, or (existing, False) when a readable hold is already there."""
    path = _file(repo, scope, target)
    if path.exists():
        try:
            return _read_hold(path, repo), False
        except (OSError, ValueError):
            pass  # an unreadable file is replaced by the new hold
    hold = Hold(
        id=uuid.uuid4().hex[:12],
        repo=repo,
        scope=scope,  # type: ignore[arg-type]
        target=target,
        reason=reason,
        placed_at=_now_iso(),
        placed_by=placed_by,
    )
    _write_atomic(path, hold.to_dict())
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
    if not base.is_dir():
        return []
    out: List[Hold] = []
    for path in sorted(base.glob("*.json")):
        if not (path.name == _REPO_FILE or _FILE_RE.match(path.name)):
            continue
        try:
            out.append(_read_hold(path, repo))
        except (OSError, ValueError):
            out.append(_unreadable_from_name(repo, path))
    return out


def epic_members(repo: str, epic: int) -> List[int]:
    """The issues the epic ticket's registry row requires, sorted. [] when there is no such epic row."""
    for row in tickets.load(repo):
        if row.get("issue") == epic and row.get("kind") == "epic":
            return sorted(tickets.requires_of(row))
    return []


def holds_for(repo: str, issue: int) -> List[Hold]:
    """Every active hold that covers `issue`. Epic membership is resolved on each call."""
    out: List[Hold] = []
    for hold in active(repo):
        if hold.scope == "repo":
            covers = True
        elif hold.scope == "ticket":
            covers = hold.target == issue
        else:
            covers = hold.target is not None and issue in epic_members(repo, hold.target)
        if covers:
            out.append(hold)
    return out


def covered(repo: str, scope: str, target: Optional[int]) -> List[int]:
    """The issues a hold at this scope and target would park. ValueError 'not an epic' for an epic with no row."""
    _file(repo, scope, target)  # validates scope and target
    if scope == "ticket":
        return [target]  # type: ignore[list-item]
    if scope == "epic":
        for row in tickets.load(repo):
            if row.get("issue") == target and row.get("kind") == "epic":
                return sorted(tickets.requires_of(row))
        raise ValueError("not an epic: #%s" % (target,))
    issues = set()
    for flow in state.FlowDir.all(repo):
        doc = flow.load()
        issue = doc.get("issue")
        if _is_int(issue) and flow.flow_state().status != "done":
            issues.add(issue)
    return sorted(issues)


def reason_text(holds: Sequence[Hold]) -> str:
    """One line naming each hold, with the command that releases it."""
    parts: List[str] = []
    for hold in holds:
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
