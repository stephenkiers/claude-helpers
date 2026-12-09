"""#609: in base verification, a gate_setup timeout or run error is retryable; a non-zero exit is a gate failure."""

import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from _test_harness import Harness

from workflow import merge_queue
from workflow.merge_queue import (
    _phase_verify_base,
    _verify_base_in_scratch,
    MergeQueueConfig,
    Step,
    StepOutcome,
    VerifyBaseOutcome,
)

h = Harness("MERGE QUEUE BASE VERIFY TRANSIENT SETUP (#609) TEST SUITE")
test_result = h.test_result


@contextmanager
def _no_queue_slot(*args, **kwargs):
    yield {}


@contextmanager
def scratch_env():
    """A temp scratch checkout, state dir and main worktree, with git and the check queue faked."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        scratch, state, main = root / "scratch", root / "state", root / "main"
        (scratch / ".git").mkdir(parents=True)
        (state / "logs").mkdir(parents=True)
        main.mkdir()
        with patch("workflow.merge_queue.get_scratch_dir", return_value=scratch), \
                patch("workflow.merge_queue.ensure_state_dir", return_value=state), \
                patch("workflow.merge_queue.Runner.run_git", return_value="dummy_sha\n"), \
                patch("workflow.check_queue.slot", _no_queue_slot):
            yield scratch, state, main


def case(name, body):
    try:
        body()
    except Exception as e:
        test_result(name, False, f"{type(e).__name__}: {e}")


def config():
    return MergeQueueConfig(base="main", gate_setup=["install-deps"], steps=[Step(cmd="true")])


def fake_setup(outcome: StepOutcome):
    """Fail only the gate_setup command with `outcome`; run everything else for real."""
    real = merge_queue.run_step

    def run(cmd, *args, **kwargs):
        return outcome if cmd == "install-deps" else real(cmd, *args, **kwargs)
    return patch("workflow.merge_queue.run_step", side_effect=run)


def transient(label, outcome, cause):
    with scratch_env() as (scratch, state, main), fake_setup(outcome):
        failure: dict = {}
        result = _verify_base_in_scratch("dummy_sha", config(), main_worktree=main, failure=failure)
        log = str(state / "logs" / "base-verify-gate-setup-0.log")
        test_result(f"{label} is INFRA_ERROR", result == VerifyBaseOutcome.INFRA_ERROR, f"outcome={result}")
        test_result(f"{label} names the setup log and cause",
                    failure == {"log": log, "cause": cause}, f"failure={failure}")


def t_timeout():
    transient("gate_setup timeout",
              StepOutcome(success=False, step_name="install-deps", error="Step timed out after 1s", timed_out=True),
              "timeout")


def t_error():
    transient("gate_setup run error",
              StepOutcome(success=False, step_name="install-deps", error="Step failed: [Errno 2] no such file"),
              "error")


def t_exit():
    with scratch_env() as (scratch, state, main):
        failure: dict = {}
        cfg = MergeQueueConfig(base="main", gate_setup=["exit 3"], steps=[Step(cmd="true")])
        result = _verify_base_in_scratch("dummy_sha", cfg, main_worktree=main, failure=failure)
        log = str(state / "logs" / "base-verify-gate-setup-0.log")
        test_result("gate_setup non-zero exit is GATE_FAILED",
                    result == VerifyBaseOutcome.GATE_FAILED, f"outcome={result}")
        test_result("gate_setup non-zero exit names the setup log",
                    failure == {"log": log, "cause": "exit"}, f"failure={failure}")


def t_note():
    note = merge_queue._gate_setup_failure_note
    test_result("note is empty when nothing failed", note({}) == "", repr(note({})))
    test_result("note names a timeout and its log",
                note({"log": "/l/x.log", "cause": "timeout"}) == "gate_setup timed out; see /l/x.log",
                repr(note({"log": "/l/x.log", "cause": "timeout"})))
    test_result("note names a non-zero exit and its log",
                note({"log": "/l/x.log", "cause": "exit"}) == "gate_setup failed; see /l/x.log",
                repr(note({"log": "/l/x.log", "cause": "exit"})))


def phase(outcome, cause):
    """Run _phase_verify_base on a poisoned base with verification faked to `outcome`."""
    tmp = tempfile.TemporaryDirectory()
    state = Path(tmp.name)

    def verify(base_sha, cfg, lock_fd_to_inherit=None, main_worktree=None, failure=None):
        if failure is not None:
            failure.update({"log": "/state/logs/base-verify-gate-setup-0.log", "cause": cause})
        return outcome

    with patch("workflow.merge_queue.scan_base", return_value=(False, ["abc123"])), \
            patch("workflow.merge_queue.ensure_state_dir", return_value=state), \
            patch("workflow.merge_queue._verify_base_in_scratch", side_effect=verify):
        result = _phase_verify_base(7, "feat", "/wt", "orig", "base1", config(), None, Path("."))
    return result, state, tmp


def t_phase_infra():
    result, state, tmp = phase(VerifyBaseOutcome.INFRA_ERROR, "timeout")
    with tmp:
        test_result("phase: setup timeout is retryable INTERNAL_ERROR",
                    result is not None and result.outcome.name == "INTERNAL_ERROR", f"result={result}")
        test_result("phase: setup timeout details name the log",
                    result is not None and "base-verify-gate-setup-0.log" in (result.details or ""),
                    f"details={getattr(result, 'details', None)}")
        test_result("phase: setup timeout writes no base-failed record",
                    not (state / "base-failed" / "base1").exists(), "base-failed record written")


def t_phase_gate_failed():
    result, state, tmp = phase(VerifyBaseOutcome.GATE_FAILED, "exit")
    with tmp:
        test_result("phase: setup exit kicks back",
                    result is not None and result.outcome.name == "KICKBACK", f"result={result}")
        test_result("phase: setup exit kickback details name the log",
                    result is not None and "gate_setup failed; see /state/logs/base-verify-gate-setup-0.log"
                    in (result.details or ""), f"details={getattr(result, 'details', None)}")
        test_result("phase: setup exit writes the base-failed record",
                    (state / "base-failed" / "base1").exists(), "no base-failed record")


case("timeout", t_timeout)
case("error", t_error)
case("exit", t_exit)
case("note", t_note)
case("phase infra", t_phase_infra)
case("phase gate failed", t_phase_gate_failed)

print()
h.summarize_and_exit()
