#!/usr/bin/env python3
"""
`./install.sh --check` reports profile link drift (T23).

Each case runs a real install into a throwaway HOME first, so --check starts clean and any later
drift comes from the profile alone.

Run with: python3 tests/test_install_profile_check.py
"""

import os
import subprocess
import tempfile
from pathlib import Path

from _test_harness import REPO_ROOT, Harness

INSTALL_SH = REPO_ROOT / "install.sh"


def isolated_env(home):
    """An environment whose HOME, flow3 config and git identity cannot reach the real user's."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("FLOW3_", "GIT_", "XDG_"))
    }
    env.update(
        HOME=str(home),
        GIT_AUTHOR_NAME="Test",
        GIT_AUTHOR_EMAIL="test@example.com",
        GIT_COMMITTER_NAME="Test",
        GIT_COMMITTER_EMAIL="test@example.com",
    )
    return env


def install(env, *args):
    # --from-worktree: the suite may itself be running inside a linked worktree.
    return subprocess.run(
        ["bash", str(INSTALL_SH), *args],
        capture_output=True,
        text=True,
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )


def profile_lines(result):
    return [line for line in result.stdout.splitlines() if line.startswith("profile-")]


def test_deleted_personal_link_is_drift():
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir).resolve()
        home = root / "home"
        home.mkdir()
        env = isolated_env(home)

        result = install(env, "--from-worktree", "--create-profile", str(root / "profile"))
        if result.returncode != 0:
            return False, f"install failed: {result.stdout}{result.stderr}"

        personal_link = home / ".claude" / "principles.md"
        if not personal_link.is_symlink():
            return False, f"install did not create the personal link {personal_link}"

        before = install(env, "--check")
        if before.returncode != 0 or profile_lines(before):
            return False, f"expected a clean check before deleting: {before.returncode} {before.stdout!r}"

        personal_link.unlink()
        after = install(env, "--check")
        if after.returncode != 1:
            return False, f"expected exit 1, got {after.returncode}: {after.stdout!r}"
        if not profile_lines(after):
            return False, f"expected a 'profile-' line: {after.stdout!r}"
        if personal_link.is_symlink() or personal_link.exists():
            return False, "--check must not recreate the link"
        return True, ""


def test_no_profile_configured_adds_no_lines():
    with tempfile.TemporaryDirectory() as tmpdir:
        home = Path(tmpdir).resolve() / "home"
        home.mkdir()
        env = isolated_env(home)

        result = install(env, "--from-worktree")
        if result.returncode != 0:
            return False, f"install failed: {result.stdout}{result.stderr}"

        check = install(env, "--check")
        if check.returncode != 0:
            return False, f"expected exit 0, got {check.returncode}: {check.stdout!r}"
        if profile_lines(check):
            return False, f"unexpected profile lines: {profile_lines(check)}"
        return True, ""


if __name__ == "__main__":
    h = Harness("INSTALL.SH PROFILE CHECK TEST SUITE")

    passed, msg = test_deleted_personal_link_is_drift()
    h.test_result("deleted personal link is reported and exits 1", passed, msg)

    passed, msg = test_no_profile_configured_adds_no_lines()
    h.test_result("no profile_repo configured prints no profile- lines", passed, msg)

    h.summarize_and_exit()
