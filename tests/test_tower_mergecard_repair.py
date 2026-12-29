#!/usr/bin/env python3
"""
Tower: the merge card carries the repair, the frozen-main text and the files added to a worker's list.
A real throwaway git repo and fake flow3 state. No network.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-mergecard-repair-")).resolve()
# A caller's GIT_DIR and friends would point the throwaway repo at a real one.
for key in [k for k in os.environ if k.startswith("GIT_")]:
    del os.environ[key]
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["TOWER_HOME"] = str(TMP / "tower")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import mainsweep  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.tower import reader  # noqa: E402

h = Harness("Tower merge card: repair, red main, added files")

WIDENED_TITLE = "Files added to a worker's list without asking"
RED_TIP = "feedfacecafe" + "0" * 28


def git(repo: Path, *args: str) -> str:
    argv = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
            "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"] + list(args)
    return subprocess.run(argv, capture_output=True, text=True, check=True).stdout.strip()


def commit(repo: Path, name: str, text: str, message: str) -> str:
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def shown(value: Any) -> List[str]:
    """Every string value in the recap, wherever the card puts it."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [s for item in value for s in shown(item)]
    return [value] if isinstance(value, str) else []


def test_card_carries_repair_red_main_and_added_files_only_when_there_are_any() -> None:
    # Imported here so that until the module exists this is one failed test, not a crashed file.
    from scripts.flow3 import repair_record

    work = TMP / "work"
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    git(work, "remote", "add", "origin", "https://example.invalid/acme/card.git")
    start = commit(work, ".claude/flow.yaml",
                   "provider: local\ncheck:\n  fast: 'true'\n  full: 'true'\n  sweep_every: 5\n", "start")
    git(work, "update-ref", "refs/remotes/origin/main", start)
    git(work, "checkout", "-q", "-b", "feature")
    approved = commit(work, "a.txt", "branch\n", "branch change")
    flow = FlowDir.create("demo", 11, "Gate 11", work)
    flow.set("worktree", str(work))
    flow.set("base", "main")
    flow.set_data("ship", {"head": approved})

    before = reader.merge_recap("demo", flow.path.name)
    # The NOT TESTED line always says that a red full check leads to a repair, so it is not a sign of one.
    banner = [ln for ln in shown(before) if ln.startswith("NOT TESTED:")]
    assert len(banner) == 1, before["sections"]
    text = "\n".join(ln for ln in shown(before) if ln not in banner).lower()
    assert WIDENED_TITLE not in [s["title"] for s in before["sections"]], before["sections"]
    assert "repair" not in text and "is frozen" not in text, text

    failed = "FAILED tests/test_own.py::test_one - assert 1 == 2"
    output = TMP / "full.out"
    output.write_text(failed + "\n")
    repair_record.start(flow, approved, failed, ["ran the full check"], str(output))
    n = repair_record.begin_round(flow, approved)
    repaired = commit(work, "a.txt", "repaired-line\n", "fix it")
    repair_record.end_round(flow, n, repaired, "green")
    repair_record.mark_judged(flow, n)
    repair_record.save(flow, phase="repaired", repaired_head=repaired)

    state = mainsweep.state_path(work)
    assert state is not None
    mainsweep.write_state(state, mainsweep.next_state(
        {}, RED_TIP, "red", [], "2026-01-01T00:00:00+00:00", output_path=str(output)))

    flow.set_data("implement", {"widened": [{"role": "worker", "files": ["pkg/from_build.py"],
                                             "reason": "the build needed it"}]})
    flow.set_data("fix_widened", {"rows": [{"role": "fixer", "files": ["pkg/from_fix.py"],
                                            "reason": "q1: add it"}]})

    recap = reader.merge_recap("demo", flow.path.name)
    text = "\n".join(shown(recap))
    assert failed in text and "+repaired-line" in text, "the repair is missing: " + text
    assert "Main is frozen: no merges until it is green." in text, "nothing says main is frozen: " + text
    assert "No ticket is marked as fixing it" in text, text
    assert "branch moved" not in text.lower(), "the repair's own commit was reported as a moved branch: " + text
    assert not [w for w in recap.get("warnings", []) if "frozen" in str(w).lower()], "frozen main shown twice"
    added = [s["lines"] for s in recap["sections"] if s["title"] == WIDENED_TITLE]
    assert added and len(added[0]) == 2, recap["sections"]
    assert "pkg/from_build.py" in added[0][0] and "the build needed it" in added[0][0], added
    assert "pkg/from_fix.py" in added[0][1] and "q1: add it" in added[0][1], added


if __name__ == "__main__":
    for test in (test_card_carries_repair_red_main_and_added_files_only_when_there_are_any,):
        try:
            test()
            h.test_result(test.__name__, True)
        except Exception:
            h.test_result(test.__name__, False, traceback.format_exc())
    h.summarize_and_exit()
