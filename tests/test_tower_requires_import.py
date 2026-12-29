#!/usr/bin/env python3
"""Spec tests for offering open requirements and importing GitHub links on add (issue #784).

No gh and no network: GitHub is a fake provider object, a LocalProvider, or a fake gh script.
Prefixes: A1-A5 are the issue's Acceptance lines in order; C is the interface contract.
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


TMP = Path(temp_dir(prefix="tower-requires-import-")).resolve()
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

h = Harness("Tower requirement offers and GitHub import (#784)")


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
    """Fake provider. ``issues`` maps number -> (title, body, state); ``links`` number -> blocked-by."""

    def __init__(self, issues, links=None, broken=()) -> None:
        self.issues = issues
        self.links = links or {}
        self.broken = set(broken)

    def get_issue(self, number):
        if number in self.broken or number not in self.issues:
            raise ProviderError(f"issue #{number} not found")
        title, body, state = self.issues[number]
        return SimpleNamespace(number=number, title=title, body=body, state=state)

    def blocked_by(self, number):
        if number in self.broken:
            raise ProviderError("boom")
        return list(self.links.get(number, []))

    def issue_states(self, numbers):
        # Per the provider contract, a failed lookup raises; only a number that is not found is omitted.
        if any(n in self.broken for n in numbers):
            raise ProviderError("lookup failed")
        return {n: self.issues[n][2] for n in numbers if n in self.issues}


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


def orch(repo, gateway, provider=None, max_running=10) -> Orchestrator:
    states = provider.issue_states if provider is not None else (lambda numbers: {})
    return Orchestrator(repo, TMP / "root", gateway, cfg={"max_running": max_running}, issue_states=states)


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


def offered(plan: dict) -> list[tuple[int, str]]:
    return sorted((o["issue"], o["title"]) for o in plan["offers"])


def links(plan: dict) -> dict:
    return {(e["from"], e["issue"]): (e["source"], e["state"], e["queued"]) for e in plan["links"]}


def simple() -> Fake:
    return Fake({123: ("Dependant work", "", "open"), 234: ("Base work", "", "open")})


def imported() -> Fake:
    return Fake({123: ("Dependant work", "intro\n\nBlocked by #234\n", "open"),
                 234: ("Body blocker", "", "open"), 235: ("Native blocker", "", "open")},
                links={123: [235]})


# --- Acceptance 1 -----------------------------------------------------------

@scenario
def test_a1_plan_offers_open_unqueued_requirement():
    plan = addplan().build("a1p.repo", 123, simple(), requires=[234])
    eq((plan["issue"], plan["title"]), (123, "Dependant work"), "root")
    eq(offered(plan), [(234, "Base work")], "offers")
    eq(links(plan), {(123, 234): ("given", "open", False)}, "links")
    eq([p["issue"] for p in plan["accept"]], [234, 123], "accept order")
    eq([p["issue"] for p in plan["decline"]], [123], "decline")
    for p in plan["accept"] + plan["decline"]:
        commands.validate("add", p)
    eq(tickets.load("a1p.repo"), [], "build writes nothing to the registry")
    eq(payloads("a1p.repo"), [], "build submits nothing")


@scenario
def test_a1_accepting_queues_both_and_requirement_starts_first():
    repo, provider = "a1.repo", simple()
    rc, text, asked, err = run_cli(["add", "123", "--repo", repo, "--requires", "234"], provider, "y")
    eq((rc, asked), (0, 1), err)
    check("234" in text and "Base work" in text, text)
    eq([p["issue"] for p in payloads(repo)], [234, 123], "queued in order")
    gw = Gateway()
    o = orch(repo, gw, provider)
    summary = o.tick(now())
    check(not summary["errors"] and not summary["rejected"], summary)
    eq(sorted(rows(repo)), [123, 234], "both queued as tickets")
    eq(rows(repo)[234]["source"], "tower", "Tower ticket")
    eq(gw.launched, [234], "requirement starts first")
    make_flow(repo, 234)
    o.tick(now(30))
    eq(gw.launched, [234, 123], "dependant afterwards")


@scenario
def test_a1_yes_flag_accepts_without_asking():
    repo = "a1y.repo"
    rc, _text, asked, err = run_cli(["add", "123", "--repo", repo, "--requires", "234", "--yes"], simple())
    eq((rc, asked), (0, 0), err)
    eq([p["issue"] for p in payloads(repo)], [234, 123], "queued")


@scenario
def test_a1_recursive_offers_in_one_confirmation():
    provider = Fake({1: ("root", "", "open"), 2: ("two", "Depends on #3", "open"),
                     3: ("three", "", "open"), 4: ("four", "", "open")}, links={3: [4]})
    plan = addplan().build("a1r.repo", 1, provider, requires=[2])
    eq(offered(plan), [(2, "two"), (3, "three"), (4, "four")], "offers")
    eq([p["issue"] for p in plan["accept"]], [4, 3, 2, 1], "requirements before dependants")
    by = {p["issue"]: p for p in plan["accept"]}
    eq((by[2]["requires"], by[3]["requires"]), ([3], [4]), "pulled-in links applied")
    eq((by[2]["requires_source"], by[3]["requires_source"]), ({"3": "body"}, {"4": "github-link"}), "sources")
    eq(links(plan)[(2, 3)], ("body", "open", False), "link from a pulled-in ticket")
    eq(links(plan)[(3, 4)], ("github-link", "open", False), "native link from a pulled-in ticket")
    rc, text, asked, err = run_cli(["add", "1", "--repo", "a1r.repo", "--requires", "2"], provider, "yes")
    eq((rc, asked), (0, 1), err)
    check(all(t in text for t in ("two", "three", "four")), text)
    eq([p["issue"] for p in payloads("a1r.repo")], [4, 3, 2, 1], "queued")


@scenario
def test_a1_closed_and_already_queued_requirements_are_not_offered():
    repo = "a1q.repo"
    tickets.add(repo, 5, "already here")
    provider = Fake({1: ("root", "", "open"), 5: ("five", "", "open"), 6: ("six", "", "closed")})
    plan = addplan().build(repo, 1, provider, requires=[5, 6])
    eq(plan["offers"], [], "offers")
    eq(links(plan), {(1, 5): ("given", "open", True), (1, 6): ("given", "closed", False)}, "links")
    eq([p["issue"] for p in plan["accept"]], [1], "only the root")
    eq(sorted(plan["accept"][0]["requires"]), [5, 6], "requirements kept")


@scenario
def test_a1_cycle_is_refused_and_named():
    provider = Fake({1: ("one", "Requires: #2", "open"), 2: ("two", "Requires: #1", "open")})
    try:
        addplan().build("a1c.repo", 1, provider)
    except ValueError as exc:
        check(all(s in str(exc) for s in ("cycle", "#1", "#2")), exc)
    else:
        raise AssertionError("cycle accepted")
    rc, text, _asked, err = run_cli(["add", "1", "--repo", "a1c.repo", "--yes"], provider)
    check(rc != 0, "cycle must exit non-zero")
    check("cycle" in err and "#2" in err, err)
    eq(payloads("a1c.repo"), [], "nothing queued")


# --- Acceptance 2 -----------------------------------------------------------

@scenario
def test_a2_declining_leaves_ticket_waiting_with_label_in_api():
    for repo, answer in (("a2n.repo", "n"), ("a2eof.repo", None), ("a2blank.repo", "")):
        provider = simple()
        rc, _text, asked, err = run_cli(["add", "123", "--repo", repo, "--requires", "234"], provider, answer)
        eq((rc, asked), (0, 1), f"{repo} {err}")
        eq([p["issue"] for p in payloads(repo)], [123], f"{repo}: only the root")
        gw = Gateway()
        orch(repo, gw, provider).tick(now())
        eq(gw.launched, [], f"{repo}: waits")
        eq(rows(repo)[123]["requires"], [234], f"{repo}: stays in requires")
        got = snap_rows(repo)[123]["requires"]
        eq(len(got), 1, repo)
        entry = got[0]
        eq((entry["issue"], entry["met"], entry["queued"], entry["label"], entry["source"]),
           (234, False, False, "requires #234, not queued", None), repo)


@scenario
def test_a2_queued_or_met_requirement_is_not_labelled_not_queued():
    repo = "a2q.repo"
    tickets.add(repo, 1, "base")
    tickets.add(repo, 2, "dependant", requires=[1, 9])
    orch(repo, Gateway(), Fake({9: ("nine", "", "closed")}), max_running=0).tick(now())
    got = {e["issue"]: e for e in snap_rows(repo)[2]["requires"]}
    eq((got[1]["queued"], got[9]["queued"]), (True, False), "queued")
    for entry in got.values():
        check("not queued" not in (entry["label"] or ""), entry)


@scenario
def test_a2_declining_applies_no_imported_link():
    repo = "a2i.repo"
    provider = imported()
    provider.issues[300] = ("typed", "", "open")
    plan = addplan().build(repo, 123, provider, requires=[300])
    root = plan["decline"][0]
    eq((root["issue"], root["requires"]), (123, [300]), "decline keeps typed only")
    check(not root.get("requires_source"), root)
    rc, _text, _asked, err = run_cli(["add", "123", "--repo", repo, "--requires", "300"], provider, "n")
    eq(rc, 0, err)
    orch(repo, Gateway(), provider).tick(now())
    eq(sorted(rows(repo)), [123], "only the root queued")
    eq(rows(repo)[123]["requires"], [300], "no imported link")


# --- Acceptance 3 -----------------------------------------------------------

@scenario
def test_a3_body_line_and_native_link_offered_with_source():
    plan = addplan().build("a3.repo", 123, imported())
    eq(offered(plan), [(234, "Body blocker"), (235, "Native blocker")], "offers")
    eq(links(plan), {(123, 234): ("body", "open", False), (123, 235): ("github-link", "open", False)}, "links")
    root = plan["accept"][-1]
    eq((root["issue"], sorted(root["requires"])), (123, [234, 235]), "accept applies imports")
    eq(root["requires_source"], {"234": "body", "235": "github-link"}, "payload sources")
    eq(plan["decline"][0].get("requires") or [], [], "never applied silently")


@scenario
def test_a3_cli_lists_sources_and_records_them():
    repo, provider = "a3c.repo", imported()
    rc, text, asked, err = run_cli(["add", "123", "--repo", repo], provider, "y")
    eq((rc, asked), (0, 1), err)
    for needle in ("234", "235", "Body blocker", "Native blocker", "body", "github-link"):
        check(needle in text, f"{needle} not printed: {text}")
    orch(repo, Gateway(), provider).tick(now())
    eq(rows(repo)[123]["requires_source"], {"234": "body", "235": "github-link"}, "stored on the row")
    eq(rows(repo)[123]["title"], "Dependant work", "title from the provider")
    got = {e["issue"]: (e["source"], e["queued"]) for e in snap_rows(repo)[123]["requires"]}
    eq(got, {234: ("body", True), 235: ("github-link", True)}, "api")


@scenario
def test_a3_imported_link_to_queued_ticket_is_still_confirmed():
    repo = "a3q.repo"
    tickets.add(repo, 234, "queued already")
    provider = Fake({123: ("d", "Blocked by #234", "open"), 234: ("b", "", "open")})
    rc, text, asked, err = run_cli(["add", "123", "--repo", repo], provider, "n")
    eq((rc, asked), (0, 1), err)
    check("234" in text and "body" in text, text)
    eq(payloads(repo)[-1].get("requires") or [], [], "declined import not applied")


@scenario
def test_a3_body_requirement_line_forms():
    parse = addplan().body_requirements
    body = ("Requires: #1\nblocked by #2\nDEPENDS ON: #3\n- Blocked by: #4\n* Depends on #5, #6\n"
            "Requires #7 and #8\nSee #90 for context.\nCloses #91\nplain text\n")
    eq(sorted(parse(body)), [1, 2, 3, 4, 5, 6, 7, 8], "numbers")
    eq(list(parse("")), [], "empty")


@scenario
def test_a3_local_provider_blocked_by():
    provider = LocalProvider(TMP / "origin-a3", "a3l.repo")
    one = provider.create_issue("a", "")
    eq(provider.blocked_by(one), [], "no file")
    (TMP / "origin-a3" / "flow3" / "issues" / f"{one}.blockedby.json").write_text("[7, 8]")
    eq(provider.blocked_by(one), [7, 8], "file")


FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as fh:
    fh.write(json.dumps(args) + "\n")
if os.environ.get("FAKE_GH_FAIL") or "repos/owner/name/issues/5/dependencies/blocked_by" not in args:
    sys.stderr.write("gh: failure\n")
    sys.exit(1)
found = [{"number": 7, "state": "open"}, {"number": 8, "state": "closed"}]
if "--jq" in args or "-q" in args:
    print("\n".join(str(i["number"]) for i in found))
else:
    print(json.dumps([found] if "--slurp" in args else found))
'''


@scenario
def test_a3_github_provider_blocked_by_uses_dependencies_api():
    fake = TMP / "fake-gh"
    fake.write_text(FAKE_GH)
    fake.chmod(0o755)
    os.environ["FAKE_GH_LOG"] = str(TMP / "gh.log")
    provider = GithubProvider("owner/name", gh_bin=str(fake))
    eq(provider.blocked_by(5), [7, 8], "numbers")
    first = json.loads((TMP / "gh.log").read_text().splitlines()[0])
    eq(first[0], "api", "argv")


# --- Acceptance 4 -----------------------------------------------------------

def ticket(issue, priority, requires=(), state="queued", minute=0):
    return {"issue": issue, "title": "t", "priority": priority, "epic": None, "state": state,
            "source": "tower", "added": f"2026-12-01T00:{minute:02d}:00+00:00",
            "requires": list(requires), "related": []}


@scenario
def test_a4_effective_priority_follows_chains_and_live_dependants_only():
    got = tickets.effective_priorities([ticket(1, "low"), ticket(2, "normal", [1]), ticket(3, "urgent", [2])])
    eq((got[1], got[2], got[3]), (100, 100, 100), "chain")
    got = tickets.effective_priorities([ticket(1, "high"), ticket(2, "low", [1])])
    eq((got[1], got[2]), (65, 10), "never lowered, never flows downward")
    got = tickets.effective_priorities([ticket(1, "low"), ticket(2, "normal", [1]), ticket(3, "high", [1])])
    eq(got[1], 65, "highest of several dependants")
    for state in ("done", "removed"):
        got = tickets.effective_priorities([ticket(1, "low"), ticket(2, "urgent", [1], state=state)])
        eq(got[1], 10, f"{state} dependant does not count")


@scenario
def test_a4_next_to_launch_orders_by_effective_priority():
    tks = [ticket(300, "normal"), ticket(234, "low", minute=1), ticket(123, "high", [234], minute=2)]
    pick = tickets.next_to_launch(tks, [], 1)
    eq([t["issue"] for t in pick["launch"]], [234], "required ticket first")
    eq(tks[1]["priority"], "low", "input not rewritten")


@scenario
def test_a4_orchestrator_launches_ahead_passes_priority_and_drops_back():
    repo = "a4.repo"
    tickets.add(repo, 300, "normal one")
    tickets.add(repo, 234, "low base", "low")
    tickets.add(repo, 123, "high dependant", "high", requires=[234])
    gw = Gateway()
    orch(repo, gw, max_running=1).tick(now())
    eq(gw.launched, [234], "ahead of the normal ticket")
    eq(gw.priorities, [65], "launch passes the effective priority")
    eq(rows(repo)[234]["priority"], 10, "never stored")

    repo = "a4b.repo"
    tickets.add(repo, 234, "low base", "low")
    tickets.add(repo, 300, "normal one")
    tickets.add(repo, 123, "high dependant", "high", requires=[234])
    tickets.remove(repo, 123)
    gw = Gateway()
    orch(repo, gw, max_running=1).tick(now())
    eq(gw.launched, [300], "drops back once the dependant is gone")


# --- Acceptance 5 -----------------------------------------------------------

@scenario
def test_a5_using_doc_describes_offers_and_import():
    text = (ROOT / "docs" / "tower" / "USING.md").read_text().lower()
    for needle in ("not queued", "--yes", "blocked by", "depends on", "github-link"):
        check(needle in text, f"USING.md does not mention {needle}")


# --- Contract ---------------------------------------------------------------

@scenario
def test_c_failed_lookup_keeps_given_requirement_and_invents_nothing():
    provider = Fake({1: ("root", "", "open")}, broken=[2])
    plan = addplan().build("c1.repo", 1, provider, title="root", requires=[2])
    eq(links(plan), {(1, 2): ("given", "unknown", False)}, "links")
    eq(plan["offers"], [], "offers")
    for key in ("accept", "decline"):
        eq([(p["issue"], p["requires"]) for p in plan[key]], [(1, [2])], key)


@scenario
def test_c_build_passes_title_priority_and_related_to_the_root():
    plan = addplan().build("c2.repo", 123, simple(), title="Mine", priority="high", requires=[234], related=[50])
    eq(plan["title"], "Mine", "title")
    for payload in (plan["accept"][-1], plan["decline"][0]):
        eq((payload["title"], payload["priority"], payload["related"]), ("Mine", 65, [50]), "root payload")


@scenario
def test_c_cli_adds_as_before_without_provider_or_findings():
    rc, _text, asked, err = run_cli(["add", "123", "--repo", "c3.repo", "--requires", "234"], None)
    eq((rc, asked), (0, 0), err)
    eq([(p["issue"], p["requires"]) for p in payloads("c3.repo")], [(123, [234])], "no provider")
    rc, _text, asked, err = run_cli(["add", "123", "--repo", "c4.repo"], simple())
    eq((rc, asked), (0, 0), err)
    eq([(p["issue"], p["title"]) for p in payloads("c4.repo")], [(123, "Dependant work")], "nothing found")


@scenario
def test_c_provider_for_unknown_repo_is_none():
    eq(addplan().provider_for("never-seen.repo"), None, "provider")


@scenario
def test_c_api_add_plan_writes_nothing_and_commands_apply_it():
    repo, provider = "c5.repo", imported()
    (Path(os.environ["TOWER_HOME"]) / repo).mkdir(parents=True, exist_ok=True)
    with provided(provider):
        status, plan = post("/api/add-plan", {"repo": repo, "issue": 123, "priority": "high"})
    eq(status, 200, plan)
    eq(offered(plan), [(234, "Body blocker"), (235, "Native blocker")], "offers")
    eq((payloads(repo), tickets.load(repo)), ([], []), "nothing written")
    o = orch(repo, Gateway(), provider, max_running=0)
    o.acquire()
    try:
        for payload in plan["accept"]:
            status, body = post("/api/command", {"repo": repo, "kind": "add", "payload": payload})
            eq(status, 200, body)
        summary = o.tick(now())
    finally:
        o.release()
    check(not summary["errors"] and not summary["rejected"], summary)
    eq(sorted(rows(repo)), [123, 234, 235], "queued")
    eq(rows(repo)[123]["requires_source"], {"234": "body", "235": "github-link"}, "sources stored")


@scenario
def test_c_api_add_plan_400_on_cycle_and_without_provider():
    (Path(os.environ["TOWER_HOME"]) / "c6.repo").mkdir(parents=True, exist_ok=True)
    provider = Fake({1: ("one", "Requires: #2", "open"), 2: ("two", "Requires: #1", "open")})
    with provided(provider):
        status, body = post("/api/add-plan", {"repo": "c6.repo", "issue": 1})
    eq(status, 400, body)
    check("cycle" in body["error"], body)
    with provided(None):
        status, body = post("/api/add-plan", {"repo": "c6.repo", "issue": 1})
    eq(status, 400, body)


h.summarize_and_exit()
