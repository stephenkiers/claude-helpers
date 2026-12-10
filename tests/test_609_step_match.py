#!/usr/bin/env python3
"""
Whether the queue's gate step can ever be reused (#609).

- T12: after `checks validate`, a step without timeout_secs gives Reuse; a skewed timeout_secs gives
  digest-mismatch, and diagnose_gate_step reports timeout-skew.
- T13: diagnose_gate_step names the reason for each fixture, agrees with decide_gate_reuse, and never raises.
- T15: `merge_queue status` prints the config warnings or the can-hit line, and exits 0.

Run with: python3 tests/test_609_step_match.py
"""

import json
import os
import subprocess
import sys
import tempfile
import traceback
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

from _test_harness import Harness  # noqa: E402
from workflow.checks import validate  # noqa: E402
from workflow.deps import ensure_deps  # noqa: E402
from workflow.gate_reuse import Miss, Reuse, decide_gate_reuse  # noqa: E402
from workflow.merge_queue import MergeQueueConfig, Step  # noqa: E402

# Drop ambient check-queue and config settings; these tests want no queueing and the default config path.
for _key in [k for k in os.environ if k.startswith("CLAUDE_CHECK_")]:
    del os.environ[_key]
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"
os.environ.pop("MERGE_QUEUE_CONFIG", None)

h = Harness("#609 STEP MATCH TEST SUITE")

WARNING = "Gate reuse config warning: "
CAN_HIT = "Gate reuse config: reuse can hit for this step"


def _git(cwd, *args):
    git_env = {
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    return subprocess.run(
        ["git", *args], cwd=str(cwd), env={**os.environ, **git_env},
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def _project_yaml(check, check_timeout=None):
    text = "commands:\n  install: 'mkdir -p node_modules'\n"
    if check is not None:
        text += f"  check: '{check}'\n"
    if check_timeout is not None:
        text += f"checkTimeoutSecs: {check_timeout}\n"
    return text


def _repo(root, check="true", check_timeout=None, javascript=True, stamp=True):
    """
    A bare origin, its main checkout at repo/worktrees/main (holding the untracked project.yaml), and a PR
    worktree beside it on branch 'feature', one commit ahead. With `stamp`, both are installed by deps.
    """
    seed = root / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    (seed / ".gitignore").write_text(".claude/\nnode_modules/\n")
    (seed / "README.md").write_text("base\n")
    if javascript:
        (seed / "package.json").write_text('{"name": "demo", "version": "1.0.0"}\n')
        (seed / "package-lock.json").write_text(
            '{"name": "demo", "version": "1.0.0", "lockfileVersion": 3, "packages": {}}\n'
        )
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "init")
    origin = root / "origin.git"
    _git(root, "clone", "-q", "--bare", str(seed), str(origin))

    parent = root / "repo" / "worktrees"
    parent.mkdir(parents=True)
    main = parent / "main"
    _git(root, "clone", "-q", str(origin), str(main))
    (main / ".claude").mkdir()
    (main / ".claude" / "project.yaml").write_text(_project_yaml(check, check_timeout))

    pr = parent / "pr"
    _git(main, "worktree", "add", "-q", "-b", "feature", str(pr))
    (pr / "feature.txt").write_text("one\n")
    _git(pr, "add", "-A")
    _git(pr, "commit", "-q", "-m", "feature")

    if javascript and stamp:
        for worktree in (main, pr):
            result = ensure_deps(worktree, main)
            assert result.status == "installed", f"fixture install failed: {result}"
    return main, pr


def _config(cmd="true", timeout_secs=None, **kwargs):
    return MergeQueueConfig(base="main", steps=[Step(cmd=cmd, timeout_secs=timeout_secs)], **kwargs)


def _decide(config, main, pr):
    return decide_gate_reuse(
        config=config,
        worktree=pr,
        main_worktree=main,
        tested_sha=_git(pr, "rev-parse", "HEAD"),
        base_sha=_git(main, "rev-parse", "origin/main"),
    )


def _diagnose(config, main, pr):
    # Imported here so a missing interface is reported as a test failure.
    from workflow.gate_reuse import diagnose_gate_step

    return diagnose_gate_step(config, pr, main)


def _detail(problems, reason):
    return next((p.detail for p in problems if p.reason == reason), None)


@contextmanager
def _case(name):
    """A fresh temp dir; an exception fails this case and lets the others run."""
    try:
        with tempfile.TemporaryDirectory() as tmp:
            yield Path(tmp).resolve()
    except Exception:
        h.test_result(name, False, traceback.format_exc())


print("[T12] the step timeout is part of what reuse matches")
name = "T12: reuse and timeout skew after validate"
with _case(name) as root:
    main, pr = _repo(root, check_timeout=600)
    report = validate(pr, mode="full", main_worktree=main)
    h.test_result(
        "T12: checks validate writes a full record",
        report.get("status") == "passed" and report.get("satisfied_by") is not None,
        f"report={report}",
    )
    decision = _decide(_config(), main, pr)
    h.test_result("T12: a step without timeout_secs gives Reuse", isinstance(decision, Reuse), f"{decision}")
    skewed = _config(timeout_secs=450)
    decision = _decide(skewed, main, pr)
    h.test_result(
        "T12: a different timeout_secs gives digest-mismatch",
        isinstance(decision, Miss) and decision.reason == "digest-mismatch",
        f"{decision}",
    )
    problems = _diagnose(skewed, main, pr)
    h.test_result(
        "T12: diagnose_gate_step reports timeout-skew",
        _detail(problems, "timeout-skew") is not None,
        f"problems={problems}",
    )


def _check_reason(name, config, main, pr, reason, agrees=True):
    problems = _diagnose(config, main, pr)
    h.test_result(
        f"T13: {name}: diagnose_gate_step reports {reason}",
        _detail(problems, reason) is not None,
        f"problems={problems}",
    )
    if agrees:
        decision = _decide(config, main, pr)
        h.test_result(
            f"T13: {name}: decide_gate_reuse gives the same reason",
            isinstance(decision, Miss) and decision.reason == reason,
            f"decision={decision}",
        )
    return _detail(problems, reason) or ""


print("[T13] diagnose_gate_step names why reuse cannot hit")
name = "T13: a matching, stamped JavaScript config"
with _case(name) as root:
    main, pr = _repo(root)
    problems = _diagnose(_config(), main, pr)
    h.test_result(f"{name} returns []", problems == [], f"problems={problems}")

name = "T13: disabled and two steps"
with _case(name) as root:
    main, pr = _repo(root)
    _check_reason("disabled", _config(gate_reuse_disabled=True), main, pr, "disabled")
    two = MergeQueueConfig(base="main", steps=[Step(cmd="true"), Step(cmd="true")])
    _check_reason("two steps", two, main, pr, "steps-unmappable")

name = "T13: command mismatch"
with _case(name) as root:
    main, pr = _repo(root, check="just check")
    detail = _check_reason(
        "command mismatch", _config("just install && just check"), main, pr, "command-mismatch",
    )
    h.test_result(
        "T13: the command-mismatch detail quotes the step, the resolved command and the source",
        "just install && just check" in detail
        and "just check" in detail.replace("just install && just check", "")
        and "project.yaml" in detail,
        f"detail={detail!r}",
    )

name = "T13: no resolved check"
with _case(name) as root:
    main, pr = _repo(root, check=None)
    _check_reason("no resolved check", _config(), main, pr, "no-resolved-check", agrees=False)

name = "T13: tracked .claude/project.yaml"
with _case(name) as root:
    main, pr = _repo(root)
    (pr / ".claude").mkdir(exist_ok=True)
    (pr / ".claude" / "project.yaml").write_text(_project_yaml("true"))
    _git(pr, "add", "-f", ".claude/project.yaml")
    _git(pr, "commit", "-q", "-m", "track project.yaml")
    _check_reason("tracked project.yaml", _config(), main, pr, "tracked-state")

name = "T13: timeout skew"
with _case(name) as root:
    main, pr = _repo(root, check_timeout=600)
    _check_reason("timeout skew", _config(timeout_secs=450), main, pr, "timeout-skew", agrees=False)

name = "T13: no JavaScript lockfile"
with _case(name) as root:
    main, pr = _repo(root, javascript=False)
    detail = _check_reason("no JavaScript lockfile", _config(), main, pr, "deps-not-covered")
    h.test_result(
        "T13: the deps-not-covered detail says reuse can never hit and does not mention deps ensure",
        "never hit" in detail and "deps ensure" not in detail,
        f"detail={detail!r}",
    )

name = "T13: unstamped JavaScript lockfile"
with _case(name) as root:
    from workflow import gate_reuse

    main, pr = _repo(root, stamp=False)
    detail = _check_reason("lockfile without a stamp", _config(), main, pr, "deps-unstamped")
    h.test_result(
        "T13: the deps-unstamped detail gives the gate_setup command and names commands.install",
        gate_reuse.GATE_SETUP_DEPS_ENSURE in detail and "commands.install in the main worktree" in detail,
        f"detail={detail!r}",
    )

name = "T13: a resolver that raises gives resolution-error"
with _case(name) as root:
    main, pr = _repo(root)
    with patch("workflow.gate_reuse.resolve_check_detail", side_effect=RuntimeError("boom")):
        problems = _diagnose(_config(), main, pr)
    h.test_result(name, _detail(problems, "resolution-error") is not None, f"problems={problems}")


def _status(root, pr, step):
    """Run `merge_queue status` in the PR worktree against the default <repo>/merge-queue.json."""
    (root / "repo" / "merge-queue.json").write_text(json.dumps({"base": "main", "steps": [step]}))
    return subprocess.run(
        [sys.executable, "-c", "import sys; from workflow.merge_queue import main; sys.exit(main(['status']))"],
        cwd=str(pr), env={**os.environ, "PYTHONPATH": str(SCRIPTS.resolve())},
        capture_output=True, text=True, timeout=120,
    )


def _check_status(name, proc, expected_prefix):
    lines = proc.stdout.splitlines()
    h.test_result(
        name,
        proc.returncode == 0 and any(line.startswith(expected_prefix) for line in lines),
        f"rc={proc.returncode} stdout={proc.stdout!r} stderr={proc.stderr!r}",
    )


print("[T15] merge_queue status reports whether reuse can hit")
name = "T15: a mismatched config prints a command-mismatch warning"
with _case(name) as root:
    main, pr = _repo(root)
    _check_status(name, _status(root, pr, "echo other"), WARNING + "command-mismatch")

name = "T15: a repo without a JavaScript lockfile prints a deps-not-covered warning"
with _case(name) as root:
    main, pr = _repo(root, javascript=False)
    _check_status(name, _status(root, pr, "true"), WARNING + "deps-not-covered")

name = "T15: a matching, stamped config prints the can-hit line"
with _case(name) as root:
    main, pr = _repo(root)
    proc = _status(root, pr, "true")
    _check_status(name, proc, CAN_HIT)
    h.test_result(
        "T15: a matching, stamped config prints no warning",
        proc.returncode == 0 and WARNING not in proc.stdout,
        f"stdout={proc.stdout!r}",
    )

name = "T15: an exception while diagnosing prints a resolution-error warning in the status shape"
try:
    import io
    from contextlib import redirect_stdout
    from workflow import merge_queue as _mq
    out = io.StringIO()
    with patch.object(_mq, "load_and_validate_config", return_value=_config()), \
            patch.object(_mq, "resolve_config_path", return_value=Path("merge-queue.json")), \
            patch.object(_mq, "_main_worktree_of", return_value=None), \
            patch.object(_mq, "diagnose_gate_step", side_effect=RuntimeError("boom")), \
            redirect_stdout(out):
        _mq._print_gate_reuse_config_lines()
    lines = out.getvalue().splitlines()
    h.test_result(name, WARNING + "resolution-error: RuntimeError: boom" in lines, f"lines={lines}")
except Exception:
    h.test_result(name, False, traceback.format_exc())

h.summarize_and_exit()
