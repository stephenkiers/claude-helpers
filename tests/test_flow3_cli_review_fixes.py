#!/usr/bin/env python3
"""Review fixes for #1291 in flow3 run-anyway, remove, abandon and the not_fit recheck: a failed registry mark
moves the flow back, nothing-judged records are refused, an overridden flow is not removed, an abandoned not_fit
row is not relaunched by Tower, the recheck fetches before the run lock, launch_pending is public, and a failed
shutdown-entry drop only warns."""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import datetime
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-notfit-cli-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT, LOG = TMP / "fake-script.json", TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)
os.environ.pop("FLOW3_STAGES", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import cli, detach, heal, provider, repoconfig, runner, suitability, tickets, watch  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import worktree  # noqa: E402
from scripts.flow3.types import FlowState, StageResult, make_stop  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402

heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("flow3 cli review fixes")

YAML = 'provider: "local"\ncheck:\n  full: "true"\n'
ORIGIN, CLONE = TMP / "origin.git", TMP / "proj"
seeded_repo(TMP, ORIGIN, CLONE, {".claude/flow.yaml": YAML}, set_head=True)
repoconfig.external_config_file(CLONE).parent.mkdir(parents=True, exist_ok=True)
repoconfig.external_config_file(CLONE).write_text(YAML)
ISSUES = ORIGIN / "flow3" / "issues"
ISSUES.mkdir(parents=True)
REPO = repoconfig.repo_name(CLONE)

PLANNED, LAUNCHED = [], []


def plan(ctx):
    PLANNED.append(1)
    return StageResult("needs_human")


STAGES = {"worktree": worktree.run, "plan": plan}
# A live pid, so a launched driver that has not run yet does not look dead.
detach.launch_detached = lambda args, log: LAUNCHED.append(list(args)) or os.getpid()


def call(argv, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    old, sys.stdin = sys.stdin, io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(argv, stages=STAGES)
    finally:
        sys.stdin = old
    return rc, out.getvalue() + err.getvalue()


def drain():
    while LAUNCHED:
        call(LAUNCHED.pop(0))


def script(kind):
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": [
        {"role": "suitability", "output": {"ticket_kind": kind, "reason": "Because.", "steps": []}}]}))


def calls():
    return [json.loads(x) for x in LOG.read_text().splitlines()] if LOG.exists() else []


def roles():
    return [c["role"] for c in calls()]


_NUMBER = [10]


def ticket(body="Look into it.\n"):
    _NUMBER[0] += 1
    (ISSUES / ("%d.md" % _NUMBER[0])).write_text("# Ticket %d\n\n%s" % (_NUMBER[0], body))
    return _NUMBER[0]


def flow(n):
    return FlowDir.find(REPO, n)


def run(n):
    return call(["run", str(n), "--repo-root", str(CLONE)])


def parked(kind="investigation"):
    n = ticket()
    script(kind)
    rc, out = run(n)
    assert flow(n) is not None, out
    return n


def run_anyway(n, *flags):
    return call(["run-anyway", str(n), "--repo", REPO, *flags])


def remove(n):
    return call(["remove", str(n), "--repo", REPO])


def stop_class(n):
    stop = flow(n).flow_state().stop
    return stop.cls if stop else None


def record(n):
    return flow(n).data("suitability") or {}


def built(n):
    path = flow(n).get("worktree")
    return bool(path) and Path(str(path)).is_dir() and flow(n).flow_state().stage == "plan"


def row(n):
    return [r for r in tickets.load(REPO) if r["issue"] == n]


def snapshot(n):
    path = flow(n).path if flow(n) else None
    files = {str(p.relative_to(path)): p.read_bytes() for p in path.rglob("*")
             if p.is_file() and "lock" not in p.name} if path else None
    return path, files, row(n)


def refused(result):
    rc, out = result
    return rc != 0 and "invalid choice" not in out


def abandon(n):
    return call(["abandon", str(n), "--repo", REPO])


def files(path):
    return {str(p.relative_to(path)): p.read_bytes() for p in path.rglob("*") if p.is_file() and "lock" not in p.name}


class Patch:
    def __init__(self, obj, name, value):
        self.obj, self.name, self.value = obj, name, value

    def __enter__(self):
        self.old = getattr(self.obj, self.name)
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *exc):
        setattr(self.obj, self.name, self.old)


def test_remove_registry_failure():
    for label, exc in (("RegistryBusy", tickets.RegistryBusy("x")), ("OSError", OSError("disk"))):
        n = parked()
        tickets.add(REPO, n, "Ticket %d" % n)
        old = flow(n).path
        before = files(old)
        state_before = row(n)[0]["state"]

        def boom(repo, issue, exc=exc):
            raise exc
        with Patch(tickets, "remove", boom):
            rc, out = remove(n)
        h.test_result("remove with %s from the registry raises CliError, moves the flow back, row not removed" % label,
                      rc != 0 and "could not mark" in out and old.is_dir() and files(old) == before
                      and flow(n) is not None and stop_class(n) == "not_fit"
                      and [r["state"] for r in row(n)] == [state_before], "rc=%s %s %s" % (rc, row(n), out))


def test_run_anyway_nothing_judged():
    cases = {
        "no record": lambda f: f.set_data("suitability", None),
        "pending": lambda f: f.set_data("suitability", {"state": "pending"}),
        "no text hash": lambda f: f.set_data("suitability", {"state": "judged", "verdict": "not_fit",
                                                            "ticket_kind": "investigation", "text_sha": ""}),
        "unknown verdict, no hash": lambda f: f.set_data("suitability", {"state": "judged", "verdict": "bogus"}),
    }
    for name, mutate in cases.items():
        n = parked()
        mutate(flow(n))
        LAUNCHED.clear()
        before = files(flow(n).path)
        result = run_anyway(n)
        h.test_result("run-anyway with %s is refused and launches nothing" % name,
                      refused(result) and "nothing was judged" in result[1] and not LAUNCHED
                      and files(flow(n).path) == before, str(result))


def _overridden(n):
    flow(n).set_data("suitability", dict(suitability.read(flow(n)), state="overridden",
                                         override_sha=suitability.read(flow(n))["text_sha"]))


def _launch(n, pid, ts):
    (flow(n).path / watch.LAUNCH_FILE).write_text(json.dumps({"pid": pid, "ts": ts}))


def test_remove_overridden_refused():
    n = parked()
    _overridden(n)
    stop = flow(n).path / "stop.json"
    now = time.time()
    os.utime(stop, (now - 60, now - 60))  # the stop is older than the fresh launch below
    _launch(n, os.getpid(), now)
    before = files(flow(n).path)
    result = remove(n)
    h.test_result("remove of an overridden record whose driver is still starting is refused and changes nothing",
                  refused(result) and "run anyway" in result[1] and files(flow(n).path) == before, str(result))


def test_remove_overridden_without_launch_succeeds():
    n = parked()
    _overridden(n)
    result = remove(n)
    h.test_result("remove of an overridden record with no launch file removes the flow",
                  result[0] == 0 and flow(n) is None, str(result))

    n = parked()
    _overridden(n)
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()  # a pid that has exited
    now = time.time()
    _launch(n, child.pid, now)
    result = remove(n)
    h.test_result("remove of an overridden record whose launch pid is dead removes the flow",
                  result[0] == 0 and flow(n) is None, str(result))


class FakeGateway:
    def __init__(self):
        self.launches = []

    def run_detached(self, repo_root, issue, title, priority, repo=None):
        self.launches.append(issue)
        return {"exit": 0, "stdout": "", "stderr": ""}


def test_abandon_not_fit_not_relaunched():
    n = parked()
    tickets.add(REPO, n, "Ticket %d" % n)
    long_ago = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=watch.LAUNCH_GRACE_SECS + 600)
    tickets.mark_launched(REPO, n, long_ago)
    rc, out = abandon(n)
    gw = FakeGateway()
    orch = Orchestrator(REPO, str(CLONE), gw, {}, issue_states=lambda nums: {x: "open" for x in nums},
                        close_issue=lambda x: None)
    res = orch.tick(datetime.datetime.now(datetime.timezone.utc))
    h.test_result("abandon of a launched not_fit row leaves it removed after a Tower tick, with no relaunch",
                  rc == 0 and [r["state"] for r in row(n)] == ["removed"] and gw.launches == []
                  and n not in res["launched"] and not res["launch_errors"], "rc=%s %s %s %s" % (rc, row(n), res, out))


def test_abandon_any_stop_not_relaunched():
    n = parked()
    flow(n).set_flow_state(FlowState(stage="implement", status="stopped",
                                     stop=make_stop("check", "check failed", "implement", "resume")))
    tickets.add(REPO, n, "Ticket %d" % n)
    long_ago = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=watch.LAUNCH_GRACE_SECS + 600)
    tickets.mark_launched(REPO, n, long_ago)
    rc, out = abandon(n)
    gw = FakeGateway()
    orch = Orchestrator(REPO, str(CLONE), gw, {}, issue_states=lambda nums: {x: "open" for x in nums},
                        close_issue=lambda x: None)
    orch.tick(datetime.datetime.now(datetime.timezone.utc))
    h.test_result("abandon of an ordinary stopped ticket leaves its row removed, with no relaunch after the grace",
                  rc == 0 and [r["state"] for r in row(n)] == ["removed"] and gw.launches == [],
                  "rc=%s %s %s %s" % (rc, row(n), gw.launches, out))


class Spy:
    """Wraps the real provider; records whether .run.lock was held during get_issue."""

    def __init__(self, inner, lock_path, during=None):
        self.inner, self.lock_path, self.during, self.held = inner, lock_path, during, None

    def get_issue(self, number):
        try:
            with nonblocking_flock(self.lock_path):
                self.held = False
        except Exception:
            self.held = True
        if self.during:
            self.during()
        return self.inner.get_issue(number)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def test_recheck_fetches_before_lock():
    n = parked()
    lock = flow(n).path / ".run.lock"
    real = provider.for_repo
    spy = []

    def install(during=None):
        def for_repo(root, cfg):
            s = Spy(real(root, cfg), lock, during)
            spy.append(s)
            return s
        return Patch(provider, "for_repo", for_repo)

    script("investigation")
    with install():
        rc, out = run(n)
    h.test_result("run on an unchanged not_fit flow fetches the ticket without holding .run.lock, then compares the hash",
                  rc == 0 and spy[-1].held is False and roles() == [] and "unchanged" in out, "%s %s" % (spy[-1].held, out))

    # The flow stops being not_fit between the fetch and the lock: refused, nothing resumed.
    def resume_elsewhere():
        flow(n).set_flow_state(FlowState(stage="implement", status="running"))
    with install(resume_elsewhere):
        result = run(n)
    h.test_result("the recheck re-reads the flow state under the lock and refuses a flow that is no longer not_fit",
                  refused(result) and spy[-1].held is False and not LAUNCHED, str(result))

    # A changed text is compared under the lock and marks the check pending.
    m = parked()
    (ISSUES / ("%d.md" % m)).write_text("# Ticket %d\n\nCHANGED text.\n" % m)
    script("investigation")
    lock = flow(m).path / ".run.lock"
    first = len(spy)
    with install():
        run(m)
    h.test_result("a changed ticket text is detected after the fetch and judged again once",
                  spy[first].held is False and roles() == ["suitability"], str(roles()))


def test_recheck_flow_moved_during_fetch():
    n = parked()
    real = provider.for_repo
    old = flow(n).path
    moved = TMP / ("moved-%d" % n)
    calls_seen = []

    class Mover:
        # _title_for fetches first (call 1); the recheck's fetch is call 2, and the flow moves away during it.
        def __init__(self, inner):
            self.inner = inner

        def get_issue(self, number):
            calls_seen.append(1)
            if len(calls_seen) == 2:
                os.rename(str(old), str(moved))
            return self.inner.get_issue(number)

        def __getattr__(self, name):
            return getattr(self.inner, name)

    script("investigation")
    with Patch(provider, "for_repo", lambda root, cfg: Mover(real(root, cfg))):
        rc, out = run(n)
    h.test_result("a flow removed during the ticket fetch is refused with 'no flow for issue', no traceback, no launch",
                  refused((rc, out)) and "no flow for issue" in out and "Traceback" not in out and not LAUNCHED
                  and moved.is_dir(), "rc=%s %s" % (rc, out))


def test_create_pending_in_same_write():
    seen = []

    def read_state(repo, issue, title, **kwargs):
        seen.append(FlowDir.find(repo, issue).data(suitability.RECORD_KEY).get("state"))

    n = ticket()
    with Patch(tickets, "ensure", read_state):
        made = FlowDir.create(REPO, n, "Ticket %d" % n, CLONE, data=suitability.pending_record())
    h.test_result("create with the pending data holds state pending on disk when tickets.ensure runs",
                  seen == ["pending"] and suitability.read(made) == {"state": "pending"}, str(seen))

    m = ticket()
    with Patch(tickets, "ensure", lambda repo, issue, title, **kwargs: None):
        plain = FlowDir.create(REPO, m, "Ticket %d" % m, CLONE)
    h.test_result("create without data leaves no suitability record",
                  suitability.read(plain) is None, str(plain.data(suitability.RECORD_KEY)))


def test_launch_pending_public():
    h.test_result("watch.launch_pending is public and _launch_pending is the same function",
                  callable(watch.launch_pending) and watch._launch_pending is watch.launch_pending and
                  "launch_pending" in open(watch.__file__).read().split("__all__")[0] + "launch_pending", "")
    n = parked()
    h.test_result("launch_pending is False with no launch record", watch.launch_pending(flow(n)) is False, "")
    watch.mark_launched(flow(n), os.getpid())
    h.test_result("launch_pending is True for a fresh launch with a live pid, through both names",
                  watch.launch_pending(flow(n)) is True and watch._launch_pending(flow(n)) is True, "")


def test_forget_parked_warn_only():
    def boom(repo, issue):
        raise RuntimeError("shutdown record unreadable")
    n = parked()
    with Patch(cli.shutdown, "forget", boom):
        rc, out = remove(n)
    h.test_result("remove still succeeds when dropping the shutdown entry fails, with a warning",
                  rc == 0 and "could not drop" in out and flow(n) is None, "rc=%s %s" % (rc, out))
    n = parked()
    with Patch(cli.shutdown, "forget", boom):
        rc, out = abandon(n)
    h.test_result("abandon still succeeds when dropping the shutdown entry fails, with a warning",
                  rc == 0 and "could not drop" in out and flow(n) is None, "rc=%s %s" % (rc, out))


rc, out = call(["doctor", "--repo-root", str(CLONE)])
h.test_result("doctor passes in the sandbox", rc == 0, out)

for scenario in (test_remove_registry_failure, test_run_anyway_nothing_judged, test_remove_overridden_refused,
                 test_remove_overridden_without_launch_succeeds,
                 test_abandon_not_fit_not_relaunched, test_abandon_any_stop_not_relaunched, test_recheck_fetches_before_lock,
                 test_recheck_flow_moved_during_fetch, test_create_pending_in_same_write,
                 test_launch_pending_public, test_forget_parked_warn_only):
    try:
        scenario()
    except Exception as exc:  # report a crash as a failure and still run the other scenarios
        h.test_result(scenario.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
