#!/usr/bin/env python3
"""
The environment of gate_setup commands (#609): they see CLAUDE_HELPERS_DIR and MERGE_QUEUE_MAIN_WORKTREE,
in Phase 7 and in the scratch checkout. Gate steps do not see MERGE_QUEUE_MAIN_WORKTREE.

Run with: python3 tests/test_609_gate_setup_env.py
"""

import os
import shlex
import subprocess
import sys
import tempfile
import traceback
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from _test_harness import Harness
from workflow import merge_queue
from workflow.gate_reuse import Miss
from workflow.merge_queue import MergeQueueConfig, Step, VerifyBaseOutcome

# Drop ambient check-queue settings and any inherited copy of the variables under test.
for _key in [k for k in os.environ if k.startswith("CLAUDE_CHECK_")]:
    del os.environ[_key]
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"
os.environ.pop("CLAUDE_HELPERS_DIR", None)
os.environ.pop("MERGE_QUEUE_MAIN_WORKTREE", None)

h = Harness("MERGE QUEUE GATE SETUP ENV")

UNSET = "__unset__"


def _git(cwd, *args):
    git_env = {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(
        ["git", *args], cwd=str(cwd), env={**os.environ, **git_env},
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _config(out):
    """A setup command and a gate step that each record the two variables they see, outside the tree."""
    def _probe(name):
        return "; ".join(
            f'printf %s "${{{var}-{UNSET}}}" > {shlex.quote(str(out / f"{name}.{var}"))}'
            for var in ("CLAUDE_HELPERS_DIR", "MERGE_QUEUE_MAIN_WORKTREE")
        )

    return MergeQueueConfig(base="main", steps=[Step(cmd=_probe("step"))], gate_setup=[_probe("setup")])


def _seen(out, name, var):
    path = out / f"{name}.{var}"
    return path.read_text() if path.exists() else None


def _check_helpers_dir(label, out):
    value = _seen(out, "setup", "CLAUDE_HELPERS_DIR")
    h.test_result(f"T18 {label}: CLAUDE_HELPERS_DIR contains scripts/workflow/cli.py",
                  value not in (None, "", UNSET) and (Path(value) / "scripts" / "workflow" / "cli.py").is_file(),
                  f"CLAUDE_HELPERS_DIR={value!r}")


def _check_main_worktree(label, out, main):
    value = _seen(out, "setup", "MERGE_QUEUE_MAIN_WORKTREE")
    h.test_result(f"T18 {label}: gate_setup sees MERGE_QUEUE_MAIN_WORKTREE as the main worktree",
                  value not in (None, "", UNSET) and Path(value).resolve() == main,
                  f"MERGE_QUEUE_MAIN_WORKTREE={value!r} main={main}")
    step_value = _seen(out, "step", "MERGE_QUEUE_MAIN_WORKTREE")
    h.test_result(f"T18 {label}: the gate step does not see MERGE_QUEUE_MAIN_WORKTREE",
                  step_value == UNSET, f"MERGE_QUEUE_MAIN_WORKTREE={step_value!r}")


@contextmanager
def _dirs():
    """A temp root with an output dir, a state dir and a main worktree."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        out, state, main = root / "out", root / "state", root / "main"
        out.mkdir()
        (state / "logs").mkdir(parents=True)
        main.mkdir()
        yield root, out, state, main


def _run_phase7(root, state, config, main_worktree):
    work = root / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    (work / "file.txt").write_text("content\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "init")
    head = _git(work, "rev-parse", "HEAD")
    with patch.object(merge_queue, "decide_gate_reuse", return_value=Miss("no-record", "x")), \
            patch.object(merge_queue, "append_queue_log", MagicMock()), \
            patch.object(merge_queue, "ensure_state_dir", return_value=state):
        kick, _sha, _fields = merge_queue._phase_run_gate_and_assertions(
            pr=1, branch="main", worktree=str(work), orig_head=head, config=config,
            lock_fd_to_inherit=None, cwd=work, base_sha=head, main_worktree=main_worktree,
        )
    return kick


def test_phase7():
    with _dirs() as (root, out, state, main):
        kick = _run_phase7(root, state, _config(out), main)
        h.test_result("T18 Phase 7: setup and gate pass", kick is None, f"kick={kick}")
        _check_helpers_dir("Phase 7", out)
        _check_main_worktree("Phase 7", out, main)


def test_phase7_without_main_worktree():
    with _dirs() as (root, out, state, _main):
        # A stale inherited value must be removed, not passed through.
        with patch.dict(os.environ, {"MERGE_QUEUE_MAIN_WORKTREE": str(root / "stale")}):
            kick = _run_phase7(root, state, _config(out), None)
        value = _seen(out, "setup", "MERGE_QUEUE_MAIN_WORKTREE")
        h.test_result("T18 Phase 7, no main worktree: MERGE_QUEUE_MAIN_WORKTREE is absent in gate_setup",
                      value == UNSET, f"MERGE_QUEUE_MAIN_WORKTREE={value!r} kick={kick}")
        _check_helpers_dir("Phase 7, no main worktree", out)


def test_scratch():
    @contextmanager
    def _no_queue_slot(*args, **kwargs):
        yield {}

    with _dirs() as (root, out, state, main):
        scratch = root / "scratch"
        (scratch / ".git").mkdir(parents=True)
        with patch.object(merge_queue, "get_scratch_dir", return_value=scratch), \
                patch.object(merge_queue, "ensure_state_dir", return_value=state), \
                patch.object(merge_queue.Runner, "run_git", return_value="dummy_sha\n"), \
                patch("workflow.check_queue.slot", _no_queue_slot):
            outcome = merge_queue._verify_base_in_scratch("dummy_sha", _config(out), main_worktree=main)
        h.test_result("T18 scratch: base is verified", outcome == VerifyBaseOutcome.VERIFIED, f"outcome={outcome}")
        _check_helpers_dir("scratch", out)
        _check_main_worktree("scratch", out, main)


for test in (test_phase7, test_phase7_without_main_worktree, test_scratch):
    try:
        test()
    except Exception:
        h.test_result(test.__name__, False, traceback.format_exc())

h.summarize_and_exit()
