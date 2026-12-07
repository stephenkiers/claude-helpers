#!/usr/bin/env python3
"""Tests for FlowDir.create under concurrency: two starts of one issue must not make two flows."""

import fcntl
import os
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
_TMP = tempfile.mkdtemp(prefix="flow3-race-test-")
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
        with mock.patch.object(state, "CREATE_LOCK_WAIT_SECS", 0.2, create=True):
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


for name, test in (
    ("T1 concurrent starts with different titles make one flow", t1_deterministic_race),
    ("T2 repeated races always have one winner", t2_repeated_race),
    ("T3 loser message names the winner and how to resume", t3_loser_message),
    ("T4 one registry row after a race", t4_one_registry_row),
    ("T5 different issues create in parallel", t5_different_issues_do_not_serialise),
    ("T6 held create lock times out, then succeeds once released", t6_held_lock_times_out),
    ("T7 failed create leaves nothing and releases the lock", t7_partial_create_is_cleaned_up),
):
    try:
        test()
        h.test_result(name, True)
    except Exception as exc:
        h.test_result(name, False, f"{type(exc).__name__}: {exc}")

h.summarize_and_exit()
