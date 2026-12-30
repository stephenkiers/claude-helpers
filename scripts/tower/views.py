"""The writer of Tower's saved quick filters, ``$TOWER_HOME/views.json`` (#1508).

The schema, its checks and the reader are in ``scripts.flow3.tower_view``. Every change here takes the
``views.lock`` file lock, reads the file again, and refuses to write over one it could not read. Before each
save the file is copied to ``views-history/`` (the newest 20 are kept), and before the first save of an older
version it is also copied to ``views.v<N>.bak.json``, which is never overwritten or removed.
"""
from __future__ import annotations

import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping

from scripts.flow3.tower_view import CURRENT_VERSION, DEFAULT_ID, MIGRATIONS, check_filter, read_views

from .store import atomic_write_bytes, atomic_write_json, locked

log = logging.getLogger("tower")

HISTORY_KEEP = 20
_HISTORY_NAME = re.compile(r"views-\d{8}T\d{12}Z\.json")

Filter = Dict[str, Any]
Migrations = Mapping[int, Callable[[Dict[str, Any]], Dict[str, Any]]]


class ViewsError(Exception):
    """A change that was refused; the message is for the person. Nothing was saved."""


class InvalidFilter(ViewsError):
    """The filter, or the change to it, is not allowed."""


class UnknownFilter(ViewsError):
    """No filter has that id."""


class ViewsConflict(ViewsError):
    """The name is taken, or the file on disk cannot safely be replaced."""


class ViewsWriteFailed(ViewsError):
    """The disk refused the write."""


def create(home: Path, name: Any, repos: Any, board: Any, needs: Any, *, current_version: int = CURRENT_VERSION,
           migrations: Migrations = MIGRATIONS) -> str:
    """Add a filter after the others and return its new id.

    Raises: InvalidFilter, ViewsConflict, ViewsWriteFailed.
    """
    made: List[str] = []

    def change(filters: List[Filter]) -> List[Filter]:
        taken = {f["id"] for f in filters}
        fid = "f-" + secrets.token_hex(4)
        while fid in taken:
            fid = "f-" + secrets.token_hex(4)
        made.append(fid)
        new = {"id": fid, "name": _trim(name), "repos": repos, "board": board, "needs": needs}
        _check(new, filters)
        return filters + [new]

    _save(home, change, current_version, migrations)
    return made[0]


def update(home: Path, fid: Any, repos: Any, board: Any, needs: Any, *, current_version: int = CURRENT_VERSION,
           migrations: Migrations = MIGRATIONS) -> None:
    """Replace what a filter shows. Its id, name and place stay.

    Raises: InvalidFilter, UnknownFilter, ViewsConflict, ViewsWriteFailed.
    """
    def change(filters: List[Filter]) -> List[Filter]:
        at = _index(filters, fid)
        new = {**filters[at], "repos": repos, "board": board, "needs": needs}
        _check(new, filters)
        return filters[:at] + [new] + filters[at + 1:]

    _save(home, change, current_version, migrations)


def rename(home: Path, fid: Any, name: Any, *, current_version: int = CURRENT_VERSION,
           migrations: Migrations = MIGRATIONS) -> None:
    """Give a filter another name. Default keeps its own.

    Raises: InvalidFilter, UnknownFilter, ViewsConflict, ViewsWriteFailed.
    """
    def change(filters: List[Filter]) -> List[Filter]:
        if fid == DEFAULT_ID:
            raise InvalidFilter("The Default filter cannot be renamed.")
        at = _index(filters, fid)
        new = {**filters[at], "name": _trim(name)}
        _check(new, filters)
        return filters[:at] + [new] + filters[at + 1:]

    _save(home, change, current_version, migrations)


def delete(home: Path, fid: Any, *, current_version: int = CURRENT_VERSION,
           migrations: Migrations = MIGRATIONS) -> None:
    """Remove a filter. Default stays.

    Raises: InvalidFilter, UnknownFilter, ViewsConflict, ViewsWriteFailed.
    """
    def change(filters: List[Filter]) -> List[Filter]:
        if fid == DEFAULT_ID:
            raise InvalidFilter("The Default filter cannot be deleted.")
        at = _index(filters, fid)
        return filters[:at] + filters[at + 1:]

    _save(home, change, current_version, migrations)


def _trim(name: Any) -> Any:
    return name.strip() if isinstance(name, str) else name


def _index(filters: List[Filter], fid: Any) -> int:
    for at, f in enumerate(filters):
        if f["id"] == fid:
            return at
    raise UnknownFilter("That filter no longer exists.")


def _check(new: Filter, filters: List[Filter]) -> None:
    try:
        check_filter(new)
    except ValueError as exc:
        raise InvalidFilter(str(exc)) from None
    for f in filters:
        if f["id"] != new["id"] and f["name"].casefold() == new["name"].casefold():
            raise ViewsConflict('A filter named "%s" already exists.' % f["name"])


def _save(home: Path, change: Callable[[List[Filter]], List[Filter]], current_version: int,
          migrations: Migrations) -> None:
    path = home / "views.json"
    try:
        with locked(home / "views.lock"):
            views = read_views(home, current_version=current_version, migrations=migrations)
            if views.state == "unreadable":
                raise ViewsConflict("The saved filters file could not be read: %s. Saving is off." % views.error)
            if views.state == "newer":
                raise ViewsConflict("The saved filters file was written by a newer Tower. Saving is off.")
            filters = change(views.filters)
            if views.state == "ok":
                _keep_copies(home, path, views.version or current_version, current_version)
            # The real path, so a views.json that is a link stays one.
            atomic_write_json(os.path.realpath(path), {"version": current_version, "filters": filters}, indent=2)
            _prune(home / "views-history")
    except OSError as exc:
        log.warning("tower: %s was not written: %s", path, exc)
        raise ViewsWriteFailed("The saved filters could not be written (%s), so nothing was saved."
                               % (exc.strerror or type(exc).__name__)) from exc


def _keep_copies(home: Path, path: Path, version: int, current_version: int) -> None:
    """Copy the file about to be replaced. Raises ViewsConflict when a copy cannot be made."""
    try:
        old = path.read_bytes()
        if version < current_version:
            backup = home / ("views.v%d.bak.json" % version)
            if not os.path.lexists(backup):
                atomic_write_bytes(backup, old)
        folder = home / "views-history"
        folder.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(_history_path(folder), old)
    except OSError as exc:
        raise ViewsConflict("The earlier version could not be copied first (%s), so nothing was saved."
                            % (exc.strerror or type(exc).__name__)) from exc


def _history_path(folder: Path) -> Path:
    now = datetime.now(timezone.utc)
    while True:
        path = folder / ("views-%s.json" % now.strftime("%Y%m%dT%H%M%S%fZ"))
        if not os.path.lexists(path):
            return path
        now += timedelta(microseconds=1)


def _prune(folder: Path) -> None:
    """Keep the newest copies this module made. Any other file in the folder is left alone."""
    try:
        ours = sorted(n for n in os.listdir(folder) if _HISTORY_NAME.fullmatch(n))
        for name in ours[:-HISTORY_KEEP]:
            os.unlink(folder / name)
    except FileNotFoundError:
        pass  # the first save has no history yet
    except OSError as exc:
        log.warning("tower: old filter copies were not removed: %s", exc)
