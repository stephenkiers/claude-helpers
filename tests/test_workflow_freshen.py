#!/usr/bin/env python3
"""
Tests for the pre-check freshen step (scripts/workflow/freshen.py and `checks freshen`), #610.
Real git repos with a temp bare origin. Run with: python3 tests/test_workflow_freshen.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import re
import shutil
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, List, Tuple
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="freshen-")).resolve()
# Keep the real user's git config and state out of the test repos.
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
for _var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "XDG_CONFIG_HOME"):
    os.environ.pop(_var, None)

from _test_harness import Harness  # noqa: E402

from scripts.workflow import merge  # noqa: E402
from scripts.workflow.freshen import freshen  # noqa: E402

h = Harness("workflow freshen (rebase a stale branch before checks)")
_counter = [0]
LEASE_FILE = "shipit-freshen-lease.json"
STALE_PUSHED = "stale pushed branch, rebase needs force-push"


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def identify(repo: Path) -> None:
    for k, v in (("user.name", "t"), ("user.email", "t@example.invalid")):
        sh(["git", "config", k, v], repo)


def commit(repo: Path, name: str, text: str) -> str:
    (repo / name).write_text(text)
    sh(["git", "add", "--", name], repo)
    sh(["git", "commit", "-q", "-m", "change " + name], repo)
    return head(repo)


def make_repo(push: bool = False) -> Path:
    """A clone of a temp bare origin, on a `feature` branch that adds f.txt to main."""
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
    commit(clone, "f.txt", "f\n")
    if push:
        sh(["git", "push", "-q", "-u", "origin", "feature"], clone)
    return clone


def push_from_elsewhere(repo: Path, branch: str, name: str, text: str) -> str:
    """Add a commit to origin's `branch` from a second clone, without touching `repo`."""
    _counter[0] += 1
    other = TMP / ("other%d" % _counter[0])
    sh(["git", "clone", "-q", "-b", branch, sh(["git", "remote", "get-url", "origin"], repo), str(other)], TMP)
    identify(other)
    sha = commit(other, name, text)
    sh(["git", "push", "-q", "origin", branch], other)
    return sha


def advance_base(repo: Path, name: str = "moved.txt", text: str = "m\n") -> str:
    return push_from_elsewhere(repo, "main", name, text)


def head(repo: Path) -> str:
    return sh(["git", "rev-parse", "HEAD"], repo)


def remote_sha(repo: Path, branch: str = "feature") -> str:
    out = sh(["git", "ls-remote", "--heads", "origin", branch], repo)
    return out.split()[0] if out else ""


def contains(repo: Path, ancestor: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", ancestor, "HEAD"], cwd=str(repo)).returncode == 0


def stashes(repo: Path) -> List[str]:
    return sh(["git", "stash", "list", "--format=%H"], repo).split()


def git_path(repo: Path, name: str) -> Path:
    path = Path(sh(["git", "rev-parse", "--git-path", name], repo))
    return path if path.is_absolute() else repo / path


def rebase_in_progress(repo: Path) -> bool:
    return git_path(repo, "rebase-merge").exists() or git_path(repo, "rebase-apply").exists()


def cli(repo: Path, *flags: str) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        [sys.executable, "-m", "scripts.workflow.cli", "checks", "freshen", "--worktree", str(repo), *flags],
        cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=120,
    )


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


@case("T9 a branch that contains origin/<base> is fresh and HEAD is unchanged")
def _t9() -> None:
    repo = make_repo()
    before = head(repo)
    result = freshen(repo)
    assert result.action == "fresh", result
    assert result.exit_code == 0 and result.lease_sha is None, result
    assert head(repo) == before


@case("T10 a stale unpushed branch is rebased, keeping dirty work and writing no lease")
def _t10() -> None:
    repo = make_repo()
    base = advance_base(repo)
    (repo / "README.md").write_text("dirty\n")
    count = len(stashes(repo))
    result = freshen(repo)
    assert result.action == "rebased", result
    assert result.exit_code == 0 and result.lease_sha is None, result
    assert not git_path(repo, LEASE_FILE).exists()
    assert contains(repo, base)
    assert (repo / "README.md").read_text() == "dirty\n"
    assert len(stashes(repo)) == count


@case("T11 a stale pushed branch without the flag needs a human and nothing changes")
def _t11() -> None:
    repo = make_repo(push=True)
    advance_base(repo)
    (repo / "README.md").write_text("dirty\n")
    before = (head(repo), sh(["git", "status", "--porcelain"], repo), stashes(repo), remote_sha(repo))
    result = freshen(repo)
    assert result.action == "needs_human" and result.exit_code == 3, result
    assert result.reason.startswith(STALE_PUSHED), result.reason
    assert (head(repo), sh(["git", "status", "--porcelain"], repo), stashes(repo), remote_sha(repo)) == before
    assert (repo / "README.md").read_text() == "dirty\n"
    assert not git_path(repo, LEASE_FILE).exists()


@case("T12 rebase_pushed rebases, records the lease in the worktree git dir and leaves the remote alone")
def _t12() -> None:
    clone = make_repo(push=True)
    sh(["git", "checkout", "-q", "main"], clone)
    repo = TMP / (clone.name + "-linked")
    sh(["git", "worktree", "add", "-q", str(repo), "feature"], clone)
    base = advance_base(repo)
    old_remote = remote_sha(repo)
    result = freshen(repo, rebase_pushed=True)
    assert result.action == "rebased" and result.exit_code == 0, result
    assert result.lease_branch == "feature" and result.lease_sha == old_remote, result
    assert contains(repo, base)
    assert remote_sha(repo) == old_remote
    record = Path(sh(["git", "rev-parse", "--absolute-git-dir"], repo)) / LEASE_FILE
    assert record.is_file(), "no lease record in the per-worktree git dir"
    assert json.loads(record.read_text())["lease_sha"] == old_remote
    assert not (repo / LEASE_FILE).exists()
    assert sh(["git", "status", "--porcelain"], repo) == ""


@case("T13 a branch stacked on another worktree's branch is skipped towards /stack-sync")
def _t13() -> None:
    repo = make_repo()
    sh(["git", "checkout", "-q", "-b", "child"], repo)
    commit(repo, "child.txt", "c\n")
    # `feature` is now the parent: check it out in another worktree.
    sh(["git", "worktree", "add", "-q", str(TMP / (repo.name + "-parent")), "feature"], repo)
    advance_base(repo)
    before = head(repo)
    result = freshen(repo)
    assert result.action == "skipped" and result.exit_code == 0, result
    assert "use /stack-sync" in result.reason, result.reason
    assert head(repo) == before


@case("T14 a failed fetch is skipped, exits 0 and prints the FRESHEN skip line")
def _t14() -> None:
    repo = make_repo()
    sh(["git", "remote", "set-url", "origin", str(TMP / "does-not-exist.git")], repo)
    result = freshen(repo)
    assert result.action == "skipped" and result.exit_code == 0, result
    assert result.reason.startswith("fetch failed"), result.reason
    proc = cli(repo)
    assert proc.returncode == 0, (proc.returncode, proc.stderr)
    assert "FRESHEN: skipped (" in proc.stderr, proc.stderr


@case("T15 an ls-remote failure is skipped and HEAD is unchanged")
def _t15() -> None:
    repo = make_repo(push=True)
    base = advance_base(repo)
    before = head(repo)
    real_git = shutil.which("git")
    assert real_git
    stub_dir = TMP / "stub-bin"
    stub_dir.mkdir()
    stub = stub_dir / "git"
    stub.write_text(
        '#!/bin/sh\nfor a in "$@"; do\n  [ "$a" = "ls-remote" ] && { echo "boom" >&2; exit 128; }\ndone\n'
        'exec "%s" "$@"\n' % real_git
    )
    stub.chmod(0o755)
    with mock.patch.dict(os.environ, {"PATH": str(stub_dir) + os.pathsep + os.environ.get("PATH", "")}):
        result = freshen(repo)
    assert result.action == "skipped" and result.exit_code == 0, result
    assert result.reason.startswith("ls-remote failed"), result.reason
    assert head(repo) == before
    assert sh(["git", "rev-parse", "origin/main"], repo) == base, "the fetch should have succeeded"


@case("T16 a remote branch ahead of HEAD with no lease record is skipped")
def _t16() -> None:
    repo = make_repo(push=True)
    theirs = push_from_elsewhere(repo, "feature", "theirs.txt", "t\n")
    advance_base(repo)
    before = head(repo)
    result = freshen(repo, rebase_pushed=True)
    assert result.action == "skipped" and result.exit_code == 0, result
    assert result.reason.startswith("remote branch ahead of HEAD"), result.reason
    assert head(repo) == before
    assert remote_sha(repo) == theirs


@case("T17 a rebase conflict is aborted and skipped")
def _t17() -> None:
    repo = make_repo()
    commit(repo, "README.md", "ours\n")
    advance_base(repo, "README.md", "theirs\n")
    before = head(repo)
    result = freshen(repo)
    assert result.action == "skipped" and result.exit_code == 0, result
    assert result.reason.startswith("rebase failed and was aborted"), result.reason
    assert not rebase_in_progress(repo)
    assert head(repo) == before
    assert sh(["git", "branch", "--show-current"], repo) == "feature"


def make_autostash_conflict() -> Path:
    repo = make_repo()
    advance_base(repo, "README.md", "theirs\n")
    (repo / "README.md").write_text("uncommitted\n")
    return repo


@case("T18 an autostash re-apply conflict is a hard stop that names the stash entry")
def _t18() -> None:
    repo = make_autostash_conflict()
    result = freshen(repo)
    assert result.action == "stop" and result.exit_code == 1, result
    assert re.search(r"stash@\{\d+\}", result.reason), result.reason
    entries = stashes(repo)
    assert entries, "the autostash entry is missing"
    shas = re.findall(r"\b[0-9a-f]{7,40}\b", result.reason)
    assert any(entry.startswith(sha) for entry in entries for sha in shas), (result.reason, entries)


def assert_skipped_untouched(repo: Path, reason: str) -> None:
    advance_base(repo)
    before = (head(repo), sh(["git", "rev-parse", "origin/main"], repo))
    result = freshen(repo)
    assert result.action == "skipped" and result.exit_code == 0, result
    assert result.reason.startswith(reason), result.reason
    assert (head(repo), sh(["git", "rev-parse", "origin/main"], repo)) == before, "fetched or rebased"


@case("T19 a rebase in progress is skipped without fetching")
def _t19a() -> None:
    repo = make_repo()
    git_path(repo, "rebase-merge").mkdir()
    assert_skipped_untouched(repo, "rebase or merge in progress")


@case("T19 a detached HEAD is skipped without fetching")
def _t19b() -> None:
    repo = make_repo()
    sh(["git", "checkout", "-q", "--detach"], repo)
    assert_skipped_untouched(repo, "detached HEAD")


def cli_result(repo: Path, *flags: str) -> Tuple[int, Any]:
    proc = cli(repo, *flags)
    assert proc.stdout.strip(), (proc.returncode, proc.stderr)
    data = json.loads(proc.stdout)
    assert set(data) == {"action", "reason", "base", "lease_branch", "lease_sha"}, data
    return proc.returncode, data


@case("T20 the CLI prints the five-key JSON object and exits 0 / 3 / 1 by action")
def _t20a() -> None:
    code, data = cli_result(make_repo())
    assert (code, data["action"]) == (0, "fresh"), (code, data)
    stale = make_repo(push=True)
    advance_base(stale)
    code, data = cli_result(stale)
    assert (code, data["action"]) == (3, "needs_human"), (code, data)
    code, data = cli_result(make_autostash_conflict())
    assert (code, data["action"]) == (1, "stop"), (code, data)


@case("T20 two flag words parse; the same flags as one argv word are a usage error")
def _t20b() -> None:
    repo = make_repo()
    code, data = cli_result(repo, "--rebase-pushed", "--interactive")
    assert (code, data["action"]) == (0, "fresh"), (code, data)
    proc = cli(repo, "--rebase-pushed --interactive")
    assert proc.returncode == 2, (proc.returncode, proc.stderr)


@case("T21 merge.fetch_base is aliased by _fetch_base, and patching the alias still takes effect")
def _t21() -> None:
    assert merge._fetch_base is merge.fetch_base
    repo = make_repo()
    assert merge._base_ancestor_fresh(repo) is True
    assert merge._behind_base(repo) is None
    with mock.patch("scripts.workflow.merge._fetch_base", return_value="patched failure"):
        assert merge._base_ancestor_fresh(repo) is False
        assert "patched failure" in str(merge._behind_base(repo))


def rebased_pushed_repo() -> Tuple[Path, str]:
    """A pushed branch rebased by freshen(rebase_pushed=True) and not yet pushed again."""
    repo = make_repo(push=True)
    advance_base(repo)
    original = remote_sha(repo)
    result = freshen(repo, rebase_pushed=True)
    assert result.action == "rebased", result
    return repo, original


@case("T25 a stranded lease is reported again until the remote is updated, then removed")
def _t25a() -> None:
    repo, original = rebased_pushed_repo()
    again = freshen(repo)
    assert again.action == "fresh" and again.exit_code == 0, again
    assert again.lease_branch == "feature" and again.lease_sha == original, again
    assert "rebase" in again.reason.lower(), again.reason
    sh(["git", "push", "-q", "--force-with-lease=feature:%s" % original, "origin",
        "%s:refs/heads/feature" % head(repo)], repo)
    after = freshen(repo)
    assert after.action == "fresh" and after.lease_sha is None, after
    assert not git_path(repo, LEASE_FILE).exists()


@case("T25 a base that advances again before the push keeps the original lease sha")
def _t25b() -> None:
    repo, original = rebased_pushed_repo()
    base = advance_base(repo, "moved-again.txt")
    before = head(repo)
    unflagged = freshen(repo)
    assert unflagged.action == "needs_human" and unflagged.exit_code == 3, unflagged
    assert unflagged.reason.startswith(STALE_PUSHED), unflagged.reason
    assert head(repo) == before
    flagged = freshen(repo, rebase_pushed=True)
    assert flagged.action == "rebased", flagged
    assert flagged.lease_branch == "feature" and flagged.lease_sha == original, flagged
    assert contains(repo, base)
    assert remote_sha(repo) == original


@case("T26 a fetch that moves origin/<base> after capture cannot strand the rebase (#921)")
def _t26() -> None:
    from scripts.workflow import freshen as freshen_mod
    repo = make_repo()
    commit(repo, "README.md", "ours\n")
    advance_base(repo, "README.md", "theirs\n")
    (repo / "f.txt").write_text("dirty\n")  # uncommitted work, so the rebase autostashes
    before, stash_before = head(repo), stashes(repo)
    real_run = freshen_mod.git.run_git_command
    moved: List[str] = []

    def racing_run(args: List[str], *a: Any, **kw: Any) -> str:
        out = real_run(args, *a, **kw)
        if args == ["rev-parse", "origin/main"] and not moved:
            # A concurrent session's fetch moves the shared remote-tracking ref right after capture.
            moved.append(advance_base(repo, "later.txt", "later\n"))
            sh(["git", "fetch", "-q", "origin", "main"], repo)
        return out

    with mock.patch.object(freshen_mod.git, "run_git_command", racing_run):
        result = freshen(repo)
    assert moved and sh(["git", "rev-parse", "origin/main"], repo) == moved[0], "the ref did not move"
    assert result.action == "skipped" and result.exit_code == 0, result
    assert result.reason.startswith("rebase failed and was aborted"), result.reason
    assert not rebase_in_progress(repo), "the worktree was left mid-rebase"
    assert head(repo) == before
    assert stashes(repo) == stash_before, "an autostash entry was left behind"
    assert (repo / "f.txt").read_text() == "dirty\n"


@case("T27 a base that moves between capture and rebase is rebased onto the captured sha, not the moved ref (#921)")
def _t27_race() -> None:
    # The captured base adds nothing to f.txt; the base that moves in the race adds a conflicting f.txt.
    # A rebase onto the moved ref conflicts and is aborted, so the success below proves the captured sha.
    repo = make_repo()
    advance_base(repo, "early.txt", "e\n")
    captured = advance_base(repo, "early2.txt", "e2\n")
    (repo / "f.txt").write_text("dirty\n")
    count = len(stashes(repo))
    real_run = subprocess.run
    fired = [0]
    moved: List[str] = []

    def race_run(args: Any, *a: Any, **kw: Any) -> Any:
        # Just before the autostash rebase, a concurrent fetch from another session moves origin/main.
        if not fired[0] and isinstance(args, (list, tuple)) and "rebase" in args and "--autostash" in args:
            fired[0] += 1
            moved.append(push_from_elsewhere(repo, "main", "f.txt", "theirs\n"))
            real_run(["git", "fetch", "-q", "origin"], cwd=str(repo), check=True)
        return real_run(args, *a, **kw)

    with mock.patch.object(subprocess, "run", race_run):
        result = freshen(repo)
    assert fired[0] == 1, "the autostash rebase never ran, so the race was not exercised"
    assert result.action == "rebased" and result.exit_code == 0, result
    assert not rebase_in_progress(repo), "the worktree is mid-rebase"
    assert contains(repo, captured), "the rebase did not land on the captured base"
    assert not contains(repo, moved[0]), "the rebase picked up the moved ref"
    assert len(stashes(repo)) == count, "an autostash entry was left behind"
    assert (repo / "f.txt").read_text() == "dirty\n", "dirty work was not restored"


h.summarize_and_exit()
