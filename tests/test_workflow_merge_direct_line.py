#!/usr/bin/env python3
"""
Tests for the direct merge route (scripts/workflow/merge.py apply_merge) on the shared merge line:
the line is taken before the check runs, the check runs at gate priority, the head is pinned on the
squash merge, and the line is released on every exit. Real git repos with a temp bare origin; gh and the
check are mocked. Run with: python3 tests/test_workflow_merge_direct_line.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import fcntl
import json
import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Tuple
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="mline-direct-")).resolve()
# apply_merge keeps its per-worktree lock file under ~/.claude/state: never touch the real home.
os.environ["HOME"] = str(TMP / "home")
os.environ.pop("MERGE_QUEUE_CONFIG", None)
os.environ.pop("CLAUDE_MERGE_LINE_HELD", None)

from _test_harness import Harness  # noqa: E402

from scripts.workflow import check_queue, git, merge, merge_line  # noqa: E402
from scripts.workflow.merge import MergePlan, apply_merge, merge_lock_path  # noqa: E402
from scripts.workflow.mutations import check_mutation_allowed  # noqa: E402

h = Harness("workflow merge direct route on the merge line")
PR = 42
_counter = [0]


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_repo() -> Path:
    """A clone of a temp bare origin, on a pushed `feature` branch that adds f.txt to main."""
    _counter[0] += 1
    n = _counter[0]
    origin, clone = TMP / ("origin%d.git" % n), TMP / ("repo%d" % n)
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    for k, v in (("user.name", "t"), ("user.email", "t@example.invalid")):
        sh(["git", "config", k, v], clone)
    (clone / ".claude").mkdir()
    (clone / ".claude" / "project.yaml").write_text("commands:\n  check: make verify\n")
    (clone / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    sh(["git", "checkout", "-q", "-b", "feature"], clone)
    (clone / "f.txt").write_text("f\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "feature"], clone)
    sh(["git", "push", "-q", "-u", "origin", "feature"], clone)
    return clone


def plan_json(repo: Path) -> str:
    return json.dumps(MergePlan(pr_number=PR, head_ref="feature", target_worktree=str(repo)).to_dict())


def lock_is_held(path: Path) -> bool:
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def tickets(sd: Path) -> List[Path]:
    d = sd / "tickets"
    return sorted(p for p in d.iterdir() if p.is_file()) if d.is_dir() else []


def line_is_free(sd: Path) -> bool:
    return not lock_is_held(sd / "merge.lock") and tickets(sd) == []


def take_line(sd: Path) -> Tuple[int, int, int]:
    """Hold the line from this process through the low-level API (no env marker is set)."""
    (sd / "tickets").mkdir(parents=True, exist_ok=True)
    alloc = sd / "alloc.lock"
    ticket, tfd = merge_line.acquire_ticket(sd, alloc, 900, "other", "/tmp/other")
    mfd = merge_line.wait_turn(sd, alloc, sd / "merge.lock", ticket)
    return ticket, mfd, tfd


def drop_line(sd: Path, held: Tuple[int, int, int]) -> None:
    merge_line.release_ticket(sd, sd / "alloc.lock", held[0], held[1], held[2])


PASSED = {"status": "passed", "all_passed": True, "failed_at": None}
FAILED = {"status": "failed", "all_passed": False, "failed_at": "make verify"}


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


# -- T19 -------------------------------------------------------------------------------------------

@case("T19 a busy line makes apply_merge wait, then fail with 'merge line busy' and no check runs")
def _t19a() -> None:
    repo = make_repo()
    sd = merge_line.state_dir_for(repo)
    held = take_line(sd)
    real_hold = merge_line.hold

    def quick_hold(*args: Any, **kwargs: Any) -> Any:
        kwargs.pop("sleep", None)
        kwargs.pop("clock", None)
        kwargs.update(max_wait_secs=0.3, poll_secs=0.05)
        return real_hold(*args, **kwargs)

    try:
        with mock.patch.object(merge_line, "hold", quick_hold), \
                mock.patch("scripts.workflow.merge._run_merge_gate_checks", return_value=(True, True, None)) as gate, \
                mock.patch("scripts.workflow.git.run_gh_command") as gh:
            result, _err = apply_merge(plan_json(repo))
    finally:
        drop_line(sd, held)
    assert not result.success
    assert "merge line busy" in str(result.error).lower(), result.error
    assert gate.call_count == 0, "the check ran although the line was busy"
    assert gh.call_count == 0


@case("T19 a branch behind origin/<base> is refused with the behind-base message and no check runs")
def _t19b() -> None:
    repo = make_repo()
    other = TMP / "other-clone"
    sh(["git", "clone", "-q", str(sh(["git", "remote", "get-url", "origin"], repo)), str(other)], TMP)
    for k, v in (("user.name", "t"), ("user.email", "t@example.invalid")):
        sh(["git", "config", k, v], other)
    (other / "moved.txt").write_text("m\n")
    sh(["git", "add", "-A"], other)
    sh(["git", "commit", "-q", "-m", "base moved"], other)
    sh(["git", "push", "-q", "origin", "main"], other)
    sh(["git", "fetch", "-q", "origin"], repo)
    assert merge._behind_base(repo), "the seam does not see the branch as behind"
    with mock.patch("scripts.workflow.merge._run_merge_gate_checks", return_value=(True, True, None)) as gate, \
            mock.patch("scripts.workflow.git.run_gh_command") as gh:
        result, _err = apply_merge(plan_json(repo))
    assert not result.success
    assert "behind" in str(result.error).lower(), result.error
    assert gate.call_count == 0 and gh.call_count == 0
    assert line_is_free(merge_line.state_dir_for(repo))


def _refused_by_behind_base(repo: Path, fetch_err: Any, is_ancestor: Any) -> Tuple[Any, Any, Any]:
    """Run apply_merge with the fetch and ancestry seams patched; return (result, gate, gh) mocks."""
    with mock.patch("scripts.workflow.merge._fetch_base", return_value=fetch_err), \
            mock.patch("scripts.workflow.git.is_ancestor", **is_ancestor), \
            mock.patch("scripts.workflow.merge._run_merge_gate_checks", return_value=(True, True, None)) as gate, \
            mock.patch("scripts.workflow.git.run_gh_command") as gh:
        result, _err = apply_merge(plan_json(repo))
    return result, gate, gh


@case("T19c a failed base fetch is refused with the could-not-fetch message and no check runs")
def _t19c() -> None:
    repo = make_repo()
    result, gate, gh = _refused_by_behind_base(repo, "network down", {"return_value": True})
    assert not result.success
    assert "could not fetch origin/main" in str(result.error), result.error
    assert "behind" not in str(result.error).lower(), result.error
    assert gate.call_count == 0 and gh.call_count == 0
    assert line_is_free(merge_line.state_dir_for(repo))


@case("T19d an ancestry compare error is refused with the could-not-compare message and no check runs")
def _t19d() -> None:
    repo = make_repo()
    result, gate, gh = _refused_by_behind_base(repo, None, {"side_effect": RuntimeError("boom")})
    assert not result.success
    assert "could not compare HEAD with origin/main" in str(result.error), result.error
    assert "boom" in str(result.error), result.error
    assert gate.call_count == 0 and gh.call_count == 0
    assert line_is_free(merge_line.state_dir_for(repo))


@case("T19e a branch that is not based on origin/<base> is refused with the behind message and no check runs")
def _t19e() -> None:
    repo = make_repo()
    result, gate, gh = _refused_by_behind_base(repo, None, {"return_value": False})
    assert not result.success
    assert "branch is behind origin/main" in str(result.error), result.error
    assert "could not" not in str(result.error).lower(), result.error
    assert gate.call_count == 0 and gh.call_count == 0
    assert line_is_free(merge_line.state_dir_for(repo))


# -- T20 -------------------------------------------------------------------------------------------

@case("T20 happy path: one gate-priority check under the line, head-pinned squash merge, line freed")
def _t20() -> None:
    repo = make_repo()
    sd = merge_line.state_dir_for(repo)
    head = sh(["git", "rev-parse", "HEAD"], repo)
    seen: List[bool] = []

    def validate(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        seen.append(lock_is_held(sd / "merge.lock"))
        return PASSED

    with mock.patch("scripts.workflow.checks.validate", side_effect=validate) as val, \
            mock.patch("scripts.workflow.git.run_gh_command", return_value="") as gh:
        result, err = apply_merge(plan_json(repo))
    assert err is None and result.success, (result, err)
    assert val.call_count == 1, val.call_args_list
    assert val.call_args.kwargs.get("priority") == check_queue.PRIORITY_GATE, val.call_args
    assert seen == [True], "the check did not run under the line"
    assert gh.call_count == 1, gh.call_args_list
    assert list(gh.call_args.args[0]) == ["pr", "merge", "--squash", "--match-head-commit", head, str(PR)], \
        gh.call_args
    assert line_is_free(sd)


# -- T21 -------------------------------------------------------------------------------------------

@case("T21 an existing per-worktree merge lock file is refused before the line is taken")
def _t21() -> None:
    repo = make_repo()
    sd = merge_line.state_dir_for(repo)
    lock_file = merge_lock_path(str(repo))
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    lock_file.write_text("locked")
    try:
        with mock.patch("scripts.workflow.merge._run_merge_gate_checks", return_value=(True, True, None)), \
                mock.patch("scripts.workflow.git.run_gh_command") as gh, \
                mock.patch.object(merge, "_merge_line_turn", wraps=merge._merge_line_turn) as turn, \
                mock.patch.object(merge_line, "acquire_ticket", wraps=merge_line.acquire_ticket) as acquire:
            result, _err = apply_merge(plan_json(repo))
    finally:
        lock_file.unlink()
    assert not result.success and "lock" in str(result.error).lower(), result.error
    assert turn.call_count == 0, "the line was taken"
    assert acquire.call_count == 0, "a ticket was requested"
    assert tickets(sd) == []
    assert gh.call_count == 0


@case("T21 a failing check releases the line")
def _t21b() -> None:
    repo = make_repo()
    sd = merge_line.state_dir_for(repo)
    with mock.patch("scripts.workflow.checks.validate", return_value=FAILED), \
            mock.patch("scripts.workflow.git.run_gh_command") as gh:
        result, _err = apply_merge(plan_json(repo))
    assert not result.success
    assert gh.call_count == 0
    assert line_is_free(sd), "the line was left held after a failing check"


@case("T21 a failing merge releases the line")
def _t21c() -> None:
    repo = make_repo()
    sd = merge_line.state_dir_for(repo)
    with mock.patch("scripts.workflow.checks.validate", return_value=PASSED), \
            mock.patch("scripts.workflow.git.run_gh_command", side_effect=RuntimeError("gh exploded")), \
            mock.patch("scripts.workflow.merge._release_lock_if_still_open"):
        result, _err = apply_merge(plan_json(repo))
    assert not result.success and "gh pr merge failed" in str(result.error), result.error
    assert line_is_free(sd), "the line was left held after a failing merge"


# -- T22 -------------------------------------------------------------------------------------------

@case("T22 pr_merge_squash with a hex match_head_commit passes the mutation funnel")
def _t22a() -> None:
    sha = "ab12" * 10
    ok, why = check_mutation_allowed(["pr", "merge", "--squash", "--match-head-commit", sha, "5"])
    assert ok, why
    with mock.patch("scripts.workflow.git.run_gh_command", return_value="") as gh:
        done, err = git.pr_merge_squash(5, match_head_commit=sha)
    assert done is True and err is None, err
    assert list(gh.call_args.args[0]) == ["pr", "merge", "--squash", "--match-head-commit", sha, "5"]


@case("T22 a match_head_commit that is not hex is refused without calling gh")
def _t22b() -> None:
    for bad in ("not-a-sha", "--delete-branch", "zz" * 20, "ab12;rm"):
        with mock.patch("scripts.workflow.git.run_gh_command") as gh:
            done, err = git.pr_merge_squash(5, match_head_commit=bad)
        assert done is False and err is not None, (bad, done, err)
        assert gh.call_count == 0, bad


h.summarize_and_exit()
