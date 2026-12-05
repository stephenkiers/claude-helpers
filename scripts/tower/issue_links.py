"""Issue-link owner comes from the flow3 config home's ``<owner>.<repo>.flow.yaml``; a link only when exactly one matches; memoised by directory mtime."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

_CACHE: dict[tuple[str, str], tuple[int, Optional[str]]] = {}


def issue_url_base(repo: str, home: Path | None) -> Optional[str]:
    """Return the GitHub issue URL base (https://github.com/{owner}/{repo}/issues/) only when exactly one flow.yaml matches."""
    if home is None or not isinstance(repo, str) or not re.match(r"^[A-Za-z0-9._-]+$", repo):
        return None

    cache_key = (str(home), repo)
    try:
        home_mtime = home.stat().st_mtime_ns
    except OSError:
        return None

    if cache_key in _CACHE:
        cached_mtime, cached_result = _CACHE[cache_key]
        if cached_mtime == home_mtime:
            return cached_result

    suffix = "." + repo + ".flow.yaml"
    try:
        files = list(home.glob("*" + suffix))
    except OSError:
        _CACHE[cache_key] = (home_mtime, None)
        return None

    matches = []
    for f in files:
        if f.name.endswith(suffix):
            owner = f.name[:-len(suffix)]
            if re.match(r"^[A-Za-z0-9_-]+$", owner):
                matches.append(owner)

    result = None
    if len(matches) == 1:
        result = f"https://github.com/{matches[0]}/{repo}/issues/"

    _CACHE[cache_key] = (home_mtime, result)
    return result
