#!/usr/bin/env python3
"""
Tests for the read-only merge-line position (#610): line_position and format_position in
scripts/workflow/merge_line.py. Real flocks on hand-built ticket files, no network.

Run with: python3 tests/test_610_line_position.py
"""
import fcntl
import json
import os
import shutil
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Callable, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

from scripts.workflow import merge_line  # noqa: E402

h = Harness("merge line position")

OUR_PR = 42
NOT_IN_LINE = "merge line: not in line yet"

_held: List[int] = []  # fds whose flock keeps a ticket live
_dirs: List[Path] = []


def new_state_dir(with_tickets: bool = True) -> Path:
    sd = Path(temp_dir(prefix="mlpos-")).resolve()
    _dirs.append(sd)
    if with_tickets:
        (sd / "tickets").mkdir()
    return sd


def ticket(sd: Path, num: int, pr: int = 0, *, live: bool = True, kind: str = "queue",
           branch: Optional[str] = None, raw: Optional[str] = None) -> Path:
    """Write tickets/<num> as acquire_ticket does; a live ticket keeps an exclusive flock."""
    path = sd / "tickets" / f"{num:012d}"
    data = {"pr": pr, "branch": branch or f"b{num}", "worktree": f"/tmp/w{num}",
            "enqueued_at": time.time(), "kind": kind}
    path.write_text(json.dumps(data) if raw is None else raw)
    if live:
        fd = os.open(str(path), os.O_RDONLY | os.O_CLOEXEC)
        fcntl.flock(fd, fcntl.LOCK_EX)
        _held.append(fd)
    return path


def listing(sd: Path) -> List[str]:
    return sorted(p.name for p in (sd / "tickets").iterdir())


def position(sd: Path) -> Any:
    return merge_line.line_position(sd, OUR_PR)


def render(sd: Path) -> str:
    return merge_line.format_position(position(sd))


def assert_not_in_line(sd: Path) -> None:
    pos = position(sd)
    assert pos.state == "not_in_line", pos
    text = merge_line.format_position(pos)
    assert text == NOT_IN_LINE, text
    assert "0 ahead" not in text, text


# -- T1 --------------------------------------------------------------------------------------------

def t1_waiting_behind_two() -> None:
    sd = new_state_dir()
    # PR numbers run opposite to ticket numbers, so ordering must follow the ticket.
    ticket(sd, 1, pr=90)
    ticket(sd, 2, pr=80)
    ticket(sd, 3, pr=OUR_PR)
    ticket(sd, 4, pr=10)  # behind us, not counted
    pos = position(sd)
    assert pos.state == "waiting", pos
    assert pos.ticket == 3, pos
    assert pos.ahead == 2, pos
    assert [t["pr"] for t in pos.ahead_tickets] == [90, 80], pos
    text = merge_line.format_position(pos)
    assert text == "merge line: waiting, 2 ahead (next: PR #90)", text


# -- T2 --------------------------------------------------------------------------------------------

def t2_dead_ticket_ignored_and_nothing_touched() -> None:
    sd = new_state_dir()
    dead = ticket(sd, 1, pr=7, live=False)
    ticket(sd, 2, pr=8)
    ticket(sd, 3, pr=OUR_PR)
    before = listing(sd)
    pos = position(sd)
    assert pos.state == "waiting", pos
    assert pos.ahead == 1, pos
    assert [t["pr"] for t in pos.ahead_tickets] == [8], pos
    assert dead.exists(), "dead ticket was removed"
    assert listing(sd) == before, listing(sd)
    assert not (sd / "alloc.lock").exists(), "alloc.lock was created"


# -- T3 --------------------------------------------------------------------------------------------

def t3_no_ticket_for_pr() -> None:
    sd = new_state_dir()
    ticket(sd, 1, pr=7)
    assert_not_in_line(sd)


def t3_dead_ticket_for_pr() -> None:
    sd = new_state_dir()
    dead = ticket(sd, 1, pr=OUR_PR, live=False)
    assert_not_in_line(sd)
    assert dead.exists(), "dead ticket was removed"


def t3_missing_tickets_dir() -> None:
    sd = new_state_dir(with_tickets=False)
    assert_not_in_line(sd)
    assert not (sd / "tickets").exists(), "tickets/ was created"


def t3_missing_state_dir() -> None:
    sd = new_state_dir(with_tickets=False) / "absent"
    assert_not_in_line(sd)
    assert not sd.exists(), "state dir was created"


# -- T4 --------------------------------------------------------------------------------------------

def t4_first_in_line() -> None:
    sd = new_state_dir()
    ticket(sd, 1, pr=7, live=False)
    ticket(sd, 2, pr=OUR_PR)
    ticket(sd, 3, pr=8)
    pos = position(sd)
    assert pos.state == "first", pos
    assert pos.ahead == 0, pos
    text = merge_line.format_position(pos)
    assert text == "merge line: first in line", text


# -- T5 --------------------------------------------------------------------------------------------

def _assert_label(label: str, **ahead: Any) -> None:
    sd = new_state_dir()
    ticket(sd, 1, **ahead)
    ticket(sd, 2, pr=OUR_PR)
    text = render(sd)
    assert text == f"merge line: waiting, 1 ahead (next: {label})", text
    assert "PR #0" not in text and "PR #None" not in text, text


def t5_direct_label() -> None:
    _assert_label("direct feature-x", pr=0, kind="direct", branch="feature-x")


def t5_flow3_label() -> None:
    _assert_label("flow3 feature-y", pr=0, kind="flow3", branch="feature-y")


def t5_unreadable_json_label() -> None:
    _assert_label("queue ?", raw="{not json")


TESTS: List[Callable[[], None]] = [
    t1_waiting_behind_two,
    t2_dead_ticket_ignored_and_nothing_touched,
    t3_no_ticket_for_pr,
    t3_dead_ticket_for_pr,
    t3_missing_tickets_dir,
    t3_missing_state_dir,
    t4_first_in_line,
    t5_direct_label,
    t5_flow3_label,
    t5_unreadable_json_label,
]

for test in TESTS:
    try:
        test()
    except Exception:
        h.test_result(test.__name__, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
    else:
        h.test_result(test.__name__, True)
    finally:
        while _held:
            os.close(_held.pop())

for d in _dirs:
    shutil.rmtree(d, ignore_errors=True)

h.summarize_and_exit()
