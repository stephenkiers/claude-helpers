"""Tower's view settings, read-only, for flow3 (#1130). flow3 never imports Tower, so the rule for where Tower's
home is lives here, and `scripts.tower.paths.tower_home` delegates to it."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import FrozenSet, Optional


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
