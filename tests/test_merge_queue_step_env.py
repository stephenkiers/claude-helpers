"""run_step must not leak the invoking worktree's direnv-scoped vars into scratch-dir steps."""

import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from _test_harness import Harness

from workflow.merge_queue import (
    SCRATCH_ENV_STRIPPED_VARS,
    run_step,
    _scratch_step_env,
    _verify_base_in_scratch,
    gate_setup_env,
    _phase_run_gate_and_assertions,
    MergeQueueConfig,
    Step,
    VerifyBaseOutcome,
)

h = Harness("MERGE QUEUE STEP ENV TEST SUITE")
test_result = h.test_result
HELPERS_DIR = Path(__file__).resolve().parent.parent

# Literal hardcoded values for environment variable test
leaked_env = {"COMPOSE_PROJECT_NAME": "leaked", "DATABASE_URL": "leaked", "KEPT_VAR": "kept"}

# Test (a): default run_step (no env) preserves both variables
with tempfile.TemporaryDirectory() as tmp:
    with patch.dict(os.environ, leaked_env):
        log = Path(tmp) / "step.log"
        outcome = run_step('echo "$COMPOSE_PROJECT_NAME|$DATABASE_URL|$KEPT_VAR"', Path(tmp), log)
        test_result("(a) Step succeeds with default env", outcome.success, f"error={outcome.error}")
        test_result(
            "(a) Default run_step (no env) preserves both variables",
            log.read_text().strip() == "leaked|leaked|kept",
            f"log={log.read_text()!r}",
        )

# Test (b): run_step with explicit env uses it verbatim
with tempfile.TemporaryDirectory() as tmp:
    with patch.dict(os.environ, leaked_env):
        config = MergeQueueConfig(base="main", steps=[])
        step_env = _scratch_step_env(config)
        log = Path(tmp) / "step.log"
        outcome = run_step('echo "$COMPOSE_PROJECT_NAME|$DATABASE_URL|$KEPT_VAR"', Path(tmp), log, env=step_env)
        test_result("(b) Step succeeds with filtered env", outcome.success, f"error={outcome.error}")
        test_result(
            "(b) run_step with filtered env strips vars",
            log.read_text().strip() == "||kept",
            f"log={log.read_text()!r}",
        )

# Test (c): _verify_base_in_scratch passes filtered env to both run_step calls
with tempfile.TemporaryDirectory() as tmp:
    config = MergeQueueConfig(base="main", steps=[Step(cmd="true")], scratch_setup=["true"])
    scratch_dir = Path(tmp) / "scratch"
    scratch_dir.mkdir()
    (scratch_dir / ".git").mkdir()

    slot_entries = []

    @contextmanager
    def _counting_gate_slot(cwd):
        slot_entries.append(cwd)
        yield {}

    run_step_mock = MagicMock(return_value=MagicMock(success=True))
    with patch("workflow.merge_queue.run_step", run_step_mock):
        with patch("workflow.merge_queue.gate_slot", _counting_gate_slot):
            with patch("workflow.merge_queue.get_scratch_dir", return_value=scratch_dir):
                with patch("workflow.merge_queue.Runner.run_git", return_value="dummy_sha\n"):
                    with patch.dict(os.environ, leaked_env):
                        verify_outcome = _verify_base_in_scratch("dummy_sha", config)
                        test_result("(c) _verify_base_in_scratch succeeds", verify_outcome == VerifyBaseOutcome.VERIFIED)
                        test_result(
                            "(c) setup and steps take one gate slot",
                            len(slot_entries) == 1,
                            f"slot entries={len(slot_entries)}",
                        )
                        test_result(
                            "(c) run_step called twice",
                            run_step_mock.call_count == 2,
                            f"call_count={run_step_mock.call_count}",
                        )
                        test_result(
                            "(c) every run_step call has a positive effective timeout",
                            all(isinstance(call.kwargs.get("timeout_secs"), int) and call.kwargs["timeout_secs"] > 0
                                for call in run_step_mock.call_args_list),
                            f"timeouts={[c.kwargs.get('timeout_secs') for c in run_step_mock.call_args_list]}",
                        )

                    # Check that both calls have env kwarg without COMPOSE_PROJECT_NAME/DATABASE_URL and with KEPT_VAR
                    for call_idx, call in enumerate(run_step_mock.call_args_list):
                        env_kwarg = call.kwargs.get("env")
                        test_result(
                            f"(c) Call {call_idx+1} env is dict",
                            isinstance(env_kwarg, dict),
                            f"env type={type(env_kwarg)}",
                        )
                        if isinstance(env_kwarg, dict):
                            test_result(
                                f"(c) Call {call_idx+1} env lacks COMPOSE_PROJECT_NAME",
                                "COMPOSE_PROJECT_NAME" not in env_kwarg,
                                f"env keys={list(env_kwarg.keys())[:10]}",
                            )
                            test_result(
                                f"(c) Call {call_idx+1} env lacks DATABASE_URL",
                                "DATABASE_URL" not in env_kwarg,
                                f"env keys={list(env_kwarg.keys())[:10]}",
                            )
                            test_result(
                                f"(c) Call {call_idx+1} env retains KEPT_VAR",
                                env_kwarg.get("KEPT_VAR") == "kept",
                                f"KEPT_VAR={env_kwarg.get('KEPT_VAR')}",
                            )

# Test (d): _phase_run_gate_and_assertions gives the Phase 7 gate steps exactly the ambient env plus the held
# gate-slot env, with the leaked vars still present (the scratch-env strip never applies here). The gate_setup
# command gets gate_setup_env over the same base. Runs under the leaked env so a strip or a dropped held env is caught.
with tempfile.TemporaryDirectory() as tmp:
    pr_worktree = Path(tmp) / "pr"
    pr_worktree.mkdir()

    config = MergeQueueConfig(base="main", steps=[Step(cmd="true")], gate_setup=["setup-cmd"])

    run_step_mock = MagicMock(return_value=MagicMock(success=True))

    @contextmanager
    def _held_gate_slot(cwd):
        yield {"HELD_SENTINEL": "1"}

    with patch.dict(os.environ, leaked_env):
        with patch("workflow.merge_queue.run_step", run_step_mock):
            with patch("workflow.merge_queue.gate_slot", _held_gate_slot):
              with patch("workflow.merge_queue.Runner.run_git", return_value="dummy_sha\n"):
                with patch("workflow.merge_queue.ensure_state_dir", return_value=Path(tmp) / "state"):
                    with patch("workflow.merge_queue.is_tree_clean", return_value=True):
                        result, tested_sha, gate_reuse_data = _phase_run_gate_and_assertions(
                            pr=1,
                            branch="test-branch",
                            worktree=str(pr_worktree),
                            orig_head="orig_sha",
                            config=config,
                            lock_fd_to_inherit=None,
                            cwd=pr_worktree,
                            base_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                            main_worktree=pr_worktree,
                        )
                        test_result(
                            "(d) _phase_run_gate_and_assertions completes without a kickback",
                            result is None,
                            f"result={result}, tested_sha={tested_sha}, gate_reuse_data={gate_reuse_data}",
                        )

                        # Expect the gate_setup command plus the one gate step
                        test_result(
                            "(d) run_step called for gate_setup and the gate step",
                            run_step_mock.call_count == 2,
                            f"call_count={run_step_mock.call_count}",
                        )

                        expected_steps_env = {**os.environ, "HELD_SENTINEL": "1"}
                        # Written out literally (not via gate_setup_env, the code under test): the helpers dir is the
                        # directory containing scripts/workflow, and the main worktree is the one this test passes.
                        expected_setup_env = {
                            **expected_steps_env,
                            "CLAUDE_HELPERS_DIR": str(HELPERS_DIR),
                            "MERGE_QUEUE_MAIN_WORKTREE": str(pr_worktree),
                        }
                        for call_idx, call in enumerate(run_step_mock.call_args_list):
                            env_kwarg = call.kwargs.get("env")
                            is_setup = call.args and call.args[0] == "setup-cmd"
                            expected_env = expected_setup_env if is_setup else expected_steps_env
                            label = "gate_setup" if is_setup else "gate step"
                            test_result(
                                f"(d) Call {call_idx+1} ({label}) env is exactly the intended env",
                                env_kwarg == expected_env,
                                f"env keys differ: {sorted(set(env_kwarg or {}) ^ set(expected_env))}",
                            )
                            test_result(
                                f"(d) Call {call_idx+1} ({label}) keeps leaked COMPOSE_PROJECT_NAME and DATABASE_URL",
                                env_kwarg is not None
                                and env_kwarg.get("COMPOSE_PROJECT_NAME") == "leaked"
                                and env_kwarg.get("DATABASE_URL") == "leaked",
                                f"env={ {k: env_kwarg.get(k) for k in ('COMPOSE_PROJECT_NAME', 'DATABASE_URL')} if env_kwarg else env_kwarg }",
                            )
                            test_result(
                                f"(d) Call {call_idx+1} ({label}) carries the held gate-slot env",
                                env_kwarg is not None and env_kwarg.get("HELD_SENTINEL") == "1",
                                f"HELD_SENTINEL={env_kwarg.get('HELD_SENTINEL') if env_kwarg else None}",
                            )
                            test_result(
                                f"(d) Call {call_idx+1} ({label}) env not passed positionally",
                                len(call.args) < 6,
                                f"args length={len(call.args)}",
                            )

# Test (e): a gate_setup failure with no main worktree is INTERNAL_ERROR, and still names the step, the log and the error.
with tempfile.TemporaryDirectory() as tmp:
    pr_worktree = Path(tmp) / "pr"
    pr_worktree.mkdir()
    config = MergeQueueConfig(base="main", steps=[Step(cmd="true")], gate_setup=["setup-cmd"])
    failing_run = MagicMock(return_value=MagicMock(success=False, error="boom"))

    @contextmanager
    def _plain_gate_slot(cwd):
        yield {}

    with patch("workflow.merge_queue.run_step", failing_run):
        with patch("workflow.merge_queue.gate_slot", _plain_gate_slot):
            with patch("workflow.merge_queue.Runner.run_git", return_value="dummy_sha\n"):
                with patch("workflow.merge_queue.ensure_state_dir", return_value=Path(tmp) / "state"):
                    with patch("workflow.merge_queue.is_tree_clean", return_value=True):
                        e_result, _, _ = _phase_run_gate_and_assertions(
                            pr=1,
                            branch="test-branch",
                            worktree=str(pr_worktree),
                            orig_head="orig_sha",
                            config=config,
                            lock_fd_to_inherit=None,
                            cwd=pr_worktree,
                            base_sha="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                            main_worktree=None,
                        )
    test_result(
        "(e) setup failure with no main worktree is INTERNAL_ERROR",
        e_result is not None and e_result.outcome.name == "INTERNAL_ERROR",
        f"result={e_result}",
    )
    test_result(
        "(e) setup failure with no main worktree names failing_step, log_path and details",
        e_result is not None
        and e_result.failing_step == "setup-0"
        and str(e_result.log_path).endswith("-setup-0.log")
        and e_result.details == "boom",
        f"failing_step={getattr(e_result, 'failing_step', None)} log_path={getattr(e_result, 'log_path', None)} "
        f"details={getattr(e_result, 'details', None)}",
    )

# Verify constant and default values
test_result(
    "SCRATCH_ENV_STRIPPED_VARS is correct",
    SCRATCH_ENV_STRIPPED_VARS == ("COMPOSE_PROJECT_NAME", "DATABASE_URL"),
    f"SCRATCH_ENV_STRIPPED_VARS={SCRATCH_ENV_STRIPPED_VARS}",
)

default_config = MergeQueueConfig(base="main", steps=[])
test_result(
    "Default MergeQueueConfig.scratch_env_strip matches constant",
    default_config.scratch_env_strip == ["COMPOSE_PROJECT_NAME", "DATABASE_URL"],
    f"scratch_env_strip={default_config.scratch_env_strip}",
)

test_result(
    "Default MergeQueueConfig.scratch_env is empty dict",
    default_config.scratch_env == {},
    f"scratch_env={default_config.scratch_env}",
)

print()
h.summarize_and_exit()
