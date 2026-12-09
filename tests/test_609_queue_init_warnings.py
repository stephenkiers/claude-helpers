#!/usr/bin/env python3
"""
What queue_init proposes, and when it warns that gate reuse cannot hit (#609).

- T14: queue_init proposes the project.yaml-declared full check exactly as declared, over an untrusted
  repo-cache value and the justfile, never proposes `just merge`, and returns `warnings` in dry run and
  write mode: [] when matching and stamped, non-empty on a mismatched explicit step or without a
  JavaScript lockfile.

Run with: python3 tests/test_609_queue_init_warnings.py
"""

import json
import os
import subprocess
import sys
import tempfile
import traceback
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from _test_harness import Harness
from workflow.deps import ensure_deps
from workflow.merge import queue_init

# Drop ambient check-queue and config settings; these tests want the default config path.
for _key in [k for k in os.environ if k.startswith("CLAUDE_CHECK_")]:
    del os.environ[_key]
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"
os.environ.pop("MERGE_QUEUE_CONFIG", None)

h = Harness("#609 QUEUE INIT WARNINGS TEST SUITE")

JUSTFILE = "merge:\n    true\n\ncheck:\n    true\n"


def _git(cwd, *args):
    git_env = {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(
        ["git", *args], cwd=str(cwd), env={**os.environ, **git_env},
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _repo(root, check="true", javascript=True):
    """
    A bare origin, its main checkout at repo/worktrees/main (holding the untracked project.yaml), and a PR
    worktree beside it. A JavaScript repo has both worktrees installed (and so stamped) by deps.
    """
    seed = root / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / ".gitignore").write_text(".claude/\nnode_modules/\n")
    (seed / "README.md").write_text("base\n")
    if javascript:
        (seed / "package.json").write_text('{"name": "demo", "version": "1.0.0"}\n')
        (seed / "package-lock.json").write_text(
            '{"name": "demo", "version": "1.0.0", "lockfileVersion": 3, "packages": {}}\n'
        )
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "init")
    origin = root / "origin.git"
    _git(root, "clone", "-q", "--bare", str(seed), str(origin))

    parent = root / "repo" / "worktrees"
    parent.mkdir(parents=True)
    main = parent / "main"
    _git(root, "clone", "-q", str(origin), str(main))
    (main / ".claude").mkdir()
    (main / ".claude" / "project.yaml").write_text(
        f"commands:\n  install: 'mkdir -p node_modules'\n  check: '{check}'\n"
    )

    pr = parent / "pr"
    _git(main, "worktree", "add", "-q", "-b", "feature", str(pr))

    if javascript:
        for worktree in (main, pr):
            result = ensure_deps(worktree, main)
            assert result.status == "installed", f"fixture install failed: {result}"
    return main, pr


@contextmanager
def _case(name):
    """A fresh temp dir; an exception fails this case and lets the others run."""
    try:
        with tempfile.TemporaryDirectory() as tmp:
            yield Path(tmp).resolve()
    except Exception:
        h.test_result(name, False, traceback.format_exc())


def _non_empty_warnings(result):
    warnings = result.get("warnings")
    return isinstance(warnings, list) and bool(warnings) and all(isinstance(w, str) and w for w in warnings)


print("[T14] the proposal is the declared full check, unmodified")
name = "T14: declared check over an untrusted repo-cache value and the justfile"
with _case(name) as root:
    declared = "just install && just check"
    main, pr = _repo(root, check=declared)
    # A package-json cache entry is ignored when this worktree has no scripts.check to re-derive it from.
    (pr / ".claude").mkdir(exist_ok=True)
    (pr / ".claude" / "repo-cache.json").write_text(json.dumps({
        "commands": {"check": "npm run check"},
        "commandSources": {"check": "package-json"},
    }))
    (pr / "justfile").write_text(JUSTFILE)
    r = queue_init(pr)
    h.test_result(f"{name}: step is exactly the declared command", r["config"]["steps"] == [declared], f"{r}")
    h.test_result(
        "T14: steps_source names the resolver source",
        r["steps_source"] == "resolved:project.yaml",
        f"{r}",
    )

name = "T14: a justfile with a merge recipe never yields `just merge`"
with _case(name) as root:
    main, pr = _repo(root)
    (pr / "justfile").write_text(JUSTFILE)
    r = queue_init(pr)
    h.test_result(name, r["config"]["steps"] == ["true"], f"{r}")

print("[T14] warnings in dry run and write mode")


def _check_warnings(name, expect_warnings, javascript=True, steps=None):
    with _case(name) as root:
        main, pr = _repo(root, javascript=javascript)
        config_path = root / "repo" / "merge-queue.json"
        for mode, write in (("dry run", False), ("write", True)):
            r = queue_init(pr, steps=steps, write=write)
            ok = _non_empty_warnings(r) if expect_warnings else r.get("warnings") == []
            h.test_result(f"{name} ({mode})", ok and r["written"] is write, f"{r}")
            h.test_result(f"{name} ({mode}): config file", config_path.exists() is write, str(config_path))


_check_warnings("T14: matching and stamped gives []", expect_warnings=False)
_check_warnings("T14: a mismatched explicit step warns", expect_warnings=True, steps=["echo other"])
_check_warnings("T14: no JavaScript lockfile warns", expect_warnings=True, javascript=False)

h.summarize_and_exit()
