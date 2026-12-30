"""Tower's view settings and saved quick filters, read-only, for flow3 (#1130, #1508). flow3 never imports Tower, so
the rule for where Tower's home is lives here, and `scripts.tower.paths.tower_home` delegates to it. The one parser
of ``views.json`` lives here too; `scripts.tower.views` imports it and adds the writes."""
# mypy: strict-equality
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, List, Literal, Mapping, Optional

ViewsState = Literal["missing", "ok", "unreadable", "newer"]
RepoFilterSource = Literal["view", "views", "unreadable"]

CURRENT_VERSION = 1
# Entry N turns a version N document into a version N+1 document. The reader sets ``version`` itself.
MIGRATIONS: Dict[int, Callable[[Dict[str, Any]], Dict[str, Any]]] = {}

DEFAULT_ID = "default"
DEFAULT_NAME = "Default"
NAME_MAX = 60
_FILTER_ID = re.compile(r"f-[0-9a-f]{8}")
# The exact keys and types of a filter's settings. tower-web's BoardSearch and NeedsSearch have the same keys.
_BOARD: Dict[str, type] = {"q": str, "minPriority": int, "needsMe": bool, "blocked": bool, "blocking": bool,
                           "epic": str}
_NEEDS: Dict[str, type] = {"q": str, "byEpic": bool}
_TYPE_WORDS = {str: "text", int: "a whole number", bool: "true or false"}


def tower_home() -> Path:
    """Return the Tower state directory.

    ``$TOWER_HOME`` when set and non-empty, else ``~/.claude/tower``. The environment is read on
    every call. The directory is not created.
    """
    env = os.environ.get("TOWER_HOME")
    if env:
        return Path(env)
    return Path.home() / ".claude" / "tower"


def hidden_repos(home: Optional[Path] = None) -> FrozenSet[str]:
    """The repo names hidden in Tower: entries of ``view.json`` ``repos`` whose ``shown`` is exactly False.

    A missing or unreadable file, invalid JSON, or an unexpected shape gives an empty set. Never raises,
    never writes.
    """
    path = (home or tower_home()) / "view.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    if not isinstance(doc, dict):
        return frozenset()
    repos = doc.get("repos")
    if not isinstance(repos, dict):
        return frozenset()
    return frozenset(name for name, value in repos.items()
                     if isinstance(name, str) and isinstance(value, dict) and value.get("shown") is False)


def default_filter() -> Dict[str, Any]:
    """The Default filter as Tower starts with it: every repo, every filter off."""
    return {"id": DEFAULT_ID, "name": DEFAULT_NAME, "repos": None,
            "board": {"q": "", "minPriority": 0, "needsMe": False, "blocked": False, "blocking": False, "epic": ""},
            "needs": {"q": "", "byEpic": False}}


def _check_keys(raw: Any, keys: Mapping[str, Any], what: str) -> None:
    if not isinstance(raw, dict):
        raise ValueError("%s must be an object" % what)
    missing = [k for k in keys if k not in raw]
    unknown = sorted(str(k) for k in raw if k not in keys)
    if missing:
        raise ValueError("%s has no %s" % (what, ", ".join(missing)))
    if unknown:
        raise ValueError("%s has unknown keys: %s" % (what, ", ".join(unknown)))


def _check_fields(raw: Any, fields: Dict[str, type], what: str) -> None:
    _check_keys(raw, fields, what)
    for key, kind in fields.items():
        if type(raw[key]) is not kind:  # exact: a bool is not a whole number
            raise ValueError("%s.%s must be %s" % (what, key, _TYPE_WORDS[kind]))


def check_filter(raw: Any) -> None:
    """Raise ValueError, in words, unless ``raw`` is one valid saved filter on its own."""
    _check_keys(raw, default_filter(), "a filter")
    fid, name, repos = raw["id"], raw["name"], raw["repos"]
    if not isinstance(fid, str) or not (fid == DEFAULT_ID or _FILTER_ID.fullmatch(fid)):
        raise ValueError("a filter's id must be default or f- and 8 hex digits")
    if not isinstance(name, str):
        raise ValueError("a filter's name must be text")
    if not name.strip():
        raise ValueError("a filter needs a name")
    if name != name.strip():
        raise ValueError("a filter's name must not start or end with a space")
    if len(name) > NAME_MAX:
        raise ValueError("a filter's name must be at most %d characters" % NAME_MAX)
    if fid == DEFAULT_ID and name != DEFAULT_NAME:
        raise ValueError("the default filter's name must be %s" % DEFAULT_NAME)
    if repos is not None:
        if not isinstance(repos, list) or not all(isinstance(r, str) and r for r in repos):
            raise ValueError("repos must be null or a list of repo names")
        if len(set(repos)) != len(repos):
            raise ValueError("repos must not repeat a name")
    _check_fields(raw["board"], _BOARD, "board")
    if not 0 <= raw["board"]["minPriority"] <= 100:
        raise ValueError("board.minPriority must be from 0 to 100")
    _check_fields(raw["needs"], _NEEDS, "needs")


def _check_doc(doc: Dict[str, Any]) -> None:
    _check_keys(doc, {"version": 1, "filters": 1}, "the file")
    filters = doc["filters"]
    if not isinstance(filters, list):
        raise ValueError("filters must be a list")
    ids, names = set(), set()
    for raw in filters:
        check_filter(raw)
        if raw["id"] in ids:
            raise ValueError("two filters have the id %s" % raw["id"])
        if raw["name"].casefold() in names:
            raise ValueError('two filters are named "%s"' % raw["name"])
        ids.add(raw["id"])
        names.add(raw["name"].casefold())
    if not filters or filters[0]["id"] != DEFAULT_ID:
        raise ValueError("the first filter must be the default one")


@dataclass(frozen=True)
class Views:
    """What ``views.json`` holds. ``filters`` always starts with the Default filter, made up when the file is not ok."""

    state: ViewsState
    filters: List[Dict[str, Any]]
    version: Optional[int] = None  # the version in the file, before any migration
    error: Optional[str] = None


def read_views(home: Optional[Path] = None, *, current_version: int = CURRENT_VERSION,
               migrations: Mapping[int, Callable[[Dict[str, Any]], Dict[str, Any]]] = MIGRATIONS) -> Views:
    """The saved quick filters. Never raises, never writes: an older file is migrated in memory only."""
    path = (home or tower_home()) / "views.json"

    def bad(error: str, version: Optional[int] = None) -> Views:
        return Views("unreadable", [default_filter()], version, error)

    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if os.path.lexists(path):
            return bad("views.json is a link to a file that does not exist")
        return Views("missing", [default_filter()])
    except (ValueError, RecursionError) as exc:
        return bad("not valid JSON (%s)" % exc)
    except OSError as exc:
        return bad(exc.strerror or type(exc).__name__)
    if not isinstance(doc, dict):
        return bad("the file must be an object")
    version = doc.get("version")
    if type(version) is not int or version < 1:
        return bad("version must be a whole number from 1")
    if version > current_version:
        return Views("newer", [default_filter()], version, "version %d, this Tower reads up to version %d"
                     % (version, current_version))
    try:
        for step in range(version, current_version):
            if step not in migrations:
                return bad("no migration from version %d" % step, version)
            doc = {**migrations[step](doc), "version": step + 1}
        _check_doc(doc)
    except Exception as exc:  # noqa: BLE001 - a migration may fail in any way, and a reader must not raise
        return bad(str(exc) or type(exc).__name__, version)
    return Views("ok", doc["filters"], version)


@dataclass(frozen=True)
class RepoFilter:
    """The repos Tower's Mac alert and ``flow3 inbox`` leave out: ``repo in f`` means hidden."""

    source: RepoFilterSource  # view (view.json's mutes), views (the Default filter) or unreadable (hides nothing)
    hidden: FrozenSet[str] = frozenset()
    only: Optional[FrozenSet[str]] = None  # when set, every repo not in it is hidden
    error: Optional[str] = None  # why views.json cannot be used, when source is unreadable

    def __contains__(self, repo: object) -> bool:
        return repo in self.hidden or (self.only is not None and repo not in self.only)


def repo_filter(home: Optional[Path] = None) -> RepoFilter:
    """Which repos alerts and the inbox leave out. With no ``views.json`` it is ``hidden_repos``; with one, only the
    Default filter counts. A file that cannot be used hides nothing: too much noise is the safe side."""
    views = read_views(home)
    if views.state == "missing":
        return RepoFilter("view", hidden=hidden_repos(home))
    if views.state != "ok":
        return RepoFilter("unreadable", error=views.error)
    repos = views.filters[0]["repos"]
    return RepoFilter("views", only=None if repos is None else frozenset(repos))
