#!/usr/bin/env python3
"""
Tower: the merge card's Check lines are the gate's, and which of them warn (#1166). One throwaway git repo,
one fake flow per case.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-mergecard-checks-")).resolve()
# A caller's GIT_DIR and friends would point the throwaway repo at a real one.
for key in [k for k in os.environ if k.startswith("GIT_")]:
    del os.environ[key]
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import gate_checks, mergegate  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.tower import reader  # noqa: E402

h = Harness("Tower merge card checks")

CONFIG = ("provider: local\ncheck:\n  fast: 'just lint'\n  full: 'just check'\n"
          "  tests: 'python3 {files}'\n")
OLD_TREE = "b" * 40
SPEC = "tests/test_t.py"
WORK = TMP / "work"


def git(*args: str) -> str:
    argv = ["git", "-C", str(WORK), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"] + list(args)
    return subprocess.run(argv, capture_output=True, text=True, check=True).stdout.strip()


def make_repo() -> None:
    (WORK / ".claude").mkdir(parents=True)
    git("init", "-q", "-b", "main")
    (WORK / ".claude" / "flow.yaml").write_text(CONFIG)
    git("add", "-A")
    git("commit", "-q", "-m", "start")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("checkout", "-q", "-b", "feature")
    (WORK / "app.txt").write_text("x\n")
    git("add", "-A")
    git("commit", "-q", "-m", "branch change")


def make_flow(issue: int, results: List[Tuple[str, str, bool]], ship_fix: bool = False) -> FlowDir:
    """A shipped flow at its gate. `results` are (mode, tree or "" for the shipped tree, ok) check events."""
    head, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
    flow = FlowDir.create("demo", issue, "Gate %d" % issue, WORK)
    for key, value in (("worktree", str(WORK)), ("branch", "feature"), ("base", "main")):
        flow.set(key, value)
    flow.set_data("ship", {"head": head})
    flow.set_data("spec_tests", {"files": [SPEC]})
    evidence: Dict[str, Any] = {"tree": tree, "head": head, "base_synced": False, "uncollected": [], "checks": {}}
    if ship_fix:
        evidence["ship_fix"] = {"before": "c" * 40, "after": head, "files": ["app.txt"]}
    flow.set_data("gate_checks", evidence)
    trees: Dict[str, Any] = {}
    for mode, on, ok in results:
        command = {"tests": "python3 " + SPEC, "fast": "just lint", "full": "just check"}[mode]
        flow.event("check", mode=mode, ok=ok, exit_code=0 if ok else 1, timed_out=False, tree=on or tree,
                   output="", command=command)
        if mode == "tests":
            trees[on or tree] = {"ok": ok, "files": [SPEC], "command": command}
    flow.set_data("ticket_tests", {"trees": trees})
    return flow


def recap_of(issue: int, results: List[Tuple[str, str, bool]], ship_fix: bool = False) -> Dict[str, Any]:
    """The card's recap, after checking its Check lines are the gate's for the same flow."""
    flow = make_flow(issue, results, ship_fix)
    recap = reader.merge_recap("demo", flow.path.name)
    card = [ln for s in recap["sections"] if s["title"] == "Check" for ln in s["lines"]]
    gate = mergegate.check_section(flow, repo="demo", has_tests_command=True, full_command="just check")
    assert card == [ln.strip() for ln in gate], "card: %r\ngate: %r" % (card, gate)
    return recap


GREEN = [("tests", "", True), ("fast", "", True)]


def test_banner_alone_is_not_a_warning() -> None:
    recap = recap_of(1, GREEN)
    lines = [ln for s in recap["sections"] if s["title"] == "Check" for ln in s["lines"]]
    assert lines and lines[0].startswith("NOT TESTED"), lines
    assert recap["level"] == "ok" and recap["warnings"] == [], recap["warnings"]


def test_failed_row_is_a_warning() -> None:
    recap = recap_of(2, [("tests", "", True), ("fast", "", False)])
    assert recap["level"] == "warn", recap
    assert any("FAILED" in w and "fast" in w.lower() for w in recap["warnings"]), recap["warnings"]


def test_tests_not_run_on_this_tree_is_a_warning() -> None:
    recap = recap_of(3, [("tests", OLD_TREE, True), ("fast", "", True), ("full", "", True)])
    assert recap["level"] == "warn", recap
    assert any("tests" in w.lower() and "not run on this tree" in w for w in recap["warnings"]), recap["warnings"]


def test_unreviewed_fix_at_ship_is_a_warning() -> None:
    recap = recap_of(4, GREEN + [("full", "", True)], ship_fix=True)
    assert recap["level"] == "warn", recap
    assert any("not reviewed" in w.lower() for w in recap["warnings"]), recap["warnings"]


def test_unreadable_check_record_is_a_warning() -> None:
    real = gate_checks.check_lines

    def boom(*args: Any, **kwargs: Any) -> List[str]:
        raise RuntimeError("record broke")

    gate_checks.check_lines = boom  # type: ignore[assignment]
    try:
        recap = recap_of(5, GREEN)
    finally:
        gate_checks.check_lines = real  # type: ignore[assignment]
    lines = [ln for s in recap["sections"] if s["title"] == "Check" for ln in s["lines"]]
    assert lines and lines[0].startswith("NOT TESTED"), lines
    assert recap["level"] == "warn", recap
    assert any(mergegate.CHECK_UNREADABLE in w and "RuntimeError" in w for w in recap["warnings"]), recap["warnings"]


if __name__ == "__main__":
    make_repo()
    for test in (test_banner_alone_is_not_a_warning, test_failed_row_is_a_warning,
                 test_tests_not_run_on_this_tree_is_a_warning, test_unreviewed_fix_at_ship_is_a_warning,
                 test_unreadable_check_record_is_a_warning):
        try:
            test()
            h.test_result(test.__name__, True)
        except Exception:
            h.test_result(test.__name__, False, traceback.format_exc())
    h.summarize_and_exit()
