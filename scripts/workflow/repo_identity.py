"""
Stdlib-only identity of a repo and of the config home kept outside it. Shared by the workflow scripts and
flow3, so both find the same per-repo files. Nothing here creates a directory.
"""

import os
import re
import subprocess
from pathlib import Path
from typing import Dict, Optional, Tuple


def config_home() -> Path:
    """
    Where per-repo config kept outside the repo lives: $FLOW3_CONFIG_HOME, else `claude-helpers` beside
    the flow3 state root (so ~/.claude/claude-helpers by default). Not created here: reading must not make it.
    """
    raw = os.environ.get("FLOW3_CONFIG_HOME")
    if raw:
        return Path(raw)
    flow_raw = os.environ.get("FLOW3_HOME")
    if flow_raw:
        return Path(flow_raw).parent / "claude-helpers"
    return Path.home() / ".claude" / "claude-helpers"


_ORIGIN_CACHE: Dict[Tuple[str, str, int, int], str] = {}


def _config_stamp(repo_root: Path) -> Optional[Tuple[str, int, int]]:
    """(common git dir, mtime_ns, size) of the repo's own config file, read without running git; None when it
    cannot be found cheaply (a bare or nested path), so the caller does not cache. A remote edit rewrites it."""
    git = repo_root / ".git"
    try:
        if git.is_dir():
            common = git
        elif git.is_file():
            gitdir = Path(git.read_text().split("gitdir:", 1)[1].strip())
            if not gitdir.is_absolute():
                gitdir = repo_root / gitdir
            link = gitdir / "commondir"
            common = (gitdir / link.read_text().strip()).resolve() if link.is_file() else gitdir
        else:
            return None
        st = (common / "config").stat()
    except (OSError, IndexError, ValueError):  # ValueError: undecodable .git or commondir
        return None
    return str(common), st.st_mtime_ns, st.st_size


def common_dir_from_files(repo_root: Path) -> Optional[str]:
    """The resolved git common dir of a checkout or linked worktree, read from its `.git` entry without running
    git; None when that cannot be done (nested or bare path, no HEAD file or objects directory), so the caller
    asks git. A non-None result is a check of the layout, not proof that git accepts the repo."""
    stamp = _config_stamp(Path(repo_root))
    if stamp is None or not (Path(stamp[0]) / "HEAD").is_file() or not (Path(stamp[0]) / "objects").is_dir():
        return None
    try:
        return str(Path(stamp[0]).resolve())
    except OSError:
        return None


def head_from_files(repo_root: Path) -> Optional[str]:
    """The commit HEAD points at, read from the repo's files without running git; None when that cannot be done
    (nested or bare path, unborn branch, reftable, anything unexpected), so the caller asks git. Never cached."""
    common = common_dir_from_files(repo_root)
    if common is None:
        return None
    try:
        dot_git = Path(repo_root) / ".git"
        gitdir = dot_git
        if dot_git.is_file():
            gitdir = Path(repo_root) / dot_git.read_text().split("gitdir:", 1)[1].strip()
        value = (gitdir / "HEAD").read_text().strip()
        if value.startswith("ref: "):
            ref = value[5:]
            loose = Path(common) / ref
            if loose.is_file():
                value = loose.read_text().strip()
            else:
                value = ""
                for line in (Path(common) / "packed-refs").read_text().splitlines():
                    sha, _, name = line.partition(" ")
                    if name == ref:
                        value = sha
    except (OSError, IndexError, UnicodeDecodeError):
        return None
    return value if len(value) in (40, 64) and all(c in "0123456789abcdef" for c in value) else None


def _origin_url(repo_root: Path) -> str:
    """_read_origin_url, remembered per repo until its git config file changes (one `git remote` per repo, not
    one per call). Nothing is remembered when the config file cannot be found."""
    stamp = _config_stamp(repo_root)
    if stamp is None:
        return _read_origin_url(repo_root)
    key = (str(repo_root),) + stamp
    if key not in _ORIGIN_CACHE:
        if len(_ORIGIN_CACHE) > 512:
            _ORIGIN_CACHE.clear()
        _ORIGIN_CACHE[key] = _read_origin_url(repo_root)
    return _ORIGIN_CACHE[key]


def _read_origin_url(repo_root: Path) -> str:
    """
    The origin remote's URL with any trailing '/' removed, or '' when there is none. Userinfo is stripped
    from `scheme://user[:pw]@host/...` and from scp-style `user@host:path`. Other URLs (local paths, paths
    containing '@', etc.) are returned unchanged apart from removing a trailing '/'.
    """
    try:
        proc = subprocess.run(["git", "-C", str(repo_root), "remote", "get-url", "origin"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=30,
                              check=False)
    except Exception:
        return ""
    if proc.returncode != 0:
        return ""
    url = proc.stdout.strip().rstrip("/")
    # Strip userinfo (tokens, user:password) so a credential never reaches the key, the file name or output.
    if "://" in url:
        # Greedy [^/]* runs to the last '@' in the authority, so a password containing '@' is fully removed.
        return re.sub(r"^([A-Za-z][A-Za-z0-9+.-]*://)[^/]*@", r"\1", url)
    # Excluding '/' and ':' from the user part keeps local paths containing '@' (e.g. /home/a@b/repo.git) intact.
    m = re.match(r"^[^/@:]+@([^/:]+:.*)$", url)
    if m:
        url = m.group(1)
    return url


def _safe_component(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "-", name).strip(".-")
    return cleaned


def repo_name(repo_root: Path, strict: bool = False) -> Optional[str]:
    """
    The repo's name for state directories: the last path component of the origin URL without `.git`,
    else the directory name. Always a safe single path component. With strict, None when the origin URL
    is missing or yields no safe name (no directory-name fallback).
    """
    return _name_from_url(repo_root, _origin_url(repo_root), strict)


def _name_from_url(repo_root: Path, url: str, strict: bool) -> Optional[str]:
    """repo_name for an origin URL already read (one `git remote get-url` per caller, not two)."""
    if url:
        last = re.split(r"[/:\\]", url)[-1]
        if last.endswith(".git"):
            last = last[:-4]
        name = _safe_component(last)
        if name:
            return name
    if strict:
        return None
    name = _safe_component(Path(repo_root).resolve().name)
    return name or "repo"


def repo_key(repo_root: Path, strict: bool = False) -> Optional[str]:
    """
    The repo's name for config kept outside the repo: `<owner>.<name>` from the origin URL, so two
    repos with the same name under different owners do not share a file. Falls back to repo_name.
    With strict, None when there is no origin URL or no safe name.
    """
    url = _origin_url(repo_root)
    name = _name_from_url(repo_root, url, strict)
    if name is None:
        return None
    parts = [p for p in re.split(r"[/:\\]", url) if p]
    owner = _safe_component(parts[-2]) if len(parts) >= 2 else ""
    return "%s.%s" % (owner, name) if owner else name
