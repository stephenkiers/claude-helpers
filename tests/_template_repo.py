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
- The commit SHA is the template's, so two copies of the same template share their base SHA, just as
  two cases built in the same second with the same content did before. A case that needs a SHA of its
  own must commit something of its own.

Not a suite (its name starts with `_`). Import it after `_test_harness`, like every helper.
"""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Dict, Mapping, Tuple, Union

_TEMPLATES: Dict[Tuple[str, str], Tuple[Path, Path, str]] = {}

Content = Union[str, bytes]


def _git(args, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def _key(files: Mapping[str, Content], user: Tuple[str, str], message: str, branch: str,
         push: bool) -> str:
    h = hashlib.sha256()
    h.update(json.dumps([list(user), message, branch, push]).encode())
    for rel in sorted(files):
        data = files[rel]
        h.update(b"\0F" + rel.encode() + b"\0")
        h.update(data if isinstance(data, bytes) else b"T" + data.encode())
    return h.hexdigest()[:16]


def _build(root: Path, files: Mapping[str, Content], user: Tuple[str, str], message: str,
           branch: str, push: bool) -> Tuple[Path, Path, str]:
    origin, clone = root / "origin.git", root / "clone"
    _git(["init", "--bare", "-q", "-b", branch, str(origin)], root)
    _git(["clone", "-q", str(origin), str(clone)], root)
    _git(["config", "user.name", user[0]], clone)
    _git(["config", "user.email", user[1]], clone)
    for rel, data in files.items():
        p = clone / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, bytes):
            p.write_bytes(data)
        else:
            p.write_text(data)
    _git(["add", "-A"], clone)
    _git(["commit", "-q", "-m", message], clone)
    if push:
        _git(["push", "-q", "origin", branch], clone)
    return origin, clone, _git(["rev-parse", "HEAD"], clone)


def seeded_repo(tmp: Union[str, Path], origin: Union[str, Path], clone: Union[str, Path],
                files: Mapping[str, Content], *, user: Tuple[str, str] = ("t", "t@example.invalid"),
                message: str = "init", branch: str = "main", push: bool = True) -> str:
    """Make `origin` (bare) and `clone` (its clone, with `files` committed and pushed) and return the
    commit SHA. Equivalent to init --bare, clone, config user.name/email, write files, add -A, commit
    -q -m message, push -q origin branch; built once per distinct content under `tmp`/.templates.

    `tmp` is the suite's temp dir (never the real HOME). `origin` and `clone` must not exist yet.
    With push=False the commit is made but not pushed, and the origin stays empty."""
    tmp, origin, clone = Path(tmp), Path(origin), Path(clone)
    user = (str(user[0]), str(user[1]))
    key = _key(files, user, message, branch, push)
    cache_key = (str(tmp), key)
    hit = _TEMPLATES.get(cache_key)
    if hit is None:
        root = tmp / ".templates" / key
        if root.exists():
            shutil.rmtree(str(root))
        root.mkdir(parents=True)
        hit = _build(root, files, user, message, branch, push)
        _TEMPLATES[cache_key] = hit
    t_origin, t_clone, sha = hit
    origin.parent.mkdir(parents=True, exist_ok=True)
    clone.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(str(t_origin), str(origin), symlinks=True)
    shutil.copytree(str(t_clone), str(clone), symlinks=True)
    _git(["remote", "set-url", "origin", str(origin)], clone)
    return sha


def template_count() -> int:
    """How many distinct templates this process has built (for tests of the helper itself)."""
    return len(_TEMPLATES)
