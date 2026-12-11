#!/usr/bin/env python3
"""
Review-fix tests for scripts/workflow/freshen.py (#610). Real temp git repos with a temp bare origin.
Run with: python3 tests/test_workflow_freshen_review.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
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
TMP = Path(temp_dir(prefix="freshen-review-")).resolve()
# Keep the real user's git config and state out of the test repos.
os.environ["HOME"] = str(TMP / "home")
(TMP / "home").mkdir()
for _var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "XDG_CONFIG_HOME"):
    os.environ.pop(_var, None)

from _test_harness import Harness  # noqa: E402

from scripts.workflow import git as wgit  # noqa: E402
from scripts.workflow.freshen import (  # noqa: E402
    freshen,
    lease_record_path,
    write_lease_record,
    _new_autostash_entries,
    _stash_snapshot,
)

h = Harness("workflow freshen review fixes (#610)")
_counter = [0]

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


def git_path(repo: Path, name: str) -> Path:
    path = Path(sh(["git", "rev-parse", "--git-path", name], repo))
    return path if path.is_absolute() else repo / path


def lease_on_disk(repo: Path) -> bool:
    return lease_record_path(repo).exists()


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


def assert_aborted_skip(r, repo: Path, before: str, label: str) -> None:
    assert r.action == "skipped", f"{label}: action={r.action} reason={r.reason}"
    assert r.exit_code == 0, f"{label}: exit_code={r.exit_code}"
    assert r.reason.startswith("rebase failed and was aborted"), f"{label}: reason={r.reason}"
    assert head(repo) == before, f"{label}: HEAD moved"
    assert r.lease_sha is None, f"{label}: lease_sha={r.lease_sha}"
    assert not lease_on_disk(repo), f"{label}: lease record left on disk"


@case("R1 a pre-rebase hook that refuses the rebase is skipped as aborted (r1-1/r1-3/r1-5/r1-9/r1-13/r1-28/r1-32)")
def _r1_hook() -> None:
    repo = make_repo()
    advance_base(repo)
    before = head(repo)
    hooks = git_path(repo, "hooks")
    hooks.mkdir(parents=True, exist_ok=True)
    hook = hooks / "pre-rebase"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    r = freshen(repo)
    assert_aborted_skip(r, repo, before, "hook")


@case("R2 an untracked file that collides with origin/<base> is skipped as aborted (r1-1/r1-3/r1-5/r1-13/r1-28)")
def _r2_untracked_collision() -> None:
    repo = make_repo()
    advance_base(repo, name="clash.txt", text="from origin\n")
    (repo / "clash.txt").write_text("local untracked\n")
    before = head(repo)
    r = freshen(repo)
    assert_aborted_skip(r, repo, before, "collision")


@case("R3 a lease record whose rebased_head is not an ancestor of HEAD survives a fetch failure with lease_sha None (r1-6)")
def _r3_offline_check() -> None:
    repo = make_repo()
    moved = advance_base(repo)  # not an ancestor of the feature HEAD
    write_lease_record(repo, "feature", moved, moved, "main")
    sh(["git", "remote", "set-url", "origin", str(TMP / "missing-origin.git")], repo)
    r = freshen(repo)
    assert r.action == "skipped", f"action={r.action} reason={r.reason}"
    assert r.reason.startswith("fetch failed"), f"reason={r.reason}"
    assert r.lease_sha is None and r.lease_branch is None, f"lease={r.lease_branch} {r.lease_sha}"
    assert lease_on_disk(repo), "record was deleted by a skip path"


@case("R4 a stacked skip keeps the known lease_sha after a rebase that was not pushed (r1-7)")
def _r4_stacked_keeps_lease() -> None:
    repo = make_repo(push=True)
    original = remote_sha(repo)
    advance_base(repo)
    r1 = freshen(repo, rebase_pushed=True)
    assert r1.action == "rebased", f"first run: {r1.action} {r1.reason}"
    advance_base(repo, name="m2.txt", text="m2\n")
    sh(["git", "branch", "other", "HEAD"], repo)  # makes feature look stacked on `other`
    r = freshen(repo)
    assert r.action == "skipped", f"action={r.action} reason={r.reason}"
    assert "use /stack-sync" in r.reason, f"reason={r.reason}"
    assert r.lease_sha == original, f"lease_sha={r.lease_sha} original={original}"


@case("R5 an unflagged stale pushed branch reports the recorded lease_sha (r1-18/r1-20, r0-6/r0-44/r0-74)")
def _r5_unflagged_lease_sha() -> None:
    repo = make_repo(push=True)
    original = remote_sha(repo)
    advance_base(repo)
    r1 = freshen(repo, rebase_pushed=True)
    assert r1.action == "rebased", f"first run: {r1.action} {r1.reason}"
    advance_base(repo, name="m2.txt", text="m2\n")
    before = head(repo)
    r = freshen(repo)
    assert r.action == "needs_human", f"action={r.action} reason={r.reason}"
    assert r.exit_code == 3, f"exit_code={r.exit_code}"
    assert r.lease_branch == "feature", f"lease_branch={r.lease_branch}"
    assert r.lease_sha == original, f"lease_sha={r.lease_sha} original={original}"
    assert head(repo) == before, "HEAD moved on needs_human"


@case("R6 a stack cache marking the branch stacked skips with use /stack-sync (r1-19a)")
def _r6_cache_stacked() -> None:
    repo = make_repo()
    advance_base(repo)
    cache_dir = repo / ".claude"
    cache_dir.mkdir(exist_ok=True)
    (cache_dir / "github-cache.json").write_text(
        json.dumps({"stack": {"isStacked": True, "parentBranch": "main"}})
    )
    before = head(repo)
    r = freshen(repo)
    assert r.action == "skipped", f"action={r.action} reason={r.reason}"
    assert "use /stack-sync" in r.reason, f"reason={r.reason}"
    assert head(repo) == before, "HEAD moved"


@case("R7 an unreadable stack cache fails closed with a skip (r1-19b)")
def _r7_cache_corrupt() -> None:
    repo = make_repo()
    advance_base(repo)
    cache_dir = repo / ".claude"
    cache_dir.mkdir(exist_ok=True)
    (cache_dir / "github-cache.json").write_text("{not json")
    before = head(repo)
    r = freshen(repo)
    assert r.action == "skipped", f"action={r.action} reason={r.reason}"
    assert r.reason.startswith("internal error: stack cache unreadable"), f"reason={r.reason}"
    assert head(repo) == before, "HEAD moved"


@case("R8 a rebase whose abort also fails is a stop with exit 1 (r1-19c)")
def _r8_abort_fails() -> None:
    repo = make_repo()
    advance_base(repo)
    orig = wgit.run_git_command
    abort_calls: List[List[str]] = []

    def fake(args, *a, **kw):  # type: ignore[no-untyped-def]
        if args[:1] == ["rebase"] and "--autostash" in args:
            marker = git_path(repo, "rebase-merge")
            marker.mkdir(parents=True, exist_ok=True)
            (marker / "orig-head").write_text(head(repo) + "\n")
            (marker / "onto").write_text(sh(["git", "rev-parse", "origin/main"], repo) + "\n")
            (marker / "head-name").write_text("refs/heads/feature\n")
            raise RuntimeError("simulated rebase failure")
        if args[:1] == ["rebase"] and "--abort" in args:
            abort_calls.append(list(args))
            raise RuntimeError("simulated abort failure")
        return orig(args, *a, **kw)

    with mock.patch.object(wgit, "run_git_command", side_effect=fake):
        r = freshen(repo)
    assert abort_calls, "freshen never attempted git rebase --abort"
    assert r.action == "stop", f"action={r.action} reason={r.reason}"
    assert r.exit_code == 1, f"exit_code={r.exit_code}"
    assert "could not be verified as aborted" in r.reason, f"abort failure not reported: {r.reason}"
    assert "simulated abort failure" in r.reason, f"the abort error was dropped: {r.reason}"


@case("R9 another worktree's autostash entry is not claimed as this run's (r1-14/r1-25/r1-30)")
def _r9_foreign_autostash() -> None:
    repo = make_repo()
    original_head = head(repo)
    (repo / "f.txt").write_text("changed\n")
    sh(["git", "stash", "push", "-m", "foreign autostash"], repo)
    stash_sha = sh(["git", "rev-parse", "stash@{0}"], repo)
    commit(repo, "g.txt", "g\n")  # HEAD moves on; the stash was made on original_head
    before: dict = {}
    assert stash_sha not in _new_autostash_entries(repo, before, head(repo)), "foreign entry claimed"
    assert stash_sha in _new_autostash_entries(repo, before, original_head), "positive control failed"
    assert stash_sha in _stash_snapshot(repo)


@case("R10 another process's rebase started after the re-check is never aborted (r1-13 race)")
def _r10_foreign_rebase_not_aborted() -> None:
    repo = make_repo()
    advance_base(repo)
    before = head(repo)
    onto = sh(["git", "rev-parse", "origin/main"], repo)
    orig = wgit.run_git_command
    aborts: List[List[str]] = []

    def fake(args, *a, **kw):  # type: ignore[no-untyped-def]
        if args[:1] == ["rebase"] and "--autostash" in args:
            # A foreign rebase from the same HEAD onto the same base appears first.
            marker = git_path(repo, "rebase-merge")
            marker.mkdir(parents=True, exist_ok=True)
            (marker / "orig-head").write_text(before + "\n")
            (marker / "onto").write_text(onto + "\n")
            (marker / "head-name").write_text("refs/heads/feature\n")
            raise RuntimeError("fatal: It seems that there is already a rebase-merge directory")
        if args[:1] == ["rebase"] and "--abort" in args:
            aborts.append(list(args))
        return orig(args, *a, **kw)

    with mock.patch.object(wgit, "run_git_command", side_effect=fake):
        r = freshen(repo)
    assert not aborts, f"rebase --abort was run on a foreign rebase: {aborts}"
    assert r.action == "skipped", f"action={r.action} reason={r.reason}"
    assert r.reason.startswith("rebase or merge in progress"), f"reason={r.reason}"
    assert git_path(repo, "rebase-merge").is_dir(), "foreign rebase marker was removed"


@case("R11 an amend after a freshen rebase keeps the lease record and names its lease_sha in a fresh result (direction: keep the record)")
def _r11_amend_keeps_record_fresh() -> None:
    repo = make_repo(push=True)
    original = remote_sha(repo)
    advance_base(repo)
    r1 = freshen(repo, rebase_pushed=True)
    assert r1.action == "rebased", f"first run: {r1.action} {r1.reason}"
    sh(["git", "commit", "-q", "--amend", "-m", "amended"], repo)
    r = freshen(repo)
    assert r.action == "fresh", f"action={r.action} reason={r.reason}"
    assert r.lease_sha is None, f"an amended branch must not reuse the lease: {r.lease_sha}"
    assert original in r.reason, f"recorded lease_sha not named: {r.reason}"
    assert lease_on_disk(repo), "lease record was deleted after an amend"


@case("R12 a rebased_head failure on a stale branch skips, keeps the record and names lease_sha (direction: report lease_sha)")
def _r12_amend_then_stale_skip() -> None:
    repo = make_repo(push=True)
    original = remote_sha(repo)
    advance_base(repo)
    r1 = freshen(repo, rebase_pushed=True)
    assert r1.action == "rebased", f"first run: {r1.action} {r1.reason}"
    sh(["git", "commit", "-q", "--amend", "-m", "amended"], repo)
    advance_base(repo, name="m2.txt", text="m2\n")
    before = head(repo)
    r = freshen(repo, rebase_pushed=True)
    assert r.action == "skipped", f"action={r.action} reason={r.reason}"
    assert r.reason.startswith("remote branch ahead of HEAD"), f"reason={r.reason}"
    assert original in r.reason, f"recorded lease_sha not named: {r.reason}"
    assert f"--force-with-lease=feature:{original}" in r.reason, f"no push hint: {r.reason}"
    assert r.lease_sha is None, f"lease_sha={r.lease_sha}"
    assert head(repo) == before, "HEAD moved on a skip"
    assert lease_on_disk(repo), "lease record was deleted when only rebased_head failed"


@case("R13 a lease record is still deleted once the remote has moved off lease_sha")
def _r13_remote_moved_deletes() -> None:
    repo = make_repo(push=True)
    advance_base(repo)
    r1 = freshen(repo, rebase_pushed=True)
    assert r1.action == "rebased", f"first run: {r1.action} {r1.reason}"
    sh(["git", "commit", "-q", "--amend", "-m", "amended"], repo)
    push_from_elsewhere(repo, "feature", "x.txt", "x\n")
    advance_base(repo, name="m3.txt", text="m3\n")
    r = freshen(repo, rebase_pushed=True)
    assert r.action == "skipped", f"action={r.action} reason={r.reason}"
    assert "lease record" not in r.reason, f"reason={r.reason}"
    assert not lease_on_disk(repo), "a record whose remote moved was kept"



def lease_cli(repo: Path, *extra: str) -> subprocess.CompletedProcess:
    root = Path(__file__).resolve().parent.parent
    env = dict(os.environ, PYTHONPATH=str(root))
    return subprocess.run(
        [sys.executable, "-m", "scripts.workflow.cli", "checks", "lease-record", "--worktree", str(repo), *extra],
        capture_output=True, text=True, env=env, cwd=str(repo),
    )


@case("R14 a lease written by the /shipit self-heal is found by a re-run's freshen, so a stop does not strand the branch")
def _r14_self_heal_lease_persists() -> None:
    repo = make_repo(push=True)
    original = remote_sha(repo)
    advance_base(repo)
    pre = lease_cli(repo, "--branch", "feature", "--lease-sha", original, "--base", "main")
    assert pre.returncode == 0, pre.stderr
    sh(["git", "fetch", "-q", "origin", "main"], repo)
    sh(["git", "rebase", "-q", "origin/main"], repo)
    post = lease_cli(repo, "--branch", "feature", "--lease-sha", original, "--rebased-head", head(repo), "--base", "main")
    assert post.returncode == 0, post.stderr
    record = json.loads(git_path(repo, "shipit-freshen-lease.json").read_text())
    assert record == {"branch": "feature", "lease_sha": original, "rebased_head": head(repo), "base": "main"}, record
    r = freshen(repo)
    assert r.action == "fresh", f"action={r.action} reason={r.reason}"
    assert r.lease_sha == original, f"the self-heal lease was not picked up: {r.lease_sha} ({r.reason})"


@case("R15 checks lease-record rejects a sha that is not 40 hex")
def _r15_lease_cli_rejects_bad_sha() -> None:
    repo = make_repo(push=True)
    bad = lease_cli(repo, "--branch", "feature", "--lease-sha", "HEAD", "--base", "main")
    assert bad.returncode == 2, f"rc={bad.returncode} {bad.stderr}"
    assert not lease_on_disk(repo), "a bad sha was written"


h.summarize_and_exit()
