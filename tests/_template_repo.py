"""A seeded git sandbox (bare origin + clone with one pushed commit), built once and copied per case.

Building a sandbox the long way (init --bare, clone, two config calls, add, commit, push) costs about
seven git processes per case. `seeded_repo` builds that sandbox once per distinct content, under a
`.templates/` folder inside the suite's own temp dir, then gives each case a copy: two `copytree`s and
one `git remote set-url` (a clone's `.git/config` holds the absolute origin path, so a plain copy would
still push to the template's origin).

Rules the callers rely on:

- The template is keyed by everything that shapes it (files, user, message, branch), so two cases that
  commit the same tree share one template, and a case that commits other files gets its own.
- `origin` and `clone` are the caller's paths. Keep the origin basename unique per case: repo name and
  key derive from the origin URL.
- Write anything that is not part of the first commit (issues under the origin, external config, flow
  dirs) after the copy, never into the template. Callers do this by writing after `seeded_repo` returns.
- `fresh_repo` is for a first commit that differs per case (for example a committed flow.yaml that
  embeds a per-case path): it copies an empty sandbox (init --bare, clone, user config) and makes the
  commit in the copy, so only the init/clone/config processes are saved.
- The commit SHA from `seeded_repo` is the template's, so two copies of the same template share their base SHA, just as
  two cases built in the same second with the same content did before. A case that needs a SHA of its
  own must commit something of its own.

Not a suite (its name starts with `_`). Import it after `_test_harness`, like every helper.
"""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Dict, Mapping, Tuple, Union

_TEMPLATES: Dict[Tuple[str, str], Tuple[Path, Path, str]] = {}

Content = Union[str, bytes]


def _git(args, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def _key(files: Mapping[str, Content], user: Tuple[str, str], message: str, branch: str,
         push: bool, set_head: bool) -> str:
    h = hashlib.sha256()
    h.update(json.dumps([list(user), message, branch, push, set_head]).encode())
    for rel in sorted(files):
        data = files[rel]
        h.update(b"\0F" + rel.encode() + b"\0")
        h.update(data if isinstance(data, bytes) else b"T" + data.encode())
    return h.hexdigest()[:16]


def _write(clone: Path, files: Mapping[str, Content]) -> None:
    for rel, data in files.items():
        p = clone / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, bytes):
            p.write_bytes(data)
        else:
            p.write_text(data)


def _commit(clone: Path, files: Mapping[str, Content], message: str, branch: str, push: bool,
            set_head: bool) -> str:
    _write(clone, files)
    _git(["add", "-A"], clone)
    _git(["commit", "-q", "-m", message], clone)
    if push:
        _git(["push", "-q", "origin", branch], clone)
        if set_head:
            _git(["remote", "set-head", "origin", branch], clone)
    return _git(["rev-parse", "HEAD"], clone)


def _template(tmp: Path, key: str, build: Callable[[Path, Path], str]) -> Tuple[Path, Path, str]:
    cache_key = (str(tmp), key)
    hit = _TEMPLATES.get(cache_key)
    if hit is None:
        root = tmp / ".templates" / key
        if root.exists():
            shutil.rmtree(str(root))
        root.mkdir(parents=True)
        t_origin, t_clone = root / "origin.git", root / "clone"
        hit = (t_origin, t_clone, build(t_origin, t_clone))
        _TEMPLATES[cache_key] = hit
    return hit


def _empty(origin: Path, clone: Path, user: Tuple[str, str], branch: str) -> str:
    _git(["init", "--bare", "-q", "-b", branch, str(origin)], origin.parent)
    _git(["clone", "-q", str(origin), str(clone)], clone.parent)
    _git(["config", "user.name", user[0]], clone)
    _git(["config", "user.email", user[1]], clone)
    return ""


def _copy(hit: Tuple[Path, Path, str], origin: Path, clone: Path) -> None:
    t_origin, t_clone, _ = hit
    origin.parent.mkdir(parents=True, exist_ok=True)
    clone.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(str(t_origin), str(origin), symlinks=True)
    shutil.copytree(str(t_clone), str(clone), symlinks=True)
    _git(["remote", "set-url", "origin", str(origin)], clone)


def seeded_repo(tmp: Union[str, Path], origin: Union[str, Path], clone: Union[str, Path],
                files: Mapping[str, Content], *, user: Tuple[str, str] = ("t", "t@example.invalid"),
                message: str = "init", branch: str = "main", push: bool = True,
                set_head: bool = False) -> str:
    """Make `origin` (bare) and `clone` (its clone, with `files` committed and pushed) and return the
    commit SHA. Equivalent to init --bare, clone, config user.name/email, write files, add -A, commit
    -q -m message, push -q origin branch (then remote set-head origin branch when set_head); built
    once per distinct content under `tmp`/.templates.

    `tmp` is the suite's temp dir (never the real HOME). `origin` and `clone` must not exist yet.
    With push=False the commit is made but not pushed, and the origin stays empty."""
    tmp, origin, clone = Path(tmp), Path(origin), Path(clone)
    user = (str(user[0]), str(user[1]))

    def build(t_origin: Path, t_clone: Path) -> str:
        _empty(t_origin, t_clone, user, branch)
        return _commit(t_clone, files, message, branch, push, set_head)

    hit = _template(tmp, _key(files, user, message, branch, push, set_head), build)
    _copy(hit, origin, clone)
    return hit[2]


def fresh_repo(tmp: Union[str, Path], origin: Union[str, Path], clone: Union[str, Path],
               files: Mapping[str, Content], *, user: Tuple[str, str] = ("t", "t@example.invalid"),
               message: str = "init", branch: str = "main", push: bool = True,
               set_head: bool = False) -> str:
    """Same result as `seeded_repo`, for a first commit whose content differs per case: copies an
    empty sandbox template, then writes `files` and commits (and pushes) in the copy. The SHA is the
    case's own."""
    tmp, origin, clone = Path(tmp), Path(origin), Path(clone)
    user = (str(user[0]), str(user[1]))
    hit = _template(tmp, "empty-" + _key({}, user, "", branch, False, False),
                    lambda o, c: _empty(o, c, user, branch))
    _copy(hit, origin, clone)
    return _commit(clone, files, message, branch, push, set_head)


def template_count() -> int:
    """How many distinct templates this process has built (for the helper's own tests)."""
    return len(_TEMPLATES)
