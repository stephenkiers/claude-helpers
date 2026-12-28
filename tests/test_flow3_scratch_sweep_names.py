#!/usr/bin/env python3
"""The leftover sweep knows both names of the main-check sweep checkout: the current one and the older `tip`.

Run with: python3 tests/test_flow3_scratch_sweep_names.py
"""
import shutil
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402
from test_flow3_scratch import (  # noqa: E402 - also puts the repo root on sys.path
    add_worktree, git, make_repo, new_dir, registered, set_age, sweep,
)

NAMES = ("0000-driver-merge-test", "tip")


def test_sweep_checkouts_are_cleaned_up(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    now = time.time()
    missing, interrupted = {}, {}
    for name, suffix in zip(NAMES, ("a1b2c3d4", "b1c2d3e4")):
        # T8: the folder is gone, its registration remains.
        gone = new_dir(tmp, "gone-%s/flow3-main-check-%s" % (name, suffix)).resolve()
        add_worktree(repo, gone / name)
        shutil.rmtree(str(gone))
        missing[name] = gone
        # T9: an unmarked folder outside the sweep root, left by an interrupted `git worktree add`.
        old = new_dir(tmp, "old-%s/flow3-main-check-%s" % (name, suffix)).resolve()
        new_dir(old, "agents")
        add_worktree(repo, old / name)
        git(repo, "worktree", "lock", "--reason", "initializing", str(old / name))
        set_age(old, now, 8)
        interrupted[name] = old
    result = sweep(repo, new_dir(tmp, "root"), now=now)
    for name in NAMES:
        h.test_result("T8 %s: stale registration removed" % name, registered(repo, missing[name]) == [],
                      repr(result))
        h.test_result("T9 %s: old folder removed" % name, not interrupted[name].exists(), repr(result))
        h.test_result("T9 %s: registration removed" % name, registered(repo, interrupted[name]) == [],
                      repr(result))


def test_other_layouts_are_left_alone(h: Harness, tmp: Path) -> None:
    repo = make_repo(tmp, "repo")
    now = time.time()
    cases = (
        ("flow3-main-check-a1b2c3d4", "mine"),
        ("flow3-doctor-a1b2c3d4", "0000-driver-merge-test"),
        ("flow3-testscheck-a1b2c3d4", "0000-driver-merge-test"),
    )
    folders = []
    for parent, leaf in cases:
        folder = new_dir(tmp, "elsewhere/" + parent).resolve()
        add_worktree(repo, folder / leaf)
        set_age(folder, now, 8)
        folders.append(folder)
    result = sweep(repo, new_dir(tmp, "root"), now=now)
    for (parent, leaf), folder in zip(cases, folders):
        label = "T10 %s/%s" % (parent, leaf)
        h.test_result(label + " kept on disk", (folder / leaf / "README").exists(), repr(result))
        h.test_result(label + " still registered", len(registered(repo, folder)) == 1, repr(result))
        h.test_result(label + " layout warning",
                      any(str(folder) in w and "not the flow3 layout; not touched" in w for w in result.warnings),
                      repr(result.warnings))


def main() -> None:
    h = Harness("Flow v3 sweep checkout names")
    tmp = Path(temp_dir(prefix="scratch-names-suite-")).resolve()
    for test in (test_sweep_checkouts_are_cleaned_up, test_other_layouts_are_left_alone):
        try:
            test(h, new_dir(tmp, test.__name__))
        except Exception:
            h.test_result(test.__name__ + " raised", False, traceback.format_exc())
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
