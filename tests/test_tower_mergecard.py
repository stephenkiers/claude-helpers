#!/usr/bin/env python3
"""
Tower: the merge card's recap. Real throwaway git repos and fake flow3 state.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import subprocess
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-mergecard-")).resolve()
# A caller's GIT_DIR and friends would point the throwaway repos at a real one.
for key in [k for k in os.environ if k.startswith("GIT_")]:
    del os.environ[key]
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")

from _test_harness import Harness  # noqa: E402

from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.tower import reader  # noqa: E402

h = Harness("Tower merge card")


def git(repo: Path, *args: str) -> str:
    argv = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"] + list(args)
    return subprocess.run(argv, capture_output=True, text=True, check=True).stdout.strip()


def commit(repo: Path, name: str, text: str, message: str) -> str:
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def make_flow(issue: int, base_file: str, base_message: str) -> str:
    """A flow at its merge gate; the base gains one commit after the branch was cut. Returns the flow name."""
    work = TMP / ("work-%d" % issue)
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    start = commit(work, "a.txt", "one\n", "start")
    git(work, "checkout", "-q", "-b", "feature")
    head = commit(work, "a.txt", "branch\n", "branch change")
    git(work, "checkout", "-q", "main")
    moved = commit(work, base_file, "base\n", base_message)
    git(work, "update-ref", "refs/remotes/origin/main", moved)
    git(work, "checkout", "-q", "feature")
    assert start != moved
    flow = FlowDir.create("demo", issue, "Gate %d" % issue, TMP / "root")
    flow.set("worktree", str(work))
    flow.set("base", "main")
    flow.set_data("ship", {"head": head})
    return flow.path.name


def test_clean_branch_behind_base_is_ok() -> None:
    recap = reader.merge_recap("demo", make_flow(5, "b.txt", "unrelated (#50)"))
    facts = recap["facts"]
    assert (facts["ahead"], facts["behind"]) == (1, 1), facts
    assert facts["conflicts"] == [], facts
    assert [f["path"] for f in facts["files"]] == ["a.txt"], facts
    assert recap["level"] == "ok" and recap["warnings"] == [], recap


def test_conflict_and_base_commit_naming_the_issue_are_danger() -> None:
    recap = reader.merge_recap("demo", make_flow(7, "a.txt", "fixed elsewhere (#7)"))
    assert recap["level"] == "danger", recap
    assert recap["facts"]["conflicts"] == ["a.txt"], recap["facts"]
    joined = " | ".join(recap["warnings"])
    assert "already has a commit naming #7" in joined and "Conflicts with main in: a.txt" in joined, joined


def test_check_section_is_for_the_shown_tree_and_says_not_tested_until_the_full_suite_passed() -> None:
    name = make_flow(12, "b.txt", "unrelated")
    flow = FlowDir.find("demo", 12)
    assert flow is not None
    tree = git(TMP / "work-12", "rev-parse", "HEAD^{tree}")

    def check() -> tuple:
        recap = reader.merge_recap("demo", name)
        return [s["lines"] for s in recap["sections"] if s["title"] == "Check"][0], recap

    flow.event("check", mode="full", ok=False, tree="e" * 40)
    lines, recap = check()
    assert lines[0].startswith("NOT TESTED:") and "has not passed on this tree" in lines[0], lines
    assert "full check not run on this tree; on an earlier tree, eeeeeeeeeeee, it failed" in lines, lines
    assert recap["level"] == "ok" and recap["warnings"] == [], recap

    flow.event("check", mode="full", ok=False, tree=tree)
    lines, recap = check()
    red = "full check FAILED on tree %s" % tree[:12]
    assert lines[0].startswith("NOT TESTED:") and "FAILED on this tree" in lines[0] and red in lines, lines
    assert recap["level"] == "warn" and recap["warnings"] == [red], recap

    flow.event("check", mode="full", ok=True, tree=tree)
    lines, recap = check()
    assert not any("NOT TESTED" in ln for ln in lines), lines
    assert "full check passed on tree %s" % tree[:12] in lines and recap["warnings"] == [], recap


def test_unknown_flow_is_404() -> None:
    try:
        reader.merge_recap("demo", "no-such-flow")
    except reader.FlowDetailError as exc:
        assert exc.status == 404, exc.status
    else:
        raise AssertionError("expected FlowDetailError")


def test_must_do_list_shows_each_item_and_warns_while_one_is_open() -> None:
    name = make_flow(9, "b.txt", "unrelated (#90)")
    flow = FlowDir.find("demo", 9)
    assert flow is not None
    row = {"severity": "", "reason": "", "disposition": "", "issue": None}
    flow.set_data("mustdo", {"items": [
        dict(row, id="r0-1", source="answer", text="Close the file", status="fixed"),
        dict(row, id="sb1-1", source="sendback", text="Rename the helper", status="open"),
        dict(row, id="r1-2", source="cap", text="Guard the input", status="dispositioned", disposition="left",
             reason="internal only")]})
    recap = reader.merge_recap("demo", name)
    lines = [s["lines"] for s in recap["sections"] if s["title"] == "Must-do list"]
    assert lines and len(lines[0]) == 3, recap["sections"]
    assert lines[0][0].startswith("- OPEN: Rename the helper"), lines
    assert "left as-is (internal only)" in lines[0][1] and lines[0][2].startswith("- FIXED: Close the file"), lines
    assert recap["level"] == "warn" and "1 must-do item still open." in recap["warnings"], recap


if __name__ == "__main__":
    for test in (test_clean_branch_behind_base_is_ok, test_conflict_and_base_commit_naming_the_issue_are_danger,
                 test_check_section_is_for_the_shown_tree_and_says_not_tested_until_the_full_suite_passed,
                 test_unknown_flow_is_404, test_must_do_list_shows_each_item_and_warns_while_one_is_open):
        try:
            test()
            h.test_result(test.__name__, True)
        except Exception:
            h.test_result(test.__name__, False, traceback.format_exc())
    h.summarize_and_exit()
