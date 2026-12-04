#!/usr/bin/env python3
"""
Test suite for install.sh recursive symlink behavior (item 5).

Covers:
1. Nested files (e.g. scripts/workflow/*.py) get symlinked into mirrored nested path
2. Doubly-nested files (e.g. scripts/workflow/providers/*.py) also get symlinked
3. Files under __pycache__ directories (at any depth) are NOT linked
4. Stale nested symlinks get pruned
5. Existing top-level-only behavior still works (pre-existing case)

Run with: python3 tests/test_install_sh_symlinks.py
"""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from _test_harness import REPO_ROOT, Harness

INSTALL_SH = REPO_ROOT / "install.sh"


def run_bash_script(args, cwd=None, env=None):
    """Run a bash script as a subprocess. Returns (returncode, stdout, stderr)."""
    cmd = ["bash"] + args
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        cwd=cwd,
        env=env,
    )
    return result.returncode, result.stdout, result.stderr


def setup_test_repo_with_install_sh(tmpdir_path, source_repo):
    """Copy install.sh into the source_repo so REPO_DIR resolves correctly."""
    install_sh_copy = source_repo / "install.sh"
    shutil.copy(INSTALL_SH, install_sh_copy)
    install_sh_copy.chmod(0o755)
    return install_sh_copy


def setup_test_settings_with_hooks(test_home):
    """Pre-seed settings.json with flow agent hooks to satisfy install.sh --check assertions."""
    import json
    settings_file = test_home / ".claude" / "settings.json"
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings = {
        "hooks": {
            "PreToolUse": [
                {"matcher": "Agent|Task", "hooks": [{"type": "command", "command": f"{test_home}/.claude/scripts/flow-agent-guard.py --agent auto"}]},
                {"matcher": "Skill", "hooks": [{"type": "command", "command": f"{test_home}/.claude/scripts/flow-skill-guard.py --agent auto"}]},
                {"matcher": "Bash", "hooks": [{"type": "command", "command": f"{test_home}/.claude/scripts/flow-bash-guard.py --agent auto"}]},
            ]
        }
    }
    settings_file.write_text(json.dumps(settings))


def test_nested_file_symlinked():
    """A nested file (scripts/workflow/cli.py) gets symlinked into mirrored path."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)

        # Create fake HOME and source repo structure
        test_home = tmpdir_path / "home"
        test_home.mkdir()

        # Pre-seed settings.json with flow agent hooks
        setup_test_settings_with_hooks(test_home)

        # Create synthetic source repo with nested file
        source_repo = tmpdir_path / "repo"
        source_repo.mkdir()
        scripts_dir = source_repo / "scripts"
        scripts_dir.mkdir()
        workflow_dir = scripts_dir / "workflow"
        workflow_dir.mkdir()

        # Create a test file in the nested directory
        test_file = workflow_dir / "test_module.py"
        test_file.write_text("# test nested file\n")

        # Also create top-level files for comparison
        top_level_file = source_repo / "commands"
        top_level_file.mkdir()
        (top_level_file / "test_cmd.md").write_text("test command\n")

        # Copy install.sh into the test repo so REPO_DIR resolves correctly
        install_sh_copy = setup_test_repo_with_install_sh(tmpdir_path, source_repo)

        # Run install.sh with our test directories
        env = os.environ.copy()
        env["HOME"] = str(test_home)

        code, stdout, stderr = run_bash_script([str(install_sh_copy)], env=env)

        # Check that the nested file was symlinked
        claude_dir = test_home / ".claude"
        target_symlink = claude_dir / "scripts" / "workflow" / "test_module.py"

        if not target_symlink.is_symlink():
            return False, f"nested symlink not created at {target_symlink}"

        # Verify it points to the right place
        link_target = target_symlink.readlink()
        expected_target = test_file
        if link_target != expected_target:
            return False, f"symlink points to {link_target}, expected {expected_target}"

        return True, ""


def test_doubly_nested_file_symlinked():
    """A doubly-nested file (scripts/workflow/providers/base.py) gets symlinked."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)

        # Create fake HOME and source repo structure
        test_home = tmpdir_path / "home"
        test_home.mkdir()

        # Pre-seed settings.json with flow agent hooks
        setup_test_settings_with_hooks(test_home)

        # Create synthetic source repo with doubly-nested file
        source_repo = tmpdir_path / "repo"
        source_repo.mkdir()
        scripts_dir = source_repo / "scripts"
        scripts_dir.mkdir()
        workflow_dir = scripts_dir / "workflow"
        workflow_dir.mkdir()
        providers_dir = workflow_dir / "providers"
        providers_dir.mkdir()

        # Create a test file in the doubly-nested directory
        test_file = providers_dir / "test_provider.py"
        test_file.write_text("# test doubly-nested file\n")

        # Create at least one top-level file so install.sh processes the dir
        top_level_file = source_repo / "commands"
        top_level_file.mkdir()
        (top_level_file / "test_cmd.md").write_text("test command\n")

        # Copy install.sh into the test repo so REPO_DIR resolves correctly
        install_sh_copy = setup_test_repo_with_install_sh(tmpdir_path, source_repo)

        # Run install.sh with our test directories
        env = os.environ.copy()
        env["HOME"] = str(test_home)

        code, stdout, stderr = run_bash_script([str(install_sh_copy)], env=env)

        # Check that the doubly-nested file was symlinked
        claude_dir = test_home / ".claude"
        target_symlink = claude_dir / "scripts" / "workflow" / "providers" / "test_provider.py"

        if not target_symlink.is_symlink():
            return False, f"doubly-nested symlink not created at {target_symlink}"

        # Verify it points to the right place
        link_target = target_symlink.readlink()
        expected_target = test_file
        if link_target != expected_target:
            return False, f"symlink points to {link_target}, expected {expected_target}"

        return True, ""


def test_pycache_files_not_symlinked():
    """Files under __pycache__ directories are NOT symlinked."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)

        # Create fake HOME and source repo structure
        test_home = tmpdir_path / "home"
        test_home.mkdir()

        # Pre-seed settings.json with flow agent hooks
        setup_test_settings_with_hooks(test_home)

        # Create synthetic source repo
        source_repo = tmpdir_path / "repo"
        source_repo.mkdir()
        scripts_dir = source_repo / "scripts"
        scripts_dir.mkdir()

        # Create __pycache__ directory with a file
        pycache_dir = scripts_dir / "__pycache__"
        pycache_dir.mkdir()
        cache_file = pycache_dir / "cli.cpython-39.pyc"
        cache_file.write_text("fake compiled python\n")

        # Create a normal file to ensure the dir is processed
        normal_file = scripts_dir / "normal.py"
        normal_file.write_text("# normal file\n")

        # Create at least one top-level file
        top_level_file = source_repo / "commands"
        top_level_file.mkdir()
        (top_level_file / "test_cmd.md").write_text("test command\n")

        # Copy install.sh into the test repo so REPO_DIR resolves correctly
        install_sh_copy = setup_test_repo_with_install_sh(tmpdir_path, source_repo)

        # Run install.sh
        env = os.environ.copy()
        env["HOME"] = str(test_home)

        code, stdout, stderr = run_bash_script([str(install_sh_copy)], env=env)

        # Check that __pycache__ file was NOT symlinked
        claude_dir = test_home / ".claude"
        pycache_target = claude_dir / "scripts" / "__pycache__"

        if pycache_target.exists():
            return False, f"__pycache__ directory should not have been created at {pycache_target}"

        # But the normal file should have been symlinked
        normal_target = claude_dir / "scripts" / "normal.py"
        if not normal_target.is_symlink():
            return False, f"normal.py should have been symlinked at {normal_target}"

        return True, ""


def test_pycache_at_any_depth_not_symlinked():
    """Files under __pycache__ at any depth are NOT symlinked."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)

        # Create fake HOME and source repo structure
        test_home = tmpdir_path / "home"
        test_home.mkdir()

        # Pre-seed settings.json with flow agent hooks
        setup_test_settings_with_hooks(test_home)

        # Create synthetic source repo
        source_repo = tmpdir_path / "repo"
        source_repo.mkdir()
        scripts_dir = source_repo / "scripts"
        scripts_dir.mkdir()
        workflow_dir = scripts_dir / "workflow"
        workflow_dir.mkdir()

        # Create __pycache__ at nested level
        pycache_dir = workflow_dir / "__pycache__"
        pycache_dir.mkdir()
        cache_file = pycache_dir / "cli.cpython-39.pyc"
        cache_file.write_text("fake compiled python\n")

        # Create a normal nested file to ensure the dir is processed
        normal_file = workflow_dir / "normal.py"
        normal_file.write_text("# normal nested file\n")

        # Create at least one top-level file
        top_level_file = source_repo / "commands"
        top_level_file.mkdir()
        (top_level_file / "test_cmd.md").write_text("test command\n")

        # Copy install.sh into the test repo so REPO_DIR resolves correctly
        install_sh_copy = setup_test_repo_with_install_sh(tmpdir_path, source_repo)

        # Run install.sh
        env = os.environ.copy()
        env["HOME"] = str(test_home)

        code, stdout, stderr = run_bash_script([str(install_sh_copy)], env=env)

        # Check that nested __pycache__ file was NOT symlinked
        claude_dir = test_home / ".claude"
        pycache_target = claude_dir / "scripts" / "workflow" / "__pycache__"

        if pycache_target.exists():
            return False, f"nested __pycache__ should not exist at {pycache_target}"

        # But the normal file should have been symlinked
        normal_target = claude_dir / "scripts" / "workflow" / "normal.py"
        if not normal_target.is_symlink():
            return False, f"normal.py should have been symlinked at {normal_target}"

        return True, ""


def test_stale_nested_symlink_pruned():
    """A stale nested symlink (pointing at deleted source) gets pruned."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)

        # Create fake HOME and source repo structure
        test_home = tmpdir_path / "home"
        test_home.mkdir()

        # Pre-seed settings.json with flow agent hooks
        setup_test_settings_with_hooks(test_home)

        claude_dir = test_home / ".claude"

        # Create synthetic source repo
        source_repo = tmpdir_path / "repo"
        source_repo.mkdir()
        scripts_dir = source_repo / "scripts"
        scripts_dir.mkdir()
        workflow_dir = scripts_dir / "workflow"
        workflow_dir.mkdir()

        # Create a normal file
        normal_file = workflow_dir / "normal.py"
        normal_file.write_text("# normal file\n")

        # Create at least one top-level file
        top_level_file = source_repo / "commands"
        top_level_file.mkdir()
        (top_level_file / "test_cmd.md").write_text("test command\n")

        # Pre-create a stale symlink (pointing at non-existent file)
        target_dir = claude_dir / "scripts" / "workflow"
        target_dir.mkdir(parents=True)
        stale_symlink = target_dir / "deleted_module.py"
        deleted_source = source_repo / "scripts" / "workflow" / "deleted_module.py"

        # Create symlink pointing to a file that doesn't exist (and won't)
        os.symlink(deleted_source, stale_symlink)

        # Verify the stale symlink exists before install.sh runs
        if not stale_symlink.is_symlink():
            return False, "failed to create test stale symlink"

        # Copy install.sh into the test repo so REPO_DIR resolves correctly
        install_sh_copy = setup_test_repo_with_install_sh(tmpdir_path, source_repo)

        # Run install.sh
        env = os.environ.copy()
        env["HOME"] = str(test_home)

        code, stdout, stderr = run_bash_script([str(install_sh_copy)], env=env)

        # Check that the stale symlink was pruned
        if stale_symlink.exists() or stale_symlink.is_symlink():
            return False, f"stale symlink should have been pruned but still exists: {stale_symlink}"

        # But the normal file should still be symlinked
        normal_target = claude_dir / "scripts" / "workflow" / "normal.py"
        if not normal_target.is_symlink():
            return False, f"normal.py should have been symlinked at {normal_target}"

        return True, ""


def test_top_level_files_still_work():
    """Existing top-level file symlinkin (pre-existing case) still works."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)

        # Create fake HOME and source repo structure
        test_home = tmpdir_path / "home"
        test_home.mkdir()

        # Pre-seed settings.json with flow agent hooks
        setup_test_settings_with_hooks(test_home)

        # Create synthetic source repo with only top-level files
        source_repo = tmpdir_path / "repo"
        source_repo.mkdir()

        # Create multiple top-level files
        for dirname in ["commands", "reviewers", "prompts", "agents", "scripts"]:
            dir_path = source_repo / dirname
            dir_path.mkdir()
            # Create a file in each directory
            (dir_path / f"test_{dirname}.txt").write_text(f"test {dirname}\n")

        # Copy install.sh into the test repo so REPO_DIR resolves correctly
        install_sh_copy = setup_test_repo_with_install_sh(tmpdir_path, source_repo)

        # Run install.sh
        env = os.environ.copy()
        env["HOME"] = str(test_home)

        code, stdout, stderr = run_bash_script([str(install_sh_copy)], env=env)

        # Check that all top-level files were symlinked
        claude_dir = test_home / ".claude"

        for dirname in ["commands", "reviewers", "prompts", "agents", "scripts"]:
            target_symlink = claude_dir / dirname / f"test_{dirname}.txt"

            if not target_symlink.is_symlink():
                return False, f"top-level symlink not created for {dirname}/test_{dirname}.txt"

            # Verify it points to the right place
            link_target = target_symlink.readlink()
            expected_target = source_repo / dirname / f"test_{dirname}.txt"
            if link_target != expected_target:
                return False, f"symlink for {dirname} points to {link_target}, expected {expected_target}"

        return True, ""


def test_empty_subdirectories_cleaned_up():
    """Empty subdirectories left behind by pruning are cleaned up."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)

        # Create fake HOME and source repo structure
        test_home = tmpdir_path / "home"
        test_home.mkdir()

        # Pre-seed settings.json with flow agent hooks
        setup_test_settings_with_hooks(test_home)

        claude_dir = test_home / ".claude"

        # Create synthetic source repo
        source_repo = tmpdir_path / "repo"
        source_repo.mkdir()
        scripts_dir = source_repo / "scripts"
        scripts_dir.mkdir()

        # Create a normal file
        normal_file = scripts_dir / "normal.py"
        normal_file.write_text("# normal file\n")

        # Create at least one top-level file
        top_level_file = source_repo / "commands"
        top_level_file.mkdir()
        (top_level_file / "test_cmd.md").write_text("test command\n")

        # Pre-create a stale symlink in a nested directory
        target_subdir = claude_dir / "scripts" / "subdir"
        target_subdir.mkdir(parents=True)
        stale_symlink = target_subdir / "stale.py"

        # Create symlink pointing to non-existent file
        os.symlink("/nonexistent/file.py", stale_symlink)

        # Verify structure exists before install.sh runs
        if not target_subdir.exists():
            return False, "failed to create test subdirectory"

        # Copy install.sh into the test repo so REPO_DIR resolves correctly
        install_sh_copy = setup_test_repo_with_install_sh(tmpdir_path, source_repo)

        # Run install.sh
        env = os.environ.copy()
        env["HOME"] = str(test_home)

        code, stdout, stderr = run_bash_script([str(install_sh_copy)], env=env)

        # Check that the empty subdirectory was cleaned up
        if target_subdir.exists():
            # If it exists, it should have at least some files
            files_in_subdir = list(target_subdir.iterdir())
            if len(files_in_subdir) == 0:
                return False, f"empty subdirectory should have been cleaned up: {target_subdir}"

        # Note: This test is checking that empty dirs get cleaned, but the dir itself
        # might be recreated by the normal linking process. The important thing is that
        # directories with only stale symlinks get their empty subdirs cleaned.

        return True, ""


def test_nested_structure_preserved():
    """Nested directory structure is preserved across multiple levels."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)

        # Create fake HOME and source repo structure
        test_home = tmpdir_path / "home"
        test_home.mkdir()

        # Pre-seed settings.json with flow agent hooks
        setup_test_settings_with_hooks(test_home)

        # Create synthetic source repo with deeply nested structure
        source_repo = tmpdir_path / "repo"
        source_repo.mkdir()
        scripts_dir = source_repo / "scripts"
        scripts_dir.mkdir()
        workflow_dir = scripts_dir / "workflow"
        workflow_dir.mkdir()
        providers_dir = workflow_dir / "providers"
        providers_dir.mkdir()

        # Create files at various levels
        (scripts_dir / "root_script.py").write_text("# root\n")
        (workflow_dir / "workflow_script.py").write_text("# workflow\n")
        (providers_dir / "provider_script.py").write_text("# provider\n")

        # Create at least one top-level file
        top_level_file = source_repo / "commands"
        top_level_file.mkdir()
        (top_level_file / "test_cmd.md").write_text("test command\n")

        # Copy install.sh into the test repo so REPO_DIR resolves correctly
        install_sh_copy = setup_test_repo_with_install_sh(tmpdir_path, source_repo)

        # Run install.sh
        env = os.environ.copy()
        env["HOME"] = str(test_home)

        code, stdout, stderr = run_bash_script([str(install_sh_copy)], env=env)

        # Check that all files at all levels were symlinked
        claude_dir = test_home / ".claude"

        test_cases = [
            ("scripts", "root_script.py"),
            ("scripts/workflow", "workflow_script.py"),
            ("scripts/workflow/providers", "provider_script.py"),
        ]

        for rel_dir, filename in test_cases:
            target_symlink = claude_dir / rel_dir / filename
            if not target_symlink.is_symlink():
                return False, f"symlink not created at {target_symlink}"

        return True, ""


def test_second_run_skips_relink_of_correct_symlink():
    """Running install.sh twice does not re-create an already-correct symlink.

    Exercises the "already correct -> skip re-linking" optimization branch
    (the `[ -L "$target_file" ] && [ "$(readlink "$target_file")" = "$source_file" ]`
    check). `ln -sf` unlinks and recreates a symlink, which changes its inode;
    if the skip branch is not taken on the second run, the symlink's inode
    will differ before vs. after the second run.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)

        test_home = tmpdir_path / "home"
        test_home.mkdir()

        # Pre-seed settings.json with flow agent hooks
        setup_test_settings_with_hooks(test_home)

        source_repo = tmpdir_path / "repo"
        source_repo.mkdir()
        scripts_dir = source_repo / "scripts"
        scripts_dir.mkdir()
        (scripts_dir / "normal.py").write_text("# normal file\n")

        top_level_file = source_repo / "commands"
        top_level_file.mkdir()
        (top_level_file / "test_cmd.md").write_text("test command\n")

        install_sh_copy = setup_test_repo_with_install_sh(tmpdir_path, source_repo)

        env = os.environ.copy()
        env["HOME"] = str(test_home)

        # First run creates the symlink.
        code, stdout, stderr = run_bash_script([str(install_sh_copy)], env=env)

        claude_dir = test_home / ".claude"
        target_symlink = claude_dir / "scripts" / "normal.py"

        if not target_symlink.is_symlink():
            return False, f"symlink not created at {target_symlink}"

        inode_before = os.lstat(target_symlink).st_ino

        # Second run should skip re-linking since the symlink is already correct.
        code, stdout, stderr = run_bash_script([str(install_sh_copy)], env=env)

        if not target_symlink.is_symlink():
            return False, f"symlink missing after second run at {target_symlink}"

        inode_after = os.lstat(target_symlink).st_ino

        if inode_before != inode_after:
            return False, (
                f"symlink was unnecessarily re-linked on second run "
                f"(inode changed from {inode_before} to {inode_after})"
            )

        return True, ""


def test_python3_not_found():
    """install.sh fails when python3 is not found in PATH."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)

        test_home = tmpdir_path / "home"
        test_home.mkdir()

        source_repo = tmpdir_path / "repo"
        source_repo.mkdir()
        commands_dir = source_repo / "commands"
        commands_dir.mkdir()
        (commands_dir / "test_cmd.md").write_text("test command\n")

        install_sh_copy = setup_test_repo_with_install_sh(tmpdir_path, source_repo)

        # Create an empty bin directory
        fake_bin_dir = tmpdir_path / "no_python3_bin"
        fake_bin_dir.mkdir()

        env = os.environ.copy()
        env["HOME"] = str(test_home)
        # Set PATH to include only /bin (which has bash) and our fake empty bin dir
        # This excludes typical Homebrew/pyenv locations where python3 lives
        env["PATH"] = "/bin:" + str(fake_bin_dir)

        code, stdout, stderr = run_bash_script([str(install_sh_copy)], env=env)

        # Should exit with non-zero code
        if code == 0:
            return False, "install.sh should have failed when python3 is not found"

        # Error message should mention python3 not found
        if "python3 not found" not in stderr:
            return False, f"expected 'python3 not found' in stderr, got: {stderr}"

        # Error should mention the affected commands
        if "/track-and-start" not in stderr or "/shipit" not in stderr:
            return False, f"expected mention of affected commands in stderr, got: {stderr}"

        return True, ""


def test_python3_old_version():
    """install.sh fails with the 'too old' message when python3 resolves but is < 3.10."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)

        test_home = tmpdir_path / "home"
        test_home.mkdir()

        source_repo = tmpdir_path / "repo"
        source_repo.mkdir()
        commands_dir = source_repo / "commands"
        commands_dir.mkdir()
        (commands_dir / "test_cmd.md").write_text("test command\n")

        install_sh_copy = setup_test_repo_with_install_sh(tmpdir_path, source_repo)

        fake_bin_dir = tmpdir_path / "fake_bin"
        fake_bin_dir.mkdir()

        # Fake python3 that behaves like a genuinely old (but not broken) interpreter:
        # the version-check invocation (`-c "import sys; sys.exit(...)"`) fails silently
        # (no stderr) with exit 1, and the follow-up version-string invocation
        # (`-c 'import platform; print(...)'`) succeeds and reports an old version.
        # This exercises the "too old" branch specifically, distinct from the
        # broken-shim branch (which fires when the version-check call itself emits stderr).
        fake_python3 = fake_bin_dir / "python3"
        fake_python3.write_text("""#!/bin/sh
# Fake python3 simulating a genuinely old (3.6.0) interpreter.
case "$2" in
    *platform.python_version*)
        echo "3.6.0"
        exit 0
        ;;
    *)
        exit 1
        ;;
esac
""")
        fake_python3.chmod(0o755)

        if not fake_python3.exists():
            return False, f"fake python3 file was not created at {fake_python3}"
        if not os.access(fake_python3, os.X_OK):
            return False, f"fake python3 file is not executable: {fake_python3}"

        env = os.environ.copy()
        env["HOME"] = str(test_home)
        env["PATH"] = str(fake_bin_dir) + ":" + env.get("PATH", "")

        code, stdout, stderr = run_bash_script([str(install_sh_copy)], env=env)

        if code == 0:
            return False, "install.sh should have exited with non-zero code when python3 is too old"

        if "3.6.0" not in stderr:
            return False, f"expected the detected old version '3.6.0' in stderr, got: {stderr}"

        if "requires Python" not in stderr:
            return False, f"expected the 'too old' error text in stderr, got: {stderr}"

        # install.sh's python3 check should prevent symlink installation and exit early
        claude_commands = test_home / ".claude" / "commands"
        if claude_commands.exists() and len(list(claude_commands.glob("*"))) > 0:
            return False, "install.sh should have exited before symlinking when python3 check fails"

        return True, ""


def test_refuses_linked_worktree():
    """install.sh refuses to run from a linked git worktree unless --from-worktree is passed."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)
        test_home = tmpdir_path / "home"
        test_home.mkdir()
        main_repo = tmpdir_path / "main"
        (main_repo / "commands").mkdir(parents=True)
        (main_repo / "commands" / "test_cmd.md").write_text("test command\n")
        # git tracks no empty dirs, so give every linked dir a file the worktree checkout keeps
        for d in ("reviewers", "prompts", "agents", "scripts"):
            (main_repo / d).mkdir()
            (main_repo / d / "keep.md").write_text("keep\n")
        (main_repo / "prompts" / "preferences.yaml.template").write_text("{}\n")
        setup_test_repo_with_install_sh(tmpdir_path, main_repo)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(main_repo)]
        subprocess.run(git[:-2] + ["init", "-q", str(main_repo)], check=True)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-qm", "init"], check=True)
        linked = tmpdir_path / "linked"
        subprocess.run(git + ["worktree", "add", "-q", str(linked)], check=True)

        env = os.environ.copy()
        env["HOME"] = str(test_home)
        claude_cmd = test_home / ".claude" / "commands" / "test_cmd.md"

        code, _, stderr = run_bash_script([str(linked / "install.sh")], env=env)
        if code == 0 or "linked worktree" not in stderr:
            return False, f"expected a refusal from the linked worktree, got code={code} stderr={stderr!r}"
        if claude_cmd.exists() or claude_cmd.is_symlink():
            return False, "refused install must not create any link"

        code, _, stderr = run_bash_script([str(linked / "install.sh"), "--from-worktree"], env=env)
        if code != 0 or not claude_cmd.is_symlink():
            return False, f"--from-worktree should install, got code={code} stderr={stderr!r}"

        # --check is read-only drift reporting, so it is exempt from the guard and must run from
        # a linked worktree. Links were just installed from there, so it should report no drift.
        code, stdout, stderr = run_bash_script([str(linked / "install.sh"), "--check"], env=env)
        if code != 0 or "linked worktree" in stderr or "No drift" not in stdout:
            return False, f"--check from a linked worktree should be exempt, got code={code} stderr={stderr!r}"

        code, _, stderr = run_bash_script([str(main_repo / "install.sh")], env=env)
        if code != 0 or claude_cmd.resolve() != (main_repo / "commands" / "test_cmd.md").resolve():
            return False, f"main worktree install should succeed and relink, got code={code} stderr={stderr!r}"

        return True, ""


def test_flow_step_agent_files_detected_by_check():
    """./install.sh --check detects missing flow-*.md, flow-step-contract.md, and flow-*-guard.py files.

    Tests the new files added in #358: agents/flow-implement.md, agents/flow-review.md,
    prompts/flow-step-contract.md, and the guard scripts.

    Uses a single temp repo: first checks for unlinked files before install, then installs,
    then verifies no drift and all files are symlinked.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir_path = Path(tmpdir)
        test_home = tmpdir_path / "home"
        test_home.mkdir()

        # Pre-seed settings.json with flow agent hooks
        setup_test_settings_with_hooks(test_home)

        # Create a single repo with the new files added but not yet installed
        source_repo = tmpdir_path / "repo"
        source_repo.mkdir()

        # Create directory structure
        for dirname in ["commands", "reviewers", "prompts", "agents", "scripts"]:
            (source_repo / dirname).mkdir()
            (source_repo / dirname / "keep.md").write_text("placeholder\n")

        # Add preferences.yaml.template (required by install.sh)
        (source_repo / "prompts" / "preferences.yaml.template").write_text("# Preferences template\n")

        # Add the six new files to the repo
        (source_repo / "agents" / "flow-implement.md").write_text("---\nname: flow-implement\n---\n")
        (source_repo / "agents" / "flow-review.md").write_text("---\nname: flow-review\n---\n")
        (source_repo / "prompts" / "flow-step-contract.md").write_text("# Step contract\n")
        (source_repo / "scripts" / "flow-agent-guard.py").write_text("#!/usr/bin/env python3\n")
        (source_repo / "scripts" / "flow-skill-guard.py").write_text("#!/usr/bin/env python3\n")
        (source_repo / "scripts" / "flow-bash-guard.py").write_text("#!/usr/bin/env python3\n")

        # Copy install.sh into the repo so REPO_DIR resolves correctly
        setup_test_repo_with_install_sh(tmpdir_path, source_repo)

        env = os.environ.copy()
        env["HOME"] = str(test_home)

        # Phase 1: Run --check before installing (should report unlinked files)
        code, stdout, stderr = run_bash_script(
            [str(source_repo / "install.sh"), "--check"],
            env=env
        )

        # The check should report unlinked files and exit nonzero
        drift_reported = (
            "unlinked:" in stdout or "unlinked:" in stderr or
            "flow-implement.md" in stdout or "flow-implement.md" in stderr
        )

        if not drift_reported:
            return False, f"--check should report unlinked flow-*.md files, got code={code} stdout: {stdout}, stderr: {stderr}"

        if code == 0:
            return False, f"--check should exit nonzero when drift is detected, got code {code}"

        # Phase 2: Run install.sh to install the files
        code, stdout, stderr = run_bash_script(
            [str(source_repo / "install.sh")],
            env=env
        )

        if code != 0:
            return False, f"install.sh should succeed, got code={code} stderr={stderr}"

        # Phase 3: Run --check again (should report no drift)
        code, stdout, stderr = run_bash_script(
            [str(source_repo / "install.sh"), "--check"],
            env=env
        )

        if code != 0 or "No drift" not in stdout:
            return False, f"--check should report no drift after installation, got code={code} stdout: {stdout}"

        # Verify the new files were actually symlinked
        new_files_to_check = [
            test_home / ".claude" / "agents" / "flow-implement.md",
            test_home / ".claude" / "agents" / "flow-review.md",
            test_home / ".claude" / "prompts" / "flow-step-contract.md",
            test_home / ".claude" / "scripts" / "flow-agent-guard.py",
            test_home / ".claude" / "scripts" / "flow-skill-guard.py",
            test_home / ".claude" / "scripts" / "flow-bash-guard.py",
        ]

        missing_links = [f for f in new_files_to_check if not f.is_symlink()]
        if missing_links:
            return False, f"New files not symlinked: {missing_links}"

        return True, ""


def test_install_sh_hooks_guarded_with_error_suppression():
    """install.sh hook_command variable is guarded with 2>/dev/null || true."""
    try:
        with open(INSTALL_SH, 'r') as f:
            lines = f.readlines()

        # Find the hook_command assignment line
        hook_command_line = None
        for i, line in enumerate(lines):
            if 'hook_command=' in line and 'run-metrics.py' in line:
                hook_command_line = line
                break

        if hook_command_line is None:
            return False, "install.sh missing hook_command assignment with run-metrics.py"

        # Verify the guard is included in the hook_command assignment
        if '2>/dev/null || true' not in hook_command_line:
            return False, f"hook_command missing '2>/dev/null || true' guard. line: {hook_command_line}"

        # Verify all 4 hook types are defined
        hook_types = ["SessionStart", "SessionEnd", "SubagentStart", "SubagentStop"]
        found_hooks = sum(1 for hook_type in hook_types if hook_type in ''.join(lines))

        if found_hooks < 4:
            return False, f"install.sh only mentions {found_hooks}/4 hook types"

        return True, ""
    except Exception as e:
        return False, f"error reading install.sh: {e}"


def test_install_sh_no_flag_prints_telemetry_already_registered():
    """install.sh no-flag branch prints already-registered message when hooks exist."""
    with tempfile.TemporaryDirectory() as tmpdir:
        # Create a minimal HOME and CLAUDE_DIR for install.sh
        test_home = Path(tmpdir) / "home"
        test_home.mkdir()
        claude_dir = test_home / ".claude"
        claude_dir.mkdir()

        # Create a fake repo with all five directories and preferences.yaml.template
        source_repo = Path(tmpdir) / "repo"
        source_repo.mkdir()
        for dirname in ["commands", "reviewers", "prompts", "agents", "scripts"]:
            (source_repo / dirname).mkdir()
            (source_repo / dirname / "keep.md").write_text("keep\n")

        # Create preferences.yaml.template (required by install.sh)
        (source_repo / "prompts" / "preferences.yaml.template").write_text("# Preferences template\n")

        # Create a settings.json with an already-registered hook
        settings_file = claude_dir / "settings.json"
        import json
        settings_file.write_text(json.dumps({
            "hooks": {
                "SessionStart": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": "python3 $HOME/.claude/scripts/run-metrics.py session-begin 2>/dev/null || true"
                            }
                        ]
                    }
                ]
            }
        }))

        # Copy install.sh into the test repo so REPO_DIR resolves correctly
        setup_test_repo_with_install_sh(Path(tmpdir), source_repo)

        # Run install.sh without --with-telemetry flag
        env = os.environ.copy()
        env["HOME"] = str(test_home)
        code, stdout, stderr = run_bash_script([str(source_repo / "install.sh")], env=env)

        # Should print "already registered" message
        output = stdout + stderr
        if "already registered" not in output.lower():
            return False, f"output missing 'already registered' message. stdout: {stdout}, stderr: {stderr}"

        return True, ""


if __name__ == "__main__":
    h = Harness("INSTALL.SH RECURSIVE SYMLINK TEST SUITE")
    test_result = h.test_result

    print("[Section 1] Nested file symlink behavior")
    passed, msg = test_nested_file_symlinked()
    test_result("nested file gets symlinked (scripts/workflow/*.py)", passed, msg)

    print()

    print("[Section 2] Doubly-nested file symlink behavior")
    passed, msg = test_doubly_nested_file_symlinked()
    test_result("doubly-nested file gets symlinked (scripts/workflow/providers/*.py)", passed, msg)

    print()

    print("[Section 3] __pycache__ exclusion")
    passed, msg = test_pycache_files_not_symlinked()
    test_result("__pycache__ files at top level not symlinked", passed, msg)

    passed, msg = test_pycache_at_any_depth_not_symlinked()
    test_result("__pycache__ files at any depth not symlinked", passed, msg)

    print()

    print("[Section 4] Stale symlink pruning")
    passed, msg = test_stale_nested_symlink_pruned()
    test_result("stale nested symlink gets pruned", passed, msg)

    print()

    print("[Section 5] Backward compatibility")
    passed, msg = test_top_level_files_still_work()
    test_result("top-level file symlinks still work (pre-existing case)", passed, msg)

    print()

    print("[Section 6] Directory cleanup")
    passed, msg = test_empty_subdirectories_cleaned_up()
    test_result("empty subdirectories cleaned up after pruning", passed, msg)

    print()

    print("[Section 7] Complex nested structure")
    passed, msg = test_nested_structure_preserved()
    test_result("deeply nested structure preserved across multiple levels", passed, msg)

    print()

    print("[Section 8] Idempotent second run")
    passed, msg = test_second_run_skips_relink_of_correct_symlink()
    test_result("second run skips re-linking an already-correct symlink", passed, msg)

    print()

    print("[Section 9] Python3 precondition checks")
    passed, msg = test_python3_not_found()
    test_result("install.sh fails when python3 not found", passed, msg)

    passed, msg = test_python3_old_version()
    test_result("install.sh fails when python3 version is too old", passed, msg)

    passed, msg = test_refuses_linked_worktree()
    test_result("install.sh refuses a linked worktree unless --from-worktree", passed, msg)

    print()

    print("[Section 10] Flow step agent files (ticket #358)")
    passed, msg = test_flow_step_agent_files_detected_by_check()
    test_result("--check detects flow-*.md, flow-step-contract.md, and flow-*-guard.py files", passed, msg)

    print()

    print("[Section 7] Telemetry hooks")
    passed, msg = test_install_sh_hooks_guarded_with_error_suppression()
    test_result("hook registrations guarded with 2>/dev/null || true", passed, msg)

    passed, msg = test_install_sh_no_flag_prints_telemetry_already_registered()
    test_result("no-flag branch prints already-registered message", passed, msg)

    print()

    h.summarize_and_exit()
