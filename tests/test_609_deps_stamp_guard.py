#!/usr/bin/env python3
"""
The deps stamp guard on gate reuse (#609): reuse needs a JavaScript lockfile and a deps stamp that records
it and matches the current manifest. A refusal runs gate_setup and the gate and is counted as a guard refusal.

Run with: python3 tests/test_609_deps_stamp_guard.py
"""

import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import traceback
from contextlib import ExitStack, redirect_stderr
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from _test_harness import Harness
from workflow import deps, merge_queue
from workflow.checks import expected_full_key, record_filename_hash
from workflow.gate_reuse import Miss, Reuse, decide_gate_reuse
from workflow.merge_queue import MergeOutcome, MergeQueueConfig, MergeResult, Step
from workflow.models import CHECK_RECORD_SCHEMA_VERSION, CheckRecord

# Drop ambient check-queue settings; these tests want no queueing.
for _key in [k for k in os.environ if k.startswith("CLAUDE_CHECK_")]:
    del os.environ[_key]
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"

h = Harness("GATE REUSE DEPS STAMP GUARD")

TIMEOUT = 300
NPM = {"package-lock.json": '{"lockfileVersion": 3}\n'}
AMBIGUOUS = {**NPM, "yarn.lock": "# yarn lockfile v1\n"}


def _git(cwd, *args):
    git_env = {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(
        ["git", *args], cwd=str(cwd), env={**os.environ, **git_env},
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _repo(root, lockfiles):
    """A clone on 'feature' with `lockfiles` committed and an ignored repo-cache.json whose check is 'true'."""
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
    for name, content in lockfiles.items():
        (work / name).write_text(content)
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "feature")
    (work / ".claude" / "repo-cache.json").write_text(
        json.dumps({"version": 1, "commands": {"check": "true"}}) + "\n"
    )
    return work.resolve()


def _stamp_file(work):
    git_dir = Path(_git(work, "rev-parse", "--absolute-git-dir"))
    return git_dir / deps.STAMP_DIR_NAME / deps.STAMP_FILE_NAME


def _write_stamp(work, **overrides):
    """A stamp in the shape deps ensure records, matching the current manifest unless overridden."""
    stamp = {
        "command": "npm ci",
        "lockfile": "package-lock.json",
        "lockfile_sha256": "a" * 64,
        "manifest_sha256": deps.manifest_sha(work),
        **overrides,
    }
    path = _stamp_file(work)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(stamp) + "\n")


def _write_full_record(work):
    """A passing full record for the key of the worktree as it is now (so write the stamp first)."""
    expected = expected_full_key(work, work, timeout=TIMEOUT)
    records = work / ".claude" / "check-records"
    records.mkdir(parents=True, exist_ok=True)
    record = CheckRecord(
        schema_version=CHECK_RECORD_SCHEMA_VERSION, key=expected.key, passed=True, written_at=time.time(),
    )
    (records / f"{record_filename_hash(expected.key)}.json").write_text(json.dumps(record.to_dict()) + "\n")


def _config(**kwargs):
    kwargs.setdefault("steps", [Step(cmd="true", timeout_secs=TIMEOUT)])
    return MergeQueueConfig(base="main", **kwargs)


def _decide(work, config=None):
    return decide_gate_reuse(
        config or _config(), work, work, _git(work, "rev-parse", "HEAD"), _git(work, "rev-parse", "main"),
    )


def _is_miss(result, reason):
    return isinstance(result, Miss) and result.reason == reason


def test_t16_deps_guard():
    # (label, lockfiles, stamp overrides or None for no stamp, expected miss reason)
    cases = [
        ("no table lockfile", {}, {}, "deps-not-covered"),
        ("ambiguous lockfiles", AMBIGUOUS, {}, "deps-not-covered"),
        ("stamp lockfile_sha256 is none", NPM, {"lockfile": None, "lockfile_sha256": None}, "deps-not-covered"),
        ("no stamp", NPM, None, "deps-unstamped"),
        ("stamp manifest differs", NPM, {"manifest_sha256": "0" * 64}, "deps-unstamped"),
    ]
    for label, lockfiles, stamp, reason in cases:
        with tempfile.TemporaryDirectory() as tmp:
            work = _repo(Path(tmp), lockfiles)
            if stamp is not None:
                _write_stamp(work, **stamp)
            _write_full_record(work)
            result = _decide(work)
            h.test_result(f"T16 {label}: Miss('{reason}') despite a full record",
                          _is_miss(result, reason), f"result={result}")
            if label == "stamp manifest differs":
                h.test_result(f"T16 {label}: the detail says to run deps ensure",
                              isinstance(result, Miss) and "run deps ensure" in result.detail,
                              f"result={result}")


def test_t16_covered_reuses():
    with tempfile.TemporaryDirectory() as tmp:
        work = _repo(Path(tmp), NPM)
        _write_stamp(work)
        result = _decide(work)
        h.test_result("T16 covered, no record: still Miss('no-record')",
                      _is_miss(result, "no-record"), f"result={result}")
        _write_full_record(work)
        result = _decide(work)
        h.test_result("T16 covered, full record: Reuse", isinstance(result, Reuse), f"result={result}")


def test_t16_other_guards_unchanged():
    with tempfile.TemporaryDirectory() as tmp:
        # No lockfile and no stamp: the deps guard would refuse, but it is checked after these guards.
        work = _repo(Path(tmp), {})
        for label, config, reason in (
            ("kill switch", _config(gate_reuse_disabled=True), "disabled"),
            ("no steps", _config(steps=[]), "steps-unmappable"),
            ("other command", _config(steps=[Step(cmd="echo other")]), "command-mismatch"),
        ):
            result = _decide(work, config)
            h.test_result(f"T16 {label} still wins over the deps guard",
                          _is_miss(result, reason), f"result={result}")

        result = _decide(work)
        h.test_result("T16 the deps guard is checked before the record lookup",
                      _is_miss(result, "deps-not-covered"), f"result={result}")

        stamp = _stamp_file(work)
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text("not json")
        result = _decide(work)
        h.test_result("T16 an unreadable stamp is still digest-uncomputable",
                      _is_miss(result, "digest-uncomputable"), f"result={result}")

        (work / "untracked.txt").write_text("x\n")
        result = _decide(work)
        h.test_result("T16 dirty tree still wins over the deps guard",
                      _is_miss(result, "dirty-tree"), f"result={result}")


def test_t17_phase7_deps_miss():
    for reason, lockfiles in (("deps-unstamped", NPM), ("deps-not-covered", {})):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = _repo(root, lockfiles)
            _write_full_record(work)
            state = root / "state"
            (state / "results").mkdir(parents=True)
            (state / "logs").mkdir()
            ran = root / "ran"
            q_ran = shlex.quote(str(ran))
            config = _config(
                steps=[Step(cmd="true", timeout_secs=TIMEOUT)], gate_setup=[f"echo setup >> {q_ran}"],
            )
            # The gate step must stay equal to the check command, so observe it through run_step.
            real_run_step = merge_queue.run_step
            run_step = MagicMock(side_effect=real_run_step)
            append = MagicMock()
            stderr = io.StringIO()
            head = _git(work, "rev-parse", "HEAD")
            with ExitStack() as stack:
                stack.enter_context(patch.object(merge_queue, "append_queue_log", append))
                stack.enter_context(patch.object(merge_queue, "ensure_state_dir", return_value=state))
                stack.enter_context(patch.object(merge_queue, "get_state_dir", return_value=state))
                stack.enter_context(patch.object(merge_queue, "prune_old_results"))
                stack.enter_context(patch.object(merge_queue, "run_step", run_step))
                with redirect_stderr(stderr):
                    kick, _sha, fields = merge_queue._phase_run_gate_and_assertions(
                        pr=7, branch="feature", worktree=str(work), orig_head=head, config=config,
                        lock_fd_to_inherit=None, cwd=work, base_sha=_git(work, "rev-parse", "main"),
                        main_worktree=work,
                    )
                result = MergeResult(
                    outcome=MergeOutcome.REFUSED, pr=7, branch="feature", worktree=str(work),
                )
                merge_queue.write_result_json(merge_queue._with_gate_fields(result, fields))

            written = json.loads((state / "result-7.json").read_text())
            h.test_result(f"T17 {reason}: the result file records the reason",
                          written.get("gate_reuse") == f"miss:{reason}", f"written={written}")

            rows = [c.args[0] for c in append.call_args_list]
            h.test_result(f"T17 {reason}: the queue log records the reason",
                          any(r.get("event") == "gate_reuse_miss" and r.get("reason") == reason for r in rows),
                          f"rows={rows}")

            lines = stderr.getvalue().splitlines()
            h.test_result(f"T17 {reason}: the miss stderr line is printed",
                          any(line.startswith(f"merge-queue: PR #7: gate reuse miss ({reason}): ")
                              and line.endswith("; running gate") for line in lines),
                          f"stderr={lines}")

            commands = [c.args[0] if c.args else c.kwargs["cmd"] for c in run_step.call_args_list]
            h.test_result(f"T17 {reason}: gate_setup runs, then the gate",
                          kick is None and ran.exists() and commands == [config.gate_setup[0], "true"],
                          f"kick={kick} commands={commands}")

            status = merge_queue._gate_reuse_status_lines(state, None)
            h.test_result(f"T17 {reason}: status counts it under guard refusals",
                          f"refused by guard: {reason} 1; unexpected: none" in status[2],
                          f"status={status}")


for test in (test_t16_deps_guard, test_t16_covered_reuses, test_t16_other_guards_unchanged,
             test_t17_phase7_deps_miss):
    try:
        test()
    except Exception:
        h.test_result(test.__name__, False, traceback.format_exc())

h.summarize_and_exit()
