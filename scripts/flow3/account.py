"""
Which Claude login a model call uses, picked from the repo it runs in (#1537).

`~/.claude/preferences.yaml` may map folders to Claude config directories:

    claude_config_dirs:
      ~/path/to/projects: ~/.claude-work

The driver's own `CLAUDE_CONFIG_DIR` cannot be trusted for this: it comes from wherever the driver was
started (the claude-helpers checkout, Tower), not from the ticket's repo. A repo is matched by its git common
dir, so linked and temporary worktrees anywhere count as their repo, else by the folder itself.
"""

import hashlib
import os
import re
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Tuple

from scripts.workflow import repo_identity

PREFS_KEY = "claude_config_dirs"
ENV_VAR = "CLAUDE_CONFIG_DIR"
# Starts every message below, so the failed call is recognised and not retried.
ERROR_PREFIX = "claude account:"


class AccountError(Exception):
    """The mapping cannot be applied. Falling back would run the call on another account, so it fails."""


def _prefs_file() -> Path:
    return Path.home() / ".claude" / "preferences.yaml"


def _path(raw: str) -> Path:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    path = Path(os.path.expanduser(value))
    if not path.is_absolute():
        raise AccountError("%s %s entries must be absolute or start with ~/, got %r"
                           % (ERROR_PREFIX, PREFS_KEY, value))
    return path


def mappings() -> List[Tuple[Path, Path]]:
    """(resolved folder, config dir) for each entry; empty when none is configured."""
    prefs = _prefs_file()
    try:
        text = prefs.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as exc:
        raise AccountError("%s cannot read %s: %s" % (ERROR_PREFIX, prefs, exc)) from exc
    found: List[Tuple[Path, Path]] = []
    inside = False
    for line in text.splitlines():
        bare = re.sub(r"(^|\s)#.*$", "", line).rstrip()
        if not bare:
            continue
        if not line[0].isspace():
            inside = bare == PREFS_KEY + ":"
            if not inside and bare.startswith(PREFS_KEY + ":"):
                raise AccountError("%s put each %s entry on its own indented line in %s"
                                   % (ERROR_PREFIX, PREFS_KEY, prefs))
            continue
        if not inside:
            continue
        folder, sep, target = bare.strip().partition(": ")
        if not sep or not target.strip():
            raise AccountError("%s unreadable %s entry in %s: %r" % (ERROR_PREFIX, PREFS_KEY, prefs, bare.strip()))
        found.append((_path(folder).resolve(), _path(target)))
    return found


def _match(entries: List[Tuple[Path, Path]], cwd: Path) -> Optional[Path]:
    common = repo_identity.common_dir_from_files(cwd)
    # The repo first: a temporary worktree outside the mapped folder still belongs to its repo.
    for candidate in ([Path(common)] if common else []) + [Path(cwd).resolve()]:
        hits = [(folder, target) for folder, target in entries if candidate == folder or folder in candidate.parents]
        if hits:
            return max(hits, key=lambda hit: len(hit[0].parts))[1]
    return None


def config_dir(cwd: Path) -> Optional[Path]:
    """The mapped config dir for a call run in `cwd`, or None for the default login."""
    entries = mappings()
    target = _match(entries, cwd) if entries else None
    if target is not None and not target.is_dir():
        raise AccountError("%s %s does not exist; log in with %s=%s claude auth login"
                           % (ERROR_PREFIX, target, ENV_VAR, target))
    return target


def child_env(base: Mapping[str, str], cwd: Path) -> Dict[str, str]:
    """`base` with CLAUDE_CONFIG_DIR set for `cwd`. An unmapped repo drops an inherited value only when it is
    one of the mapped dirs (left over from another repo); any other value was set on purpose and stays."""
    env = dict(base)
    target = config_dir(cwd)
    if target is not None:
        env[ENV_VAR] = str(target)
    elif env.get(ENV_VAR) and Path(env[ENV_VAR]) in [mapped for _, mapped in mappings()]:
        del env[ENV_VAR]
    return env


def limit_key(cwd: Optional[Path]) -> str:
    """A file name part for the login used in `cwd`: "" for the default one. A usage limit belongs to a login."""
    if cwd is None:
        return ""
    try:
        target = config_dir(cwd)
    except AccountError:
        return "-unusable"  # not the default login's back-off: the call must fail now, not wait and then fail
    return "" if target is None else "-" + hashlib.sha1(str(target).encode("utf-8")).hexdigest()[:10]
