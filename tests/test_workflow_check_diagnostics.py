#!/usr/bin/env python3
"""
Tests for scripts/workflow/check_diagnostics.py and its wiring into apply_cleanup:
full-output log files, bounded failure excerpts, and best-effort environment snapshots.

Run with: python3 tests/test_workflow_check_diagnostics.py
"""

import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock
from contextlib import contextmanager

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from workflow import check_diagnostics as diag, validation, git, procs
from workflow.checks import CheckResult, execute_check
from workflow.validation import ValidationVerdict
from _test_harness import Harness
from _tempdirs import temp_dir  # noqa: E402

# apply_cleanup's dirty/unpushed probes run real git; this suite mocks the worktree, so pin them.
import workflow.cleanup as _cl_probe
_cl_probe.worktree_dirty_state = lambda wt: (_cl_probe.CLEAN, "")
_cl_probe.unpushed_state = lambda tip, merged=None, repo=None: (_cl_probe.PUSHED, "")


def _setup_test_isolation():
    """
    Patch validation probes to avoid side effects on the real checkout.
    """
    # Patch validation_lock to skip actual locking
    @contextmanager
    def mock_validation_lock(main_worktree: Path):
        yield None

    validation.validation_lock = mock_validation_lock

    # Patch git probes to avoid real filesystem access
    def mock_fingerprint(cwd):
        from workflow.git import Fingerprint
        return Fingerprint(
            head="abc123",
            status=b"",
            diff_sha="def456"
        )

    git.tracked_fingerprint = mock_fingerprint

    # Patch compose detection to default to false
    def mock_is_compose(main_worktree: Path):
        return False

    validation._is_compose_repo = mock_is_compose

    # Patch abs_git_common_dir to return a safe temp path
    def mock_abs_git_common_dir(cwd):
        import tempfile
        temp_path = Path(tempfile.gettempdir()) / ".mock-git-common-dir"
        temp_path.mkdir(parents=True, exist_ok=True)
        return temp_path

    git.abs_git_common_dir = mock_abs_git_common_dir

    # Patch pull_ff_only to succeed by default
    def mock_pull_ff_only(remote, branch, cwd=None):
        return (True, None)

    git.pull_ff_only = mock_pull_ff_only


if __name__ == "__main__":
    _setup_test_isolation()
    h = Harness("CHECK DIAGNOSTICS TEST SUITE")
    test_result = h.test_result
    tmp_root = Path(temp_dir(prefix="diag-test-"))
    # Private temp root for the whole suite: make_log_dir globs/prunes cleanup-checks-* under
    # tempfile.gettempdir(), so a shared root lets peer suites (run_all.py runs them concurrently)
    # create and delete dirs underneath it and perturb the pruning count and log-dir assertions.
    _saved_tempdir = tempfile.tempdir
    tempfile.tempdir = str(tmp_root)

    try:
        # --- _redact function ---
        test_result("_redact redacts token=VALUE", diag._redact("token=secret123") == "token=<redacted>")
        test_result("_redact redacts password=VALUE", diag._redact("password=mypass") == "password=<redacted>")
        test_result("_redact redacts Authorization: Bearer", diag._redact("Authorization: Bearer abc123def") == "Authorization: Bearer <redacted>")
        test_result("_redact case-insensitive TOKEN", diag._redact("TOKEN=xyz") == "TOKEN=<redacted>")
        test_result("_redact preserves normal text", diag._redact("normal output") == "normal output")
        test_result("_redact handles api_key", diag._redact("api_key=secret") == "api_key=<redacted>")
        test_result("_redact handles key: syntax", diag._redact("key: myvalue") == "key: <redacted>")

        # Test JSON-shaped secrets with quoted keys
        result = diag._redact('{"password": "mysecret123"}')
        test_result(
            "_redact redacts JSON password pattern",
            "password" in result and "mysecret123" not in result,
            f"Expected JSON password to be redacted, got '{result}'"
        )

        # Test JSON-shaped api_key pattern
        result = diag._redact('{"api_key": "abc123def456"}')
        test_result(
            "_redact redacts JSON api_key pattern",
            "api_key" in result and "abc123def456" not in result,
            f"Expected JSON api_key to be redacted, got '{result}'"
        )

        # Test bare GitHub token (ghp_ prefix)
        result = diag._redact("ghp_abc123def456xyz789")
        test_result(
            "_redact redacts bare GitHub token ghp_",
            "ghp_" not in result or "<redacted>" in result,
            f"Expected GitHub token to be redacted, got '{result}'"
        )

        # Test bare GitHub token (ghs_ prefix)
        result = diag._redact("ghs_xyz789abc123def456")
        test_result(
            "_redact redacts bare GitHub token ghs_",
            "ghs_" not in result or "<redacted>" in result,
            f"Expected GitHub token to be redacted, got '{result}'"
        )

        # Test AWS access key ID (AKIA prefix)
        result = diag._redact("AKIA1234567890ABCDEF")
        test_result(
            "_redact redacts AWS access key ID",
            "AKIA" not in result or "<redacted>" in result,
            f"Expected AWS key to be redacted, got '{result}'"
        )

        # --- execute_check captures stdout ---
        r = execute_check("echo out-line; echo err-line >&2; exit 3", cwd=tmp_root)
        test_result("execute_check captures stdout", "out-line" in r.stdout, r.stdout)
        test_result("execute_check captures stderr and exit code", "err-line" in r.stderr and r.returncode == 3)

        # --- excerpt ---
        stdout = "running 3 tests\ntest a ... ok\ntest b ... FAILED\nfailures:\n    b\n" + "noise\n" * 100
        ex = diag.build_failure_excerpt(stdout, "thread 'b' panicked at src/lib.rs:1")
        test_result("excerpt includes FAILED line", "test b ... FAILED" in ex, ex)
        test_result("excerpt includes panic from stderr", "panicked" in ex, ex)
        test_result("excerpt omits non-matching noise", "noise" not in ex, ex)

        tail_src = "\n".join(f"line{i}" for i in range(200))
        ex = diag.build_failure_excerpt(tail_src, "")
        test_result("excerpt falls back to last 40 lines", "line199" in ex and "line160" in ex and "line159" not in ex, ex)

        ex = diag.build_failure_excerpt("error: " + "x" * 10000, "")
        test_result("excerpt is size bounded", len(ex) <= diag.EXCERPT_MAX_CHARS + 20, str(len(ex)))
        test_result("excerpt of empty output is empty", diag.build_failure_excerpt("", "") == "")

        # --- excerpt redacts secrets ---
        stdout_with_secret = "test FAILED token=secret123abc"
        ex = diag.build_failure_excerpt(stdout_with_secret, "")
        test_result("excerpt redacts secrets in output", "secret123abc" not in ex and "<redacted>" in ex, ex)

        # --- log writing ---
        log_dir = tmp_root / "logs"
        log_dir.mkdir()
        fail = CheckResult(success=False, returncode=1, stdout="STDOUT-BODY", stderr="STDERR-BODY")
        with mock.patch.object(diag, "environment_snapshot", return_value="SNAP") as snap:
            p = diag.write_check_log(log_dir, 0, "just check", fail, datetime.now(timezone.utc), 1.5, tmp_root)
            text = p.read_text()
            test_result("failed log has stdout, stderr, command, exit code",
                        all(s in text for s in ("STDOUT-BODY", "STDERR-BODY", "command: just check", "exit_code: 1", "duration_secs: 1.50")), text)
            test_result("failed log includes environment snapshot", "SNAP" in text and snap.called)

            ok = CheckResult(success=True, returncode=0, stdout="fine")
            snap.reset_mock()
            p2 = diag.write_check_log(log_dir, 1, "true", ok, datetime.now(timezone.utc), 0.1, tmp_root)
            test_result("passing check is logged without snapshot", "fine" in p2.read_text() and not snap.called)

        test_result("None log_dir yields None", diag.write_check_log(None, 0, "x", fail, datetime.now(timezone.utc), 0, None) is None)
        test_result("unwritable log_dir yields None, no raise",
                    diag.write_check_log(tmp_root / "missing", 0, "x", fail, datetime.now(timezone.utc), 0, None) is None)

        # --- log writing redacts secrets ---
        log_dir_secret = tmp_root / "logs_secret"
        log_dir_secret.mkdir()
        secret_fail = CheckResult(success=False, returncode=1, stdout="output token=mysecret", stderr="error password=pass123")
        with mock.patch.object(diag, "environment_snapshot", return_value="SNAP"):
            p = diag.write_check_log(log_dir_secret, 0, "check", secret_fail, datetime.now(timezone.utc), 1.0, tmp_root)
            logged_text = p.read_text() if p else ""
            test_result("log file redacts secrets from stdout/stderr",
                        "mysecret" not in logged_text and "pass123" not in logged_text and "<redacted>" in logged_text, logged_text)

        # --- snapshot never raises ---
        with mock.patch("subprocess.run", side_effect=OSError("boom")), \
                mock.patch("shutil.disk_usage", side_effect=OSError("nodisk")):
            s = diag.environment_snapshot(tmp_root)
        test_result("snapshot survives subprocess/disk errors", "unavailable" in s, s)
        s = diag.environment_snapshot(tmp_root)
        test_result("snapshot has expected sections",
                    all(k in s for k in ("main HEAD", "git status --porcelain", "cargo/rustc/just", "free disk")), s)

        # --- make_log_dir with pruning ---
        # Create multiple old log dirs and verify pruning keeps only the most recent N.
        # Parallel-safe (run_all.py runs suites concurrently): this block only creates and removes the
        # dirs it made, under a per-pid prefix, and never globs or clears the shared prefix. The
        # make_log_dir prune can remove a peer suite's dirs, but no assertion here depends on them.
        created_test_dirs = []
        for i in range(diag.LOG_DIR_RETENTION_COUNT + 5):
            test_dir = Path(temp_dir(prefix=f"{diag.LOG_DIR_PREFIX}test-{os.getpid()}-"))
            created_test_dirs.append(test_dir)

        # Verify all were created
        test_result("created test dirs", len(created_test_dirs) == diag.LOG_DIR_RETENTION_COUNT + 5)

        # Now call make_log_dir, which should prune old ones
        new_dir = diag.make_log_dir()
        test_result("make_log_dir returns a valid path", new_dir is not None and new_dir.exists())

        # Check that only the most recent retention_count + 1 (for the new one we just created) exist
        remaining = [d for d in created_test_dirs if d.exists()]
        # After pruning and creating a new dir, we should have at most LOG_DIR_RETENTION_COUNT old + 1 new
        test_result("pruning keeps retention-bounded log dirs", len(remaining) <= diag.LOG_DIR_RETENTION_COUNT)

        # Clean up test dirs
        for d in created_test_dirs:
            shutil.rmtree(d, ignore_errors=True)
        if new_dir:
            shutil.rmtree(new_dir, ignore_errors=True)

        # --- apply_cleanup wiring ---
        import json
        from workflow.cleanup import apply_cleanup, CleanupPlan

        wt_dir = tmp_root / "worktree"
        wt_dir.mkdir()

        def run_cleanup(check_result):
            plan = CleanupPlan(target_worktree=str(wt_dir), current_branch="feature", pr_state="MERGED",
                               expected_head_sha="abc123", cache_hash=None, check_commands=["just check"])
            with mock.patch("workflow.git.get_current_branch", return_value="feature"), \
                    mock.patch("workflow.git.get_head_sha", return_value="abc123"), \
                    mock.patch("workflow.git.pull_ff_only", return_value=(True, None)), \
                    mock.patch("workflow.git.delete_branch", return_value=(True, None)), \
                    mock.patch("workflow.git.remove_worktree", return_value=(True, None)), \
                    mock.patch("workflow.checks.execute_check", return_value=check_result), \
                    mock.patch("workflow.procs.caller_chain", return_value=[]), \
                    mock.patch("workflow.procs.live_in", return_value=procs.NOT_LIVE), \
                    mock.patch.object(Path, "home", return_value=tmp_root), \
                    mock.patch.object(diag, "environment_snapshot", return_value="SNAP"):
                return apply_cleanup(json.dumps(plan.to_dict()))[0]

        res = run_cleanup(CheckResult(success=False, returncode=1,
                                      stdout="test rust_test::b ... FAILED\nfailures:\n    b\n", stderr=""))
        msg = res.validation_failures[0] if res.validation_failures else ""
        test_result("failure message is generated for non-pass check", len(res.validation_failures) > 0, msg)
        test_result("validation is not PASS", res.validation != ValidationVerdict.PASS)
        # Log files are kept when checks fail; they have the format check-<i>-attempt-<n>.log
        # The failure message no longer includes detailed output, just the check command and result status
        test_result("validation_failures has content", msg != "" and "just check" in msg or "Check" in msg, msg)

        created_dirs = []
        real_make = diag.make_log_dir

        def tracking_make():
            d = real_make()
            created_dirs.append(d)
            return d

        with mock.patch.object(diag, "make_log_dir", side_effect=tracking_make):
            res = run_cleanup(CheckResult(success=True, returncode=0, stdout="ok"))
        test_result("passing check still passes", res.validation == ValidationVerdict.PASS and not res.validation_failures)
        test_result("log dir is removed when all checks pass",
                    len(created_dirs) == 1 and created_dirs[0] is not None and not created_dirs[0].exists())

        with mock.patch.object(diag, "make_log_dir", side_effect=tracking_make):
            res = run_cleanup(CheckResult(success=False, returncode=1, stdout="x FAILED"))
        kept = created_dirs[-1]
        test_result("log dir is kept when a check fails", kept is not None and kept.exists())
        if kept:
            shutil.rmtree(kept, ignore_errors=True)
    except SystemExit:
        raise
    except Exception as e:  # pragma: no cover - surfaces setup problems as a failure
        test_result("apply_cleanup wiring setup", False, repr(e))
    finally:
        tempfile.tempdir = _saved_tempdir
        shutil.rmtree(tmp_root, ignore_errors=True)

    h.summarize_and_exit()
