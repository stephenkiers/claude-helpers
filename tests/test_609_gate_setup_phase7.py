#!/usr/bin/env python3
"""
Phase 7 and gate_setup (#609): setup runs before the gate only when reuse misses, a failed or dirtying
setup kicks back without running the gate, and one check-queue turn covers setup and gate steps.

Run with: python3 tests/test_609_gate_setup_phase7.py
"""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import traceback
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from _test_harness import Harness
from workflow import merge_queue
from workflow.checks import ExpectedFullKey
from workflow.gate_reuse import Miss, Reuse
from workflow.merge_queue import MergeOutcome, MergeQueueConfig, Step, StepOutcome
from workflow.models import FullKey

# Drop ambient check-queue settings; only the queue test below sets a limit.
for _key in [k for k in os.environ if k.startswith("CLAUDE_CHECK_")]:
    del os.environ[_key]
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"

h = Harness("MERGE QUEUE GATE SETUP PHASE 7")

SETUP = ["setup-a", "setup-b"]
GATE = "gate-cmd"


def _git(cwd, *args):
    git_env = {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(
        ["git", *args], cwd=str(cwd), env={**os.environ, **git_env},
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _setup_git_repo(root):
    """A bare origin on main and a work clone on branch 'feature'."""
    seed = root / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / "file.txt").write_text("content\n")
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "init")
    origin = root / "origin.git"
    _git(root, "clone", "-q", "--bare", str(seed), str(origin))
    work = root / "work"
    _git(root, "clone", "-q", str(origin), str(work))
    _git(work, "checkout", "-q", "-b", "feature")
    return work.resolve()


def _reuse_for(work):
    return Reuse(
        record_name="rec-x",
        written_at=1.0,
        expected=ExpectedFullKey(
            command_digest="c" * 64,  # placeholder digests: decide_gate_reuse is patched
            toolchain_digest="t" * 64,
            key=FullKey(tree=_git(work, "rev-parse", "HEAD^{tree}"), full_digest="d" * 64),
        ),
    )


def _run_phase7(work, state, outcome, config, run_step=None, append=None):
    """Phase 7 with the reuse decision and queue state replaced; run_step is real unless given."""
    head = _git(work, "rev-parse", "HEAD")
    with ExitStack() as stack:
        stack.enter_context(patch("workflow.merge_queue.decide_gate_reuse", return_value=outcome))
        stack.enter_context(patch("workflow.merge_queue.append_queue_log", append or MagicMock()))
        stack.enter_context(patch("workflow.merge_queue.ensure_state_dir", return_value=state))
        if run_step is not None:
            stack.enter_context(patch("workflow.merge_queue.run_step", run_step))
        return merge_queue._phase_run_gate_and_assertions(
            pr=1, branch="feature", worktree=str(work), orig_head=head, config=config,
            lock_fd_to_inherit=None, cwd=work, base_sha=_git(work, "rev-parse", "main"),
            main_worktree=work,
        )


def _calls(run_step):
    """(cmd, cwd) of every run_step call, in order."""
    out = []
    for call in run_step.call_args_list:
        cmd = call.args[0] if call.args else call.kwargs["cmd"]
        cwd = call.args[1] if len(call.args) > 1 else call.kwargs["cwd"]
        out.append((cmd, Path(cwd).resolve()))
    return out


def test_t2_order_and_reuse():
    config = MergeQueueConfig(base="main", steps=[Step(cmd=GATE)], gate_setup=list(SETUP))
    with tempfile.TemporaryDirectory() as tmp:
        work = _setup_git_repo(Path(tmp))
        state = Path(tmp) / "state"
        expected = [(cmd, work) for cmd in SETUP + [GATE]]

        run_step = MagicMock(return_value=StepOutcome(success=True))
        kick, _sha, _fields = _run_phase7(work, state, Miss("no-record", "x"), config, run_step)
        h.test_result("T2 miss: setup commands then the gate step, in order, in the PR worktree",
                      kick is None and _calls(run_step) == expected,
                      f"kick={kick} calls={_calls(run_step)}")

        run_step = MagicMock(return_value=StepOutcome(success=True))
        kick, _sha, fields = _run_phase7(work, state, _reuse_for(work), config, run_step)
        h.test_result("T2 reuse: neither setup nor the gate runs",
                      kick is None and fields.get("gate_reuse") == "reused" and run_step.call_count == 0,
                      f"kick={kick} fields={fields} calls={_calls(run_step)}")

        def _audit_fails(event):
            if event.get("event") == "gate_reused":
                raise OSError("queue.jsonl is not writable")

        run_step = MagicMock(return_value=StepOutcome(success=True))
        kick, _sha, fields = _run_phase7(
            work, state, _reuse_for(work), config, run_step, MagicMock(side_effect=_audit_fails),
        )
        h.test_result("T2 audit-write-failed downgrade: setup runs before the gate",
                      kick is None and fields.get("gate_reuse") == "miss:audit-write-failed"
                      and _calls(run_step) == expected,
                      f"kick={kick} fields={fields} calls={_calls(run_step)}")


def test_t3_setup_failure_and_timeout():
    config = MergeQueueConfig(base="main", steps=[Step(cmd=GATE)], gate_setup=["setup-a"])
    cases = {
        "failing": StepOutcome(success=False),
        "timed out": StepOutcome(success=False, timed_out=True, error="Step timed out after 300s"),
    }
    for label, setup_outcome in cases.items():
        with tempfile.TemporaryDirectory() as tmp:
            work = _setup_git_repo(Path(tmp))
            state = Path(tmp) / "state"
            orig_head = _git(work, "rev-parse", "HEAD")
            base_sha = _git(work, "rev-parse", "main")
            rebased = []

            def _fake_rebase(*_args, **_kwargs):
                # Move HEAD as a real rebase would, so the restore is observable.
                _git(work, "commit", "-q", "--allow-empty", "-m", "rebased")
                rebased.append(_git(work, "rev-parse", "HEAD"))
                return None

            run_step = MagicMock(return_value=setup_outcome)
            with ExitStack() as stack:
                for name, value in (
                    ("_phase_validate_config", (None, config)),
                    ("_phase_validate_pr", None),
                    ("_phase_fetch_and_verify_lease", (None, orig_head, base_sha)),
                    ("_phase_verify_base", None),
                    ("decide_gate_reuse", Miss("no-record", "x")),
                    ("ensure_state_dir", state),
                ):
                    stack.enter_context(patch.object(merge_queue, name, return_value=value))
                stack.enter_context(patch.object(merge_queue, "_phase_rebase", side_effect=_fake_rebase))
                stack.enter_context(patch.object(merge_queue, "append_queue_log", MagicMock()))
                stack.enter_context(patch.object(merge_queue, "run_step", run_step))
                result = merge_queue._locked_flow(1, "feature", str(work), config, -1, None)

            h.test_result(f"T3 {label} setup: KICKBACK naming setup-0 and its log",
                          result.outcome == MergeOutcome.KICKBACK
                          and result.failing_step == "setup-0"
                          and result.reason == "Setup setup-0 failed"
                          and str(result.log_path).endswith("-setup-0.log"),
                          f"result={result}")
            h.test_result(f"T3 {label} setup: tested_sha and gate fields are kept",
                          bool(rebased) and result.tested_sha == rebased[0]
                          and result.gate_reuse == "miss:no-record"
                          and result.gate_reuse_decided_at is not None,
                          f"rebased={rebased} result={result}")
            h.test_result(f"T3 {label} setup: the gate step is never called",
                          [c for c, _ in _calls(run_step)] == ["setup-a"],
                          f"calls={_calls(run_step)}")
            h.test_result(f"T3 {label} setup: the worktree is restored to orig_head",
                          _git(work, "rev-parse", "HEAD") == orig_head,
                          f"head={_git(work, 'rev-parse', 'HEAD')} orig={orig_head}")


def test_t4_dirtying_setup():
    with tempfile.TemporaryDirectory() as tmp:
        work = _setup_git_repo(Path(tmp))
        marker = Path(tmp) / "gate-ran"
        config = MergeQueueConfig(
            base="main",
            steps=[Step(cmd=f"touch {shlex.quote(str(marker))}")],
            gate_setup=["echo changed >> file.txt"],
        )
        kick, _sha, _fields = _run_phase7(work, Path(tmp) / "state", Miss("no-record", "x"), config)
        h.test_result("T4: a setup that dirties a tracked file kicks back with a reason naming gate_setup",
                      kick is not None and kick.outcome == MergeOutcome.KICKBACK
                      and "gate_setup" in (kick.reason or ""),
                      f"kick={kick}")
        h.test_result("T4: the gate step is not run", not marker.exists())


def test_t4_head_moving_setup():
    with tempfile.TemporaryDirectory() as tmp:
        work = _setup_git_repo(Path(tmp))
        marker = Path(tmp) / "gate-ran"
        config = MergeQueueConfig(
            base="main",
            steps=[Step(cmd=f"touch {shlex.quote(str(marker))}")],
            gate_setup=["git commit --allow-empty -m x"],
        )
        git_env = {
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
        }
        with patch.dict(os.environ, git_env):
            kick, _sha, _fields = _run_phase7(work, Path(tmp) / "state", Miss("no-record", "x"), config)
        h.test_result("T4: a setup that moves HEAD kicks back with reason 'HEAD moved during gate_setup'",
                      kick is not None and kick.outcome == MergeOutcome.KICKBACK
                      and kick.reason == "HEAD moved during gate_setup",
                      f"kick={kick}")
        h.test_result("T4: the gate marker is not created when HEAD moved during gate_setup",
                      not marker.exists())


def test_t5_one_queue_turn():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work = _setup_git_repo(root)
        queue = root / "queue"
        out = root / "out"
        out.mkdir()
        q_out = shlex.quote(str(out))

        def _probe(name):
            """Record the held env, the live tickets and the queue events seen by this command."""
            return (
                f'printf %s "$CLAUDE_CHECK_QUEUE_HELD" > {q_out}/{name}.held; '
                f'ls "$CLAUDE_CHECK_QUEUE_DIR"/*/*.json > {q_out}/{name}.tickets 2>/dev/null; '
                f'cat "$CLAUDE_CHECK_QUEUE_DIR"/*/events.jsonl > {q_out}/{name}.events 2>/dev/null; true'
            )

        def _events(path):
            if not path.exists():
                return []
            return [json.loads(line).get("event") for line in path.read_text().splitlines()]

        config = MergeQueueConfig(base="main", steps=[Step(cmd=_probe("step"))], gate_setup=[_probe("setup")])
        env = {"CLAUDE_CHECK_MAX_CONCURRENT": "1", "CLAUDE_CHECK_QUEUE_DIR": str(queue)}
        # The short max wait only bounds a hang if a second turn is wrongly requested.
        with patch.dict(os.environ, env), patch.object(merge_queue, "GATE_QUEUE_MAX_WAIT_SECS", 15):
            kick, _sha, _fields = _run_phase7(work, root / "state", Miss("no-record", "x"), config)

        h.test_result("T5: setup and gate both pass", kick is None, f"kick={kick}")
        for name in ("setup", "step"):
            held = out / f"{name}.held"
            tickets = out / f"{name}.tickets"
            h.test_result(f"T5: the held env reaches the {name} command",
                          held.exists() and held.read_text() != "")
            h.test_result(f"T5: exactly one ticket is held while the {name} command runs",
                          tickets.exists() and len(tickets.read_text().splitlines()) == 1)
        h.test_result("T5: the turn is not released between setup and the gate step",
                      (out / "step.held").exists() and "done" not in _events(out / "step.events"),
                      f"events={_events(out / 'step.events')}")
        final = [e for log in queue.glob("*/events.jsonl") for e in _events(log)]
        h.test_result("T5: Phase 7 takes the slot once and releases it, never running unqueued",
                      final.count("done") == 1 and "max-wait" not in final,
                      f"events={final}")


for test in (test_t2_order_and_reuse, test_t3_setup_failure_and_timeout,
             test_t4_dirtying_setup, test_t4_head_moving_setup, test_t5_one_queue_turn):
    try:
        test()
    except Exception:
        h.test_result(test.__name__, False, traceback.format_exc())

h.summarize_and_exit()
