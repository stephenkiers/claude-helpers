#!/usr/bin/env python3
"""Tests for FlowDir.create under concurrency: two starts of one issue must not make two flows."""

import _test_harness  # noqa: F401  (isolates direct runs)

import fcntl
import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Resolved: atomic_write_text writes to the real path, and macOS reaches the temp dir through a symlink.
from _tempdirs import temp_dir  # noqa: E402
_TMP = str(Path(temp_dir(prefix="flow3-race-test-")).resolve())
os.environ["FLOW3_HOME"] = _TMP

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import state, tickets  # noqa: E402

h = Harness("flow3 create race")
REPO = "repo-race"
ROOT = Path(_TMP) / "checkout"
TITLES = ("Title A", "Title B")


@contextmanager
def slow_slugify(secs: float = 0.3):
    """Widen the window between find and mkdir."""
    original = state.slugify

    def slow(*args, **kwargs):
        time.sleep(secs)
        return original(*args, **kwargs)

    with mock.patch.object(state, "slugify", slow):
        yield


def run_together(calls):
    """Run FlowDir.create(REPO, issue, title) for each (issue, title) at once. Returns results in order."""
    barrier = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def worker(index, issue, title):
        try:
            barrier.wait(timeout=5)
            results[index] = state.FlowDir.create(REPO, issue, title, ROOT)
        except BaseException as exc:  # reported through the results
            results[index] = exc

    threads = [threading.Thread(target=worker, args=(i, *call), daemon=True) for i, call in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(t.is_alive() for t in threads), "a create call hung"
    return results


def issue_dirs(issue: int):
    return [p for p in state.repo_dir(REPO).glob(f"{issue}-*") if p.is_dir()]


def race(issue: int):
    """Two starts of one issue with different titles. Asserts one winner; returns (winner, title, loser)."""
    results = run_together([(issue, title) for title in TITLES])
    winners = [(r, t) for r, t in zip(results, TITLES) if isinstance(r, state.FlowDir)]
    losers = [r for r in results if isinstance(r, FileExistsError)]
    assert len(winners) == 1 and len(losers) == 1, f"issue {issue}: {results!r}"
    dirs = issue_dirs(issue)
    assert dirs == [winners[0][0].path], f"issue {issue}: dirs {dirs}"
    assert (dirs[0] / "state.json").is_file(), f"issue {issue}: no state.json"
    return winners[0][0], winners[0][1], losers[0]


def assert_loser_message(message: str, winner, title: str) -> None:
    assert str(winner.path) in message, message
    assert repr(title) in message, message
    assert "resume" in message, message


def second_create_error(issue: int, title: str) -> str:
    try:
        state.FlowDir.create(REPO, issue, title, ROOT)
    except FileExistsError as exc:
        return str(exc)
    raise AssertionError("second create did not raise FileExistsError")


def t1_deterministic_race():
    with slow_slugify():
        race(101)


def t2_repeated_race():
    for i in range(20):
        if i % 2:
            race(200 + i)
        else:
            with slow_slugify():
                race(200 + i)


def t3_loser_message():
    first = state.FlowDir.create(REPO, 301, "Title A", ROOT)
    assert_loser_message(second_create_error(301, "Title B"), first, "Title A")

    with slow_slugify():
        winner, title, loser = race(302)
    assert_loser_message(str(loser), winner, title)
    other = TITLES[1] if title == TITLES[0] else TITLES[0]
    sequential = second_create_error(302, other)
    assert str(loser) == sequential, f"concurrent {loser!s} != sequential {sequential}"


def t4_one_registry_row():
    with slow_slugify():
        _, title, _ = race(401)
    rows = [row for row in tickets.load(REPO) if row["issue"] == 401]
    assert len(rows) == 1 and rows[0]["title"] == title, rows


def t5_different_issues_do_not_serialise():
    with slow_slugify(1.0):
        started = time.monotonic()
        results = run_together([(501, "Title A"), (502, "Title B")])
        elapsed = time.monotonic() - started
    assert all(isinstance(r, state.FlowDir) for r in results), results
    assert elapsed < 1.7, f"creates serialised: {elapsed:.2f}s"
    for issue, flow in zip((501, 502), results):
        assert (state.repo_dir(REPO) / f".create-{issue}.lock").is_file(), f"no create lock file for {issue}"
        found = state.FlowDir.find(REPO, issue)
        assert found is not None and found.path == flow.path, found
    listed = [f.path for f in state.FlowDir.all(REPO)]
    assert all(r.path in listed for r in results), listed
    assert all(p.is_dir() and not p.name.startswith(".create-") for p in listed), listed


def t6_held_lock_times_out():
    lock_path = state.repo_dir(REPO) / ".create-601.lock"
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with mock.patch.object(state, "CREATE_LOCK_WAIT_SECS", 0.2):
            result = run_together([(601, "Title A")])[0]
            assert isinstance(result, RuntimeError), repr(result)
            assert "another flow3 start for issue 601 is in progress" in str(result), str(result)
            assert issue_dirs(601) == [], issue_dirs(601)
            fcntl.flock(fd, fcntl.LOCK_UN)
            flow = state.FlowDir.create(REPO, 601, "Title A", ROOT)
        assert issue_dirs(601) == [flow.path], issue_dirs(601)
    finally:
        os.close(fd)


def t7_partial_create_is_cleaned_up():
    original = state.atomic_write_text
    failed = []

    def fail_once(*args, **kwargs):
        if not failed:
            failed.append(True)
            raise OSError("disk full")
        return original(*args, **kwargs)

    with mock.patch.object(state, "atomic_write_text", fail_once):
        try:
            state.FlowDir.create(REPO, 701, "X", ROOT)
            raised = False
        except OSError:
            raised = True
        assert raised, "create did not raise"
        assert issue_dirs(701) == [], f"left behind: {issue_dirs(701)}"
        result = run_together([(701, "X")])[0]
    assert isinstance(result, state.FlowDir), repr(result)
    assert (result.path / "state.json").is_file()


def skeleton(issue: int) -> Path:
    """A directory a killed start leaves behind: SUBDIRS only, no state.json."""
    path = state.repo_dir(REPO) / f"{issue}-title-a"
    path.mkdir(parents=True)
    for sub in state.SUBDIRS:
        (path / sub).mkdir()
    return path


def fingerprint(p: Path):
    """Nested snapshot of a path's contents; symlinks are compared by target, not followed."""
    if os.path.islink(p):
        return ("link", os.readlink(p))
    if os.path.isdir(p):
        return ("dir", tuple((n, fingerprint(p / n)) for n in sorted(os.listdir(p))))
    if os.path.isfile(p):
        return ("file", p.read_bytes())
    return ("missing",)


def t8_killed_start_skeleton_is_cleared():
    issue = 801
    path = skeleton(issue)
    temps = []
    # Capture the real temp name atomic_write_text picks, by stopping before the rename.
    with mock.patch.object(os, "replace", side_effect=lambda src, dst: temps.append(src)):
        state.atomic_write_text(path / "state.json", "{}\n")
    assert len(temps) == 1 and os.path.exists(temps[0]), temps
    temp = Path(temps[0])
    assert temp.parent == path and temp.name.startswith(".state.json.") and temp.name.endswith(".tmp"), temp

    flow = state.FlowDir.create(REPO, issue, "Title A", ROOT)
    assert flow.path == path, flow.path
    assert not temp.exists(), f"temp file survived: {temp}"
    assert (path / "state.json").is_file()
    assert issue_dirs(issue) == [path], issue_dirs(issue)


def t9_leftovers_are_refused_and_kept():
    outside = Path(_TMP) / "outside"
    outside.mkdir(exist_ok=True)
    state.repo_dir(REPO).mkdir(parents=True, exist_ok=True)

    def file_in_calls(issue):
        path = skeleton(issue)
        (path / "calls" / "001-x.txt").write_text("keep")
        return [path]

    def unknown_top_file(issue):
        path = skeleton(issue)
        (path / "notes.txt").write_text("keep")
        return [path]

    def symlink_entry(issue):
        path = skeleton(issue)
        (path / "link").symlink_to(outside)
        return [path]

    def symlinked_flow_path(issue):
        target = Path(_TMP) / f"target-{issue}"
        target.mkdir()
        (target / "keep.txt").write_text("keep")
        path = state.repo_dir(REPO) / f"{issue}-title-a"
        path.symlink_to(target)
        return [path, target]

    def regular_file_at_path(issue):
        path = state.repo_dir(REPO) / f"{issue}-title-a"
        path.write_text("keep")
        return [path]

    def mixed(issue):
        path = skeleton(issue)
        (path / "stray.txt").write_text("keep")
        (path / ".state.json.x.1.tmp").write_text("temp")
        return [path]

    cases = (
        ("file inside calls/", file_in_calls),
        ("unknown top-level file", unknown_top_file),
        ("symlink entry", symlink_entry),
        ("symlinked flow path", symlinked_flow_path),
        ("regular file at path", regular_file_at_path),
        ("mixed: valid subdir plus stray file", mixed),
    )
    for offset, (label, build) in enumerate(cases):
        issue = 810 + offset
        watch = build(issue)
        before = [fingerprint(p) for p in watch]
        try:
            state.FlowDir.create(REPO, issue, "Title A", ROOT)
        except FileExistsError as exc:
            message = str(exc)
        else:
            raise AssertionError(f"{label}: create succeeded over leftovers")
        assert "leftover flow directory" in message, f"{label}: {message}"
        after = [fingerprint(p) for p in watch]
        assert before == after, f"{label}: leftovers changed: {before!r} -> {after!r}"


def t10_skeleton_under_other_slug_is_cleared():
    issue = 820
    old = skeleton(issue)  # <issue>-title-a
    flow = state.FlowDir.create(REPO, issue, "Title B", ROOT)
    assert not old.exists() and not os.path.islink(old), f"old skeleton survived: {old}"
    assert flow.path.name.startswith(f"{issue}-title-b"), flow.path
    assert issue_dirs(issue) == [flow.path], issue_dirs(issue)
    assert (flow.path / "state.json").is_file()


def t11_non_skeleton_under_other_slug_is_kept():
    base = state.repo_dir(REPO)
    base.mkdir(parents=True, exist_ok=True)
    outside = Path(_TMP) / "outside-other-slug"
    outside.mkdir(exist_ok=True)

    def calls_file(issue):
        path = base / f"{issue}-title-a"
        (path / "calls").mkdir(parents=True)
        (path / "calls" / "001-x.txt").write_text("keep")
        return path

    def symlinked_dir(issue):
        target = Path(_TMP) / f"other-target-{issue}"
        target.mkdir()
        (target / "keep.txt").write_text("keep")
        path = base / f"{issue}-title-a"
        path.symlink_to(target)
        return path

    for offset, (label, build) in enumerate((("file inside calls/ under other slug", calls_file),
                                            ("symlinked dir under other slug", symlinked_dir))):
        issue = 830 + offset
        leftover = build(issue)
        before = fingerprint(leftover)
        flow = state.FlowDir.create(REPO, issue, "Title B", ROOT)
        assert flow.path.name.startswith(f"{issue}-title-b"), f"{label}: {flow.path}"
        after = fingerprint(leftover)
        assert before == after, f"{label}: leftover changed: {before!r} -> {after!r}"
        assert (flow.path / "state.json").is_file(), label


for name, test in (
    ("T1 concurrent starts with different titles make one flow", t1_deterministic_race),
    ("T2 repeated races always have one winner", t2_repeated_race),
    ("T3 loser message names the winner and how to resume", t3_loser_message),
    ("T4 one registry row after a race", t4_one_registry_row),
    ("T5 different issues create in parallel", t5_different_issues_do_not_serialise),
    ("T6 held create lock times out, then succeeds once released", t6_held_lock_times_out),
    ("T7 failed create leaves nothing and releases the lock", t7_partial_create_is_cleaned_up),
    ("T8 killed-start skeleton with a temp file is cleared and create succeeds", t8_killed_start_skeleton_is_cleared),
    ("T9 leftovers that are not a killed-start skeleton are refused and kept", t9_leftovers_are_refused_and_kept),
    ("T10 killed-start skeleton under another slug is cleared on a retry with a new title", t10_skeleton_under_other_slug_is_cleared),
    ("T11 non-skeleton leftovers under another slug are kept and do not block the start", t11_non_skeleton_under_other_slug_is_kept),
):
    try:
        test()
        h.test_result(name, True)
    except Exception as exc:
        h.test_result(name, False, f"{type(exc).__name__}: {exc}")

h.summarize_and_exit()
