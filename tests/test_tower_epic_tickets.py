#!/usr/bin/env python3
"""Spec tests for Tower epic tickets (issue #637).

No gh and no network: GitHub is a fake provider object, a LocalProvider, or a fake gh script.
Prefixes: A1-A4 are the issue's Acceptance lines in order; C is the interface contract.
"""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import builtins
import contextlib
import datetime
import io
import json
import os
import sys
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402


TMP = Path(temp_dir(prefix="tower-epic-tickets-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_GH_BIN"] = "/usr/bin/false"  # no test may reach a real gh
for _d in ("flow3", "tower", "userhome", "root"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import tickets  # noqa: E402
from scripts.flow3.provider import GithubProvider, LocalProvider, ProviderError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402
from scripts.tower import cli, commands  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

h = Harness("Tower epic tickets (#637)")


def check(cond: object, msg: object = "") -> None:
    if not cond:
        raise AssertionError(str(msg))


def eq(got: object, want: object, label: str = "") -> None:
    check(got == want, f"{label}: got {got!r}, want {want!r}")


def scenario(fn):
    try:
        fn()
    except BaseException:  # keep going: one missing signature must not hide the rest
        h.test_result(fn.__name__, False, traceback.format_exc())
    else:
        h.test_result(fn.__name__, True)
    return fn


def addplan():
    from scripts.tower import addplan as module  # lazy: each test reports its own failure
    return module


class Fake:
    """Fake provider. ``issues`` maps number -> (title, body, state); ``links`` number -> blocked-by;
    ``subs`` number -> sub-issues."""

    def __init__(self, issues, links=None, subs=None) -> None:
        self.issues = dict(issues)
        self.links = links or {}
        self.subs = subs or {}
        self.closed: list[int] = []

    def get_issue(self, number):
        if number not in self.issues:
            raise ProviderError(f"issue #{number} not found")
        title, body, state = self.issues[number]
        return SimpleNamespace(number=number, title=title, body=body, state=state)

    def blocked_by(self, number):
        return list(self.links.get(number, []))

    def sub_issues(self, number):
        return list(self.subs.get(number, []))

    def issue_states(self, numbers):
        return {n: self.issues[n][2] for n in numbers if n in self.issues}

    def close_issue(self, number):
        self.closed.append(number)
        self.set_state(number, "closed")

    def set_state(self, number, state):
        title, body, _old = self.issues[number]
        self.issues[number] = (title, body, state)


@contextlib.contextmanager
def provided(provider):
    module = addplan()
    old = module.provider_for
    module.provider_for = lambda repo: provider
    try:
        yield
    finally:
        module.provider_for = old


def run_cli(argv, provider, answer=None):
    """Run ``tower add``. Returns (rc, printed text including prompts, input() call count, stderr)."""
    out, err, prompts = io.StringIO(), io.StringIO(), []

    def fake_input(prompt=""):
        prompts.append(str(prompt))
        if answer is None:
            raise EOFError
        return answer

    old = builtins.input
    builtins.input = fake_input
    try:
        with provided(provider):
            with contextlib.redirect_stdout(out):
                rc = cli.main(argv, stdout=out, stderr=err)
    finally:
        builtins.input = old
    return rc, out.getvalue() + "".join(prompts), len(prompts), err.getvalue()


class Gateway:
    dry_run = False

    def __init__(self) -> None:
        self.launched: list[int] = []
        self.priorities: list[str] = []

    def run_detached(self, repo_root, issue, title, priority, repo=None):
        self.launched.append(issue)
        self.priorities.append(priority)
        return {"argv": [], "exit": 0, "stdout": "", "stderr": "", "dry_run": False}


def orch(repo, gateway, provider=None, max_running=10, **kw) -> Orchestrator:
    states = provider.issue_states if provider is not None else (lambda numbers: {})
    kw.setdefault("merge_evidence", lambda numbers: {"merged": list(numbers), "unverified": {}})  # closed here means merged
    return Orchestrator(repo, TMP / "root", gateway, cfg={"max_running": max_running}, issue_states=states, **kw)


def now(plus: int = 0) -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=plus)


def make_flow(repo: str, issue: int, status: str = "done", stage: str = "done") -> None:
    flow = FlowDir.create(repo, issue, f"Issue {issue}", TMP / "root")
    flow.set_flow_state(FlowState(stage=stage, status=status))
    flow.event("start", note="fake")


def rows(repo: str) -> dict:
    return {r["issue"]: r for r in tickets.load(repo)}


def payloads(repo: str) -> list[dict]:
    return [c["payload"] for c in commands.pending(repo)]


def snap_rows(repo: str) -> dict:
    snap = tower_server.TowerApp(8765, dist_dir=None).snapshot()
    check(not snap.get("repo_errors", {}).get(repo), snap.get("repo_errors"))
    return {r["issue"]: r for r in snap["tickets"][repo]}


def post(path: str, data: dict) -> tuple[int, dict]:
    app = tower_server.TowerApp(8765, dist_dir=None)
    status, _headers, body = app.handle(
        "POST", path, {"Host": "127.0.0.1:8765", "X-Tower-Token": app.token}, json.dumps(data).encode())
    return status, json.loads(body)


def links(plan: dict) -> dict:
    return {(e["from"], e["issue"]): (e["source"], e["state"]) for e in plan["links"]}


SUBS = (11, 12, 13, 14, 15)
OPEN_REQS = [11, 12, 14, 15, 16]
ALL_REQS = [11, 12, 13, 14, 15, 16, 17]


def epic_provider() -> Fake:
    return Fake({1: ("Grand plan", "Work list\n\n- [ ] #16\n- [x] #17\n", "open"),
                 11: ("Alpha schema", "", "open"),
                 12: ("Bravo reader", "Blocked by #11\n", "open"),
                 13: ("Charlie groundwork", "", "closed"),
                 14: ("Delta writer", "", "open"),
                 15: ("Echo screen", "Depends on #14", "open"),
                 16: ("Foxtrot listed", "", "open"),
                 17: ("Golf ticked", "", "closed")},
                links={14: [12]}, subs={1: list(SUBS)})


def small() -> Fake:
    return Fake({1: ("Grand plan", "", "open"), 11: ("Alpha schema", "", "open"),
                 12: ("Bravo reader", "", "open")}, subs={1: [11, 12]})


def add_epic(repo, provider, number=1, extra=()):
    rc, text, asked, err = run_cli(["add", str(number), "--repo", repo, "--epic", "--yes", *extra], provider)
    eq((rc, asked), (0, 0), err)
    return text


def tick(o, plus=0) -> dict:
    summary = o.tick(now(plus))
    check(not summary["errors"] and not summary["rejected"], summary)
    return summary


def ready_epic(repo, **kw):
    """An epic over #11 and #12, both closed, ticked into ready_to_close."""
    provider = small()
    add_epic(repo, provider)
    provider.set_state(11, "closed")
    provider.set_state(12, "closed")
    gw = kw.pop("gateway", None) or Gateway()
    # add commands are applied by a live gateway; the caller's gateway takes over afterwards
    tickets_gw = Gateway()
    o = orch(repo, tickets_gw, provider, **kw)
    tick(o)
    eq(rows(repo)[1]["state"], "ready_to_close", "precondition")
    o.gateway = gw
    return provider, o


def command_status(repo, cid) -> str:
    return commands.status(repo, cid)["status"]


# --- Acceptance 1 -----------------------------------------------------------

@scenario
def test_a1_plan_links_match_sub_issues_task_list_and_blocked_by():
    plan = addplan().build("a1p.repo", 1, epic_provider(), epic=True)
    got = links(plan)
    for n in (11, 12, 14, 15):
        eq(got[(1, n)], ("sub-issue", "open"), f"epic -> #{n}")
    eq(got[(1, 16)], ("task-list", "open"), "unticked task-list ref")
    eq(got[(1, 17)], ("task-list", "closed"), "ticked task-list ref")
    eq(got[(12, 11)], ("body", "open"), "Blocked by line between sub-issues")
    eq(got[(14, 12)], ("github-link", "open"), "native link between sub-issues")
    eq(got[(15, 14)], ("body", "open"), "Depends on line between sub-issues")
    eq(sorted(o["issue"] for o in plan["offers"]), OPEN_REQS, "offers")
    order = [p["issue"] for p in plan["accept"]]
    eq((order[-1], sorted(order[:-1])), (1, OPEN_REQS), "root last")
    for first, then in ((11, 12), (12, 14), (14, 15)):
        check(order.index(first) < order.index(then), order)
    root = plan["accept"][-1]
    eq((root.get("kind"), sorted(root["requires"])), ("epic", ALL_REQS), "root payload")
    check(all(p.get("kind") != "epic" for p in plan["accept"][:-1]), plan["accept"])
    eq(plan["decline"], [], "declining queues nothing")
    for p in plan["accept"]:
        commands.validate("add", p)
    eq((tickets.load("a1p.repo"), payloads("a1p.repo")), ([], []), "build writes nothing")


@scenario
def test_a1_cli_shows_whole_plan_once_and_queues_on_confirmation():
    for repo, answer in (("a1y.repo", "y"), ("a1yes.repo", "yes")):
        provider = epic_provider()
        rc, text, asked, err = run_cli(["add", "1", "--repo", repo, "--epic"], provider, answer)
        eq((rc, asked), (0, 1), err)
        for needle in ("Grand plan", "Alpha schema", "Bravo reader", "Charlie groundwork", "Delta writer",
                       "Echo screen", "Foxtrot listed", "Golf ticked", "body", "github-link"):
            check(needle in text, f"{needle} not printed: {text}")
        queued = payloads(repo)
        eq((queued[-1]["issue"], sorted(p["issue"] for p in queued)), (1, [1] + OPEN_REQS), "queued")
        tick(orch(repo, Gateway(), provider, max_running=0))
        got = rows(repo)
        eq(sorted(got), [1] + OPEN_REQS, "tickets")
        eq((got[1].get("kind"), sorted(got[1]["requires"])), ("epic", ALL_REQS), "epic row")
        eq((got[12]["requires"], got[14]["requires"], got[15]["requires"]), ([11], [12], [14]), "links")
        check(all(got[n].get("kind") is None for n in OPEN_REQS), got)


@scenario
def test_a1_yes_flag_accepts_without_asking():
    add_epic("a1f.repo", epic_provider())
    eq(len(payloads("a1f.repo")), 1 + len(OPEN_REQS), "queued")


@scenario
def test_a1_declining_queues_nothing():
    for repo, answer in (("a1n.repo", "n"), ("a1eof.repo", None), ("a1blank.repo", ""), ("a1x.repo", "sure")):
        rc, _text, asked, err = run_cli(["add", "1", "--repo", repo, "--epic"], epic_provider(), answer)
        eq((rc, asked), (0, 1), f"{repo} {err}")
        eq((payloads(repo), tickets.load(repo)), ([], []), repo)


@scenario
def test_a1_running_flow_is_named_with_its_stage_and_adopted():
    repo, provider = "a1flow.repo", small()
    make_flow(repo, 11, status="running", stage="implement")
    plan = addplan().build(repo, 1, provider, epic=True)
    marked = [e for e in plan["offers"] + plan["links"] if e["issue"] == 11]
    check(marked and all(e.get("flow") == "implement" for e in marked), marked)
    check(not any(e.get("flow") for e in plan["offers"] + plan["links"] if e["issue"] == 12), plan)
    rc, text, asked, err = run_cli(["add", "1", "--repo", repo, "--epic"], provider, "y")
    eq((rc, asked), (0, 1), err)
    check("implement" in text, text)
    gw = Gateway()
    tick(orch(repo, gw, provider))
    eq(gw.launched, [12], "the running flow is not launched again")
    check(11 in rows(repo)[1]["requires"], rows(repo)[1])


@scenario
def test_a1_done_flow_is_not_reported_as_running():
    repo = "a1done.repo"
    make_flow(repo, 11)
    plan = addplan().build(repo, 1, small(), epic=True)
    check(not any(e.get("flow") for e in plan["offers"] + plan["links"]), plan)


# --- Acceptance 2 -----------------------------------------------------------

@scenario
def test_a2_epic_never_launches_and_becomes_ready_when_all_met():
    repo, provider = "a2.repo", epic_provider()
    add_epic(repo, provider)
    gw = Gateway()
    o = orch(repo, gw, provider)
    tick(o)
    eq(sorted(gw.launched), [11, 16], "only unblocked sub-issues")
    eq(rows(repo)[1]["state"], "queued", "waiting")
    for step, issue in enumerate((11, 16, 12, 14), 1):
        make_flow(repo, issue)
        tick(o, 30 * step)
        eq(rows(repo)[1]["state"], "queued", f"one requirement left after #{issue}")
    make_flow(repo, 15)
    tick(o, 200)
    eq(rows(repo)[1]["state"], "ready_to_close", "all met")
    tick(o, 230)
    eq(rows(repo)[1]["state"], "ready_to_close", "stays")
    eq(sorted(gw.launched), OPEN_REQS, "the epic was never launched")
    eq(provider.closed, [], "Tower closes nothing on its own")


@scenario
def test_a2_next_to_launch_never_picks_an_epic():
    def row(issue, **kw):
        return dict({"issue": issue, "title": "t", "priority": "urgent", "state": "queued", "source": "tower",
                     "added": "2026-12-01T00:00:00+00:00", "requires": [], "related": []}, **kw)

    pick = tickets.next_to_launch([row(1, kind="epic"), row(2, kind="epic", requires=[9]),
                                   row(3, priority="low")], [], 5, closed=frozenset({9}))
    eq([t["issue"] for t in pick["launch"]], [3], "launch")


@scenario
def test_a2_ready_epic_goes_back_to_queued_when_a_requirement_is_unmet():
    provider, o = ready_epic("a2back.repo")
    provider.set_state(12, "open")
    tick(o, 30)
    eq(rows("a2back.repo")[1]["state"], "queued", "reopened")
    check(1 not in o.gateway.launched, o.gateway.launched)


@scenario
def test_a2_epic_with_closed_issue_becomes_done():
    provider, o = ready_epic("a2closed.repo")
    provider.set_state(1, "closed")
    tick(o, 30)
    eq(rows("a2closed.repo")[1]["state"], "done", "done")
    eq(provider.closed, [], "not closed by Tower")


# --- Acceptance 3 -----------------------------------------------------------

@scenario
def test_a3_closed_sub_issues_are_in_requires_never_offered():
    plan = addplan().build("a3.repo", 1, epic_provider(), epic=True)
    eq(links(plan)[(1, 13)], ("sub-issue", "closed"), "link")
    check(not {13, 17} & {o["issue"] for o in plan["offers"]}, plan["offers"])
    check(not {13, 17} & {p["issue"] for p in plan["accept"]}, plan["accept"])
    check({13, 17} <= set(plan["accept"][-1]["requires"]), plan["accept"][-1])


@scenario
def test_a3_closed_sub_issues_show_as_met():
    repo, provider = "a3m.repo", epic_provider()
    text = add_epic(repo, provider)
    for number in ("#13", "#17"):
        check(any(number in line and "met" in line.lower() for line in text.splitlines()), f"{number}: {text}")
    tick(orch(repo, Gateway(), provider, max_running=0))
    got = {e["issue"]: e["met"] for e in snap_rows(repo)[1]["requires"]}
    eq(got, {n: n in (13, 17) for n in ALL_REQS}, "met")


# --- Acceptance 4 -----------------------------------------------------------

@scenario
def test_a4_docs_describe_epics():
    for path in (ROOT / "docs" / "tower" / "USING.md", ROOT / "commands" / "flow3.md"):
        text = path.read_text().lower()
        for needle in ("--epic", "sub-issue"):
            check(needle in text, f"{path.name} does not mention {needle}")
        check("ready to close" in text or "ready_to_close" in text, f"{path.name}: ready to close")


# --- Contract: close_epic ----------------------------------------------------

@scenario
def test_c_close_epic_closes_the_issue_and_marks_done():
    closed: list[int] = []
    repo = "cc.repo"
    _provider, o = ready_epic(repo, close_issue=closed.append)
    eq(closed, [], "nothing closed before the command")
    cid = commands.submit(repo, "close_epic", {"issue": 1})
    tick(o, 30)
    eq((closed, rows(repo)[1]["state"], command_status(repo, cid)), ([1], "done", "ok"), "closed")


@scenario
def test_c_close_epic_refused_unless_ready_epic():
    closed: list[int] = []
    repo, provider = "ccr.repo", small()
    add_epic(repo, provider)
    o = orch(repo, Gateway(), provider, max_running=0, close_issue=closed.append)
    tick(o)
    for step, issue in enumerate((1, 11, 99), 1):  # waiting epic, ordinary ticket, unknown
        cid = commands.submit(repo, "close_epic", {"issue": issue})
        o.tick(now(30 * step))
        check(command_status(repo, cid) in ("error", "rejected"), (issue, commands.status(repo, cid)))
    eq((closed, rows(repo)[1]["state"]), ([], "queued"), "nothing closed")


@scenario
def test_c_failed_close_leaves_epic_ready():
    def boom(number):
        raise ProviderError("gh said no")

    repo = "ccf.repo"
    _provider, o = ready_epic(repo, close_issue=boom)
    cid = commands.submit(repo, "close_epic", {"issue": 1})
    o.tick(now(30))
    eq((command_status(repo, cid), rows(repo)[1]["state"]), ("error", "ready_to_close"), "failed close")


@scenario
def test_c_dry_run_closes_nothing():
    class Dry(Gateway):
        dry_run = True

    closed: list[int] = []
    repo = "ccd.repo"
    _provider, o = ready_epic(repo, gateway=Dry(), close_issue=closed.append)
    commands.submit(repo, "close_epic", {"issue": 1})
    o.tick(now(30))
    eq((closed, rows(repo)[1]["state"]), ([], "ready_to_close"), "dry run")


# --- Contract: add plan and CLI ----------------------------------------------

@scenario
def test_c_given_requirements_join_the_sub_issues():
    provider = small()
    provider.issues[30] = ("Typed extra", "", "open")
    plan = addplan().build("cg.repo", 1, provider, epic=True, requires=[30])
    eq(sorted(plan["accept"][-1]["requires"]), [11, 12, 30], "union")


@scenario
def test_c_epic_with_its_own_running_flow_is_refused():
    repo = "co.repo"
    make_flow(repo, 1, status="running", stage="implement")
    try:
        addplan().build(repo, 1, small(), epic=True)
    except ValueError:
        pass
    else:
        raise AssertionError("an epic with a running flow was accepted")
    rc, _text, _asked, err = run_cli(["add", "1", "--repo", repo, "--epic", "--yes"], small())
    check(rc != 0 and err, (rc, err))
    eq(payloads(repo), [], "nothing queued")


@scenario
def test_c_existing_ticket_can_be_marked_epic_and_gain_requirements():
    repo, provider = "cm.repo", small()
    provider.issues[30] = ("Earlier need", "", "open")
    tickets.add(repo, 30, "Earlier need")
    tickets.add(repo, 1, "Grand plan", requires=[30])
    add_epic(repo, provider)
    o = orch(repo, Gateway(), provider, max_running=0)
    tick(o)
    eq((rows(repo)[1].get("kind"), sorted(rows(repo)[1]["requires"])), ("epic", [11, 12, 30]), "marked")
    eq(sorted(rows(repo)), [1, 11, 12, 30], "sub-issues queued")

    # again, after a new sub-issue appears and an old one is no longer listed
    provider.issues[18] = ("Late addition", "", "open")
    provider.subs[1] = [12, 18]
    plan = addplan().build(repo, 1, provider, epic=True)
    check(18 in [x["issue"] for x in plan["offers"]], plan["offers"])
    add_epic(repo, provider)
    tick(o, 30)
    eq(sorted(rows(repo)[1]["requires"]), [11, 12, 18, 30], "nothing removed")
    check(18 in rows(repo), rows(repo))


@scenario
def test_c_epic_can_gain_requirements_after_ready():
    provider, o = ready_epic("cgain.repo")
    provider.issues[18] = ("Late addition", "", "open")
    provider.subs[1] = [11, 12, 18]
    add_epic("cgain.repo", provider)
    tick(o, 30)
    eq(rows("cgain.repo")[1]["state"], "queued", "unmet again")


@scenario
def test_c_cli_epic_without_provider():
    rc, _text, _asked, err = run_cli(["add", "1", "--repo", "cn.repo", "--epic", "--requires", "5", "--yes"], None)
    eq(rc, 0, err)
    eq([(p["issue"], p.get("kind"), p["requires"]) for p in payloads("cn.repo")], [(1, "epic", [5])], "queued")
    rc, _text, _asked, err = run_cli(["add", "1", "--repo", "cn2.repo", "--epic", "--yes"], None)
    check(rc != 0 and err, (rc, err))
    eq(payloads("cn2.repo"), [], "nothing queued")


# --- Contract: labels replaced -----------------------------------------------

@scenario
def test_c_epic_label_is_dropped():
    repo = "cl.repo"
    check(not hasattr(tickets, "set_epic"), "set_epic still exists")
    tickets.add(repo, 2, "new row")
    check("epic" not in rows(repo)[2], rows(repo)[2])
    path = tickets.registry_path(repo)
    data = json.loads(path.read_text())
    data[0]["epic"] = "old label"
    path.write_text(json.dumps(data))
    tickets.set_priority(repo, 2, "high")
    check("epic" not in json.loads(path.read_text())[0], path.read_text())
    commands.submit(repo, "add", {"issue": 3, "title": "legacy", "epic": "old label"})
    tick(orch(repo, Gateway(), max_running=0))
    check("epic" not in rows(repo)[3], rows(repo)[3])


@scenario
def test_c_snapshot_kind_and_computed_epic_field():
    repo, provider = "cs.repo", small()
    provider.issues[2] = ("Second umbrella", "", "open")
    provider.subs[2] = [11]
    add_epic(repo, provider)
    o = orch(repo, Gateway(), provider, max_running=0)
    tick(o)
    add_epic(repo, provider, number=2)
    tick(o, 30)
    tickets.add(repo, 40, "loner")
    make_flow(repo, 11, status="merge_gate", stage="merge")
    make_flow(repo, 12, status="running", stage="implement")
    got = snap_rows(repo)
    eq((got[1]["kind"], got[2]["kind"], got[11].get("kind"), got[40].get("kind")),
       ("epic", "epic", None, None), "kind")
    eq((got[12]["epic"], got[40]["epic"], got[1]["epic"]), ("#1 Grand plan", None, None), "epic field")
    eq(sorted(got[11]["epic"].split(", ")), ["#1 Grand plan", "#2 Second umbrella"], "several")
    app = tower_server.TowerApp(8765, dist_dir=None)
    snap = app.snapshot()
    flows = {f["issue"]: f for f in snap["flows"][repo]}
    eq(flows[12]["epic"], "#1 Grand plan", "flow row")
    needs = [e for e in snap["needs"]["entries"] if (e["repo"], e["issue"]) == (repo, 11)]
    check(needs and "#2 Second umbrella" in needs[0]["epic"], needs)
    status, _headers, body = app.handle(
        "GET", f"/api/flow?repo={repo}&flow={flows[12]['name']}",
        {"Host": "127.0.0.1:8765", "X-Tower-Token": app.token}, b"")
    detail = json.loads(body)
    eq((status, detail.get("epic")), (200, "#1 Grand plan"), "flow detail")


# --- Contract: providers ------------------------------------------------------

@scenario
def test_c_local_provider_sub_issues_and_close():
    provider = LocalProvider(TMP / "origin", "cp.repo")
    one = provider.create_issue("a", "")
    eq(provider.sub_issues(one), [], "no file")
    (TMP / "origin" / "flow3" / "issues" / f"{one}.subissues.json").write_text("[7, 8]")
    eq(provider.sub_issues(one), [7, 8], "file")
    provider.close_issue(one)
    check((TMP / "origin" / "flow3" / "issues" / f"{one}.closed").exists(), "marker")
    eq(provider.get_issue(one).state, "closed", "state")


FAKE_GH = r"""#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as fh:
    fh.write(json.dumps(args) + "\n")
if args[:2] == ["issue", "close"]:
    sys.exit(1 if os.environ.get("FAKE_GH_FAIL") else 0)
if os.environ.get("FAKE_GH_FAIL") or "repos/owner/name/issues/5/sub_issues" not in args:
    sys.stderr.write("gh: failure\n")
    sys.exit(1)
mine = "https://api.github.com/repos/owner/name"
found = [{"number": 7, "state": "open", "repository_url": mine},
         {"number": 9, "state": "open", "repository_url": "https://api.github.com/repos/other/place"},
         {"number": 8, "state": "closed", "repository_url": mine}]
if "--jq" in args or "-q" in args:
    print("7\n8")
else:
    print(json.dumps([found] if "--slurp" in args else found))
"""


@scenario
def test_c_github_provider_sub_issues_and_close():
    fake, log = TMP / "fake-gh", TMP / "gh.log"
    fake.write_text(FAKE_GH)
    fake.chmod(0o755)
    os.environ["FAKE_GH_LOG"] = str(log)
    provider = GithubProvider("owner/name", gh_bin=str(fake))
    eq(provider.sub_issues(5), [7, 8], "same repo only")
    argv = json.loads(log.read_text().splitlines()[-1])
    check(argv[0] == "api" and "--paginate" in argv, argv)
    provider.close_issue(5)
    argv = json.loads(log.read_text().splitlines()[-1])
    eq(argv[:3], ["issue", "close", "5"], "argv")
    check("owner/name" in argv, argv)
    os.environ["FAKE_GH_FAIL"] = "1"
    try:
        for call in (provider.sub_issues, provider.close_issue):
            try:
                call(5)
            except ProviderError:
                pass
            else:
                raise AssertionError(f"{call.__name__} swallowed a gh failure")
    finally:
        del os.environ["FAKE_GH_FAIL"]


h.summarize_and_exit()
