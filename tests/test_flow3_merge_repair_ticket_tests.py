#!/usr/bin/env python3
"""
A merge repair proves the ticket's own tests on the repaired tree before it goes back to the merge gate.

Local provider with a temp bare origin and the fake claude. No network.
Run with: python3 tests/test_flow3_merge_repair_ticket_tests.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import re
import sys
import traceback
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-repairtickets-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "check-queue")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("CLAUDE_MERGE_LINE_HELD", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, engine, gitops, heal, mergegate, runner, stages  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Event, FlowState, StageResult  # noqa: E402

h = Harness("flow3 merge repair ticket tests")
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
mergegate._sleep = lambda s: None  # type: ignore[assignment]

# The repo's full check: red while the branch's x.txt is not "fixed". The base has no x.txt.
OWN_PY = '''import sys
from pathlib import Path
x = Path("x.txt")
if x.exists() and x.read_text() != "fixed\\n":
    print("FAILED tests/test_own.py::test_one - assert 1 == 2")
    sys.exit(1)
'''
# The ticket's own test, which the full check does not run: red while y.txt is not "ok".
TICKET = "tests/test_t.py"
TICKET_PY = '''import sys
from pathlib import Path
if Path("y.txt").read_text() != "ok\\n":
    print("FAILED tests/test_t.py::test_t - y is not ok")
    sys.exit(1)
def test_t():
    pass
'''


def merge_red(name: str, has_tests: bool) -> "tuple[FlowDir, Path]":
    """Merge a ticket whose full check is red and whose fixer turns it green; its own test stays red."""
    yml = ["provider: local", "check:", "  fast: 'python3 tests/test_own.py'", "  full: 'python3 tests/test_own.py'",
           "  confirm_red: false", "  sweep_every: 0"]
    if has_tests:
        yml.append("  tests: 'python3 {files}'")
    origin, clone, wt = TMP / (name + "-origin.git"), TMP / name, TMP / (name + "-wt")
    base = fresh_repo(TMP, origin, clone, {".claude/flow.yaml": "\n".join(yml) + "\n",
                                           "tests/test_own.py": OWN_PY}, set_head=True)
    (origin / "flow3" / "issues").mkdir(parents=True, exist_ok=True)
    (origin / "flow3" / "issues" / "1.md").write_text("# Add feature X\n\nbody\n")
    flow = FlowDir.create(name, 1, "Add feature X", clone)
    branch = "flow3/1-add-feature-x"
    gitops.create_worktree(clone, wt, branch, "origin/main")
    for key, value in (("worktree", str(wt)), ("branch", branch), ("base", "main")):
        flow.set(key, value)
    (wt / "x.txt").write_text("x\n")
    (wt / "y.txt").write_text("no\n")
    (wt / TICKET).write_text(TICKET_PY)
    gitops.commit_all(wt, "Issue #1: Add feature X")
    gitops.push(wt, branch)
    pr = context.build(flow).provider.open_pr(branch, "main", "Add feature X", "body\n\nCloses #1")
    flow.set("pr", pr.number)
    flow.set_data("worktree", {"base_sha": base})
    flow.set_data("spec_tests", {"files": [TICKET]})
    flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Add feature X", "head": gitops.head_sha(wt)})
    flow.set_data("plan", {"plan": {"goal": "g", "units": [{"id": "u1", "title": "X", "files": ["x.txt"]}]}})
    flow.set_flow_state(FlowState(stage="merge_gate", status="merge_gate"))
    script = TMP / (name + "-script.json")
    done = {"status": "done", "summary": "did it"}
    script.write_text(json.dumps({"calls": [{"role": "fixer", "write_files": {"x.txt": "fixed\n"}, "output": done}],
                                  "default": {"output": done}}))
    os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
    run(flow, Event("merge_decision", decision="merge"))
    return flow, wt


def run(flow: FlowDir, event: Event) -> None:
    table = dict(stages.registry())
    table["ship"] = lambda ctx: StageResult("done", {})  # shipping again is not under test
    engine.run_flow(flow, event, table, context.build)


def case(name: str) -> Callable[[Callable[[], None]], None]:
    def deco(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            h.test_result(name, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
        else:
            h.test_result(name, True)
    return deco


@case("T12 red ticket tests stop the repair as check; once green it returns to the gate with the repaired tree")
def _red_then_green() -> None:
    flow, wt = merge_red("tickets", has_tests=True)
    state = flow.flow_state()
    assert (wt / "x.txt").read_text() == "fixed\n", "the full check was not repaired: %s" % (state,)
    assert state.status == "stopped" and state.stop is not None and state.stop.cls == "check", state

    (wt / "y.txt").write_text("ok\n")
    gitops.commit_all(wt, "by hand")
    run(flow, Event("resume"))

    assert flow.flow_state().status == "merge_gate", flow.flow_state()
    evidence = flow.data("gate_checks") or {}
    assert evidence.get("tree") == gitops.tree_id(wt), evidence
    assert evidence.get("head") == gitops.head_sha(wt), evidence
    tests = (evidence.get("checks") or {}).get("tests") or {}
    assert tests.get("ok") is True and TICKET in tests.get("files", []), evidence


@case("T12 without check.tests the repair goes on and journals that the ticket's tests were not run")
def _no_tests_command() -> None:
    flow, _wt = merge_red("nocommand", has_tests=False)
    assert flow.flow_state().status == "merge_gate", flow.flow_state()
    journal = (flow.path / "journal.md").read_text()
    said = [e for e in journal.split("\n## ") if "ticket" in e.lower() and re.search(r"not (been )?run", e.lower())]
    assert said, journal


@case("T12 a repair recomputes base_synced for the repaired head, even when the old record said False")
def _base_synced_recomputed() -> None:
    from scripts.flow3.steps import merge_repair
    flow, wt = merge_red("basesync", has_tests=False)
    flow.set_data("gate_checks", {"tree": "old", "head": "old", "base_synced": False, "checks": {}, "uncollected": []})
    merge_repair._record_tests(context.build(flow), None)
    evidence = flow.data("gate_checks") or {}
    assert evidence.get("head") == gitops.head_sha(wt), evidence
    assert evidence.get("base_synced") is True, evidence


@case("T12 an uncollected file before a repair still gives missing with quiet output after it")
def _uncollected_kept() -> None:
    from types import SimpleNamespace
    from scripts.flow3 import mergegate, suite_scan
    from scripts.flow3.steps import merge_repair
    flow, _wt = merge_red("uncollected", has_tests=True)
    flow.set_data("gate_checks", {"tree": "old", "head": "old", "base_synced": True,
                                  "checks": {"collect": {"ok": False, "summary": "n", "unknown": []}},
                                  "uncollected": [TICKET, "tests/gone.py"]})
    merge_repair._record_tests(context.build(flow), None)
    evidence = flow.data("gate_checks") or {}
    assert evidence.get("uncollected") == [TICKET], evidence
    assert (evidence.get("checks") or {}).get("collect", {}).get("ok") is None, evidence
    quiet = TMP / "quiet-output.txt"
    quiet.write_text("all green\n")
    known = mergegate._known_uncollected(context.build(flow))
    scan = suite_scan.scan_run([TICKET], SimpleNamespace(output_path=str(quiet), tree="", command="", mode="full"),
                               flow.events(), uncollected=known)
    assert scan.state == "missing", scan.data()


h.summarize_and_exit()
