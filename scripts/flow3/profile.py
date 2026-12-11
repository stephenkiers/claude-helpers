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
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Tuple

from scripts.flow3 import principles
from scripts.flow3.paths import config_home

LAYOUT_VERSION = 1
MODES = ('include', 'principles-only', 'exclude')

_GIT_TIMEOUT_S = 60
_PUSH_TIMEOUT_S = 120
GH_TIMEOUT_S = 20
_LOCK_TIMEOUT_S = 30.0
_LOCK_POLL_S = 0.1
_KEY_RE = re.compile(r'[A-Za-z0-9._-]+')
_PROFILE_LINE_RE = re.compile(r'^profile_repo:\s*(.*)$')
_SOURCES_HEADER = '# key: include|principles-only|exclude\n'
_CHECKOUT = Path(__file__).resolve().parents[2]
_GH_CREATE_TIMEOUT_S = 60
_REPO_NAME_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')
# GitHub logins: letters, digits and inner hyphens. A sanity filter, not GitHub's full rule.
_LOGIN_RE = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?')
_README = """\
# Claude profile

This is a private **profile repo** for claude-helpers. It holds your principles: the rules you want
Claude to apply across your projects. Keeping them in their own private git repo lets them follow you
from machine to machine without ending up in a code repository.

**Keep this repo private.** It records how you work and can quote your own words as evidence. The
claude-helpers tooling refuses to push it unless GitHub confirms the remote is private.

## What is in here

| Path | What it holds |
| --- | --- |
| `principles.md` | Your personal principles, applied in every project. |
| `projects/<owner>.<name>.md` | The principles for one project, one file per repo. |
| `evidence/<owner>.<name>/<id>.md` | The quotes behind each principle, one folder per source repo. |
| `sources.yaml` | How much each source repo may contribute: `include`, `principles-only` or `exclude`. |
| `VERSION` | The layout version. Leave it alone. |
| `README.md` | This file. Not read by any tool. |

## Use it on another machine

1. Clone this repo.
2. In your claude-helpers checkout, run `./install.sh --profile <path to the clone>`.

That records the path as `profile_repo:` in `~/.claude/preferences.yaml` and links
`~/.claude/principles.md`, and one file per project, into this repo. Nothing here is copied; Claude
reads the files through those links.

## Day to day

Run these from your claude-helpers checkout.

- Pull this repo before adding to it, so two machines do not write over each other.
- `python3 -m scripts.flow3 profile add ...` records a principle you have accepted, as a local commit.
- `python3 -m scripts.flow3 profile push` pushes the commits. It refuses unless the remote is private.
- `./install.sh --check` reports links that have drifted. A plain `./install.sh` repairs them.
- After pulling new `projects/*.md` files from another machine, run `./install.sh` to link them.
"""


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


def _redact(text: str) -> str:
    """Strip user:credential from URLs so tokens never reach messages or logs."""
    return re.sub(r'//[^/@]+@', '//', text)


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


def check_recordable(path: Path) -> None:
    """Raise when path could not be read back from preferences.yaml. Writes nothing."""
    if not Path(path).is_absolute():
        raise ProfileError(f'profile path must be absolute, got {path}')
    text = str(path)
    # profile_path reads the value back with _strip_value, which cuts at ' #' and strips quotes.
    if ' #' in text or '\n' in text or '\r' in text or text[:1] in ('"', "'"):
        raise ProfileError(
            f'profile path {text!r} cannot be recorded: use a path without " #", '
            'line breaks, or a leading quote character'
        )


def set_profile_path(path: Optional[Path], prefs: Optional[Path] = None) -> None:
    """Record (or clear, when path is None) the profile repo path."""
    prefs = prefs if prefs is not None else prefs_file()
    # Follow a symlinked preferences file so its real file is updated, not replaced.
    prefs = Path(os.path.realpath(prefs))
    if path is not None:
        check_recordable(path)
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


def _git(root: Path, args: list[str], *, identity: bool = False,
         timeout: float = _GIT_TIMEOUT_S, env: Optional[dict] = None) -> subprocess.CompletedProcess:
    cmd = ['git', '-C', str(root)]
    if identity:
        cmd += ['-c', 'user.name=claude-helpers profile', '-c', 'user.email=profile@localhost']
    cmd += args
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False, env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProfileError(_redact(f'git {" ".join(args)} failed in {root}: {exc}')) from exc


def _needs_identity(root: Path) -> bool:
    name = _git(root, ['config', 'user.name'])
    email = _git(root, ['config', 'user.email'])
    return name.returncode != 0 or email.returncode != 0


def _commit(root: Path, paths: list[str], message: str) -> bool:
    """Stage and commit exactly `paths`. Returns False when there was nothing to commit."""
    add = _git(root, ['add', '--', *paths])
    if add.returncode != 0:
        raise ProfileError(f'git add failed in {root}: {add.stderr.strip()}')
    staged = _git(root, ['diff', '--cached', '--quiet', '--', *paths])
    if staged.returncode == 0:
        return False
    if staged.returncode != 1:
        raise ProfileError(f'git diff failed in {root}: {staged.stderr.strip()}')
    identity = _needs_identity(root)
    commit = _git(root, ['commit', '-m', message, '--', *paths], identity=identity)
    if commit.returncode != 0:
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
        'README.md': _README,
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
        raise ProfileError(
            f'profile repo {resolved} is not an existing directory. If the repo moved, run '
            './install.sh --profile <new path>; to start a new one, run '
            './install.sh --create-profile <path>; --skip-profile carries on without it for one run'
        )
    probe = _git(resolved, ['rev-parse', '--is-inside-work-tree'])
    if probe.returncode != 0 or probe.stdout.strip() != 'true':
        raise ProfileError(f'profile repo {resolved} is not a git work tree')
    top = _git(resolved, ['rev-parse', '--show-toplevel'])
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != resolved:
        raise ProfileError(f'profile repo {resolved} is not the top of a git work tree')
    read_version(resolved)
    return resolved


# ---------------------------------------------------------------- source modes

_MODE_RESTRICTIVENESS = {'exclude': 0, 'principles-only': 1, 'include': 2}


def _unquote(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        value = value[1:-1]
    return value.strip()


def _source_row_key(line: str) -> Optional[str]:
    """The key a sources.yaml line is about, or None for a blank or comment line.

    One classifier for the reader and the writer. A line with ':' is 'key: mode'. A colon-less
    line is a malformed row whose key is its head before whitespace or '='. Keys are unquoted
    the same way values are, so "owner.repo": exclude counts as owner.repo.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith('#'):
        return None
    if ':' in stripped:
        return _unquote(stripped.partition(':')[0])
    return _unquote(re.split(r'[\s=]', stripped, maxsplit=1)[0])


def _parse_sources(text: str, path: Path) -> list[tuple[Optional[str], str]]:
    """Return (key, value) rows. A key of None marks a row whose key is not a valid key.

    A non-comment line with no ':' is a malformed row whose value is 'exclude', so a
    hand-edited entry fails closed, and a warning names it.
    """
    pairs: list[tuple[Optional[str], str]] = []
    for raw in text.splitlines():
        key = _source_row_key(raw)
        if key is None:
            continue
        line = raw.strip()
        if ':' not in line:
            _warn(f'malformed line {line!r} in {path} (expected key: include|principles-only|exclude); '
                  f'treating {key or line!r} as excluded')
            value = 'exclude'
        else:
            value = _strip_value(line.partition(':')[2])
        try:
            pairs.append((validate_key(key), value))
        except ProfileError:
            _warn(f'invalid key row {line!r} in {path}; every source is treated as excluded until it is fixed')
            pairs.append((None, value))
    return pairs


def source_mode(root: Path, key: str) -> Optional[str]:
    """Return the stored mode for key; None when unset, 'exclude' when invalid or unreadable.

    Keys match case-insensitively; when several rows match, the most restrictive wins. A row
    whose key is not valid makes every key 'exclude' (fail closed).
    """
    path = Path(root) / 'sources.yaml'
    try:
        text = path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        _warn(f'cannot read {path} ({exc}); treating {key} as excluded')
        return 'exclude'
    wanted = key.casefold()
    modes: list[str] = []
    for found_key, value in _parse_sources(text, path):
        if found_key is None:
            return 'exclude'
        if found_key.casefold() != wanted:
            continue
        if value not in MODES:
            _warn(f'invalid mode {value!r} for {key} in {path}; treating it as excluded')
            value = 'exclude'
        modes.append(value)
    if not modes:
        return None
    return min(modes, key=_MODE_RESTRICTIVENESS.__getitem__)


def _write_source_mode(root: Path, key: str, mode: str) -> None:
    """Caller must hold the lock. On a failed commit the previous sources.yaml is restored."""
    validate_key(key)
    if mode not in MODES:
        raise ProfileError(f'invalid mode {mode!r}; expected one of {", ".join(MODES)}')
    root = Path(root)
    path = root / 'sources.yaml'
    previous: Optional[str] = None
    try:
        if path.exists():
            previous = path.read_text(encoding='utf-8')
            text = previous
        else:
            text = _SOURCES_HEADER
    except (OSError, UnicodeDecodeError) as exc:
        raise ProfileError(f'cannot read {path}: {exc}') from exc

    # Drop every row for this key (the same classifier the reader uses, so a malformed row
    # is dropped too), then write the single new row.
    new_line = f'{key}: {mode}\n'
    out: list[str] = []
    for line in text.splitlines(keepends=True):
        row_key = _source_row_key(line)
        if row_key is not None and row_key.casefold() == key.casefold():
            continue
        out.append(line)
    if out and not out[-1].endswith('\n'):
        out[-1] = out[-1] + '\n'
    out.append(new_line)

    _atomic_write(path, ''.join(out))
    try:
        _commit(root, ['sources.yaml'], f'profile: {key} -> {mode}')
    except BaseException:
        # Put the previous answer back, so a 'could not be recorded' note is true.
        # File first: a git failure in the reset must not leave the new mode on disk.
        with contextlib.suppress(OSError, ProfileError):
            if previous is None:
                with contextlib.suppress(FileNotFoundError):
                    path.unlink()
            else:
                _atomic_write(path, previous)
        with contextlib.suppress(ProfileError):
            _git(root, ['reset', '-q', '--', 'sources.yaml'])
        raise


def _invalid_rows(path: Path) -> List[str]:
    """'line N: text' for each row of sources.yaml whose key is not a valid key."""
    found: List[str] = []
    for number, raw in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        key = _source_row_key(raw)
        if key is None:
            continue
        try:
            validate_key(key)
        except ProfileError:
            found.append(f'line {number}: {raw.strip()!r}')
    return found


def set_source_mode(root: Path, key: str, mode: str) -> None:
    """Record mode for key. Raises when the stored rows still give the key a different mode."""
    with lock(root):
        _write_source_mode(root, key, mode)
        if source_mode(root, key) != mode:
            path = Path(root) / 'sources.yaml'
            rows = '; '.join(_invalid_rows(path))
            raise ProfileError(
                f'wrote "{key}: {mode}" to {path}, but it has no effect: invalid row(s) ({rows}) '
                'make every source excluded. Fix or delete them by hand.'
            )


# ---------------------------------------------------------------- lock

@contextlib.contextmanager
def lock(root: Path) -> Iterator[None]:
    """Exclusive advisory lock at <root>/.git/profile.lock. Not reentrant."""
    gitdir = _git(Path(root), ['rev-parse', '--absolute-git-dir'])
    if gitdir.returncode != 0 or not gitdir.stdout.strip():
        raise ProfileError(f'cannot find the git directory for {root}')
    lock_path = Path(gitdir.stdout.strip()) / 'profile.lock'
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


# ---------------------------------------------------------------- links

@dataclass(frozen=True)
class LinkStatus:
    link: Path
    target: Path
    state: str  # 'ok', 'missing', 'wrong-link', 'dangling', 'not-a-link'


_PRINCIPLES_SUFFIX = '.principles.md'


def project_link_path(key: str) -> Path:
    """Where repoconfig.external_principles_file points for the repo with this key."""
    return config_home() / (validate_key(key) + _PRINCIPLES_SUFFIX)


def _personal_link() -> Path:
    return Path.home() / '.claude' / 'principles.md'


def _warn(message: str) -> None:
    print(f'warning: {message}', file=sys.stderr)


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _link_points_into(link: Path, root: Path) -> bool:
    """True when the existing symlink at link points inside root."""
    old = Path(os.readlink(link))
    if not old.is_absolute():
        old = link.parent / old
    return _is_within(old, root)


def plan_links(root: Path) -> List[Tuple[Path, Path]]:
    """Return (link, target) pairs that setup should maintain for this profile."""
    root = Path(root)
    pairs: List[Tuple[Path, Path]] = [(_personal_link(), root / 'principles.md')]
    covered: set = set()

    projects = root / 'projects'
    if projects.is_dir():
        for entry in sorted(projects.iterdir()):
            if not entry.name.endswith('.md'):
                continue
            key = entry.name[:-len('.md')]
            try:
                validate_key(key)
            except ProfileError:
                continue
            if entry.is_symlink():
                _warn(f'skipping symlink {entry}; profile files must be regular files')
                continue
            if not entry.is_file():
                continue
            if not _is_within(entry, root):
                _warn(f'skipping {entry}: resolves outside {root}')
                continue
            link = project_link_path(key)
            covered.add(link)
            pairs.append((link, entry))

    cfg = config_home()
    if cfg.is_dir():
        for entry in sorted(cfg.iterdir()):
            if not entry.name.endswith(_PRINCIPLES_SUFFIX):
                continue
            key = entry.name[:-len(_PRINCIPLES_SUFFIX)]
            try:
                validate_key(key)
            except ProfileError:
                continue
            if entry.is_symlink() or not entry.is_file():
                continue
            if entry in covered:
                continue
            if source_mode(root, key) == 'exclude':
                continue
            pairs.append((entry, projects / (key + '.md')))
    return pairs


def _status(link: Path, target: Path) -> LinkStatus:
    if link.is_symlink():
        if os.readlink(link) != str(target):
            state = 'wrong-link'
        elif not target.exists():
            state = 'dangling'
        else:
            state = 'ok'
    elif link.exists():
        state = 'not-a-link'
    else:
        state = 'missing'
    return LinkStatus(link=link, target=target, state=state)


def check_links(root: Path) -> List[LinkStatus]:
    """Report link state for every planned pair. Writes nothing."""
    return [_status(link, target) for link, target in plan_links(root)]


def _make_link(link: Path, target: Path) -> None:
    """Create or replace link with a symlink to target, atomically."""
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp = link.with_name(f'.{link.name}.tmp-{os.getpid()}')
    try:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        os.symlink(str(target), tmp)
        os.replace(tmp, link)
    except OSError as exc:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise ProfileError(f'cannot link {link} -> {target}: {exc}') from exc


def adopt_command(root: Path) -> str:
    """A command that adopts real principles files into root, runnable from any directory."""
    return (f'cd {shlex.quote(str(_CHECKOUT))} && python3 -m scripts.flow3 profile setup --adopt '
            f'--path {shlex.quote(str(root))}')


def _differs(link: Path, target: Path) -> bool:
    """True when target already has content that is not the content of the file at link."""
    try:
        return (target.exists() and target.stat().st_size > 0
                and link.read_bytes() != target.read_bytes())
    except OSError as exc:
        raise ProfileError(f'cannot compare {link} with {target}: {exc}') from exc


def _differs_message(root: Path, link: Path, target: Path) -> str:
    return (
        f'{link} and {target} both have content and differ. Merge them into {target}, '
        f'move {link} aside (e.g. to {link}.bak), then run `{adopt_command(root)}`'
    )


def _adopt(root: Path, link: Path, target: Path) -> None:
    """Copy the real file at link into the profile at target, link it, and commit only that path.

    The real file is replaced only by the link, atomically, once target holds its content.
    Re-checks the link under the lock, so a concurrent adopt that already linked it is a no-op.
    """
    with lock(root):
        if _status(link, target).state != 'not-a-link':
            return
        if _differs(link, target):
            raise ProfileError(_differs_message(root, link, target))
        if not (target.exists() and target.stat().st_size > 0):
            target.parent.mkdir(parents=True, exist_ok=True)
            # Copy beside the target, then rename: a failed copy never leaves a partial target.
            tmp = target.with_name(f'.{target.name}.tmp-{os.getpid()}')
            try:
                shutil.copy2(link, tmp)
                os.replace(tmp, target)
            except OSError as exc:
                with contextlib.suppress(OSError):
                    tmp.unlink()
                raise ProfileError(f'cannot copy {link} to {target}: {exc}') from exc
        # Link first, so a failed commit cannot leave the flows without their principles.
        _make_link(link, target)
        _commit(root, [str(target.relative_to(root))], f'profile: adopt {target.name}')


def _foreign_link_message(link: Path, target: Path) -> str:
    return (
        f'{link} points to {os.readlink(link)}, not {target}; '
        'remove or repoint it by hand (setup --adopt only moves real files)'
    )


def _link_blockers(root: Path, pairs: List[Tuple[Path, Path]], adopt: bool) -> List[Tuple[Path, str]]:
    """(link, message) for every pair that cannot be linked without a human. Writes nothing."""
    found: List[Tuple[Path, str]] = []
    for link, target in pairs:
        state = _status(link, target).state
        if state == 'wrong-link' and not _link_points_into(link, root):
            found.append((link, _foreign_link_message(link, target)))
        elif state == 'not-a-link':
            if not link.is_file():
                found.append((link, f'{link} is not a regular file or a link; move it aside by hand'))
            elif not adopt:
                found.append((link, f'{link} is a real file, not a profile link; run '
                                    f'`{adopt_command(root)}` to move it into the profile, or merge by hand'))
            elif _differs(link, target):
                found.append((link, _differs_message(root, link, target)))
    return found


def apply_links(root: Path, adopt: bool = False, strict: bool = True) -> List[LinkStatus]:
    """Bring every planned link into place without destroying real files.

    Every pair is checked before anything changes. With strict, any blocker raises one error
    listing them all. Without it, blockers are printed as warnings and the other links are made.
    """
    root = Path(root)
    pairs = plan_links(root)
    blockers = _link_blockers(root, pairs, adopt)
    if blockers and strict:
        raise ProfileError('\n'.join(message for _, message in blockers))
    for _, message in blockers:
        _warn(message)
    blocked = {link for link, _ in blockers}
    for link, target in pairs:
        if link in blocked:
            continue
        state = _status(link, target).state
        if state in ('missing', 'dangling', 'wrong-link'):
            _make_link(link, target)
        elif state == 'not-a-link':
            # _adopt links under the lock, and does nothing if the state changed meanwhile.
            _adopt(root, link, target)
    return [_status(link, target) for link, target in plan_links(root)]


def _blocker_for(root: Path, key: str) -> Optional[str]:
    link = project_link_path(key)
    target = Path(root) / 'projects' / (key + '.md')
    status = _status(link, target)
    if status.state in ('ok', 'missing', 'dangling'):
        return None
    if status.state == 'wrong-link':
        if _link_points_into(link, Path(root)):
            return None
        return _foreign_link_message(link, target)
    return (
        f'{link} already exists and is not a profile link; '
        f'run `{adopt_command(Path(root))}` to move it into the profile first'
    )


def project_link_blocker(root: Path, key: str) -> Optional[str]:
    """Read-only: the message link_project would raise, or None when it would succeed."""
    validate_key(key)
    return _blocker_for(root, key)


def link_project(root: Path, key: str) -> LinkStatus:
    """Ensure the project principles link for key points into the profile."""
    validate_key(key)
    blocker = _blocker_for(root, key)
    if blocker is not None:
        raise ProfileError(blocker)
    link = project_link_path(key)
    target = Path(root) / 'projects' / (key + '.md')
    if _status(link, target).state != 'ok':
        _make_link(link, target)
    return _status(link, target)


def check_report(prefs: Optional[Path] = None) -> Tuple[List[str], bool]:
    """Read-only drift report. Returns (lines, drift)."""
    try:
        path = profile_path(prefs)
    except ProfileError as exc:
        return [f'profile-missing: {prefs or prefs_file()} ({exc})'], True
    if path is None:
        return [], False
    try:
        root = validate_root(path)
    except ProfileError as exc:
        return [f'profile-missing: {path} ({exc})'], True
    lines = [
        f'profile-{st.state}: {st.link}'
        for st in check_links(root)
        if st.state != 'ok'
    ]
    return lines, bool(lines)


def check_hints(prefs: Optional[Path] = None) -> List[str]:
    """What to run or fix for the drift check_report lists. Read-only."""
    try:
        path = profile_path(prefs)
    except ProfileError:
        return ['fix the profile_repo: line, or run `flow3 profile setup --path <path>`']
    if path is None:
        return []
    try:
        root = validate_root(path)
    except ProfileError:
        return ['if the profile repo moved, run `flow3 profile setup --path <new path>`; '
                'otherwise fix the problem above']
    pairs = plan_links(root)
    blockers = _link_blockers(root, pairs, adopt=False)
    blocked = {link for link, _ in blockers}
    hints = [message for _, message in blockers]
    if any(link not in blocked and _status(link, target).state != 'ok' for link, target in pairs):
        hints.append('run `flow3 profile setup --relink` (or ./install.sh) to relink')
    return hints


# ---------------------------------------------------------------- visibility

def push_url(root: Path, remote: str = 'origin') -> Optional[str]:
    """The URL a push to remote would use (pushurl and insteadOf applied), or None."""
    result = _git(Path(root), ['remote', 'get-url', '--push', remote])
    if result.returncode != 0:
        return None
    url = result.stdout.strip()
    return url or None


_GITHUB_PATTERNS = (
    re.compile(r'^https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$'),
    re.compile(r'^git@github\.com:([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$'),
    re.compile(r'^ssh://git@github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$'),
)


def parse_github(url: str) -> Optional[Tuple[str, str]]:
    """Return (owner, name) for a GitHub remote URL, or None for anything else."""
    text = url.strip().rstrip('/')
    if text.endswith('.git'):
        text = text[:-len('.git')]
    for pattern in _GITHUB_PATTERNS:
        match = pattern.fullmatch(text)
        if match:
            owner, name = match.group(1), match.group(2)
            if owner in ('.', '..') or name in ('.', '..'):
                return None
            return owner, name
    return None


def remote_visibility(root: Path, remote: str = 'origin') -> Tuple[str, Optional[str], str]:
    """Return (state, url, reason); state is 'private', 'public', 'unknown' or 'none'."""
    url = push_url(root, remote)
    if url is None:
        return 'none', None, f"no remote '{remote}'"
    parsed = parse_github(url)
    if parsed is None:
        return 'unknown', url, 'not a GitHub remote (push it by hand)'
    owner, name = parsed
    try:
        # Explicit github.com host, so GH_HOST cannot redirect the query to another server.
        result = subprocess.run(
            ['gh', 'repo', 'view', f'github.com/{owner}/{name}', '--json', 'visibility'],
            capture_output=True, text=True, timeout=GH_TIMEOUT_S, check=False,
        )
    except FileNotFoundError:
        return 'unknown', url, 'gh is not installed'
    except subprocess.TimeoutExpired:
        return 'unknown', url, f'gh timed out after {GH_TIMEOUT_S}s'
    except OSError as exc:
        return 'unknown', url, f'cannot run gh: {_redact(str(exc))}'
    if result.returncode != 0:
        first = (result.stderr or '').strip().splitlines()
        detail = _redact(first[0]) if first else f'exit {result.returncode}'
        return 'unknown', url, f'gh failed: {detail}'
    try:
        data = json.loads(result.stdout)
        visibility = data.get('visibility') if isinstance(data, dict) else None
    except (ValueError, TypeError):
        return 'unknown', url, 'gh returned unparsable output'
    if visibility == 'PRIVATE':
        return 'private', url, 'private on GitHub'
    if visibility == 'PUBLIC':
        return 'public', url, 'public on GitHub'
    return 'unknown', url, f'visibility is {visibility!r}, not PRIVATE'


def _gh(args: List[str], timeout: float, cwd: Optional[Path] = None) -> subprocess.CompletedProcess:
    """Run gh against github.com only, so GH_HOST cannot send the call to another server."""
    try:
        return subprocess.run(
            ['gh', *args], capture_output=True, text=True, timeout=timeout, check=False,
            cwd=str(cwd) if cwd is not None else None,
            env={**os.environ, 'GH_HOST': 'github.com', 'GH_PROMPT_DISABLED': '1'},
        )
    except FileNotFoundError as exc:
        raise ProfileError('gh is not installed') from exc
    except subprocess.TimeoutExpired as exc:
        raise ProfileError(f'gh timed out after {timeout:g}s') from exc
    except OSError as exc:
        raise ProfileError(f'cannot run gh: {_redact(str(exc))}') from exc


def _gh_detail(result: subprocess.CompletedProcess) -> str:
    first = (result.stderr or '').strip().splitlines()
    return _redact(first[0]) if first else f'exit {result.returncode}'


def gh_login() -> Tuple[Optional[str], str]:
    """Return (login, reason): the GitHub account gh is signed in as, or None and why not."""
    try:
        result = _gh(['api', 'user', '--jq', '.login'], GH_TIMEOUT_S)
    except ProfileError as exc:
        return None, str(exc)
    if result.returncode != 0:
        return None, f'gh is not signed in to github.com ({_gh_detail(result)})'
    login = result.stdout.strip()
    if not _LOGIN_RE.fullmatch(login):
        return None, 'gh returned no account name'
    return login, 'signed in'


def _existing_repo_hint(root: Path, repo_name: str, remote: str) -> str:
    """Extra error text when a repo of this name now exists on GitHub after a failed create. Never raises."""
    try:
        login, _why = gh_login()
        if login is None:
            return ''
        try:
            probe = _gh(['repo', 'view', f'{login}/{repo_name}', '--json', 'visibility',
                         '--jq', '.visibility'], GH_TIMEOUT_S)
        except ProfileError:
            return f' Could not check whether {login}/{repo_name} now exists on GitHub; look before you retry.'
        if probe.returncode != 0:
            return ''
        visibility = probe.stdout.strip()
        if visibility.startswith('{'):
            try:
                data = json.loads(visibility)
                visibility = str(data.get('visibility', '')) if isinstance(data, dict) else ''
            except ValueError:
                visibility = ''
        if visibility.upper() == 'PRIVATE':
            # A create that failed late (a timeout, say) may already have written the remote.
            verb = 'add' if push_url(root, remote) is None else 'set-url'
            return (f' A private repo {login}/{repo_name} already exists on GitHub. To use it, run: '
                    f'git -C {root} remote {verb} {remote} https://github.com/{login}/{repo_name}.git, '
                    'then `flow3 profile push`.')
        return (f' A repo {login}/{repo_name} already exists on GitHub and is not private, so it must not '
                'be used for a profile. Delete it or make it private first.')
    except Exception:
        return ''


def repo_name_problem(name: str) -> Optional[str]:
    """Return why `name` cannot be a GitHub repo name for a profile, or None when it can."""
    if _REPO_NAME_RE.fullmatch(name) and name not in ('.', '..'):
        return None
    return (f'{name!r} is not a usable GitHub repo name (letters, digits, ".", "_" and "-" only, '
            'starting with a letter or digit)')


def create_remote(root: Path, name: Optional[str] = None, remote: str = 'origin') -> str:
    """Create a private GitHub repo for a local-only profile, add it as remote, and push.

    The repo is always created private, under the account gh is signed in as (never an organisation).
    The name is `name`, or else the directory name, and must match _REPO_NAME_RE (letters, digits,
    ".", "_", "-", starting with a letter or digit). The push goes through push(), so it happens only
    after GitHub confirms the new repo is private. Returns the remote URL.

    Raises:
        ProfileError, in order of the failure:
        1. root is not a valid profile repo.
        2. the remote already exists.
        3. the name is not usable. Cases 1 to 3 leave no side effects, locally or on GitHub.
        4. `gh repo create` failed or timed out. Nothing is pushed, but the repo may already exist
           on GitHub, and gh may already have added the remote; the message says so when a probe
           finds a private repo, with `git remote add` or, when the remote is there, `set-url`.
        5. gh created the repo but added no remote. A GitHub repo exists; nothing is pushed.
        6. the push was refused or failed (for example, the repo does not read back as PRIVATE).
           A GitHub repo and the local remote exist and nothing is pushed; `flow3 profile push` retries.

    A failure to set the upstream branch after a successful push is only a warning.
    """
    root = validate_root(root)
    if push_url(root, remote) is not None:
        raise ProfileError(f"the profile repo already has a remote '{remote}'; nothing was created")
    repo_name = root.name if name is None else name
    name_problem = repo_name_problem(repo_name)
    if name_problem is not None:
        raise ProfileError(name_problem)
    try:
        result = _gh(
            ['repo', 'create', repo_name, '--private', '--source', str(root), '--remote', remote,
             '--description', 'Private claude-helpers profile: my principles'],
            _GH_CREATE_TIMEOUT_S, cwd=root,
        )
    except ProfileError as exc:
        raise ProfileError(
            f'gh repo create failed: {exc}.' + _existing_repo_hint(root, repo_name, remote)
        ) from exc
    if result.returncode != 0:
        raise ProfileError(
            f'gh repo create failed: {_gh_detail(result)}.' + _existing_repo_hint(root, repo_name, remote)
        )
    url = push_url(root, remote)
    if url is None:
        raise ProfileError(
            f"gh created the repo but did not add the remote '{remote}'; add it by hand, then run "
            '`flow3 profile push`'
        )
    try:
        push(root, remote)
    except ProfileError as exc:
        raise ProfileError(
            f'created {_redact(url)}, but nothing was pushed: {exc}. Run `flow3 profile push` to retry.'
        ) from exc
    head = _git(root, ['symbolic-ref', '--short', 'HEAD'])
    branch = head.stdout.strip()
    if head.returncode == 0 and branch:
        tracking = _git(root, ['branch', f'--set-upstream-to={remote}/{branch}', branch])
        if tracking.returncode != 0:
            _warn(f'pushed, but could not set the upstream of {branch}: {_redact(tracking.stderr.strip())}')
    return url


def push(root: Path, remote: str = 'origin') -> str:
    """Push the profile to remote, only when gh confirms that remote is PRIVATE."""
    root = validate_root(root)
    head = _git(root, ['symbolic-ref', '--short', 'HEAD'])
    if head.returncode != 0 or not head.stdout.strip():
        raise ProfileError(f'cannot read the current branch in {root} (detached HEAD?)')
    branch = head.stdout.strip()

    state, url, reason = remote_visibility(root, remote)
    if state == 'none':
        raise ProfileRefused(
            f"refusing to push: the profile repo has no remote '{remote}' "
            '(local-only profiles are fine; nothing was pushed)'
        )
    if state == 'public':
        raise ProfileRefused(
            f'refusing to push: {_redact(url or remote)} is public. Make it private, then push again.'
        )
    if state != 'private' or url is None:
        raise ProfileRefused(
            f'refusing to push: cannot confirm {_redact(url or remote)} is private ({reason})'
        )

    # git applies url.*.insteadOf / pushInsteadOf to a URL given on the command line again, so a
    # matching rule could send the push somewhere gh never checked. Refuse rather than guess.
    # -z: newline separates key from value, so a space inside the rule's base URL cannot split it.
    rules = _git(root, ['config', '-z', '--get-regexp', r'^url\..*\.(pushinsteadof|insteadof)$'])
    if rules.returncode not in (0, 1):
        raise ProfileRefused(
            f'refusing to push: cannot read git url rewrite rules: {_redact(rules.stderr.strip())}'
        )
    for rule in rules.stdout.split('\0'):
        _name, _, value = rule.partition('\n')
        if value and url.startswith(value):
            raise ProfileRefused(
                f'refusing to push: a git url rewrite rule matches {_redact(url)}; push by hand'
            )

    # Resolve the commit once: what is pushed and what is recorded as pushed must be the same.
    head_sha_result = _git(root, ['rev-parse', '--verify', 'HEAD^{commit}'])
    if head_sha_result.returncode != 0 or not head_sha_result.stdout.strip():
        raise ProfileError(f'cannot read HEAD in {root}')
    sha = head_sha_result.stdout.strip()

    ahead = _git(root, ['rev-list', '--count', f'{remote}/{branch}..{sha}'])
    ahead_text = ahead.stdout.strip() if ahead.returncode == 0 and ahead.stdout.strip() else 'all'
    print(f'pushing to {_redact(url)} (private): {ahead_text} commit(s) ahead')

    result = _git(
        root, ['push', url, f'{sha}:refs/heads/{branch}'],
        timeout=_PUSH_TIMEOUT_S, env={**os.environ, 'GIT_TERMINAL_PROMPT': '0'},
    )
    if result.returncode != 0:
        raise ProfileError(f'git push failed in {root}: {_redact(result.stderr.strip())}')
    # A push to a bare URL does not move the tracking ref; record the commit that was just pushed.
    tracking = _git(root, ['update-ref', f'refs/remotes/{remote}/{branch}', sha])
    if tracking.returncode != 0:
        _warn(f'pushed, but could not update refs/remotes/{remote}/{branch}: '
              f'{_redact(tracking.stderr.strip())}')
    return url


# ---------------------------------------------------------------- add (the write gate)

@dataclass(frozen=True)
class Evidence:
    quote: str
    session: str
    date: str


@dataclass(frozen=True)
class AddResult:
    mode: str
    written: List[Path]
    committed: bool


def _default_ask(prompt: str) -> str:
    sys.stderr.write(prompt + ' ')
    sys.stderr.flush()
    return input()


def _ask_mode(key: str, ask: Optional[Callable[[str], str]]) -> Optional[str]:
    """Ask once, without the lock, for an unset key. None when the answer is invalid or ask fails."""
    prompt = f'Mode for {key} [include/principles-only/exclude] (default include):'
    try:
        answer = (ask or _default_ask)(prompt)
        answer = (answer or '').strip() or 'include'
    except (Exception, KeyboardInterrupt):
        print(f'note: could not get a mode for {key}; treating this write as principles-only',
              file=sys.stderr)
        return None
    if answer not in MODES:
        print(f'note: invalid mode {answer!r} for {key}; treating this write as principles-only',
              file=sys.stderr)
        return None
    return answer


def resolve_mode(root: Path, key: str, interactive: bool,
                 answer: Optional[str] = None) -> str:
    """Return the mode for key, recording a validated answer when one was given.

    Caller must hold the lock. Never takes it and never prompts: the answer comes from
    _ask_mode, which runs before the lock is taken. A mode already stored wins.
    """
    validate_key(key)
    stored = source_mode(root, key)
    if stored is not None:
        return stored
    if not interactive or answer is None:
        print(f'note: {key} has no mode set; treating as principles-only. The mode is the human\'s '
              f'choice, recorded with `flow3 profile mode <mode> --key {key}`', file=sys.stderr)
        return 'principles-only'
    try:
        _write_source_mode(root, key, answer)
    except Exception as exc:
        # Fail toward the human's answer: an 'exclude' answer must never become a write.
        fallback = 'exclude' if answer == 'exclude' else 'principles-only'
        print(f'note: could not record the mode for {key} ({exc}); treating this write as {fallback}',
              file=sys.stderr)
        return fallback
    return answer


def _snapshot(path: Path) -> Optional[bytes]:
    return path.read_bytes() if path.exists() else None


def _restore(path: Path, data: Optional[bytes]) -> None:
    if data is None:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


_SINGLE_LINE_FIELDS = ('title', 'statement', 'spirit', 'revisit_if')


def _check_principle(principle: principles.Principle) -> None:
    """Reject anything that would break the file format, before any write."""
    validate_principle_id(principle.id)
    for name in _SINGLE_LINE_FIELDS:
        value = getattr(principle, name)
        if len(value.splitlines()) > 1 or '\n' in value or '\r' in value:
            raise ProfileError(f'{name} must be a single line')


_DATE_RE = re.compile(r'\d{4}-\d{2}-\d{2}')
_SESSION_RE = re.compile(r'[A-Za-z0-9._:-]+')


def _check_evidence(evidence: Evidence) -> None:
    """The header lines are parsed back (source: <key>), so they must be single, well-formed tokens."""
    if not _DATE_RE.fullmatch(evidence.date or ''):
        raise ProfileError(f'evidence date {evidence.date!r} must look like YYYY-MM-DD')
    if not _SESSION_RE.fullmatch(evidence.session or ''):
        raise ProfileError(
            f'evidence session {evidence.session!r} may only contain A-Z a-z 0-9 . _ : -'
        )
    if not (evidence.quote or '').strip():
        raise ProfileError('evidence quote must not be empty')


def _norm_text(text: str) -> str:
    return ' '.join(text.split()).lower()


def _append_text(path: Path, block: str) -> None:
    text = path.read_text(encoding='utf-8') if path.exists() else ''
    if text and not text.endswith('\n'):
        text += '\n'
    if text.strip():
        text += '\n'
    _atomic_write(path, text + block)


def add_principle(root: Path, principle: principles.Principle, scope: str, source_key: str,
                  evidence: Optional[Evidence] = None, interactive: bool = False,
                  ask: Optional[Callable[[str], str]] = None) -> AddResult:
    """The only function that adds principle or evidence content from a source session.

    Preconditions, checked before anything is written: principle.id is a valid key
    (no ':', whitespace or newline); title, statement, spirit and revisit_if are
    single lines; and evidence, when given, has a YYYY-MM-DD date, a session made of
    A-Z a-z 0-9 . _ : - and a non-empty quote.

    Raises ProfileError for a broken precondition, a duplicate id, a principles-only
    principle that repeats the quote, a link blocked by a real file or a link that
    points outside the profile, or a failed git step.

    Besides the profile files, it creates or repoints the link the principle is read
    through (the personal or the project link). On any failure after the first write,
    the touched files are restored and unstaged and that link is put back, so a retry
    of the same add can succeed.
    """
    root = validate_root(root)
    read_version(root)
    validate_key(source_key)
    if scope not in ('personal', 'project'):
        raise ProfileError(f'invalid scope {scope!r}; expected personal or project')
    _check_principle(principle)
    if evidence is not None:
        _check_evidence(evidence)

    # Ask for an unset mode before taking the lock, so an unanswered prompt cannot block
    # other sessions. resolve_mode re-reads the stored mode under the lock.
    answer = None
    if interactive and source_mode(root, source_key) is None:
        answer = _ask_mode(source_key, ask)

    with lock(root):
        mode = resolve_mode(root, source_key, interactive, answer)
        if mode == 'exclude':
            return AddResult('exclude', [], False)

        if scope == 'project':
            blocker = project_link_blocker(root, source_key)
            if blocker is not None:
                raise ProfileError(blocker)
            target = root / 'projects' / (source_key + '.md')
            link_path = project_link_path(source_key)
        else:
            target = root / 'principles.md'
            link_path = _personal_link()
            # A principle in the profile only applies if ~/.claude/principles.md links to it.
            link_state = _status(link_path, target)
            if link_state.state == 'not-a-link':
                raise ProfileError(
                    f'{link_path} is a real file, not a profile link, so a personal principle would never '
                    f'apply; run `{adopt_command(root)}` to move it into the profile first'
                )
            if link_state.state == 'wrong-link' and not _link_points_into(link_path, root):
                raise ProfileError(_foreign_link_message(link_path, target))

        text = target.read_text(encoding='utf-8') if target.exists() else ''
        _goal, existing = principles.parse(text, scope)
        if any(p.id == principle.id for p in existing):
            raise ProfileError(f'principle {principle.id!r} already exists in {target}')

        if evidence is not None and mode == 'principles-only':
            quote = _norm_text(evidence.quote)
            haystack = _norm_text(' '.join((
                principle.id, principle.title, principle.statement,
                principle.spirit, principle.revisit_if,
            )))
            if len(quote) >= 20 and quote in haystack:
                raise ProfileError(
                    'principle text contains the source quote; principles-only repos may not carry quotes'
                )
            evidence = None

        evid_path: Optional[Path] = None
        if evidence is not None and mode == 'include':
            evid_path = _evidence_path(root, principle.id, source_key)

        touched = [target] + ([evid_path] if evid_path is not None else [])
        before = {path: _snapshot(path) for path in touched}
        # The link is the last thing that can change outside the profile; remember it so a
        # rollback can undo it. Linking happens before the commit, so a failed link is never committed.
        link_state_before = _status(link_path, target).state
        link_before = os.readlink(link_path) if link_path.is_symlink() else None
        link_changed = False
        written: List[Path] = []
        committed = False
        try:
            _append_text(target, principles.as_text('', [principle]))
            written.append(target)

            if evid_path is not None and evidence is not None:
                quote_lines = '\n'.join('> ' + line for line in evidence.quote.strip().splitlines())
                block = (f'## {evidence.date} {evidence.session}\n'
                         f'source: {source_key}\n\n{quote_lines}\n')
                evid_path.parent.mkdir(parents=True, exist_ok=True)
                _append_text(evid_path, block)
                written.append(evid_path)

            if link_state_before != 'ok':
                link_changed = True
                if scope == 'project':
                    link_project(root, source_key)
                else:
                    _make_link(link_path, target)

            rel = [str(p.relative_to(root)) for p in written]
            committed = _commit(root, rel, f'profile: add {principle.id} ({scope})')
        except BaseException:
            for path in touched:
                with contextlib.suppress(OSError):
                    _restore(path, before[path])
            if link_changed:
                _restore_link(link_path, link_before)
            rel_all = [str(p.relative_to(root)) for p in touched]
            with contextlib.suppress(ProfileError):
                _git(root, ['reset', '-q', '--', *rel_all])
            raise

        return AddResult(mode, written, committed)


def _restore_link(link: Path, before: Optional[str]) -> None:
    """Undo a link change made by a failed add: remove a link it created, or point it back."""
    with contextlib.suppress(OSError, ProfileError):
        if before is None:
            if link.is_symlink():
                link.unlink()
        elif not link.is_symlink() or os.readlink(link) != before:
            _make_link(link, Path(before))


# ---------------------------------------------------------------- leftovers

def _evidence_blocks(path: Path) -> Optional[List[Tuple[str, str]]]:
    """(header, source) for each '## ' block in an evidence file; source is '' when it has none.

    None when the file cannot be read, which is not the same as holding no blocks.
    """
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return None
    blocks: List[Tuple[str, str]] = []
    header: Optional[str] = None
    source = ''
    for line in text.splitlines():
        if line.startswith('## '):
            if header is not None:
                blocks.append((header, source))
            header, source = line, ''
        elif header is not None and not source and line.startswith('source:'):
            source = line[len('source:'):].strip()
    if header is not None:
        blocks.append((header, source))
    return blocks


def _evidence_path(root: Path, pid: str, key: str) -> Path:
    """Where key's quotes for principle pid go: one folder per source, since ids repeat across repos."""
    return Path(root) / 'evidence' / key / (pid + '.md')


def _entries_named(directory: Path, name: str) -> List[Path]:
    """Entries of directory called name, ignoring case (as source_mode does for keys)."""
    if not directory.is_dir():
        return []
    wanted = name.casefold()
    return sorted(entry for entry in directory.iterdir() if entry.name.casefold() == wanted)


def leftovers_for(root: Path, key: str, mode: str) -> List[Tuple[Path, str]]:
    """What a source's content already in the profile would keep sharing after a tighter mode.

    Read-only; deletes nothing. For principles-only that is the quote blocks tagged
    'source: <key>' under evidence/. For exclude, also projects/<key>.md and its link. Each entry
    is (path, description): for a quote block the description is its '## <date> <session>'
    header, plus a note when the file also holds another source's blocks. An evidence file that
    cannot be read is always listed, since it may hold this source's quotes. Personal principles
    carry no source, so they are never listed.
    """
    validate_key(key)
    if mode not in MODES:
        raise ProfileError(f'invalid mode {mode!r}; expected one of {", ".join(MODES)}')
    if mode == 'include':
        return []
    root = Path(root)
    wanted = key.casefold()
    found: List[Tuple[Path, str]] = []
    evid_dir = root / 'evidence'
    if evid_dir.is_dir():
        for path in sorted(evid_dir.rglob('*.md')):
            if not path.is_file():
                continue
            blocks = _evidence_blocks(path)
            if blocks is None:
                found.append((path, 'could not be read; check by hand'))
                continue
            mine = [header for header, source in blocks if source.casefold() == wanted]
            if not mine:
                continue
            shared = any(source.casefold() != wanted for _, source in blocks)
            note = ' (file also holds evidence from other repos; remove only these blocks)' if shared else ''
            for header in mine:
                found.append((path, header + note))
    if mode == 'exclude':
        for project_file in _entries_named(root / 'projects', key + '.md'):
            if project_file.is_file():
                found.append((project_file, 'project principles file'))
        for link in _entries_named(config_home(), key + _PRINCIPLES_SUFFIX):
            if link.is_symlink():
                found.append((link, 'project link (points into the profile)'))
    return found
