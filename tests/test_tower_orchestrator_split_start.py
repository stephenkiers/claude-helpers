#!/usr/bin/env python3
"""Tower orchestrator: start_split, split issue states and refused resumes (#1145). Fake gateway and provider."""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-orch-split-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for _d in ("flow3", "tower", "userhome", "root"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, StopInfo  # noqa: E402
from scripts.tower import addplan, commands, splitstart, store  # noqa: E402
from scripts.tower.orchestrator import Orchestrator, saved_issue_states  # noqa: E402

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
FILED = [{"number": 21, "title": "Part 21", "depends_on": []}, {"number": 22, "title": "Part 22", "depends_on": [21]}]
RESUMES = ("resume", "commit_resume", "release_resume", "commit_release_resume")

h = Harness("Tower orchestrator: split parent start (#1145)")


class World:
    """One repo with split parent #7: its flow dir, a fake provider, gateway and issue-state lookup."""

    def __init__(self, repo: str, row: str = "tower", cls: str = "split") -> None:
        self.repo = repo
        self.states: Dict[int, str] = {}
        self.unreadable: set = set()
        self.links: Dict[int, list] = {}
        self.calls: list = []
        self.asked: list = []
        self.ticks = 0
        if row == "tower":
            tickets.add(repo, 7, "Issue 7")
            tickets.mark_launched(repo, 7, NOW)
        flow = FlowDir.create(repo, 7, "Issue 7", TMP / "root")
        flow.set_data("plan", {"split": {"choice": "split", "done": True, "filed": FILED}})
        stop = StopInfo(cls=cls, reason="r", stage="plan", evidence=None, tried=(), resume_command="resume")
        flow.set_flow_state(FlowState(stage="plan", status="stopped", stop=stop))
        addplan.provider_for = lambda _repo: self
        self.orch = Orchestrator(repo, TMP / "root", self, {"max_running": 2}, issue_states=self.issue_states,
                                 merge_evidence=lambda numbers: {"merged": list(numbers), "unverified": {}})

    # provider
    def get_issue(self, number: int) -> Any:
        if number in self.unreadable:
            raise RuntimeError("cannot read #%d" % number)
        title = "Issue 7" if number == 7 else "Part %d" % number
        return SimpleNamespace(number=number, title=title, body="", state=self.states.get(number, "open"))

    def blocked_by(self, number: int) -> list:
        return list(self.links.get(number, []))

    def issue_states(self, numbers: list) -> Dict[int, str]:
        self.asked.append(set(numbers))
        return {n: self.states.get(n, "open") for n in numbers}

    # gateway
    def __getattr__(self, name: str) -> Any:
        if name not in RESUMES + ("run_detached", "say", "resume_check"):
            raise AttributeError(name)

        def call(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            self.calls.append((name,) + args)
            return {"exit": 0, "stdout": "", "stderr": ""}

        return call

    def tick(self) -> Dict[str, Any]:
        self.ticks += 1
        return self.orch.tick(NOW + timedelta(seconds=self.ticks))

    def send(self, kind: str, **payload: Any) -> Dict[str, Any]:
        """Submit a command for #7, tick, and return the command's result (plus what the tick launched)."""
        cid = commands.submit(self.repo, kind, dict({"issue": 7}, **payload))
        summary = self.tick()
        done = next((TMP / "tower" / self.repo / "commands-done").glob("*-%s.json" % cid))
        return dict(store.read_json(done)["result"], launched=summary["launched"])

    def row(self, issue: int) -> Dict[str, Any]:
        return next((t for t in tickets.load(self.repo) if t["issue"] == issue), {})


def check(name: str, fn) -> None:
    try:
        fn()
    except BaseException:
        h.test_result(name, False, traceback.format_exc())
    else:
        h.test_result(name, True)


def start_queues_parts_in_order() -> None:
    for source in ("tower", "flow3"):
        w = World("start-" + source, row=source)
        assert w.row(7).get("source") == source, w.row(7)
        got = w.send("start_split")
        assert got["ok"] and got["launched"] == [21], (source, got)
        parent = w.row(7)
        assert (parent.get("kind"), parent.get("state")) == ("epic", "queued"), parent
        assert sorted(parent["requires"]) == [21, 22] and w.row(22).get("state") == "queued", tickets.load(w.repo)

        before = tickets.load(w.repo)
        again = w.send("start_split")
        assert again["ok"] and again["launched"] == [], (source, again)
        assert tickets.load(w.repo) == before, (before, tickets.load(w.repo))

        w.states[21] = "closed"
        assert w.tick()["launched"] == [22], (source, tickets.load(w.repo))


def start_with_every_part_closed() -> None:
    w = World("all-closed")
    w.states.update({21: "closed", 22: "closed"})
    got = w.send("start_split")
    assert got["ok"] and got["launched"] == [] and sorted(got["skipped"]) == [21, 22], got
    assert w.tick()["launched"] == [] and w.calls == [], w.calls
    assert w.row(7).get("state") == "ready_to_close", w.row(7)


def start_refused_changes_nothing() -> None:
    for name in ("closed-parent", "unreadable-part"):
        w = World(name)
        if name == "closed-parent":
            w.states[7] = "closed"
        else:
            w.unreadable.add(22)
        before = tickets.load(w.repo)
        got = w.send("start_split")
        assert got["ok"] is False and got["error"], (name, got)
        assert tickets.load(w.repo) == before and w.calls == [], (name, tickets.load(w.repo), w.calls)


def lookup_covers_an_unstarted_split() -> None:
    w = World("states")
    w.states[21] = "closed"
    w.tick()
    assert w.asked and {7, 21, 22} <= w.asked[-1], w.asked
    assert saved_issue_states(w.repo) == {7: "open", 21: "closed", 22: "open"}, saved_issue_states(w.repo)

    tickets.set_state(w.repo, 7, "done")
    w.asked.clear()
    w.tick()
    assert not any({7, 21, 22} & asked for asked in w.asked), w.asked
    assert saved_issue_states(w.repo) == {}, saved_issue_states(w.repo)


def start_leaves_a_failed_part_failed() -> None:
    w = World("failed-part")
    tickets.add(w.repo, 22, "Part 22", requires=[21])
    tickets.set_state(w.repo, 22, "launch_failed")
    got = w.send("start_split")
    assert got["ok"] and got["queued"] == [21], got
    assert w.row(22).get("state") == "launch_failed" and 21 in w.row(22).get("requires", []), w.row(22)


def start_queues_a_part_with_a_github_link() -> None:
    w = World("github-link")  # part 21 records depends_on []; GitHub says #30 blocks it
    w.links[21] = [30]
    got = w.send("start_split")
    assert got["ok"], got
    assert 30 in w.row(21).get("requires", []), w.row(21)


def start_refusal_names_the_cause() -> None:
    w = World("named-cause")
    w.unreadable.add(22)
    got = w.send("start_split")
    assert got["ok"] is False and "cannot read #22" in got["error"], got
    assert "from GitHub" not in got["error"], got


def lookup_drops_a_closed_split_parents_parts() -> None:
    w = World("closed-split")
    w.tick()  # nothing saved yet: the parent and its parts are asked about
    w.states[7] = "closed"
    w.tick()
    w.asked.clear()
    w.tick()
    assert w.asked and w.asked[-1] == {7}, w.asked  # saved closed: the parent alone
    w.states[7] = "open"
    w.asked.clear()
    w.tick()  # reopened: the parent is asked about and seen as open
    assert saved_issue_states(w.repo).get(7) == "open", saved_issue_states(w.repo)
    w.asked.clear()
    w.tick()
    assert w.asked and {7, 21, 22} <= w.asked[-1], w.asked


def start_gives_up_when_github_is_slow() -> None:
    w = World("slow")
    clock = [1000.0]
    real = splitstart.time.monotonic
    splitstart.time.monotonic = lambda: clock[0]
    read = w.get_issue

    def slow(number: int) -> Any:
        clock[0] += 30.0  # each read takes 30 seconds on the patched clock
        return read(number)

    w.get_issue = slow
    try:
        plan = splitstart.plan("slow", 7, w)
    finally:
        splitstart.time.monotonic = real
    assert plan["error"] and "too slow" in plan["error"] and plan["parts"] == [], plan


def resume_of_a_finished_split_is_refused() -> None:
    w = World("refused")
    for kind in RESUMES:
        got = w.send(kind)
        assert got["ok"] is False and got["error"] == "#7 was split; press Start on its card in Tower", (kind, got)
    got = w.send("resume_note", text="try again")
    assert got["ok"] is False and got["error"] == "#7 was split; press Start on its card in Tower", got
    assert w.calls == [], w.calls

    env = World("environment", cls="environment")
    got = env.send("resume")
    assert got["ok"] and env.calls == [("resume", "environment", 7)], (got, env.calls)


check("start_split makes the parent an epic and launches parts in order, tower and flow3 rows",
      start_queues_parts_in_order)
check("start_split with every part closed launches nothing and the parent becomes ready to close",
      start_with_every_part_closed)
check("start_split on a closed parent or an unreadable part fails and changes nothing", start_refused_changes_nothing)
check("the issue-state lookup covers a split parent and its parts until the parent is done",
      lookup_covers_an_unstarted_split)
check("resume commands on a finished split are refused; an environment stop still resumes",
      resume_of_a_finished_split_is_refused)
check("start_split leaves a launch_failed part failed and out of queued", start_leaves_a_failed_part_failed)
check("start_split reads a GitHub blocked-by link on a part with depends_on []", start_queues_a_part_with_a_github_link)
check("a refused Start names the cause of a failed read", start_refusal_names_the_cause)
check("the issue-state lookup asks a closed split parent alone, and its parts again once it reopens",
      lookup_drops_a_closed_split_parents_parts)
check("start_split gives up with nothing queued when GitHub reads run past the budget",
      start_gives_up_when_github_is_slow)

h.summarize_and_exit()
