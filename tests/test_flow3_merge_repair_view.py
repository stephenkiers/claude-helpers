#!/usr/bin/env python3
"""
What the human is shown after a red full check at merge was repaired: the repair view and the merge gate screen.

Local provider with a temp bare origin. No network.
Run with: python3 tests/test_flow3_merge_repair_view.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
import traceback
from pathlib import Path
from typing import Callable, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-repairview-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, gitops, mergegate, repair_record  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

h = Harness("flow3 merge repair view")

FAILED = "FAILED tests/test_own.py::test_one - assert 1 == 2"
DIFF_HEADERS = ("diff ", "index ", "@@", "+", "--- ", "new file")


def case(name: str) -> Callable[[Callable[[], None]], None]:
    def deco(fn: Callable[[], None]) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            h.test_result(name, False, " | ".join(traceback.format_exc().strip().splitlines()[-3:]))
        else:
            h.test_result(name, True)
    return deco


def outside_the_diff(shown: List[str]) -> str:
    """The shown lines without the diff's own header and added lines, so a file named here was listed."""
    return "\n".join(ln for ln in shown if not ln.strip().startswith(DIFF_HEADERS))


@case("T7 the view and the gate screen show what was repaired, and cut a long diff")
def _view() -> None:
    clone = TMP / "v1"
    fresh_repo(TMP, TMP / "v1-origin.git", clone,
               {".claude/flow.yaml": "provider: local\ncheck:\n  fast: 'true'\n  full: 'true'\n",
                "tests/test_own.py": "# own\n"}, set_head=True)
    flow = FlowDir.create("v1", 1, "Add feature X", clone)
    wt = TMP / "v1-wt"
    branch = "flow3/1-add-feature-x"
    gitops.create_worktree(clone, wt, branch, "origin/main")
    for key, value in (("worktree", str(wt)), ("branch", branch), ("base", "main")):
        flow.set(key, value)
    (wt / "x.txt").write_text("x\n")
    gitops.commit_all(wt, "Issue #1: Add feature X")
    approved = gitops.head_sha(wt)
    ctx = context.build(flow)
    assert repair_record.view(flow, wt, ctx.cfg) is None, "a view with no repair"

    output = TMP / "full.out"
    output.write_text(FAILED + "\n")
    repair_record.start(flow, approved, FAILED, ["ran the full check"], str(output))

    def repair_round(files: dict) -> List[str]:
        n = repair_record.begin_round(flow, gitops.head_sha(wt))
        for path, text in files.items():
            (wt / path).write_text(text)
        gitops.commit_all(wt, "repair %d" % n)
        repair_record.end_round(flow, n, gitops.head_sha(wt), "green")
        repair_record.mark_judged(flow, n)
        repair_record.save(flow, phase="repaired", repaired_head=gitops.head_sha(wt))
        found = repair_record.view(flow, wt, ctx.cfg)
        assert found is not None
        return repair_record.lines(found)

    shown = repair_round({"x.txt": "repaired-line\n"})
    text = "\n".join(shown)
    assert "not merged" in text.lower(), text
    assert FAILED in text, text
    assert "+repaired-line" in text, text
    assert "tests/test_own.py" not in text.replace(FAILED, ""), "listed a test the repair did not edit: " + text

    shown = repair_round({"tests/test_own.py": "# own, edited\n", "helper.txt": "h\n",
                          "zz_long.txt": "".join("row %05d\n" % i for i in range(20000))})
    text = "\n".join(shown)
    listed = outside_the_diff(shown)
    assert "existing test" in text.lower() and "tests/test_own.py" in listed.replace(FAILED, ""), listed
    assert "outside" in text.lower() and "helper.txt" in listed and "zz_long.txt" in listed, listed
    assert "row 00000" in text and "row 19999" not in text, "the long diff was not cut"
    assert any("git" in ln and "diff" in ln and approved[:7] in ln for ln in shown), listed

    screen = mergegate.screen(ctx)
    missing = [ln for ln in shown if ln.strip() not in screen]
    assert not missing and "row 19999" not in screen, missing[:5]

    (wt / "hand.txt").write_text("by hand\n")
    gitops.commit_all(wt, "a commit after the repair")
    assert repair_record.view(flow, wt, ctx.cfg) is None, "the view survived a commit the repair did not make"

    # A repair that was only main merged in says so, and does not show what main brought.
    merged = gitops.head_sha(wt)
    repair_record.start(flow, approved, FAILED, [], str(output))
    repair_record.save(flow, phase="repaired", repaired_head=merged, synced_head=merged)
    found = repair_record.view(flow, wt, ctx.cfg)
    assert found is not None and found["main_merged_in"], found
    text = "\n".join(repair_record.lines(found))
    assert repair_record.SYNC_NOTE in text and "by hand" not in text, text


h.summarize_and_exit()
