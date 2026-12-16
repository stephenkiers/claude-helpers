"""Where Tower keeps its state on disk."""
from __future__ import annotations

from pathlib import Path

from scripts.flow3.tower_view import tower_home as _flow3_tower_home


def tower_home() -> Path:
    """Return the Tower state directory.

    ``$TOWER_HOME`` when set and non-empty, else ``~/.claude/tower``. The environment is read on
    every call. The directory is not created.
    """
    return _flow3_tower_home()


def repo_dir(repo: str) -> Path:
    """Return ``tower_home() / repo`` without creating it.

    Raises ValueError for an empty name, a name containing '/', a backslash, a NUL or '..',
    a dots-only name (including '.'), or a name starting with '-'.
    """
    if (
        not repo
        or any(c in repo for c in ("/", "\\", "\x00"))
        or ".." in repo
        or set(repo) == {"."}
        or repo.startswith("-")
    ):
        raise ValueError("invalid repo name: %r" % (repo,))
    return tower_home() / repo
