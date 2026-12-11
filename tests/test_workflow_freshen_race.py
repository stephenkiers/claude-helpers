#!/usr/bin/env python3
"""
Tests that freshen rebases onto the commit it captured, not the moving origin/<base> ref (#921).
Real git repos with a temp bare origin. Run with: python3 tests/test_workflow_freshen_race.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import re
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Callable, List
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="freshen-race-")).resolve()
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
for _var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "XDG_CONFIG_HOME"):
    os.environ.pop(_var, None)

from _test_harness import Harness  # noqa: E402

from scripts.workflow import git as wgit  # noqa: E402
from scripts.workflow.freshen import freshen  # noqa: E402

h = Harness("workflow freshen (rebase onto the captured sha)")
_counter = [0]
HEX40 = re.compile(r"^[0-9a-f]{40}$")


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def identify(repo: Path) -> None:
    for k, v in (("user.name", "t"), ("user.email", "t@example.invalid")):
        sh(["git", "config", k, v], repo)


def head(repo: Path) -> str:
    return sh(["git", "rev-parse", "HEAD"], repo)


def commit(repo: Path, name: str, text: str) -> str:
    (repo / name).write_text(text)
    sh(["git", "add", "--", name], repo)
    sh(["git", "commit", "-q", "-m", "change " + name], repo)
    return head(repo)


def make_repo(feature_file: str = "f.txt", feature_text: str = "f\n") -> Path:
    """A clone of a temp bare origin, on an unpushed `feature` branch with one commit on main's base."""
    _counter[0] += 1
    n = _counter[0]
    origin, clone = TMP / ("origin%d.git" % n), TMP / ("repo%d" % n)
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    identify(clone)
    commit(clone, "README.md", "hi\n")
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    sh(["git", "checkout", "-q", "-b", "feature"], clone)
    commit(clone, feature_file, feature_text)
    return clone


def advance_base(repo: Path, name: str, text: str) -> str:
    """Add a commit to origin/main from a second clone, without touching `repo`."""
    _counter[0] += 1
    other = TMP / ("other%d" % _counter[0])
    sh(["git", "clone", "-q", "-b", "main", sh(["git", "remote", "get-url", "origin"], repo), str(other)], TMP)
    identify(other)
    sha = commit(other, name, text)
    sh(["git", "push", "-q", "origin", "main"], other)
    return sha


def contains(repo: Path, ancestor: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", ancestor, "HEAD"], cwd=str(repo)).returncode == 0


def git_path(repo: Path, name: str) -> Path:
    path = Path(sh(["git", "rev-parse", "--git-path", name], repo))
    return path if path.is_absolute() else repo / path


def rebase_in_progress(repo: Path) -> bool:
    return git_path(repo, "rebase-merge").exists() or git_path(repo, "rebase-apply").exists()


def stashes(repo: Path) -> List[str]:
    return sh(["git", "stash", "list", "--format=%H"], repo).split()


def origin_main(repo: Path) -> str:
    return sh(["git", "rev-parse", "refs/remotes/origin/main"], repo)


class Mover:
    """Wraps the real run_git_command; moves origin/main right before `rebase --autostash` runs."""

    def __init__(self, repo: Path, move: bool = True, name: str = "moved.txt", text: str = "m\n") -> None:
        self.repo, self.move, self.name, self.text = repo, move, name, text
        self.fired = False
        self.moved_sha = ""
        self.before = ""
        self.rebase_calls: List[List[str]] = []
        self._real = wgit.run_git_command

    def __call__(self, args, *a, **kw):
        if args and args[0] == "rebase" and "--autostash" in args:
            self.rebase_calls.append(list(args))
            if self.move:
                self.before = origin_main(self.repo)
                self.moved_sha = advance_base(self.repo, self.name, self.text)
                sh(["git", "fetch", "-q", "origin"], self.repo)
                assert origin_main(self.repo) != self.before, "origin/main did not move"
                self.fired = True
        return self._real(args, *a, **kw)

    def run(self):
        with mock.patch.object(wgit, "run_git_command", self):
            return freshen(self.repo)


def case(name: str) -> Callable[[Callable[[], None]], Callable[[], None]]:
    def deco(fn: Callable[[], None]) -> Callable[[], None]:
        try:
            fn()
        except BaseException as exc:  # noqa: BLE001
            if isinstance(exc, KeyboardInterrupt):
                raise
            h.test_result(name, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
        else:
            h.test_result(name, True)
        return fn
    return deco


@case("S1 a ref move before a clean rebase does not change what the branch is rebased onto")
def _s1() -> None:
    repo = make_repo()
    captured = advance_base(repo, "base.txt", "b\n")
    mover = Mover(repo)
    result = mover.run()
    assert mover.fired, "wrapper never saw the rebase"
    assert result.action == "rebased", result
    assert mover.before == captured, (mover.before, captured)
    assert contains(repo, captured)
    assert not contains(repo, mover.moved_sha)
    assert not rebase_in_progress(repo)
    assert HEX40.match(mover.rebase_calls[-1][-1]), mover.rebase_calls[-1]


@case("S2 a ref move before a conflicting rebase still aborts cleanly and restores everything")
def _s2() -> None:
    repo = make_repo("README.md", "feature line\n")
    advance_base(repo, "README.md", "base line\n")
    # an uncommitted tracked change, so --autostash makes a stash
    commit(repo, "g.txt", "g\n")
    (repo / "g.txt").write_text("dirty\n")
    before_head, before_stash = head(repo), stashes(repo)
    mover = Mover(repo, name="other.txt")
    result = mover.run()
    assert mover.fired, "wrapper never saw the rebase"
    assert result.reason.startswith("rebase failed and was aborted"), result
    assert not rebase_in_progress(repo)
    assert head(repo) == before_head
    assert sh(["git", "rev-parse", "--abbrev-ref", "HEAD"], repo) == "feature"
    assert stashes(repo) == before_stash
    assert (repo / "g.txt").read_text() == "dirty\n"


@case("S3 with no ref move a stale unpushed branch rebases onto a 40-hex sha")
def _s3() -> None:
    repo = make_repo()
    advance_base(repo, "base.txt", "b\n")
    mover = Mover(repo, move=False)
    result = mover.run()
    assert result.action == "rebased", result
    assert result.reason == "rebased onto origin/main", result
    assert len(mover.rebase_calls) == 1, mover.rebase_calls
    assert mover.rebase_calls[0][:2] == ["rebase", "--autostash"]
    assert HEX40.match(mover.rebase_calls[0][-1]), mover.rebase_calls[0]


h.summarize_and_exit()
