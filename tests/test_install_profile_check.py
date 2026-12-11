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

from _tempdirs import temp_dir  # noqa: E402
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


def install(env, *args, cwd=None):
    # --from-worktree: the suite may itself be running inside a linked worktree.
    return subprocess.run(
        ["bash", str(INSTALL_SH), *args],
        cwd=cwd,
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


def sandbox(tmpdir):
    """A throwaway HOME, a separate directory to run install.sh from, and the environment."""
    root = Path(tmpdir).resolve()
    home, caller = root / "home", root / "caller"
    home.mkdir()
    caller.mkdir()
    return home, caller, isolated_env(home)


def recorded_profile(home):
    """The profile_repo: value in preferences.yaml, or None."""
    prefs = home / ".claude" / "preferences.yaml"
    if not prefs.exists():
        return None
    for line in prefs.read_text().splitlines():
        if line.startswith("profile_repo:"):
            return line.split(":", 1)[1].strip() or None
    return None


def test_relative_profile_paths_resolve_against_the_caller():
    for arg, base_name in (("rel/path", "caller"), ("~/tilde-profile", "home")):
        with tempfile.TemporaryDirectory() as tmpdir:
            home, caller, env = sandbox(tmpdir)
            base = caller if base_name == "caller" else home
            expected = base / arg.replace("~/", "")

            result = install(env, "--from-worktree", "--create-profile", arg, cwd=str(caller))
            if result.returncode != 0:
                return False, f"{arg}: install failed: {result.stdout}{result.stderr}"
            if not (expected / "VERSION").is_file():
                return False, f"{arg}: no profile repo at {expected}"
            if recorded_profile(home) != str(expected):
                return False, f"{arg}: recorded {recorded_profile(home)!r}, expected {expected}"
            if (REPO_ROOT / "rel").exists():
                return False, f"{arg}: a profile was created inside the claude-helpers checkout"
    return True, ""


def test_failed_profile_setup_finishes_install_and_exits_1():
    with tempfile.TemporaryDirectory() as tmpdir:
        home, caller, env = sandbox(tmpdir)
        not_a_repo = caller / "plain"
        not_a_repo.mkdir()

        result = install(env, "--from-worktree", "--profile", str(not_a_repo), cwd=str(caller))
        if result.returncode != 1:
            return False, f"expected exit 1, got {result.returncode}: {result.stdout}{result.stderr}"
        if "profile setup failed" not in result.stderr:
            return False, f"expected the failure to be reported: {result.stderr!r}"
        if "Claude helpers installed!" not in result.stdout:
            return False, f"the rest of the install did not finish: {result.stdout!r}"
        if not (home / ".claude" / "commands" / "setup-local.md").is_symlink():
            return False, "the other links were not created"
        if recorded_profile(home) is not None:
            return False, f"a failed setup recorded {recorded_profile(home)!r}"
        return True, ""


def test_skip_profile_records_nothing():
    with tempfile.TemporaryDirectory() as tmpdir:
        home, caller, env = sandbox(tmpdir)

        result = install(env, "--from-worktree", "--skip-profile", cwd=str(caller))
        if result.returncode != 0:
            return False, f"install failed: {result.stdout}{result.stderr}"
        if recorded_profile(home) is not None:
            return False, f"--skip-profile recorded {recorded_profile(home)!r}"
        if (home / ".claude" / "principles.md").is_symlink():
            return False, "--skip-profile created the personal link"
        return True, ""


def test_profile_flag_without_value_is_an_error():
    for flag in ("--profile", "--create-profile"):
        with tempfile.TemporaryDirectory() as tmpdir:
            home, caller, env = sandbox(tmpdir)

            result = install(env, "--from-worktree", flag, cwd=str(caller))
            if result.returncode != 1:
                return False, f"{flag}: expected exit 1, got {result.returncode}"
            if "needs a PATH" not in result.stderr:
                return False, f"{flag}: unexpected message: {result.stderr!r}"
            if (home / ".claude").exists():
                return False, f"{flag}: install went ahead anyway"
    return True, ""


def test_plain_install_relinks_a_recorded_profile():
    with tempfile.TemporaryDirectory() as tmpdir:
        home, caller, env = sandbox(tmpdir)
        profile = caller / "profile"
        env["FLOW3_CONFIG_HOME"] = str(home / ".claude" / "claude-helpers")

        result = install(env, "--from-worktree", "--create-profile", str(profile), cwd=str(caller))
        if result.returncode != 0:
            return False, f"setup install failed: {result.stdout}{result.stderr}"
        if recorded_profile(home) != str(profile):
            return False, f"profile not recorded: {recorded_profile(home)!r}"

        # A project file pulled in from another machine, after the profile was set up.
        (profile / "projects").mkdir(exist_ok=True)
        (profile / "projects" / "o.n.md").write_text("# o/n\n")

        # Plain install: no profile flag, non-TTY stdin (install() uses DEVNULL).
        plain = install(env, "--from-worktree", cwd=str(caller))
        link = home / ".claude" / "claude-helpers" / "o.n.principles.md"
        if not link.is_symlink():
            return False, f"plain install did not link projects/o.n.md: rc={plain.returncode} {plain.stdout}{plain.stderr}"
        if link.resolve() != (profile / "projects" / "o.n.md").resolve():
            return False, f"link points at {os.readlink(link)}, expected the profile's projects/o.n.md"
        return True, ""


def test_plain_install_is_offline_and_survives_an_unadopted_file():
    home, caller, env = sandbox(temp_dir(prefix="install-relink-"))
    profile = caller / "profile"
    config = home / ".claude" / "claude-helpers"
    env["FLOW3_CONFIG_HOME"] = str(config)
    result = install(env, "--from-worktree", "--create-profile", str(profile), cwd=str(caller))
    if result.returncode != 0:
        return False, f"setup install failed: {result.stdout}{result.stderr}"

    # A GitHub origin (so a visibility check would call gh), a fake gh that logs calls, a real file
    # where one project link belongs, and another project file that still needs its link.
    subprocess.run(["git", "-C", str(profile), "remote", "add", "origin", "https://github.com/o/n"], check=True)
    bin_dir = caller / "bin"
    bin_dir.mkdir()
    log = caller / "gh.log"
    (bin_dir / "gh").write_text('#!/bin/sh\necho called >> "%s"\necho \'{"visibility":"PUBLIC"}\'\n' % log)
    (bin_dir / "gh").chmod(0o755)
    env["PATH"] = str(bin_dir) + os.pathsep + env["PATH"]
    for key in ("o.blocked", "o.free"):
        (profile / "projects" / (key + ".md")).write_text("# %s\n" % key)
    config.mkdir(parents=True, exist_ok=True)
    real = config / "o.blocked.principles.md"
    real.write_text("local\n")

    plain = install(env, "--from-worktree", cwd=str(caller))
    if plain.returncode != 0:
        return False, f"plain install failed over an unadopted file: {plain.stdout}{plain.stderr}"
    if "is a real file" not in plain.stderr or "setup --adopt" not in plain.stderr:
        return False, f"the unadopted file was not warned about: {plain.stderr!r}"
    if real.is_symlink() or real.read_text() != "local\n":
        return False, "the real file was touched"
    if not (config / "o.free.principles.md").is_symlink():
        return False, "the other project link was not made"
    if log.exists():
        return False, "plain install called gh"
    return True, ""


def test_profile_remote_with_skip_profile_is_an_error():
    with tempfile.TemporaryDirectory() as tmpdir:
        home, caller, env = sandbox(tmpdir)

        result = install(env, "--from-worktree", "--profile-remote", "--skip-profile", cwd=str(caller))
        if result.returncode != 1:
            return False, f"expected exit 1, got {result.returncode}: {result.stdout}{result.stderr}"
        if "Error: --profile-remote cannot be used with --skip-profile" not in result.stderr:
            return False, f"the conflict was not named on stderr: {result.stderr!r}"
        if (home / ".claude").exists() or recorded_profile(home) is not None:
            return False, "the conflicting run changed the install before refusing"
        return True, ""


if __name__ == "__main__":
    h = Harness("INSTALL.SH PROFILE CHECK TEST SUITE")

    passed, msg = test_deleted_personal_link_is_drift()
    h.test_result("deleted personal link is reported and exits 1", passed, msg)

    passed, msg = test_no_profile_configured_adds_no_lines()
    h.test_result("no profile_repo configured prints no profile- lines", passed, msg)

    passed, msg = test_relative_profile_paths_resolve_against_the_caller()
    h.test_result("relative and ~ profile paths resolve against the caller", passed, msg)

    passed, msg = test_failed_profile_setup_finishes_install_and_exits_1()
    h.test_result("a failed profile setup finishes the install and exits 1", passed, msg)

    passed, msg = test_skip_profile_records_nothing()
    h.test_result("--skip-profile records nothing", passed, msg)

    passed, msg = test_profile_flag_without_value_is_an_error()
    h.test_result("a profile flag with no PATH exits 1", passed, msg)

    passed, msg = test_plain_install_relinks_a_recorded_profile()
    h.test_result("plain install re-links a recorded profile's projects/<key>.md", passed, msg)

    passed, msg = test_plain_install_is_offline_and_survives_an_unadopted_file()
    h.test_result("plain install is offline and does not fail on an unadopted file", passed, msg)

    passed, msg = test_profile_remote_with_skip_profile_is_an_error()
    h.test_result("--profile-remote with --skip-profile exits 1 before changing anything", passed, msg)

    h.summarize_and_exit()
