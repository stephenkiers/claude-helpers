#!/usr/bin/env python3
"""Spec tests for Tower ticket ``requires`` / ``related`` / ``required_by`` (issue #783).

No gh and no network: GitHub is a LocalProvider, a fake callable, or a fake gh script.
Prefixes: A1-A6 are the issue's Acceptance lines in order; C is the interface contract.
"""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import datetime
import io
import json
import logging
import os
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402


TMP = Path(temp_dir(prefix="tower-requires-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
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

h = Harness("Tower requires/related (#783)")
NOW = datetime.datetime(2026, 12, 4, 12, 0, tzinfo=datetime.timezone.utc)


def check(cond: object, msg: object = "") -> None:
    if not cond:
        raise AssertionError(str(msg))


def eq(got: object, want: object, label: str = "") -> None:
    check(got == want, f"{label}: got {got!r}, want {want!r}")


def raises(exc: type, fn) -> None:
    try:
        fn()
    except exc:
        return
    raise AssertionError(f"expected {exc.__name__}")


def scenario(fn):
    try:
        fn()
    except BaseException:  # keep going: one missing signature must not hide the rest
        h.test_result(fn.__name__, False, traceback.format_exc())
    else:
        h.test_result(fn.__name__, True)
    return fn


class Gateway:
    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self.launched: list[int] = []

    def run_detached(self, repo_root, issue, title, priority, repo=None):
        if not self.dry_run:
            self.launched.append(issue)
        return {"argv": [], "exit": None if self.dry_run else 0, "stdout": "", "stderr": "",
                "dry_run": self.dry_run}


class States:
    """Fake issue-state lookup that records every call."""

    def __init__(self, states=None, error: Exception | None = None) -> None:
        self.states = dict(states or {})
        self.error = error
        self.calls: list[list[int]] = []

    def __call__(self, numbers):
        self.calls.append(list(numbers))
        if self.error is not None:
            raise self.error
        return {n: self.states[n] for n in numbers if n in self.states}


def make_flow(repo: str, issue: int, status: str = "done", stage: str = "done") -> FlowDir:
    flow = FlowDir.create(repo, issue, f"Issue {issue}", TMP / "root")
    flow.set_flow_state(FlowState(stage=stage, status=status))
    flow.event("start", note="fake")
    return flow


def orch(repo: str, gateway: Gateway, states: States) -> Orchestrator:
    return Orchestrator(repo, TMP / "root", gateway, cfg={"max_running": 10}, issue_states=states,
                        merge_evidence=lambda numbers: {"merged": list(numbers), "unverified": {}})


def row(repo: str, issue: int) -> dict:
    return next(r for r in tickets.load(repo) if r["issue"] == issue)


def app() -> "tower_server.TowerApp":
    return tower_server.TowerApp(8765, dist_dir=None)


def snap_rows(repo: str) -> dict:
    snap = app().snapshot()
    check(not snap.get("repo_errors", {}).get(repo), snap.get("repo_errors"))
    return {r["issue"]: r for r in snap["tickets"][repo]}


def detail(repo: str, flow: FlowDir) -> dict:
    """The /api/flow detail through the real request handler (no socket)."""
    server = app()
    out = server._flow({"repo": [repo], "flow": [Path(flow.path).name]})
    if isinstance(out, tuple):
        out = next(x for x in out if isinstance(x, (dict, bytes)))
    if isinstance(out, bytes):
        out = json.loads(out)
    return out


def find_fields(obj):
    """The dict inside the flow detail that carries the three relation fields."""
    if isinstance(obj, dict):
        if {"requires", "required_by", "related"} <= set(obj):
            return obj
        for value in obj.values():
            found = find_fields(value)
            if found is not None:
                return found
    return None


def by_issue(items: list[dict]) -> dict:
    return {i["issue"]: (i["met"], i["why"]) for i in items}


# --- Acceptance 1 -----------------------------------------------------------

@scenario
def test_a1_open_requirement_blocks_until_closed_on_github():
    repo = "a1.repo"
    provider = LocalProvider(TMP / "origin-a1", repo)
    need = provider.create_issue("needed", "body")
    states = States()
    states_fn = lambda numbers: (states.calls.append(list(numbers)), provider.issue_states(numbers))[1]  # noqa: E731
    tickets.add(repo, 40, "dependent", requires=[need])
    gw = Gateway()
    o = Orchestrator(repo, TMP / "root", gw, cfg={"max_running": 10}, issue_states=states_fn,
                     merge_evidence=lambda numbers: {"merged": list(numbers), "unverified": {}})
    first = o.tick(NOW)
    eq(gw.launched, [], "open requirement")
    check(not first["launched"], first)
    (TMP / "origin-a1" / "flow3" / "issues" / f"{need}.closed").write_text("")
    o.tick(NOW + datetime.timedelta(seconds=30))
    eq(gw.launched, [40], "launches on the next tick")
    eq(states.calls, [[need], [need]], "one lookup per tick")


# --- Acceptance 2 -----------------------------------------------------------

@scenario
def test_a2_requirement_with_done_flow_starts_without_lookup():
    repo = "a2.repo"
    make_flow(repo, 10)
    tickets.add(repo, 11, "dependent", requires=[10])
    gw, states = Gateway(), States()
    orch(repo, gw, states).tick(NOW)
    eq(gw.launched, [11], "done flow meets requirement")
    eq(states.calls, [], "no lookup when every requirement is met by a done flow")


@scenario
def test_a2_next_to_launch_done_closed_and_stopped():
    base = {"title": "t", "priority": "normal", "epic": None, "state": "queued", "source": "tower",
            "added": "2026-12-01T00:00:00+00:00", "related": []}
    tks = [dict(base, issue=2, requires=[1])]
    pick = lambda flows, **kw: tickets.next_to_launch(tks, flows, 5, **kw)  # noqa: E731
    eq([t["issue"] for t in pick([{"issue": 1, "status": "done"}])["launch"]], [2], "done")
    eq(pick([])["launch"], [], "unmet")
    eq([t["issue"] for t in pick([], closed={1}, merged={1})["launch"]], [2], "closed and merged")
    eq(pick([], closed={1})["launch"], [], "closed without a merge")
    stopped = [{"issue": 1, "status": "stopped"}]
    eq(pick(stopped), {"launch": [], "blocked": [{"issue": 2, "blocker": 1, "why": "stopped",
                                                 "message": "#1's flow stopped; resume or fix it"}]}, "stopped")
    met = pick(stopped, closed={1}, merged={1})
    eq(([t["issue"] for t in met["launch"]], met["blocked"]), ([2], []), "stopped but merged")


# --- Acceptance 3 -----------------------------------------------------------

@scenario
def test_a3_requirement_status_marks_met_and_why():
    flows = [{"issue": 1, "status": "done"}, {"issue": 3, "status": "stopped"}]
    got = tickets.requirement_status([1, 2, 3, 4, 5], flows, {2: "closed", 4: "open"}, merged={2})
    eq([i["issue"] for i in got], [1, 2, 3, 4, 5], "every requirement listed, in order")
    eq(by_issue(got), {1: (True, "merged"), 2: (True, "merged"), 3: (False, "stopped"),
                       4: (False, "open"), 5: (False, "unknown")}, "status")


@scenario
def test_a3_met_requirements_stay_on_row_and_snapshot():
    repo = "a3.repo"
    make_flow(repo, 10)
    tickets.add(repo, 12, "dependent", requires=[10, 20, 30], related=[50])
    gw, states = Gateway(), States({20: "closed", 30: "open"})
    orch(repo, gw, states).tick(NOW)
    eq(row(repo, 12)["requires"], [10, 20, 30], "stored row keeps met requirements")
    got = snap_rows(repo)[12]
    eq(by_issue(got["requires"]), {10: (True, "merged"), 20: (True, "merged"), 30: (False, "open")}, "api")
    eq(got["related"], [50], "related")
    eq(got["required_by"], [], "required_by")
    eq(len(states.calls), 1, "server never calls the lookup")


@scenario
def test_a3_flow_detail_carries_the_three_fields():
    repo = "a3d.repo"
    make_flow(repo, 10)
    flow = make_flow(repo, 12, status="running", stage="fix")
    tickets.add(repo, 12, "adopted", requires=[10, 20], related=[50])
    tickets.add(repo, 14, "later", requires=[12])
    orch(repo, Gateway(), States({20: "closed"})).tick(NOW)
    got = find_fields(detail(repo, flow))
    check(got is not None, "detail has no requires/required_by/related")
    eq(by_issue(got["requires"]), {10: (True, "merged"), 20: (True, "merged")}, "requires")
    eq(got["required_by"], [14], "required_by")
    eq(got["related"], [50], "related")


# --- Acceptance 4 -----------------------------------------------------------

@scenario
def test_a4_required_by_chain_and_fan_in():
    repo = "a4.repo"
    tickets.add(repo, 1, "base")
    tickets.add(repo, 2, "chain mid", requires=[1])
    tickets.add(repo, 3, "chain end", requires=[2])
    tickets.add(repo, 6, "fan b", requires=[1])
    tickets.add(repo, 5, "fan a", requires=[1])
    got = tickets.required_by(tickets.load(repo))
    eq({k: v for k, v in got.items() if v}, {1: [2, 5, 6], 2: [3]}, "required_by")
    api = snap_rows(repo)
    eq([api[i]["required_by"] for i in (1, 2, 3)], [[2, 5, 6], [3], []], "api required_by")
    raw = json.loads(tickets.registry_path(repo).read_text())
    check(all("required_by" not in r for r in raw), "required_by must not be stored")
    tickets.remove(repo, 6)
    eq(tickets.required_by(tickets.load(repo))[1], [2, 5], "removed rows excluded")


# --- Acceptance 5 -----------------------------------------------------------

def write_old_registry(repo: str) -> Path:
    path = tickets.registry_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    base = {"priority": "normal", "epic": None, "state": "queued", "source": "tower"}
    path.write_text(json.dumps([
        dict(base, issue=1, title="one", depends_on=[], added="2026-12-01T00:00:00+00:00"),
        dict(base, issue=2, title="two", depends_on=[1], added="2026-12-01T00:00:01+00:00"),
    ]))
    return path


@scenario
def test_a5_old_depends_on_rows_load_as_requires_and_convert_on_write():  # depends_on kept one release
    repo = "a5.repo"
    path = write_old_registry(repo)
    eq([(r["requires"], r["related"]) for r in tickets.load(repo)], [([], []), ([1], [])], "load")
    check(all("depends_on" not in r for r in tickets.load(repo)), "depends_on still returned")
    tickets.set_priority(repo, 1, "high")
    raw = json.loads(path.read_text())
    eq([r["depends_on"] for r in raw], [r["requires"] for r in raw], "depends_on mirrors requires on disk")
    eq({r["issue"]: r["requires"] for r in raw}, {1: [], 2: [1]}, "converted")


@scenario
def test_a5_old_registry_launches_as_before():
    repo = "a5l.repo"
    write_old_registry(repo)
    gw = Gateway()
    o = orch(repo, gw, States({1: "open"}))
    o.tick(NOW)
    eq(gw.launched, [1], "only the unblocked ticket")
    make_flow(repo, 1)
    o.tick(NOW + datetime.timedelta(seconds=30))
    eq(gw.launched, [1, 2], "dependant after done")


@scenario
def test_a5_pending_add_command_with_depends_on_reads_as_requires():
    repo = "a5c.repo"
    commands.submit(repo, "add", {"issue": 8, "title": "old", "priority": "normal",
                                  "depends_on": [7]}, ttl_secs=3600)
    summary = orch(repo, Gateway(), States({7: "open"})).tick(datetime.datetime.now(datetime.timezone.utc))
    check(not summary["rejected"] and not summary["errors"], summary)
    eq(row(repo, 8)["requires"], [7], "requires")


# --- Acceptance 6 -----------------------------------------------------------

@scenario
def test_a6_using_doc_describes_requires_and_related():
    text = (ROOT / "docs" / "tower" / "USING.md").read_text()
    for needle in ("requires", "related", "--requires", "--related"):
        check(needle in text, f"USING.md does not mention {needle}")
    check("--after" not in text, "USING.md still documents --after")


# --- Contract ---------------------------------------------------------------

@scenario
def test_c_add_and_ensure_take_requires_and_related():
    repo = "c1.repo"
    tickets.add(repo, 1, "a", "normal", [9], None, [8])
    tickets.ensure(repo, 2, "b", state="queued", source="tower", requires=[1], related=[3])
    for issue, want in ((1, ([9], [8])), (2, ([1], [3]))):
        got = row(repo, issue)
        eq((got["requires"], got["related"]), want, f"row {issue}")
        check("depends_on" not in got, "depends_on in row")
    raises(TypeError, lambda: tickets.add(repo, 5, "x", depends_on=[1]))
    raises(TypeError, lambda: tickets.ensure(repo, 6, "x", state="queued", source="tower", depends_on=[1]))


@scenario
def test_c_cycle_check_covers_requires_only():
    repo = "c2.repo"
    raises(ValueError, lambda: tickets.add(repo, 1, "self", requires=[1]))
    tickets.add(repo, 2, "a", requires=[3])
    raises(ValueError, lambda: tickets.add(repo, 3, "b", requires=[2]))
    tickets.add(repo, 4, "r1", related=[5])
    tickets.add(repo, 5, "r2", related=[4])
    tickets.add(repo, 6, "mixed", requires=[7])
    tickets.add(repo, 7, "mixed back", related=[6])


@scenario
def test_c_one_batched_lookup_per_tick():
    repo = "c3.repo"
    make_flow(repo, 10)
    tickets.add(repo, 1, "a", requires=[10, 20, 21], related=[99])
    tickets.add(repo, 2, "b", requires=[21, 22])
    tickets.add(repo, 3, "gone", requires=[77])
    tickets.remove(repo, 3)
    states = States({20: "open", 21: "open", 22: "open"})
    orch(repo, Gateway(), states).tick(NOW)
    eq(len(states.calls), 1, "calls")
    eq(sorted(states.calls[0]), [20, 21, 22], "numbers")


@scenario
def test_c_no_lookup_without_requirements():
    repo = "c4.repo"
    tickets.add(repo, 1, "a", related=[5])
    states = States()
    orch(repo, Gateway(), states).tick(NOW)
    eq(states.calls, [], "calls")


@scenario
def test_c_failed_lookup_fails_closed_logs_and_tick_continues():
    repo = "c5.repo"
    tickets.add(repo, 1, "blocked", requires=[20])
    tickets.add(repo, 2, "free")
    records: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Capture()
    names = ("", "tower", "flow3", "scripts.tower.orchestrator")
    for name in names:
        logging.getLogger(name).addHandler(handler)
    try:
        gw = Gateway()
        orch(repo, gw, States(error=ProviderError("boom"))).tick(NOW)
    finally:
        for name in names:
            logging.getLogger(name).removeHandler(handler)
    eq(gw.launched, [2], "blocked stays blocked, the rest launches")
    check(any(r.levelno == logging.WARNING for r in records), [r.getMessage() for r in records])
    eq(by_issue(snap_rows(repo)[1]["requires"]), {20: (False, "unknown")}, "api")


@scenario
def test_c_default_lookup_fails_closed():
    repo = "c6.repo"
    tickets.add(repo, 1, "blocked", requires=[20])
    gw = Gateway()
    old = os.environ.get("FLOW3_GH_BIN")
    os.environ["FLOW3_GH_BIN"] = "/usr/bin/false"
    try:
        Orchestrator(repo, TMP / "root", gw, cfg={"max_running": 10}).tick(NOW)
    finally:
        if old is None:
            os.environ.pop("FLOW3_GH_BIN")
        else:
            os.environ["FLOW3_GH_BIN"] = old
    eq(gw.launched, [], "no launch")


@scenario
def test_c_dry_run_reports_would_be_launches():
    repo = "c7.repo"
    tickets.add(repo, 1, "a", requires=[20])
    states = States({20: "open"})
    o = orch(repo, Gateway(dry_run=True), states)
    check(not o.tick(NOW)["dry_run_launches"], "open requirement must not be reported")
    states.states[20] = "closed"
    reported = o.tick(NOW + datetime.timedelta(seconds=30))["dry_run_launches"]
    check(reported, "closed requirement should be reported")


@scenario
def test_c_local_provider_issue_states():
    provider = LocalProvider(TMP / "origin-c8", "c8.repo")
    one, two = provider.create_issue("a", ""), provider.create_issue("b", "")
    (TMP / "origin-c8" / "flow3" / "issues" / f"{two}.closed").write_text("")
    eq(provider.issue_states([one, two, 999]), {one: "open", two: "closed"}, "states")


FAKE_GH = r'''#!/usr/bin/env python3
import json, os, re, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as fh:
    fh.write(json.dumps(args) + "\n")
if os.environ.get("FAKE_GH_FAIL") or args[:2] != ["api", "graphql"] or "-R" in args:
    sys.stderr.write("gh: failure\n")
    sys.exit(1)
fields = dict(a.split("=", 1) for a in args if "=" in a)
query = fields.get("query", "")
known = {1: "OPEN", 2: "CLOSED"}
repo, errors = {}, []
for alias, kind, num in re.findall(r"(\w+)\s*:\s*(issue\w*)\s*\(\s*number\s*:\s*(\d+|\$\w+)", query):
    n = int(fields[num[1:]] if num.startswith("$") else num)
    repo[alias] = {"__typename": "Issue", "number": n, "state": known[n]} if n in known else None
    if n not in known:
        errors.append({"type": "NOT_FOUND", "path": ["repository", alias],
                       "message": "Could not resolve to an Issue with the number of %d." % n})
out = {"data": {"repository": repo}}
if errors:
    out["errors"] = errors
print(json.dumps(out))
sys.exit(1 if errors else 0)
'''


@scenario
def test_c_github_provider_one_graphql_call():
    fake = TMP / "fake-gh"
    fake.write_text(FAKE_GH)
    fake.chmod(0o755)
    log = TMP / "gh.log"
    os.environ["FAKE_GH_LOG"] = str(log)
    provider = GithubProvider("owner/name", gh_bin=str(fake))
    eq(provider.issue_states([1, 2, 999]), {1: "open", 2: "closed"}, "states")
    calls = [json.loads(x) for x in log.read_text().splitlines()]
    eq(len(calls), 1, "one gh call")
    eq(calls[0][:2], ["api", "graphql"], "argv")
    os.environ["FAKE_GH_FAIL"] = "1"
    try:
        raises(ProviderError, lambda: provider.issue_states([1]))
    finally:
        del os.environ["FAKE_GH_FAIL"]


@scenario
def test_c_cli_requires_and_related_flags():
    repo = "c9.repo"
    out, err = io.StringIO(), io.StringIO()
    rc = cli.main(["add", "42", "--repo", repo, "--requires", "40,41", "--related", "50"],
                  stdout=out, stderr=err)
    eq(rc, 0, err.getvalue())
    payload = commands.pending(repo)[0]["payload"]
    eq((payload["requires"], payload["related"]), ([40, 41], [50]), "payload")
    check("depends_on" not in payload, payload)
    orch(repo, Gateway(), States({40: "open"})).tick(datetime.datetime.now(datetime.timezone.utc))
    eq((row(repo, 42)["requires"], row(repo, 42)["related"]), ([40, 41], [50]), "row")


@scenario
def test_c_cli_after_is_removed():
    repo = "c10.repo"
    try:
        rc = cli.main(["add", "42", "--repo", repo, "--after", "40"], stdout=io.StringIO(), stderr=io.StringIO())
    except SystemExit as exc:
        rc = exc.code
    check(rc != 0, "--after still accepted")
    eq(len(commands.pending(repo)), 0, "nothing submitted")


@scenario
def test_c_add_payload_validation():
    good = {"issue": 1, "title": "t", "priority": "normal", "requires": [2], "related": [3]}
    commands.validate("add", good)
    raises(ValueError, lambda: commands.validate("add", dict(good, requires=["2"])))
    raises(ValueError, lambda: commands.validate("add", dict(good, related="3")))


h.summarize_and_exit()
