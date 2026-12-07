"""Profile repo core: preferences path, fixed layout, VERSION, keys, source modes, lock.

The profile repo is a private git repo holding the human's principles. This
module owns the pieces every other profile code path depends on: where the
repo is recorded, what its on-disk layout looks like, how keys are validated,
how each source repo's sharing mode is stored, and the lock that serialises
writers.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Iterator, Optional

LAYOUT_VERSION = 1
MODES = ('include', 'principles-only', 'exclude')

_GIT_TIMEOUT_S = 60
_LOCK_TIMEOUT_S = 30.0
_LOCK_POLL_S = 0.1
_KEY_RE = re.compile(r'[A-Za-z0-9._-]+')
_PROFILE_LINE_RE = re.compile(r'^profile_repo:\s*(.*)$')
_SOURCES_HEADER = '# key: include|principles-only|exclude\n'


class ProfileError(Exception):
    """A profile operation failed."""


class ProfileRefused(ProfileError):
    """A profile operation was refused on purpose (e.g. unsafe target)."""


# ---------------------------------------------------------------- preferences

def prefs_file() -> Path:
    return Path.home() / '.claude' / 'preferences.yaml'


def _strip_value(raw: str) -> str:
    value = raw.strip()
    # Trailing ' #comment' (the space before '#' distinguishes it from a path fragment).
    idx = value.find(' #')
    if idx != -1:
        value = value[:idx].rstrip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        value = value[1:-1]
    return value.strip()


def profile_path(prefs: Optional[Path] = None) -> Optional[Path]:
    """Return the configured profile repo path, or None when unset."""
    prefs = prefs if prefs is not None else prefs_file()
    try:
        text = prefs.read_text(encoding='utf-8')
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileError(f'cannot read {prefs}: {exc}') from exc

    for line in text.splitlines():
        match = _PROFILE_LINE_RE.match(line)
        if not match:
            continue
        value = _strip_value(match.group(1))
        if not value:
            return None
        path = Path(os.path.expanduser(value))
        if not path.is_absolute():
            raise ProfileError(
                f'profile_repo in {prefs} must be an absolute path, got {value!r}'
            )
        return path
    return None


def set_profile_path(path: Optional[Path], prefs: Optional[Path] = None) -> None:
    """Record (or clear, when path is None) the profile repo path."""
    prefs = prefs if prefs is not None else prefs_file()
    if path is not None and not Path(path).is_absolute():
        raise ProfileError(f'profile path must be absolute, got {path}')
    new_line = f'profile_repo: {path}\n' if path is not None else 'profile_repo:\n'

    try:
        text = prefs.read_text(encoding='utf-8')
    except FileNotFoundError:
        text = ''

    lines = text.splitlines(keepends=True)
    replaced = False
    out: list[str] = []
    for line in lines:
        if not replaced and _PROFILE_LINE_RE.match(line.rstrip('\r\n')):
            out.append(new_line)
            replaced = True
        else:
            out.append(line)
    if not replaced:
        if out and not out[-1].endswith('\n'):
            out[-1] = out[-1] + '\n'
        out.append(new_line)

    _atomic_write(prefs, ''.join(out))


def _atomic_write(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f'.{target.name}.tmp-{os.getpid()}')
    try:
        tmp.write_text(content, encoding='utf-8')
        os.replace(tmp, target)
    except OSError as exc:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise ProfileError(f'cannot write {target}: {exc}') from exc


# ---------------------------------------------------------------- keys

def validate_key(key: str) -> str:
    """Accept only [A-Za-z0-9._-]+, rejecting '..' and leading '.' or '-'."""
    if not isinstance(key, str) or not key:
        raise ProfileError('key must not be empty')
    if not _KEY_RE.fullmatch(key):
        raise ProfileError(f'invalid key {key!r}: only A-Z a-z 0-9 . _ - allowed')
    if key == '..' or key.startswith('.') or key.startswith('-'):
        raise ProfileError(f'invalid key {key!r}: must not start with . or -')
    return key


def validate_principle_id(pid: str) -> str:
    try:
        return validate_key(pid)
    except ProfileError as exc:
        raise ProfileError(f'invalid principle id {pid!r}: {exc}') from exc


# ---------------------------------------------------------------- layout

def read_version(root: Path) -> int:
    path = Path(root) / 'VERSION'
    try:
        raw = path.read_text(encoding='utf-8').strip()
    except FileNotFoundError:
        raise ProfileError(
            f'{root} has no VERSION file; expected layout version <= {LAYOUT_VERSION}'
        ) from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileError(f'cannot read {path}: {exc}') from exc
    try:
        version = int(raw)
    except ValueError:
        raise ProfileError(
            f'{path} is unparsable ({raw!r}); supported layout version is {LAYOUT_VERSION}'
        ) from None
    if version > LAYOUT_VERSION:
        raise ProfileError(
            f'{path} is layout version {version}; this code supports up to {LAYOUT_VERSION}. '
            'Upgrade claude-helpers before writing to this profile.'
        )
    return version


def _git(root: Path, args: list[str], *, identity: bool = False) -> subprocess.CompletedProcess:
    cmd = ['git', '-C', str(root)]
    if identity:
        cmd += ['-c', 'user.name=claude-helpers profile', '-c', 'user.email=profile@localhost']
    cmd += args
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=_GIT_TIMEOUT_S, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProfileError(f'git {" ".join(args)} failed in {root}: {exc}') from exc


def _needs_identity(root: Path) -> bool:
    name = _git(root, ['config', 'user.name'])
    email = _git(root, ['config', 'user.email'])
    return name.returncode != 0 or email.returncode != 0


def _commit(root: Path, paths: list[str], message: str) -> bool:
    """Stage and commit exactly `paths`. Returns False when there was nothing to commit."""
    add = _git(root, ['add', '--', *paths])
    if add.returncode != 0:
        raise ProfileError(f'git add failed in {root}: {add.stderr.strip()}')
    identity = _needs_identity(root)
    commit = _git(root, ['commit', '-m', message, '--', *paths], identity=identity)
    if commit.returncode != 0:
        if 'nothing to commit' in (commit.stdout + commit.stderr):
            return False
        raise ProfileError(f'git commit failed in {root}: {commit.stderr.strip()}')
    return True


def init_layout(root: Path) -> None:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    if not (root / '.git').exists():
        init = _git(root, ['init'])
        if init.returncode != 0:
            raise ProfileError(f'git init failed in {root}: {init.stderr.strip()}')

    (root / 'projects').mkdir(exist_ok=True)
    (root / 'evidence').mkdir(exist_ok=True)
    files = {
        'principles.md': '',
        'projects/.gitkeep': '',
        'evidence/.gitkeep': '',
        'VERSION': '1\n',
        'sources.yaml': _SOURCES_HEADER,
    }
    for rel, content in files.items():
        target = root / rel
        if target.exists():
            continue
        target.write_text(content, encoding='utf-8')

    _commit(root, list(files), 'profile: layout v1')


# ---------------------------------------------------------------- validation

def validate_root(root: Path) -> Path:
    resolved = Path(root).expanduser().resolve()
    if not resolved.is_dir():
        raise ProfileError(f'profile repo {resolved} is not an existing directory')
    probe = _git(resolved, ['rev-parse', '--is-inside-work-tree'])
    if probe.returncode != 0 or probe.stdout.strip() != 'true':
        raise ProfileError(f'profile repo {resolved} is not a git work tree')
    read_version(resolved)
    return resolved


# ---------------------------------------------------------------- source modes

def _parse_sources(text: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or ':' not in line:
            continue
        key, _, value = line.partition(':')
        value = _strip_value(value)
        pairs.append((key.strip(), value))
    return pairs


def source_mode(root: Path, key: str) -> Optional[str]:
    """Return the stored mode for key; None when unset, 'exclude' when invalid or unreadable."""
    path = Path(root) / 'sources.yaml'
    try:
        text = path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        return 'exclude'
    for found_key, value in _parse_sources(text):
        if found_key == key:
            return value if value in MODES else 'exclude'
    return None


def _write_source_mode(root: Path, key: str, mode: str) -> None:
    """Caller must hold the lock."""
    validate_key(key)
    if mode not in MODES:
        raise ProfileError(f'invalid mode {mode!r}; expected one of {", ".join(MODES)}')
    root = Path(root)
    path = root / 'sources.yaml'
    try:
        text = path.read_text(encoding='utf-8')
    except FileNotFoundError:
        text = _SOURCES_HEADER
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileError(f'cannot read {path}: {exc}') from exc

    new_line = f'{key}: {mode}\n'
    lines = text.splitlines(keepends=True)
    replaced = False
    out: list[str] = []
    for line in lines:
        stripped = line.strip()
        if (not replaced and stripped and not stripped.startswith('#')
                and ':' in stripped and stripped.partition(':')[0].strip() == key):
            out.append(new_line)
            replaced = True
        else:
            out.append(line)
    if not replaced:
        if out and not out[-1].endswith('\n'):
            out[-1] = out[-1] + '\n'
        out.append(new_line)

    _atomic_write(path, ''.join(out))
    _commit(root, ['sources.yaml'], f'profile: {key} -> {mode}')


def set_source_mode(root: Path, key: str, mode: str) -> None:
    with lock(root):
        _write_source_mode(root, key, mode)


# ---------------------------------------------------------------- lock

@contextlib.contextmanager
def lock(root: Path) -> Iterator[None]:
    """Exclusive advisory lock at <root>/.git/profile.lock. Not reentrant."""
    lock_path = Path(root) / '.git' / 'profile.lock'
    try:
        fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as exc:
        raise ProfileError(f'cannot open lock {lock_path}: {exc}') from exc
    deadline = time.monotonic() + _LOCK_TIMEOUT_S
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise ProfileError(
                        f'timed out after {_LOCK_TIMEOUT_S:g}s waiting for {lock_path}'
                    ) from None
                time.sleep(_LOCK_POLL_S)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
