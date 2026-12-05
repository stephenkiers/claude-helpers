"""Issue-link owner comes from the flow3 config home's ``<owner>.<repo>.flow.yaml``.

A link is built only when exactly one file matches and its ``provider:`` is ``github`` (absent means
``github``, flow3's own default). The parsed provider is memoised per process, keyed by the matched
file's name, mtime and size, so a new or renamed file is seen on the next call whatever the directory's
mtime resolution. The cache is a plain dict, unlocked by design: a racing writer can only store the same
answer twice.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml  # type: ignore[import-untyped]

_REPO_RE = re.compile(r"[A-Za-z0-9._-]+")
_OWNER_RE = re.compile(r"[A-Za-z0-9_-]+")
_CACHE: dict[tuple[str, str], tuple[tuple[str, int, int], str | None]] = {}


def _is_github(path: Path) -> bool | None:
    """True when the flow.yaml at path declares ``provider: github`` or no provider, False for any other
    provider or unparseable content, None when the file cannot be read (not cached: may be transient)."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError:
        return False
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        return False
    provider = raw.get("provider")
    return provider is None or provider == "github"


def issue_url_base(repo: str, home: Path | None) -> str | None:
    """Return ``https://github.com/{owner}/{repo}/issues/``, or None.

    None when: ``home`` is None or unreadable (a missing directory or a glob ``OSError``); ``repo`` fails
    ``[A-Za-z0-9._-]+`` (full match, so a trailing newline, ``/`` or ``..`` path is rejected); zero or
    two-plus files match with a valid owner (``[A-Za-z0-9_-]+``, no dots); or the single match's provider
    is not ``github``. An error is never cached, so a transient failure clears on the next call.
    Never forks git.
    """
    if home is None or not isinstance(repo, str) or not _REPO_RE.fullmatch(repo) or repo in (".", ".."):
        return None

    suffix = "." + repo + ".flow.yaml"
    try:
        files = sorted(home.glob("*" + suffix))
    except OSError:
        return None

    matches: list[tuple[str, Path]] = []
    for f in files:
        if f.name.endswith(suffix):
            owner = f.name[:-len(suffix)]
            if _OWNER_RE.fullmatch(owner):
                matches.append((owner, f))
    if len(matches) != 1:
        return None

    owner, path = matches[0]
    try:
        st = path.stat()
    except OSError:
        return None
    cache_key = (str(home), repo)
    stamp = (path.name, st.st_mtime_ns, st.st_size)
    cached = _CACHE.get(cache_key)
    if cached is not None and cached[0] == stamp:
        return cached[1]

    github = _is_github(path)
    if github is None:
        return None
    result = f"https://github.com/{owner}/{repo}/issues/" if github else None
    _CACHE[cache_key] = (stamp, result)
    return result
