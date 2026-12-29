#!/usr/bin/env python3
"""Tower epic tickets (#637): task lists, marking a held ticket, provider calls, close_epic edges. No gh, no network."""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import io
import json
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402


TMP = Path(temp_dir(prefix="tower-epic-impl-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for _d in ("flow3", "tower", "userhome", "root"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.provider import LocalProvider, ProviderError  # noqa: E402
from scripts.tower import addplan, cli, commands, server, tickets  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

h = Harness("Tower epic tickets (#637)")
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def eq(got: object, want: object, label: str = "") -> None:
    if got != want:
        raise AssertionError(f"{label}: got {got!r}, want {want!r}")


def scenario(fn):
    try:
        fn()
    except BaseException:
        h.test_result(fn.__name__, False, traceback.format_exc())
    else:
        h.test_result(fn.__name__, True)
    return fn


class Gateway:
    dry_run = False

    def run_detached(self, repo_root, issue, title, priority, repo=None):
        return {"argv": [], "exit": 0, "stdout": "", "stderr": "", "dry_run": False}


def orch(repo: str, states: dict, close=None, gateway=None) -> Orchestrator:
    return Orchestrator(repo, TMP / "root", gateway or Gateway(),
                        issue_states=lambda numbers: {n: states[n] for n in numbers if n in states},
                        close_issue=close or (lambda _n: None))


def row(repo: str, issue: int) -> dict:
    return next(t for t in tickets.load(repo) if t["issue"] == issue)


def close_command(repo: str, o: Orchestrator, issue: int) -> dict:
    cid = commands.submit(repo, "close_epic", {"issue": issue})
    o.tick(NOW)
    rec = commands.status(repo, cid)
    assert rec is not None
    return rec


@scenario
def test_task_list_refs_skip_code_and_other_repos():
    body = "- [ ] #2\n* [x] #3 done\n- [ ] other/repo#4\n- #5\n```\n- [ ] #6\n```\n- [X] #2\n"
    eq(addplan.task_list_refs(body), [2, 3])


@scenario
def test_local_provider_sub_issues_and_close():
    p = LocalProvider(TMP / "p1", "p1")
    (p.data / "issues" / "1.md").write_text("# One\n", encoding="utf-8")
    eq(p.sub_issues(1), [])
    (p.data / "issues" / "1.subissues.json").write_text(json.dumps([2, 3]), encoding="utf-8")
    eq(p.sub_issues(1), [2, 3])
    p.close_issue(1)
    eq(p.issue_states([1]), {1: "closed"})
    try:
        p.close_issue(99)
    except ProviderError:
        pass
    else:
        raise AssertionError("closing a missing issue must fail")


@scenario
def test_marking_a_held_ticket_unions_requirements():
    repo = "r1.repo"
    tickets.add(repo, 1, "held", "high", [2])
    tickets.add(repo, 1, "ignored", None, [3], kind="epic")
    held = row(repo, 1)
    eq((held["kind"], held["requires"], held["priority"], held["title"]), ("epic", [2, 3], 65, "held"))
    eq(tickets.epic_labels(tickets.load(repo)), {2: "#1 held", 3: "#1 held"})


@scenario
def test_failed_close_stays_ready_and_unmet_goes_back():
    repo = "r2.repo"
    tickets.add(repo, 1, "epic", requires=[2], kind="epic")
    states = {1: "open", 2: "closed"}

    def boom(_n):
        raise ProviderError("no permission")

    o = orch(repo, states, close=boom)
    o.tick(NOW)
    eq(row(repo, 1)["state"], "ready_to_close")
    rec = close_command(repo, o, 1)
    eq(rec["status"], "error")
    eq(row(repo, 1)["state"], "ready_to_close")
    states[2] = "open"
    o.tick(NOW)
    eq(row(repo, 1)["state"], "queued")
    eq(close_command(repo, o, 1)["status"], "error", "not ready")


@scenario
def test_dry_run_closes_nothing():
    repo = "r3.repo"
    tickets.add(repo, 1, "epic", requires=[2], kind="epic")
    closed: list[int] = []
    gateway = Gateway()
    gateway.dry_run = True
    o = orch(repo, {1: "open", 2: "closed"}, close=closed.append, gateway=gateway)
    o.tick(NOW)
    eq(close_command(repo, o, 1)["status"], "dry_run")
    eq((closed, row(repo, 1)["state"]), ([], "ready_to_close"))


@scenario
def test_old_label_is_dropped_on_the_next_write():
    repo = "r4.repo"
    tickets.add(repo, 1, "old")
    path = TMP / "flow3" / repo / "tickets.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0]["epic"] = "E1"
    path.write_text(json.dumps(rows), encoding="utf-8")
    tickets.set_priority(repo, 1, "high")
    assert "epic" not in json.loads(path.read_text(encoding="utf-8"))[0]


@scenario
def test_epic_add_shows_the_plan_queues_it_and_never_launches_the_epic():
    repo = "r5.repo"
    p = LocalProvider(TMP / "p5", "p5")
    issues = p.data / "issues"
    for n in (100, 101, 102, 103, 104):
        (issues / f"{n}.md").write_text(f"# Title {n}\n\nbody\n", encoding="utf-8")
    (issues / "100.subissues.json").write_text("[101, 102, 103, 104]", encoding="utf-8")
    (issues / "102.blockedby.json").write_text("[101]", encoding="utf-8")
    (issues / "104.closed").write_text("", encoding="utf-8")
    original, addplan.provider_for = addplan.provider_for, lambda _repo: p
    out = io.StringIO()
    try:
        eq(cli.main(["add", "100", "--repo", repo, "--epic", "--yes"], stdout=out, stderr=io.StringIO()), 0)
    finally:
        addplan.provider_for = original
    text = out.getvalue()
    for want in ("Epic #100 Title 100", "#104 Title 104", "closed (met only if its work is merged)", "#102 requires #101"):
        assert want in text, (want, text)

    launched: list[int] = []

    class Recording(Gateway):
        def run_detached(self, repo_root, issue, title, priority, repo=None):
            launched.append(issue)
            return super().run_detached(repo_root, issue, title, priority, repo)

    states = {100: "open", 101: "open", 102: "open", 103: "open", 104: "closed"}
    o = orch(repo, states, gateway=Recording())
    o.tick(NOW)
    eq(sorted(launched), [101, 103], "102 waits for 101; the epic and the closed one never launch")
    eq((row(repo, 100)["kind"], row(repo, 100)["requires"]), ("epic", [101, 102, 103, 104]))
    states.update({101: "closed", 102: "closed", 103: "closed"})
    o.tick(NOW)
    eq(row(repo, 100)["state"], "ready_to_close")
    eq(close_command(repo, o, 100)["status"], "ok")
    eq(row(repo, 100)["state"], "done")
    assert 100 not in launched


@scenario
def test_linked_ticket_details_prefer_a_done_flow():
    rows = [{"issue": 2, "title": "Two", "state": "queued"}, {"issue": 4, "title": "Gone", "state": "removed"}]
    flows = [{"issue": 3, "name": "3-b", "title": "Three", "stage": "plan", "status": "running", "created": "2"},
             {"issue": 3, "name": "3-a", "title": "Three", "stage": "done", "status": "done", "created": "1"}]
    info = server._link_infos(rows, flows)
    eq(info(2), {"issue": 2, "title": "Two", "stage": "queued", "has_flow": False, "flow": None})
    eq(info(3), {"issue": 3, "title": "Three", "stage": "done", "has_flow": True, "flow": "3-a"})
    eq(info(4), {"issue": 4, "title": None, "stage": None, "has_flow": False, "flow": None})


@scenario
def test_rows_carry_link_details():
    repo = "links"
    tickets.add(repo, 1, "One", requires=[2], related=[3])
    tickets.add(repo, 2, "Two")
    one, two = server._with_links(repo, tickets.load(repo), [])
    eq((one["requires"][0]["title"], one["requires"][0]["stage"], one["requires"][0]["has_flow"]),
       ("Two", "queued", False))
    eq(one["related_links"], [{"issue": 3, "title": None, "stage": None, "has_flow": False, "flow": None}])
    eq((two["required_by"], [x["title"] for x in two["required_by_links"]]), ([1], ["One"]))


if __name__ == "__main__":
    h.summarize_and_exit()
