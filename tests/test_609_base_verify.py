"""#609: base verification in the scratch checkout runs gate_setup and uses the check's own timeout."""

import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from _test_harness import Harness

from workflow.merge_queue import (
    _verify_base_in_scratch,
    MergeQueueConfig,
    Step,
    VerifyBaseOutcome,
)

h = Harness("MERGE QUEUE BASE VERIFY (#609) TEST SUITE")
test_result = h.test_result


@contextmanager
def _no_queue_slot(*args, **kwargs):
    """Stand in for the check queue so the host's concurrency limit cannot stall the test."""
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
    """Run one case, reporting an exception as a failure so the other cases still run."""
    try:
        body()
    except Exception as e:
        test_result(name, False, f"{type(e).__name__}: {e}")


def order_of(scratch: Path) -> list:
    order = scratch / "order"
    return order.read_text().split() if order.exists() else []


# T7: the step depends on something only gate_setup installs
def t7_verified():
    with scratch_env() as (scratch, state, main):
        config = MergeQueueConfig(
            base="main",
            scratch_setup=["echo scratch-setup >> order"],
            gate_setup=["echo gate-setup >> order && touch installed"],
            steps=[Step(cmd="test -f installed && echo step >> order")],
        )
        outcome = _verify_base_in_scratch("dummy_sha", config, main_worktree=main)
        test_result("T7 install only in gate_setup is VERIFIED",
                    outcome == VerifyBaseOutcome.VERIFIED, f"outcome={outcome}")
        test_result("T7 order is scratch_setup, gate_setup, steps",
                    order_of(scratch) == ["scratch-setup", "gate-setup", "step"], f"order={order_of(scratch)}")
        test_result("T7 gate_setup writes base-verify-gate-setup-0.log",
                    (state / "logs" / "base-verify-gate-setup-0.log").exists(),
                    f"logs={sorted(p.name for p in (state / 'logs').iterdir())}")


def t7_failing_setup():
    with scratch_env() as (scratch, _state, main):
        config = MergeQueueConfig(base="main", gate_setup=["false"], steps=[Step(cmd="echo step >> order")])
        outcome = _verify_base_in_scratch("dummy_sha", config, main_worktree=main)
        test_result("T7 failing gate_setup is GATE_FAILED",
                    outcome == VerifyBaseOutcome.GATE_FAILED, f"outcome={outcome}")
        test_result("T7 steps do not run after a failing gate_setup",
                    order_of(scratch) == [], f"order={order_of(scratch)}")


def t7_no_main_worktree():
    with scratch_env() as (scratch, _state, _main):
        config = MergeQueueConfig(
            base="main", gate_setup=["echo gate-setup >> order"], steps=[Step(cmd="true")],
        )
        with patch("workflow.merge_queue._main_worktree_of", return_value=None), \
                patch("workflow.git.get_worktree_list_porcelain", side_effect=RuntimeError("no worktrees")):
            outcome = _verify_base_in_scratch("dummy_sha", config, main_worktree=None)
        test_result("T7 gate_setup with no main worktree is INFRA_ERROR",
                    outcome == VerifyBaseOutcome.INFRA_ERROR, f"outcome={outcome}")
        test_result("T7 gate_setup is not run with no main worktree",
                    order_of(scratch) == [], f"order={order_of(scratch)}")


# T8: a step equal to the resolved check gets the check's timeout, not mutation_timeout_secs
def t8_check_timeout():
    with scratch_env() as (_scratch, _state, main):
        (main / ".claude").mkdir()
        (main / ".claude" / "repo-cache.json").write_text(json.dumps(
            {"version": 1, "commands": {"check": "just check"}, "checkTimeoutSecs": 900}
        ))
        config = MergeQueueConfig(base="main", steps=[Step(cmd="just check")], mutation_timeout_secs=111)
        run_step_mock = MagicMock(return_value=MagicMock(success=True))
        with patch("workflow.merge_queue.run_step", run_step_mock), patch.dict(os.environ):
            os.environ.pop("SHIPIT_CHECK_TIMEOUT_SECS", None)
            outcome = _verify_base_in_scratch("dummy_sha", config, main_worktree=main)
        test_result("T8 base verification succeeds",
                    outcome == VerifyBaseOutcome.VERIFIED, f"outcome={outcome}")
        timeouts = [c.kwargs.get("timeout_secs") for c in run_step_mock.call_args_list]
        test_result("T8 step equal to the resolved check gets a 900 s timeout",
                    timeouts == [900], f"timeouts={timeouts}")


case("T7 install only in gate_setup", t7_verified)
case("T7 failing gate_setup", t7_failing_setup)
case("T7 no main worktree", t7_no_main_worktree)
case("T8 check timeout", t8_check_timeout)

print()
h.summarize_and_exit()
