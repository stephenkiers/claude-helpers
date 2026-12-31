#!/usr/bin/env python3
"""
The merge stage says whether the full suite's output shows that the ticket's test files ran (#1166). Two git
sandboxes, on the local provider with a temp bare origin. No network.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
import traceback
from pathlib import Path
from typing import Any, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-mgscan-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, gitops, heal, mergegate, runner, suite_scan  # noqa: E402
from scripts.flow3.provider import ProviderError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402
from scripts.workflow.merge_line import state_dir_for  # noqa: E402

h = Harness("flow3 merge suite scan")
_REAL_SLEEPS = (heal._sleep, runner._sleep, mergegate._sleep)
heal._sleep = runner._sleep = mergegate._sleep = lambda s: None  # type: ignore[assignment]

TICKET = "tests/test_ticket.py"

# Logs, per run, whether the merge line was held and whether the branch was still unmerged, then prints `output`.
CHECK_PY = '''
import os, subprocess, sys
ctl, origin, tickets = sys.argv[1:4]
locked = os.path.isdir(tickets) and bool(os.listdir(tickets))
unmerged = subprocess.call(["git", "--git-dir", origin, "cat-file", "-e", "main:x.txt"],
                           stderr=subprocess.DEVNULL) != 0
open(ctl + "/runs", "a").write("%s %s\\n" % (locked, unmerged))
print(open(ctl + "/output").read())
'''


class Box:
    """A shipped ticket with one spec test file. check.fast and check.full are the same command."""

    def __init__(self, name: str, output: str) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        (self.ctl / "output").write_text(output)
        origin, clone = TMP / (name + "-origin.git"), TMP / name
        command = "python3 %s/check.py %s %s %s" % (self.ctl, self.ctl, origin,
                                                    clone / ".git" / "merge-queue" / "tickets")
        yml = "provider: local\ncheck:\n  fast: '%s'\n  full: '%s'\n" % (command, command)
        fresh_repo(TMP, origin, clone, {".claude/flow.yaml": yml, "README.md": "hi\n"}, set_head=True)
        assert state_dir_for(clone) == clone / ".git" / "merge-queue"
        (origin / "flow3" / "issues").mkdir(parents=True, exist_ok=True)
        (origin / "flow3" / "issues" / "1.md").write_text("# Add feature X\n\nbody\n")
        self.flow = FlowDir.create(name, 1, "Add feature X", clone)
        branch, wt = "flow3/1-add-feature-x", TMP / (name + "-wt")
        gitops.create_worktree(clone, wt, branch, "origin/main")
        for key, value in (("worktree", str(wt)), ("branch", branch), ("base", "main")):
            self.flow.set(key, value)
        (wt / "tests").mkdir(exist_ok=True)
        (wt / TICKET).write_text("def test_ticket():\n    pass\n")
        (wt / "x.txt").write_text("x\n")
        gitops.commit_all(wt, "Issue #1: Add feature X")
        gitops.push(wt, branch)
        self.head = gitops.head_sha(wt)
        self.ctx = context.build(self.flow)
        pr = self.ctx.provider.open_pr(branch, "main", "Add feature X", "body\n\nCloses #1")
        self.flow.set("pr", pr.number)
        self.flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Add feature X", "head": self.head})
        self.flow.set_data("spec_tests", {"files": [TICKET]})

    def runs(self) -> List[str]:
        log = self.ctl / "runs"
        return log.read_text().splitlines() if log.exists() else []

    def step_record(self) -> str:
        return "".join(p.read_text() for p in (self.flow.path / "steps").glob("*-merge.md"))


def missing_after_reused_fast_pass() -> None:
    b = Box("missing", "tests/test_other.py PASSED\n")
    heal.check(b.ctx, "fast")  # the real pass, logged as mode `fast`
    res = mergegate.run(b.ctx)
    merged = b.flow.data("merge")
    saved = b.flow.data("suite_scan")
    warnings = " ".join(res.info.get("warnings") or [])
    h.test_result("T11: the recorded pass is reused at merge", len(b.runs()) == 1, str(b.runs()))
    h.test_result("T11: its output is scanned and the ticket's file is missing",
                  (merged.get("suite_scan") or {}).get("state") == "missing"
                  and merged["suite_scan"]["missing"] == [TICKET], str(merged))
    h.test_result("T11: a missing file adds a warning, not `assumed passed`",
                  merged.get("merged") is True and "test_ticket.py" in warnings
                  and "assumed passed" not in b.step_record(), warnings + "\n" + b.step_record())
    h.test_result("T11: the scan is saved with the judged head", saved.get("head") == b.head, str(saved))

    mergegate.run(b.ctx)  # resume: the PR is already merged
    again = b.flow.data("merge").get("suite_scan")
    h.test_result("T11: an already-merged resume reports the saved scan", again == merged.get("suite_scan")
                  and again is not None, str(again))
    b.flow.set_data("suite_scan", {**saved, "head": "b" * 40})
    mergegate.run(b.ctx)
    other = b.flow.data("merge").get("suite_scan")
    h.test_result("T11: a resume does not report a scan saved for another head", bool(again) and not other,
                  str(other))


def raising_scan_then_quiet_suite() -> None:
    b = Box("quiet", "5 passed in 0.10s\n")
    calls: List[Any] = []

    def boom(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        raise RuntimeError("scan broke")

    def refuse(*args: Any) -> None:
        calls.append("merge_pr")
        raise ProviderError("not now")

    real = (suite_scan.scan_run, suite_scan.scan, b.ctx.provider.merge_pr)
    suite_scan.scan_run = suite_scan.scan = boom  # type: ignore[assignment]
    b.ctx.provider.merge_pr = refuse  # type: ignore[assignment]
    stop = None
    try:
        mergegate.run(b.ctx)
    except FlowStop as exc:
        stop = exc
    finally:
        suite_scan.scan_run, suite_scan.scan, b.ctx.provider.merge_pr = real  # type: ignore[assignment]
    h.test_result("T11: a scan that raises does not stop the merge", len(calls) == 2 and calls[-1] == "merge_pr"
                  and stop is not None and stop.cls == "merge", "%s %s" % (calls, stop))
    h.test_result("T11: the full command runs under the merge lock, before the merge", b.runs() == ["True True"],
                  str(b.runs()))

    res = mergegate.run(b.ctx)  # the same tree: the recorded pass is reused
    scan = b.flow.data("merge").get("suite_scan") or {}
    record = b.step_record()
    h.test_result("T11: the full command ran once in all", len(b.runs()) == 1, str(b.runs()))
    h.test_result("T11: a quiet suite adds no warning", b.flow.data("merge").get("merged") is True
                  and not res.info.get("warnings"), str(res.info))
    h.test_result("T11: the step record says `assumed passed` with the hint",
                  scan.get("state") == "assumed" and "assumed passed" in record
                  and bool(scan.get("hint")) and scan["hint"] in record, "%s\n%s" % (scan, record))


MISNAMED = "tests/check_widget.py"


def _scan_of(b: Box) -> dict:
    return b.flow.data("merge").get("suite_scan") or {}


def _warnings_of(b: Box) -> str:
    return " ".join(b.flow.data("merge").get("warnings") or [])


def uncollected_ship_record_is_missing() -> None:
    b = Box("uncollected", "5 passed in 0.10s\n")
    b.flow.set_data("gate_checks", {"uncollected": [TICKET]})
    mergegate.run(b.ctx)
    suite, warnings = _scan_of(b), _warnings_of(b)
    h.test_result("T11: a ticket file the ship record says the runner does not collect is missing, not assumed",
                  suite.get("state") == "missing" and suite.get("missing") == [TICKET] and "test_ticket.py" in warnings,
                  "%s\n%s" % (suite, warnings))


def misnamed_file_the_flow_knows_is_missing() -> None:
    b = Box("misnamed", "5 passed in 0.10s\n")
    wt = Path(b.ctx.worktree)
    (wt / MISNAMED).write_text("def test_widget():\n    pass\n")
    gitops.commit_all(wt, "Add a misnamed test file")
    b.flow.set_data("ticket_tests", {"collection": {"uncollected": [
        {"path": MISNAMED, "reason": "its name matches no python_files pattern"}]}})
    mergegate.run(b.ctx)
    suite = _scan_of(b)
    h.test_result("T11: a misnamed test file the flow knows the runner skips is missing, with check.collect unset",
                  suite.get("state") == "missing" and suite.get("missing") == [MISNAMED], str(suite))


def helpers_and_removed_spec_files_are_not_expected() -> None:
    b = Box("helpers", "tests/test_ticket.py PASSED\n")
    wt = Path(b.ctx.worktree)
    (wt / "tests" / "conftest.py").write_text("import pytest\n")
    (wt / "tests" / "test_shapes.py").write_text("SHAPES = []\n")
    gitops.commit_all(wt, "Add helper files")
    b.flow.set_data("spec_tests", {"files": [TICKET, "tests/conftest.py", "tests/test_shapes.py",
                                             "tests/test_gone.py"]})
    mergegate.run(b.ctx)
    suite = _scan_of(b)
    h.test_result("T11: a conftest, a helper with no tests and a removed spec file are not named, so no warning",
                  suite.get("state") == "seen" and suite.get("files") == [TICKET] and not suite.get("missing"),
                  str(suite))


for test in (missing_after_reused_fast_pass, raising_scan_then_quiet_suite, uncollected_ship_record_is_missing,
             misnamed_file_the_flow_knows_is_missing, helpers_and_removed_spec_files_are_not_expected):
    try:
        test()
    except Exception:  # noqa: BLE001 - includes a FlowStop from the merge
        h.test_result("T11: " + test.__name__, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))

heal._sleep, runner._sleep, mergegate._sleep = _REAL_SLEEPS
h.summarize_and_exit()
