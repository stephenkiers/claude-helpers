"""Does ``<repo>#<n>`` name a real GitHub issue or PR? Asked with ``gh``, so card text links only real ones.

The owner of the card's own repo comes from ``issue_links``. A cross-repo target is ``name`` (another Tower
repo's owner when it has one, else the card repo's owner) or ``owner/name``. Answers, including "no such
number", are cached for ``TTL_SECS``; a failed lookup (offline, logged out, rate limit) is not cached.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from . import issue_links

log = logging.getLogger(__name__)

TTL_SECS = 300.0
_CACHE_CAP = 2000
_OWNER_RE = re.compile(r"[A-Za-z0-9_-]+")
_NAME_RE = re.compile(r"[A-Za-z0-9._-]+")
_BASE_RE = re.compile(r"https://github\.com/([A-Za-z0-9_-]+)/([A-Za-z0-9._-]+)/issues/")
# Unlocked like issue_links: a racing writer only stores an equivalent answer twice.
_CACHE: Dict[Tuple[str, str, int], Tuple[float, Optional[Dict[str, Any]]]] = {}


def target_repo(repo: str, target: str, home: Optional[Path]) -> Optional[Tuple[str, str]]:
    """``(owner, name)`` for a reference written on a card of ``repo``, or None when it cannot be told."""
    if "/" in target:
        owner, _, name = target.partition("/")
    else:
        name = target or repo
        base = issue_links.issue_url_base(name, home) or issue_links.issue_url_base(repo, home)
        match = _BASE_RE.fullmatch(base or "")
        if match is None:
            return None
        owner = match.group(1)
    if not _OWNER_RE.fullmatch(owner) or not _NAME_RE.fullmatch(name) or name in (".", ".."):
        return None
    return owner, name


def _fetch(owner: str, name: str, number: int) -> Optional[Dict[str, Any]]:
    """The issue or PR, or None when GitHub says there is none. Raises OSError when it cannot be asked.

    GitHub's issues endpoint answers for PRs too, and marks them with ``pull_request``.
    """
    try:
        proc = subprocess.run(["gh", "api", "repos/%s/%s/issues/%d" % (owner, name, number)],
                              capture_output=True, text=True, timeout=10, check=False)
    except subprocess.TimeoutExpired:
        raise OSError("gh timed out") from None
    if proc.returncode != 0:
        if "HTTP 404" in proc.stderr or "HTTP 410" in proc.stderr:
            return None
        raise OSError("gh exited %s: %s" % (proc.returncode, proc.stderr.strip()[:200]))
    try:
        raw = json.loads(proc.stdout)
    except ValueError:
        raise OSError("gh returned no JSON") from None
    if not isinstance(raw, dict):
        raise OSError("gh returned an unexpected shape")
    kind = "pull" if "pull_request" in raw else "issues"
    return {"url": "https://github.com/%s/%s/%s/%d" % (owner, name, kind, number),
            "open": raw.get("state") == "open",
            "title": str(raw.get("title") or "")}


def lookup(repo: str, target: str, number: int, home: Optional[Path]) -> Optional[Dict[str, Any]]:
    """``{url, open, title}`` for the reference, or None (no such number, unknown owner, or lookup failed)."""
    found = target_repo(repo, target, home)
    if found is None:
        return None
    key = (found[0], found[1], number)
    now = time.monotonic()
    cached = _CACHE.get(key)
    if cached is not None and now - cached[0] < TTL_SECS:
        return cached[1]
    try:
        result = _fetch(found[0], found[1], number)
    except OSError as exc:
        log.warning("tower: cannot check %s/%s#%d: %s", found[0], found[1], number, exc)
        return None
    if len(_CACHE) >= _CACHE_CAP:
        _CACHE.clear()
    _CACHE[key] = (now, result)
    return result
