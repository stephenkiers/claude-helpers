#!/usr/bin/env python3
"""Tower's add plan: open requirements, GitHub links, effective priority (issue #784). No gh, no network."""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import builtins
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


TMP = Path(temp_dir(prefix="tower-addplan-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for _d in ("flow3", "tower", "userhome", "root"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3.provider import LocalProvider, ProviderError  # noqa: E402
from scripts.tower import addplan, cli, commands, tickets  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

h = Harness("Tower add plan (#784)")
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


def provider(name: str, issues: dict, blocked: dict | None = None, closed: tuple = ()) -> LocalProvider:
    p = LocalProvider(TMP / name, name)
    for n, body in issues.items():
        (p.data / "issues" / f"{n}.md").write_text(f"# Title {n}\n\n{body}\n", encoding="utf-8")
    for n, links in (blocked or {}).items():
        (p.data / "issues" / f"{n}.blockedby.json").write_text(json.dumps(links), encoding="utf-8")
    for n in closed:
        (p.data / "issues" / f"{n}.closed").write_text("", encoding="utf-8")
    return p


class Gateway:
    dry_run = False

    def __init__(self) -> None:
        self.launched: list[tuple[int, str]] = []

    def run_detached(self, repo_root, issue, title, priority, repo=None):
        self.launched.append((issue, priority))
        return {"argv": [], "exit": 0, "stdout": "", "stderr": "", "dry_run": False}


def orch(repo: str, gateway: Gateway, max_running: int = 10) -> Orchestrator:
    return Orchestrator(repo, TMP / "root", gateway, cfg={"max_running": max_running},
                        issue_states=lambda numbers: {n: "open" for n in numbers})


def add(repo: str, argv: list, prov: object, answer: str | None = None) -> tuple[int, str, str, int]:
    """Run `tower add` with a fake provider and answer; (exit, stdout, stderr, questions asked)."""
    asked = []

    def fake_input(*_a):
        asked.append(1)
        if answer is None:
            raise EOFError
        return answer

    real_input, real_for = builtins.input, addplan.provider_for
    builtins.input, addplan.provider_for = fake_input, lambda _repo: prov
    out, err = io.StringIO(), io.StringIO()
    try:
        rc = cli.main(["add", *argv, "--repo", repo], stdout=out, stderr=err)
    finally:
        builtins.input, addplan.provider_for = real_input, real_for
    return rc, out.getvalue(), err.getvalue(), len(asked)


def snapshot_row(repo: str, issue: int) -> dict:
    snap = tower_server.TowerApp(8765, dist_dir=None).snapshot()
    return next(t for t in snap["tickets"][repo] if t["issue"] == issue)


@scenario
def test_body_lines():
    body = ("Requires: #1\n- blocked by #2, #3\n* **Depends on:** #4 and #1\n"
            "This depends on #9 in prose\nRequires other/repo#8\n```\nRequires: #7\n```\n")
    eq(addplan.body_requirements(body), [1, 2, 3, 4])


@scenario
def test_build_is_recursive_ordered_and_writes_nothing():
    p = provider("p1", {1: "Blocked by #2", 2: "Requires: #3\nDepends on #4", 3: "", 4: ""}, {1: [3]}, closed=(4,))
    plan = addplan.build("r1.repo", 1, p, priority="high")
    eq([o["issue"] for o in plan["offers"]], [3, 2], "offers")
    eq([a["issue"] for a in plan["accept"]], [3, 2, 1], "requirements first")
    eq(plan["accept"][-1]["requires_source"], {"3": "github-link", "2": "body"})
    eq([a.get("priority") for a in plan["accept"]], [None, None, 65])
    eq(plan["decline"], [{"issue": 1, "title": "Title 1", "priority": 65, "requires": [], "related": []}])
    eq(next(x["state"] for x in plan["links"] if x["issue"] == 4), "closed")
    eq((commands.pending("r1.repo"), tickets.load("r1.repo")), ([], []))


@scenario
def test_cycle_is_named_and_queues_nothing():
    p = provider("p2", {1: "Requires: #2", 2: "Requires: #1"})
    rc, _out, err, asked = add("r2.repo", ["1"], p, "y")
    eq((rc, asked, len(commands.pending("r2.repo"))), (1, 0, 0))
    assert "dependency cycle: #1 -> #2 -> #1" in err, err


@scenario
def test_missing_requirement_is_refused_as_dangling():
    """A requirement the provider cannot find (not in the registry) is refused, not only warned about."""
    try:
        addplan.build("r3.repo", 1, provider("p3", {1: ""}), requires=[99])
    except ValueError as exc:
        assert "99" in str(exc), str(exc)
    else:
        raise AssertionError("expected ValueError for a dangling requirement")


@scenario
def test_failed_lookup_marks_plan_incomplete():
    """F1: when add plan has a failed lookup, it marks the plan incomplete."""
    p = provider("p_incomplete", {1: ""})

    def unreadable(_numbers):
        raise ProviderError("lookup failed")

    p.issue_states = unreadable
    plan = addplan.build("r_incomplete.repo", 1, p, requires=[99])
    eq(plan.get("incomplete"), True, "plan should have incomplete=True on failed lookup")


@scenario
def test_cli_accept_queues_both_and_requirement_starts_first():
    p = provider("p4", {123: "Blocked by #234", 234: ""})
    rc, out, err, asked = add("r4.repo", ["123"], p, "y")
    eq((rc, asked), (0, 1), err)
    assert "#234 Title 234 (required by #123, body)" in out, out
    gateway = Gateway()
    orch("r4.repo", gateway).tick(NOW)
    eq([n for n, _ in gateway.launched], [234])
    eq({t["issue"] for t in tickets.load("r4.repo")}, {123, 234})


@scenario
def test_cli_decline_waits_and_snapshot_says_not_queued():
    p = provider("p5", {123: "", 234: ""}, {123: [234]})
    rc, out, _err, asked = add("r5.repo", ["123", "--requires", "234"], p, "n")
    eq((rc, asked), (0, 1))
    assert "#234 Title 234" in out, out
    gateway = Gateway()
    orch("r5.repo", gateway).tick(NOW)
    eq(gateway.launched, [])
    link = snapshot_row("r5.repo", 123)["requires"][0]
    eq((link["queued"], link["source"], link["label"]), (False, None, "requires #234, not queued"))


@scenario
def test_cli_decline_applies_no_imported_link_and_yes_does_not_ask():
    p = provider("p6", {1: "Requires: #2", 2: ""})
    rc, _out, _err, _ = add("r6.repo", ["1"], p)  # EOF declines
    eq([(c["payload"]["issue"], c["payload"]["requires"]) for c in commands.pending("r6.repo")], [(1, [])])
    rc, _out, _err, asked = add("r7.repo", ["1", "--yes"], p)
    eq((rc, asked), (0, 0))
    eq([c["payload"]["issue"] for c in commands.pending("r7.repo")], [2, 1])
    orch("r7.repo", Gateway()).tick(NOW)
    link = snapshot_row("r7.repo", 1)["requires"][0]
    eq((link["queued"], link["source"], link["label"]), (True, "body", None))


@scenario
def test_effective_priority_orders_and_is_passed_to_the_launch():
    repo = "r8.repo"
    tickets.add(repo, 1, "older normal")
    tickets.add(repo, 2, "low base", "low")
    tickets.add(repo, 3, "middle", "low", [2])
    tickets.add(repo, 4, "high", "high", [3])
    eq(tickets.effective_priorities(tickets.load(repo)), {1: 30, 2: 65, 3: 65, 4: 65})
    gateway = Gateway()
    orch(repo, gateway, max_running=1).tick(NOW)
    eq(gateway.launched, [(2, 65)])
    eq(next(t["priority"] for t in tickets.load(repo) if t["issue"] == 2), 10, "never stored")
    rows = [dict(t, state="removed") if t["issue"] == 4 else t for t in tickets.load(repo)]
    eq(tickets.effective_priorities(rows)[2], 10, "a removed dependant no longer counts")


@scenario
def test_add_plan_api():
    app = tower_server.TowerApp(8765, dist_dir=None)
    (app.home / "api.repo").mkdir()
    (app.home / "api.repo" / "control.json").write_text("{}", encoding="utf-8")
    real = addplan.provider_for

    def call(prov):
        addplan.provider_for = lambda _repo: prov
        try:
            return 200, app._add_plan({"repo": "api.repo", "issue": 1})
        except tower_server.ApiError as exc:
            return exc.status, None
        finally:
            addplan.provider_for = real

    status, plan = call(provider("p9", {1: "Requires: #2", 2: ""}))
    eq((status, plan["offers"]), (200, [{"issue": 2, "title": "Title 2"}]))
    eq(call(provider("p10", {1: "Requires: #1"}))[0], 400, "cycle")
    eq(call(None)[0], 400, "no provider")
    eq(commands.pending("api.repo"), [])


h.summarize_and_exit()
