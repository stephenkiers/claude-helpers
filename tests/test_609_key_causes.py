#!/usr/bin/env python3
"""
Why the expected full key could not be computed (#609).

- T9: expected_full_key_detail names the cause: deps-stamp-unreadable, node-probe-failed,
  python3-probe-timeout, no-tree.
- T10: decide_gate_reuse puts the cause in the digest-uncomputable detail; the other guards are unchanged.
- T11: _tool_version retries after a non-zero exit, and keeps memoising a version and 'absent'.

Run with: python3 tests/test_609_key_causes.py
"""

import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from _test_harness import Harness
from workflow import checks
from workflow.deps import STAMP_DIR_NAME, STAMP_FILE_NAME
from workflow.gate_reuse import Miss, decide_gate_reuse
from workflow.merge_queue import MergeQueueConfig, Step

# Drop any ambient check-queue setting; these tests assume no queueing.
for _key in [k for k in os.environ if k.startswith("CLAUDE_CHECK_")]:
    del os.environ[_key]
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"

h = Harness("#609 KEY CAUSES TEST SUITE")

OLD_DETAIL = "expected full key could not be computed for this tree"


def _git(cwd, *args):
    git_env = {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(
        ["git", *args], cwd=str(cwd), env={**os.environ, **git_env},
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _fixture(root):
    """A clone on 'feature', one commit ahead of main, with an untracked, ignored repo-cache.json."""
    seed = root / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / ".claude").mkdir()
    (seed / ".claude" / ".gitignore").write_text("check-records/\nrepo-cache.json\n")
    (seed / "README.md").write_text("base\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "init")
    origin = root / "origin.git"
    _git(root, "clone", "-q", "--bare", str(seed), str(origin))
    work = root / "work"
    _git(root, "clone", "-q", str(origin), str(work))
    _git(work, "checkout", "-q", "-b", "feature")
    (work / "feature.txt").write_text("one\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "feature")
    (work / ".claude" / "repo-cache.json").write_text(
        json.dumps({"version": 1, "commands": {"check": "true"}}) + "\n"
    )
    return work


def _break_stamp(work):
    git_dir = Path(_git(work, "rev-parse", "--absolute-git-dir"))
    stamp_dir = git_dir / STAMP_DIR_NAME
    stamp_dir.mkdir(exist_ok=True)
    (stamp_dir / STAMP_FILE_NAME).write_text("{")


def _script(path, body):
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)
    return path


@contextmanager
def _fake_tool(root, name, body):
    """Put a fake executable called `name` first on PATH."""
    bin_dir = root / "fake-bin"
    bin_dir.mkdir(exist_ok=True)
    _script(bin_dir / name, body)
    with patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}):
        yield


@contextmanager
def _case(name):
    """A fresh temp dir and probe memo; an exception fails this case and lets the others run."""
    checks._TOOL_VERSION_MEMO.clear()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            yield Path(tmp)
    except Exception as e:
        h.test_result(name, False, f"{type(e).__name__}: {e}")
    finally:
        checks._TOOL_VERSION_MEMO.clear()


def _check_cause(name, work, cause):
    result = checks.expected_full_key_detail(work, work, timeout=300)
    h.test_result(
        name,
        isinstance(result, checks.KeyUnavailable) and result.cause == cause,
        f"result={result}",
    )


print("[T9] expected_full_key_detail names why the key is unavailable")
name = "T9: a deps stamp containing '{' gives deps-stamp-unreadable"
with _case(name) as root:
    work = _fixture(root)
    _break_stamp(work)
    _check_cause(name, work, "deps-stamp-unreadable")

name = "T9: package.json and a failing node --version give node-probe-failed"
with _case(name) as root:
    work = _fixture(root)
    (work / "package.json").write_text("{}\n")
    with _fake_tool(root, "node", "exit 1"):
        _check_cause(name, work, "node-probe-failed")

name = "T9: a hanging python3 --version gives python3-probe-timeout"
with _case(name) as root:
    work = _fixture(root)
    with _fake_tool(root, "python3", "exec sleep 5"):
        with patch.object(checks, "TOOLCHAIN_PROBE_TIMEOUT_SECS", 0.5):
            _check_cause(name, work, "python3-probe-timeout")

name = "T9: a directory with no computable tree gives no-tree"
with _case(name) as root:
    plain = root / "plain"
    plain.mkdir()
    _check_cause(name, plain, "no-tree")


def _decide(work, config=None, base_sha=None):
    return decide_gate_reuse(
        config=config or MergeQueueConfig(base="main", steps=[Step(cmd="true")]),
        worktree=work,
        main_worktree=work,
        tested_sha=_git(work, "rev-parse", "HEAD"),
        base_sha=base_sha or _git(work, "rev-parse", "main"),
    )


def _check_digest_miss(name, result, cause):
    h.test_result(
        name,
        isinstance(result, Miss)
        and result.reason == "digest-uncomputable"
        and result.detail.startswith(OLD_DETAIL)
        and f"cause: {cause}" in result.detail,
        f"result={result}",
    )


print("[T10] decide_gate_reuse names the cause of digest-uncomputable")
name = "T10: an unreadable deps stamp is named in the digest-uncomputable detail"
with _case(name) as root:
    work = _fixture(root)
    _break_stamp(work)
    _check_digest_miss(name, _decide(work), "deps-stamp-unreadable")

name = "T10: a key built for another tree is named tree-changed"
with _case(name) as root:
    work = _fixture(root)
    # Only checks' view of the tree is replaced, as if it changed after the gate's own tree guard.
    with patch.object(checks, "worktree_tree", return_value="a" * 40):
        _check_digest_miss(name, _decide(work), "tree-changed")

name = "T10: earlier guards keep their outcomes with an unreadable deps stamp"
with _case(name) as root:
    work = _fixture(root)
    _break_stamp(work)
    head = _git(work, "rev-parse", "HEAD")
    outcomes = {
        "disabled": _decide(work, MergeQueueConfig(base="main", steps=[Step(cmd="true")], gate_reuse_disabled=True)),
        "steps-unmappable": _decide(work, MergeQueueConfig(base="main", steps=[])),
        "command-mismatch": _decide(work, MergeQueueConfig(base="main", steps=[Step(cmd="other")])),
        "stale-base": _decide(work, base_sha=head),
    }
    (work / "untracked.txt").write_text("x\n")
    outcomes["dirty-tree"] = _decide(work)
    _git(work, "add", "-f", ".claude/repo-cache.json")
    _git(work, "commit", "-q", "-m", "track cache")
    outcomes["tracked-state"] = _decide(work)
    for reason, result in outcomes.items():
        h.test_result(
            f"T10: {reason} is unchanged",
            isinstance(result, Miss) and result.reason == reason,
            f"result={result}",
        )

print("[T11] _tool_version memo")
name = "T11: a non-zero exit is probed again in the same process"
with _case(name) as root:
    tool = _script(root / "tool", "exit 1")
    first = checks._tool_version([str(tool), "--version"], root)
    _script(tool, "echo v1")
    second = checks._tool_version([str(tool), "--version"], root)
    h.test_result(name, first is None and second == "v1", f"first={first!r} second={second!r}")

name = "T11: a successful version stays memoised"
with _case(name) as root:
    tool = _script(root / "tool", "echo v1")
    first = checks._tool_version([str(tool), "--version"], root)
    _script(tool, "echo v2")
    second = checks._tool_version([str(tool), "--version"], root)
    h.test_result(name, first == "v1" and second == "v1", f"first={first!r} second={second!r}")

name = "T11: 'absent' stays memoised"
with _case(name) as root:
    tool = root / "tool"
    first = checks._tool_version([str(tool), "--version"], root)
    _script(tool, "echo v1")
    second = checks._tool_version([str(tool), "--version"], root)
    h.test_result(name, first == "absent" and second == "absent", f"first={first!r} second={second!r}")

h.summarize_and_exit()
