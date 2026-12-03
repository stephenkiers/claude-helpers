#!/usr/bin/env python3
"""
Tests for the shell_split extraction out of scripts/flow-bash-guard.py.

Covers:
1. The guard keeps its behaviour: every command in the quotes-test corpus gets the same
   check_command_for_agent result, the splitter in shell_split agrees with the guard's, and the
   prefix list is still read from the guard module at call time.
2. A copy of the guard without shell_split.py next to it fails closed (exit 2, BLOCKED).

Run with: python3 tests/test_shell_split_extraction.py
"""

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import Harness, REPO_ROOT

import test_flow_bash_guard_quotes as corpus  # noqa: E402

SCRIPTS = REPO_ROOT / "scripts"
GUARD_PATH = SCRIPTS / "flow-bash-guard.py"
sys.path.insert(0, str(SCRIPTS))


def load_guard():
    spec = importlib.util.spec_from_file_location("flow_bash_guard_extraction", GUARD_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def split_or_error(module, command):
    try:
        return module.split_segments(command)
    except module.UnparseableCommand:
        return "unparseable"


def main():
    h = Harness("SHELL_SPLIT EXTRACTION")
    guard = load_guard()
    import shell_split

    print("[Section 1] Guard behaviour is kept")
    entries = (
        [(c, False) for c, _ in corpus.MUST_BECOME_ALLOWED]
        + [(c, False) for c, _ in corpus.MUST_STAY_ALLOWED]
        + [(c, True) for c, _ in corpus.MUST_STAY_BLOCKED]
        + [(c, True) for c, _ in corpus.MUST_BECOME_BLOCKED]
        + [(c, False) for c, _ in corpus.FALSE_NEGATIVE_LEDGER]
    )
    for command, expect_blocked in entries:
        blocked, reason, _rule = guard.check_command_for_agent(command, "flow-implement")
        h.test_result(
            f"corpus result unchanged: {command!r}",
            blocked == expect_blocked,
            f"expected blocked={expect_blocked}, got {blocked} ({reason})",
        )
        h.test_result(
            f"guard and shell_split split the same: {command!r}",
            split_or_error(guard, command) == split_or_error(shell_split, command),
            "split_segments differs between the guard and shell_split",
        )

    tokens = ["FOO=1", "time", "git", "push"]
    h.test_result(
        "strip_command_prefix with () leaves tokens unchanged",
        shell_split.strip_command_prefix(list(tokens), ()) == tokens,
        "tokens were stripped",
    )
    h.test_result(
        "strip_command_prefix with () leaves a zsh =name unchanged",
        shell_split.strip_command_prefix(["=git", "push"], ()) == ["=git", "push"],
        "=git was rewritten",
    )

    original = guard.TRANSPARENT_PREFIXES
    try:
        h.test_result(
            "guard strips prefixes by default",
            guard.strip_command_prefix(list(tokens)) == ["git", "push"],
            f"got {guard.strip_command_prefix(list(tokens))}",
        )
        setattr(guard, "TRANSPARENT_PREFIXES", ())
        h.test_result(
            "emptying guard.TRANSPARENT_PREFIXES stops guard.strip_command_prefix stripping",
            guard.strip_command_prefix(list(tokens)) == tokens,
            f"got {guard.strip_command_prefix(list(tokens))}",
        )
    finally:
        setattr(guard, "TRANSPARENT_PREFIXES", original)

    print()
    print("[Section 2] Guard copied without shell_split.py fails closed")
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "flow-bash-guard.py"
        shutil.copy(GUARD_PATH, copy)
        payload = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": tmp}
        result = subprocess.run(
            [sys.executable, str(copy), "--agent", "flow-implement"],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            cwd=tmp,
            timeout=30,
        )
        h.test_result(
            "missing shell_split.py exits 2",
            result.returncode == 2,
            f"exit {result.returncode}, stderr={result.stderr!r}",
        )
        h.test_result(
            "missing shell_split.py prints BLOCKED",
            "BLOCKED" in result.stderr,
            f"stderr={result.stderr!r}",
        )

    print()
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
