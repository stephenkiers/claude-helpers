#!/usr/bin/env python3
"""T12-T14: `flow3 run-anyway`, `flow3 remove` and `flow3 run` on a not_fit flow. The real CLI, engine and
worktree stage, with a stub plan stage and the fake claude binary. One sandbox repo, a new ticket per case."""

import _test_harness  # noqa: F401  (isolates direct runs)

import contextlib
import io
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-notfit-cli-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT, LOG = TMP / "fake-script.json", TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)
os.environ.pop("FLOW3_STAGES", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import cli, detach, heal, questions, repoconfig, runner, tickets  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import worktree  # noqa: E402
from scripts.flow3.types import FlowState, StageResult, make_stop  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402

heal._sleep = runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("flow3 cli not_fit")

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
    run(n)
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


def test_run_anyway():
    rc, out = call(["doctor", "--repo-root", str(CLONE)])
    h.test_result("doctor passes in the sandbox", rc == 0, out)

    # T12: a wrong sha is refused; the recorded one resumes, once, even when sent twice
    n = parked()
    sha = record(n).get("text_sha", "")
    before = snapshot(n)
    result = run_anyway(n, "--text-sha", "0" * 64)
    h.test_result("T12 run-anyway with a different sha is refused and changes nothing",
                  refused(result) and not LAUNCHED and snapshot(n) == before, str(result))

    script("investigation")
    PLANNED.clear()
    rc, out = run_anyway(n, "--text-sha", sha)
    run_anyway(n, "--text-sha", sha)
    drivers = len(LAUNCHED) + len(PLANNED)
    drain()
    h.test_result("T12 run-anyway sent twice starts one driver and the flow gets past the check",
                  rc == 0 and drivers == 1 and built(n) and record(n).get("state") == "overridden",
                  "rc=%s drivers=%s %s" % (rc, drivers, out))
    call(["resume", REPO, str(n)])
    h.test_result("T12 run-anyway and a later resume make no suitability call", roles() == [], str(roles()))

    before = snapshot(n)
    result = run_anyway(n, "--text-sha", sha)
    h.test_result("T12 run-anyway on a flow that is not a stopped not_fit flow is refused",
                  refused(result) and not LAUNCHED and snapshot(n) == before, str(result))
    result = remove(n)
    h.test_result("T13 remove of a flow already resumed by run-anyway is refused",
                  refused(result) and snapshot(n) == before, str(result))

    n = parked("unsure")
    before = snapshot(n)
    result = remove(n)
    h.test_result("T13 remove of a flow waiting on a card is refused",
                  flow(n).flow_state().status == "waiting_human" and refused(result) and snapshot(n) == before,
                  str(result))
    cards = (questions.open_batch(flow(n)) or {}).get("cards") or [{}]
    call(["answer", str(n), "--repo", REPO, "--wait"], stdin="%s: dont_build\n" % cards[0].get("id"))
    drain()
    declined = record(n).get("state") == "declined" and stop_class(n) == "not_fit"
    rc, out = run_anyway(n)
    drain()
    h.test_result("T12 run-anyway on a declined flow works", declined and rc == 0 and built(n),
                  "declined=%s rc=%s %s" % (declined, rc, out))


def test_remove_and_rerun():
    # T13: states that are not a stopped not_fit flow
    for name, state in (
            ("running", FlowState(stage="implement", status="running")),
            ("at the merge gate", FlowState(stage="merge", status="merge_gate")),
            ("stopped for another class", FlowState(stage="worktree", status="stopped", stop=make_stop(
                "dependency", "Waiting on #1.", "worktree", "resume")))):
        n = ticket()
        FlowDir.create(REPO, n, "Ticket %d" % n, CLONE).set_flow_state(state)
        before = snapshot(n)
        result = remove(n)
        h.test_result("T13 remove of a flow %s is refused and changes nothing" % name,
                      refused(result) and snapshot(n) == before, str(result))

    n = parked()
    before = snapshot(n)
    with nonblocking_flock(flow(n).path / ".run.lock"):
        rc, out = remove(n)
    h.test_result("T13 remove while the run lock is held fails as busy",
                  rc != 0 and "FlowBusy" in out and snapshot(n) == before, out)

    # T14: unchanged text is not judged again; a changed body or comment is, once
    script("investigation")
    rc, out = run(n)
    h.test_result("T14 run on an unchanged not_fit flow shows the verdict and both commands, with no model call",
                  roles() == [] and "run-anyway" in out and "remove" in out
                  and ("investigation" in out or "not_fit" in out), "%s %s" % (roles(), out))
    (ISSUES / ("%d.md" % n)).write_text("# Ticket %d\n\nEDITED-BODY text.\n" % n)
    script("investigation")
    run(n)
    h.test_result("T14 an edited body gets exactly one call on the new text",
                  roles() == ["suitability"] and "EDITED-BODY" in calls()[0]["prompt"]
                  and stop_class(n) == "not_fit", "%s %s" % (roles(), stop_class(n)))
    (ISSUES / ("%d.comments.json" % n)).write_text(json.dumps(
        [{"author": "mallory", "association": "none", "created": "2026-01-01", "body": "NEW-COMMENT"}]))
    script("build")
    rc, out = run(n)
    drain()
    h.test_result("T14 a new comment gets exactly one call on the new text",
                  roles() == ["suitability"] and "NEW-COMMENT" in calls()[0]["prompt"] and built(n),
                  "%s %s" % (roles(), out))

    # T13: remove, then queue and run the issue again
    n = parked()
    old = flow(n).path
    rc, out = remove(n)
    h.test_result("T13 remove moves a not_fit flow aside and marks its row removed",
                  rc == 0 and not old.exists() and flow(n) is None
                  and [r["state"] for r in row(n)] == ["removed"], "rc=%s %s %s" % (rc, row(n), out))
    script("investigation")
    tickets.add(REPO, n, "Ticket %d" % n)
    run(n)
    h.test_result("T13 re-added and run: a fresh flow with exactly one suitability call",
                  flow(n) is not None and roles() == ["suitability"] and stop_class(n) == "not_fit",
                  "%s %s" % (roles(), flow(n)))


for scenario in (test_run_anyway, test_remove_and_rerun):
    try:
        scenario()
    except Exception as exc:  # report a crash as a failure and still run the other scenario
        h.test_result(scenario.__name__, False, "%s: %s" % (type(exc).__name__, exc))

h.summarize_and_exit()
