#!/usr/bin/env python3
"""Unit tests for scripts/flow3/ticket_metrics.py: the active/waiting/idle split, line counts and row rendering."""

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.flow3 import engine, paths, ticket_metrics  # noqa: E402
from scripts.flow3.ticket_metrics import TicketRow  # noqa: E402

h = _test_harness.Harness("flow3 ticket metrics")

BASE = datetime(2026, 1, 10, 0, 0, 0, tzinfo=timezone.utc)


def at(secs: float) -> str:
    return (BASE + timedelta(seconds=secs)).isoformat()


def e(t: float, kind: str, /, **fields: Any) -> Dict[str, Any]:
    return {"ts": at(t), "kind": kind, **fields}


def close_to(got: Any, want: float) -> bool:
    return got is not None and abs(got - want) < 1.0


def counts(a: int) -> Dict[str, int]:
    return {"code_added": a, "code_removed": 0, "test_added": 0, "test_removed": 0, "binary_files": 0}


# One resume-bookkeeping predicate, shared by the engine and the time split.
h.test_result("engine and ticket_metrics use the same resume_bookkeeping function",
              engine.resume_bookkeeping is ticket_metrics.resume_bookkeeping)

# r0-3 / r0-11 / r0-13 / r0-22 / r0-24: a refused resume between the death and the successful resume.
refused = ticket_metrics.flow_times([
    e(0, "transition", status="running"),
    e(100, "stage_start", stage="implement"),
    e(200, "driver_start"),
    e(200, "error", stage=engine.REFUSED_STAGE, reason="dirty tree"),
    e(300, "driver_start"),
    e(300, "driver_died", stage="implement", last_event="stage_start", last_ts=at(100)),
])
h.test_result("refused resume after a dead driver: active is up to the last real event, the rest idle",
              close_to(refused.active_secs, 100) and close_to(refused.idle_secs, 200)
              and close_to(refused.person_wait_secs, 0),
              str(refused))

# A commit that failed after a dead driver is bookkeeping too.
failed_commit = ticket_metrics.flow_times([
    e(0, "transition", status="running"),
    e(100, "stage_start", stage="merge"),
    e(200, "driver_start"),
    e(200, "error", stage=engine.COMMIT_FAILED_STAGE, reason="git"),
    e(300, "driver_start"),
    e(300, "driver_died", stage="merge", last_event="stage_start", last_ts=at(100)),
])
h.test_result("failed --commit after a dead driver: the gap is idle",
              close_to(failed_commit.active_secs, 100) and close_to(failed_commit.idle_secs, 200),
              str(failed_commit))

# r0-16 / r0-22: two driver_start rows in a row after a crashed resume.
doubled = ticket_metrics.flow_times([
    e(0, "transition", status="running"),
    e(100, "stage_start", stage="implement"),
    e(200, "driver_start"),
    e(300, "driver_start"),
    e(300, "driver_died", stage="implement", last_event="stage_start", last_ts=at(100)),
])
h.test_result("two driver_start rows from a crashed resume: the gap starts at the last real event",
              close_to(doubled.active_secs, 100) and close_to(doubled.idle_secs, 200), str(doubled))

# r0-4 / r0-6 / r0-12 / r0-21 / r0-25 / r0-26 / r0-33 / r0-35: a dead running flow closed by hand.
by_hand = ticket_metrics.flow_times([
    e(0, "transition", status="running"),
    e(60, "call", role="r", cost_usd=0.1),
    e(172800, "merged_elsewhere", previous_status="running", previous_stage="merge"),
])
h.test_result("merged-elsewhere on a dead running flow: the 48 h after the last event is idle, not active",
              close_to(by_hand.active_secs, 60) and close_to(by_hand.idle_secs, 172800 - 60)
              and close_to(by_hand.person_wait_secs, 0), str(by_hand))

# r0-9: two overlapping rate-limit waits inside one running span count their union as idle.
limited = ticket_metrics.flow_times([
    e(0, "transition", status="running"),
    e(100, "heal", cls="limit", action="waiting then retrying the same call", wait_secs=100),
    e(150, "heal", cls="limit", action="waiting then retrying the same call", wait_secs=100),
    e(1000, "finish", stage="done"),
])
h.test_result("two overlapping limit waits: idle is their union (150 s), active the rest",
              close_to(limited.idle_secs, 150) and close_to(limited.active_secs, 850), str(limited))

# r1-10: a limit wait cut short by a limit stop is clipped at the stop (the `min(e, end)` clip in _union_secs).
cut_by_stop = ticket_metrics.flow_times([
    e(0, "transition", status="running"),
    e(100, "heal", cls="limit", action="waiting then retrying the same call", wait_secs=1000),
    e(200, "stop", cls="limit", reason="usage limit"),
    e(500, "transition", status="running"),
    e(1000, "finish", stage="done"),
])
h.test_result("a limit stop inside a 1000 s wait: the sleep is counted once, the stop's idle is not double counted",
              close_to(cut_by_stop.active_secs, 600) and close_to(cut_by_stop.idle_secs, 400)
              and cut_by_stop.active_secs is not None and cut_by_stop.active_secs >= 0, str(cut_by_stop))

# r1-10: a driver dies during a 1000 s limit sleep; the dead gap starts at its last real event (200 s).
cut_by_death = ticket_metrics.flow_times([
    e(0, "transition", status="running"),
    e(100, "heal", cls="limit", action="waiting then retrying the same call", wait_secs=1000),
    e(200, "stage_start", stage="implement"),
    e(300, "driver_start"),
    e(300, "driver_died", stage="implement", last_event="stage_start", last_ts=at(200)),
    e(1000, "finish", stage="done"),
])
h.test_result("a driver that dies during a limit sleep: active 800 s, idle 200 s",
              close_to(cut_by_death.active_secs, 800) and close_to(cut_by_death.idle_secs, 200)
              and close_to(cut_by_death.person_wait_secs, 0), str(cut_by_death))

# r1-18 / r1-27: a call that starts under a shared back-off writes limit_wait before it sleeps; that sleep is idle.
shared_backoff = ticket_metrics.flow_times([
    e(0, "transition", status="running"),
    e(100, "limit_wait", secs=300, role="r"),
    e(400, "finish", stage="done"),
])
h.test_result("a limit_wait under a shared back-off: 300 s idle, the rest active",
              close_to(shared_backoff.idle_secs, 300) and close_to(shared_backoff.active_secs, 100), str(shared_backoff))

# r1-18 / r1-23: a sibling call of the same flow still working during a limit sleep keeps that time active.
sibling = ticket_metrics.flow_times([
    e(0, "transition", status="running"),
    e(100, "heal", cls="limit", action="waiting then retrying the same call", wait_secs=300),
    e(300, "call", role="r", cost_usd=0.1, duration_ms=150000),
    e(1000, "finish", stage="done"),
])
h.test_result("a sibling call running during a limit sleep: idle is only the part no call covers (150 s)",
              close_to(sibling.idle_secs, 150) and close_to(sibling.active_secs, 850), str(sibling))

# r0-29 / r0-41: a later successful ship supersedes an earlier merge record.
picked, at_kind = ticket_metrics._lines_of([
    {"kind": "changed_lines", "at": "merge", **counts(1)},
    {"kind": "changed_lines", "at": "ship", **counts(2)},
    {"kind": "merged_elsewhere"},
], None)
h.test_result("merge(ok, H1) then ship(ok, H2): the row shows H2 counts with lines_at ship",
              picked == counts(2) and at_kind == "ship", "%r %r" % (picked, at_kind))

# Sleep during a call is idle, not active; two calls that slept through one nap count it once.
napped = ticket_metrics.flow_times([
    e(0, "transition", status="running"),
    e(950, "call", duration_ms=40000, slept_ms=900000),
    e(951, "call", duration_ms=40000, slept_ms=900000),
    e(1000, "finish"),
])
h.test_result("sleep moves from active to idle once",
              close_to(napped.active_secs, 99.0) and close_to(napped.idle_secs, 901.0), str(napped))

# r0-15: the code/test split uses flow3's test-path rule, for any language.
saved_git = ticket_metrics.gitops.git
ticket_metrics.gitops.git = lambda args, repo, **kw: "3\t1\tsrc/foo.test.ts\n2\t0\tpkg/x_test.go\n5\t0\tsrc/main.ts\n"
try:
    split = ticket_metrics.changed_lines(ROOT, "base", "head")
finally:
    ticket_metrics.gitops.git = saved_git
h.test_result("changed_lines counts src/foo.test.ts and pkg/x_test.go as test lines",
              split["test_added"] == 5 and split["test_removed"] == 1 and split["code_added"] == 5
              and split["code_removed"] == 0, str(split))
h.test_result("paths.is_test_path names tests in any language, and counts helpers in test dirs as test lines",
              paths.is_test_path("src/foo.test.ts") and paths.is_test_path("pkg/x_test.go")
              and paths.is_test_path("spec/a_spec.rb") and not paths.is_test_path("src/main.ts")
              and paths.is_test_path("tests/helpers.py"))

# r0-8: control characters in a title cannot reach the table.
row = TicketRow(repo="r", issue=1, title="bad\x1b[31m title\rwith\nbreaks" + "x" * 60, finished=None, attempts=1,
                lines=None, lines_at=None, review_lines=None, light=None, cost_usd=None, plan_cost_usd=None,
                unpriced_calls=0, active_secs=None, person_wait_secs=None, idle_secs=None, check_secs=None,
                queue_wait_secs=None, check_unmeasured=0, merged_elsewhere=False, code_head=None, unreadable=None)
cells: List[str] = ticket_metrics._cells(row)
title_cell = cells[-1]
h.test_result("a title with ESC, CR and newline prints as one printable line, at most 40 characters",
              all(c.isprintable() for c in title_cell) and len(title_cell) <= 40 and "\x1b" not in title_cell,
              repr(title_cell))

# numstat rename and binary rows: classification uses the new path; a binary row counts no lines.
numstat_table = [
    # (label, numstat line, expected nonzero counts)
    ("plain code row", "3\t1\tsrc/a.py", {"code_added": 3, "code_removed": 1}),
    ("whole-path rename into tests", "2\t0\tsrc/old.py => tests/test_new.py", {"test_added": 2}),
    ("whole-path rename out of tests", "2\t1\ttests/test_old.py => src/new.py", {"code_added": 2, "code_removed": 1}),
    ("brace rename into tests", "4\t0\t{src => tests}/test_x.py", {"test_added": 4}),
    ("brace rename out of tests", "4\t2\t{tests => src}/helper.py", {"code_added": 4, "code_removed": 2}),
    ("brace rename with an empty side", "1\t0\tpkg/{ => tests}/test_y.py", {"test_added": 1}),
    ("binary row", "-\t-\ttests/fixture.bin", {"binary_files": 1}),
    ("binary rename", "-\t-\t{a => tests}/img.png", {"binary_files": 1}),
]
for label, line, nonzero in numstat_table:
    want = {"code_added": 0, "code_removed": 0, "test_added": 0, "test_removed": 0, "binary_files": 0, **nonzero}
    got = ticket_metrics.numstat_counts(line)
    h.test_result("numstat: %s" % label, got == want, "%r -> %r" % (line, got))

# light / non-light median lines under the table: unknowns skipped, n= is the group size, light=None in neither group.
def costs_row(issue: int, light: Any, cost: Any, plan: Any, active: Any, lines: Any) -> TicketRow:
    return TicketRow(repo="r", issue=issue, title="t", finished="2026-01-10", attempts=1,
                     lines=None if lines is None else {**counts(lines)}, lines_at=None, review_lines=None,
                     light=light, cost_usd=cost, plan_cost_usd=plan, unpriced_calls=0, active_secs=active,
                     person_wait_secs=None, idle_secs=None, check_secs=None, queue_wait_secs=None,
                     check_unmeasured=0, merged_elsewhere=False, code_head=None, unreadable=None)


split_text = ticket_metrics.render([
    costs_row(1, True, 1.0, 0.5, 3600, 10),
    costs_row(2, True, 3.0, None, 7200, 30),
    costs_row(3, True, None, 0.7, None, None),
    costs_row(4, False, 10.0, 2.0, 36000, 200),
    costs_row(5, None, 99.0, 99.0, 360000, 9999),
])
split_lines = split_text.splitlines()
h.test_result("ticket-costs prints a light median line with unknowns skipped and n= the light rows",
              "light medians (n=3): spend$ 2.00  plan$ 0.60  active_h 1.5  lines 20" in split_lines, split_text)
h.test_result("ticket-costs prints a non-light median line; a row with unknown light is in neither group",
              "non-light medians (n=1): spend$ 10.00  plan$ 2.00  active_h 10.0  lines 200" in split_lines, split_text)
h.test_result("an empty group prints n=0 and dashes",
              "non-light medians (n=0): spend$ -  plan$ -  active_h -  lines -"
              in ticket_metrics.render([costs_row(1, True, 1.0, None, None, None)]).splitlines())

h.summarize_and_exit()
