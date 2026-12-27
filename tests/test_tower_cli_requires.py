#!/usr/bin/env python3
"""Spec tests for `tower requires N --repo R --on A,B | --none` (queues a set_requires command).

No gh and no network: addplan.provider_for is replaced by a fake. Nothing is launched.
"""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import io
import os
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-cli-requires-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_GH_BIN"] = "/usr/bin/false"  # no test may reach a real gh
for _d in ("flow3", "tower", "userhome"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402
from scripts.tower import addplan, cli, commands  # noqa: E402

h = Harness("Tower requires CLI")


def check(cond: object, msg: object = "") -> None:
    if not cond:
        raise AssertionError(str(msg))


def scenario(fn):
    try:
        fn()
    except BaseException:
        h.test_result(fn.__name__, False, traceback.format_exc())
    else:
        h.test_result(fn.__name__, True)
    return fn


class Fake:
    """Fake provider: get_issue raises for numbers not in ``known``, returns None for numbers in ``none``,
    and records every lookup."""

    def __init__(self, known=(), none=()) -> None:
        self.known = set(known)
        self.none = set(none)
        self.calls = []

    def get_issue(self, number):
        self.calls.append(number)
        if number in self.none:
            return None
        if number not in self.known:
            raise RuntimeError(f"issue #{number} not found")
        return SimpleNamespace(number=number, title=f"t{number}", body="", state="open")


def run(argv, provider=None):
    out, err = io.StringIO(), io.StringIO()
    old = addplan.provider_for
    addplan.provider_for = lambda _repo: provider
    try:
        rc = cli.main(argv, stdout=out, stderr=err)
    finally:
        addplan.provider_for = old
    return rc, out.getvalue(), err.getvalue()


def queued(repo, number=12, **kw):
    tickets.add(repo, number, f"Ticket {number}", **kw)


def pending_sets(repo):
    return [c for c in commands.pending(repo) if c["kind"] == "set_requires"]


@scenario
def test_t8_queues_with_warning_and_summary_line():
    repo = "t8a.repo"
    queued(repo)
    rc, out, err = run(["requires", "12", "--repo", repo, "--on", "10,11"])
    check(rc == 0, (rc, out, err))
    check("warning" in (out + err).lower(), out + err)
    check("#12 requires: (none) -> #10, #11" in out, out)
    cmds = pending_sets(repo)
    check(len(cmds) == 1, cmds)
    check(cmds[0]["payload"]["issue"] == 12 and cmds[0]["payload"]["requires"] == [10, 11], cmds)


@scenario
def test_t8_none_queues_empty_requires():
    repo = "t8b.repo"
    queued(repo, requires=[10])
    rc, out, err = run(["requires", "12", "--repo", repo, "--none"])
    check(rc == 0, (rc, out, err))
    check("#12 requires: #10 -> (none)" in out, out)
    cmds = pending_sets(repo)
    check(len(cmds) == 1 and cmds[0]["payload"]["requires"] == [], cmds)


@scenario
def test_t8_refusals_queue_nothing():
    repo = "t8c.repo"
    queued(repo)
    queued(repo, 13)
    queued(repo, 14, requires=[12])
    tickets.add(repo, 15, "Launched")
    tickets.set_state(repo, 15, "launched")
    cases = {
        "on and none": ["requires", "12", "--repo", repo, "--on", "10", "--none"],
        "neither": ["requires", "12", "--repo", repo],
        "no repo": ["requires", "12", "--on", "10"],
        "launched": ["requires", "15", "--repo", repo, "--on", "10"],
        "cycle": ["requires", "12", "--repo", repo, "--on", "14"],
    }
    for name, argv in cases.items():
        rc, out, err = run(argv)
        check(rc != 0, (name, rc, out, err))
    check(pending_sets(repo) == [], pending_sets(repo))


@scenario
def test_t9_unknown_new_number_refused_and_named():
    repo = "t9a.repo"
    queued(repo)
    rc, out, err = run(["requires", "12", "--repo", repo, "--on", "99"], Fake(known=[10]))
    check(rc != 0, (rc, out, err))
    check("#99" in out + err or "99" in out + err, out + err)
    check(pending_sets(repo) == [], pending_sets(repo))


@scenario
def test_t9_known_number_queues():
    repo = "t9b.repo"
    queued(repo)
    rc, out, err = run(["requires", "12", "--repo", repo, "--on", "10"], Fake(known=[10]))
    check(rc == 0, (rc, out, err))
    cmds = pending_sets(repo)
    check(len(cmds) == 1 and cmds[0]["payload"]["requires"] == [10], cmds)


@scenario
def test_t9_existing_requirement_not_looked_up_again():
    repo = "t9c.repo"
    queued(repo, requires=[10])
    prov = Fake(known=[11])  # #10 would raise if looked up
    rc, out, err = run(["requires", "12", "--repo", repo, "--on", "10,11"], prov)
    check(rc == 0, (rc, out, err))
    check(prov.calls == [11], prov.calls)


@scenario
def test_t8_more_refusals_queue_nothing():
    repo = "t8d.repo"
    queued(repo)
    queued(repo, 16)
    tickets.set_state(repo, 16, "done")
    cases = {
        "done ticket": (["requires", "16", "--repo", repo, "--on", "10"], None),
        "no row": (["requires", "99", "--repo", repo, "--on", "10"], None),
        "provider returns None": (["requires", "12", "--repo", repo, "--on", "17"], Fake(known=[10], none=[17])),
    }
    for name, (argv, prov) in cases.items():
        rc, out, err = run(argv, prov)
        check(rc != 0, (name, rc, out, err))
    check(pending_sets(repo) == [], pending_sets(repo))


@scenario
def test_t8_duplicate_numbers_listed_once_and_queued_once():
    repo = "t8e.repo"
    queued(repo)
    prov = Fake(known=[5])
    rc, out, err = run(["requires", "12", "--repo", repo, "--on", "5,5"], prov)
    check(rc == 0, (rc, out, err))
    check("#12 requires: (none) -> #5\n" in out and "-> #5, #5" not in out, out)
    check(prov.calls == [5], prov.calls)
    cmds = pending_sets(repo)
    check(len(cmds) == 1 and cmds[0]["payload"]["requires"] == [5], cmds)


@scenario
def test_t8_second_edit_shows_the_first_pending_edit_as_old():
    repo = "t8f.repo"
    queued(repo)
    rc, out, err = run(["requires", "12", "--repo", repo, "--on", "10"], Fake(known=[10, 11]))
    check(rc == 0, (rc, out, err))
    rc, out, err = run(["requires", "12", "--repo", repo, "--on", "11"], Fake(known=[10, 11]))
    check(rc == 0, (rc, out, err))
    check("#12 requires: #10 -> #11" in out, out)


@scenario
def test_t8_opposite_edits_second_refused_while_first_pending():
    repo = "t8g.repo"
    queued(repo, 1)
    queued(repo, 2)
    rc, out, err = run(["requires", "1", "--repo", repo, "--on", "2"], Fake(known=[2]))
    check(rc == 0, (rc, out, err))
    rc, out, err = run(["requires", "2", "--repo", repo, "--on", "1"], Fake(known=[1]))
    check(rc != 0 and "dependency cycle" in err, (rc, out, err))
    check(len(pending_sets(repo)) == 1, pending_sets(repo))


@scenario
def test_t8_output_says_queued_and_ends_with_command_id():
    repo = "t8h.repo"
    queued(repo)
    rc, out, err = run(["requires", "12", "--repo", repo, "--none"])
    check(rc == 0, (rc, out, err))
    lines = out.splitlines()
    check(any("queued; applied at the next orchestrator tick" in ln for ln in lines), out)
    check(lines[-1] in [c["id"] for c in pending_sets(repo)], (lines, pending_sets(repo)))


h.summarize_and_exit()
