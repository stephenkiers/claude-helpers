#!/usr/bin/env python3
"""
The deps guard's miss details and the recommended deps-ensure command (#609, review r0-7, r0-13, r0-49).

- The absent-stamp miss says to run deps ensure, as the agreed interface requires.
- GATE_SETUP_DEPS_ENSURE, run from a PR worktree that has a decoy scripts/workflow package, runs the installed
  claude-helpers CLI and never the decoy.

Run with: python3 tests/test_609_deps_guard.py
"""

import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from _test_harness import Harness
from workflow import gate_reuse
from workflow.gate_reuse import GATE_SETUP_DEPS_ENSURE, Miss

h = Harness("GATE REUSE DEPS GUARD")

HELPERS_DIR = Path(__file__).resolve().parent.parent
NPM = {"package-lock.json": '{"lockfileVersion": 3}\n'}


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
    """A clone on 'feature' with `lockfiles` committed."""
    seed = root / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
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
    return work.resolve()


def test_absent_stamp_detail_says_run_deps_ensure():
    with tempfile.TemporaryDirectory() as tmp:
        work = _repo(Path(tmp), NPM)
        result = gate_reuse._deps_guard(work)
        h.test_result("absent stamp: Miss('deps-unstamped')",
                      isinstance(result, Miss) and result.reason == "deps-unstamped", f"result={result}")
        h.test_result("absent stamp: the detail contains 'run deps ensure'",
                      isinstance(result, Miss) and "run deps ensure" in result.detail, f"result={result}")


def test_deps_ensure_ignores_pr_worktree_scripts_package():
    with tempfile.TemporaryDirectory() as tmp:
        # A main worktree and a linked PR worktree beside it, so deps ensure accepts the PR worktree and runs to
        # its own verdict (skipped: no lockfile) instead of refusing the path.
        parent = Path(tmp).resolve() / "worktrees"
        parent.mkdir()
        main = parent / "main"
        _git(parent, "init", "-q", "-b", "main", str(main))
        _git(main, "commit", "-q", "--allow-empty", "-m", "init")
        work = parent / "feature"
        _git(main, "worktree", "add", "-q", "-b", "feature", str(work))
        # A decoy that would write the marker if it were imported in place of the installed package.
        decoy = work / "scripts" / "workflow"
        decoy.mkdir(parents=True)
        (decoy / "__init__.py").write_text("")
        (decoy / "cli.py").write_text(
            "import os, pathlib\n"
            "pathlib.Path(os.environ['DECOY_MARKER']).write_text('decoy ran\\n')\n"
        )
        marker = Path(tmp) / "decoy-marker"
        env = {
            **os.environ,
            "CLAUDE_HELPERS_DIR": str(HELPERS_DIR),
            "MERGE_QUEUE_MAIN_WORKTREE": str(main),
            "DECOY_MARKER": str(marker),
        }
        env.pop("PYTHONPATH", None)
        run = subprocess.run(["sh", "-c", GATE_SETUP_DEPS_ENSURE], cwd=str(work), env=env,
                             capture_output=True, text=True, timeout=120)
        h.test_result("deps ensure from a PR worktree with a decoy scripts/workflow: the decoy does not run",
                      not marker.exists(), f"marker exists={marker.exists()}")
        h.test_result("the installed deps ensure ran: it prints 'DEPS: skipped: no lockfile' and exits 5",
                      run.returncode == 5 and "DEPS: skipped: no lockfile" in run.stdout.splitlines(),
                      f"rc={run.returncode} stdout={run.stdout!r} stderr={run.stderr[-500:]!r}")

        # The old form (cwd on sys.path) does run the decoy, so the check above has teeth.
        old_form = ('PYTHONPATH="$CLAUDE_HELPERS_DIR" python3 -m scripts.workflow.cli deps ensure '
                    '--worktree . --main-worktree "$MERGE_QUEUE_MAIN_WORKTREE"')
        subprocess.run(["sh", "-c", old_form], cwd=str(work), env=env, capture_output=True, text=True, timeout=120)
        h.test_result("the old form imports the decoy (the test is sensitive to the cwd on sys.path)",
                      marker.exists(), f"marker exists={marker.exists()}")


def test_stamped_main_checkout_without_deps_ensure_warns():
    """A main checkout with a deps stamp but no 'deps ensure' in gate_setup does not show PR worktrees get one."""
    from types import SimpleNamespace
    from workflow import deps as deps_module
    with tempfile.TemporaryDirectory() as tmp:
        work = _repo(Path(tmp), NPM)
        git_dir = Path(_git(work, "rev-parse", "--absolute-git-dir"))
        stamp_dir = git_dir / deps_module.STAMP_DIR_NAME
        stamp_dir.mkdir(parents=True, exist_ok=True)
        (stamp_dir / deps_module.STAMP_FILE_NAME).write_text(
            '{"command": "npm ci", "lockfile_sha256": "x", "manifest_sha256": "y"}\n'
        )
        config = SimpleNamespace(gate_reuse_disabled=False, steps=[], steps_dropped=0, gate_setup=["npm test"])
        problems = gate_reuse._diagnose(config, work, work)
        unstamped = [p for p in problems if p.reason == "deps-unstamped"]
        h.test_result("stamped main checkout, gate_setup without deps ensure: deps-unstamped is reported",
                      len(unstamped) == 1, f"problems={problems}")
        h.test_result("the main-checkout detail names GATE_SETUP_DEPS_ENSURE and the main checkout's stamp",
                      len(unstamped) == 1 and GATE_SETUP_DEPS_ENSURE in unstamped[0].detail
                      and "main checkout" in unstamped[0].detail, f"problems={problems}")

        config_ok = SimpleNamespace(gate_reuse_disabled=False, steps=[], steps_dropped=0,
                                    gate_setup=[GATE_SETUP_DEPS_ENSURE])
        problems_ok = gate_reuse._diagnose(config_ok, work, work)
        h.test_result("stamped main checkout with deps ensure in gate_setup: no deps-unstamped",
                      not any(p.reason == "deps-unstamped" for p in problems_ok), f"problems={problems_ok}")


def test_queued_merge_doc_publishes_the_shipped_deps_ensure_string():
    """commands/queued-merge.md publishes exactly GATE_SETUP_DEPS_ENSURE (the JSON escapes are undone first)."""
    doc = (HELPERS_DIR / "commands" / "queued-merge.md").read_text()
    unescaped = doc.replace('\\"', '"')
    h.test_result("queued-merge.md contains the shipped GATE_SETUP_DEPS_ENSURE string verbatim",
                  GATE_SETUP_DEPS_ENSURE in unescaped, f"constant={GATE_SETUP_DEPS_ENSURE!r}")


def test_status_opportunity_excludes_deps_not_covered_runs():
    """ADR-0021 #609 amendment: deps-not-covered runs cannot hit, so they are not counted as opportunity."""
    import json
    from datetime import datetime, timezone
    from workflow import merge_queue
    with tempfile.TemporaryDirectory() as tmp:
        state = Path(tmp) / "state"
        results = state / "results"
        results.mkdir(parents=True)
        now = datetime.now(timezone.utc).isoformat()
        rows = [
            {"gate_reuse": "reused", "gate_reuse_full_record_seen": True, "gate_reuse_decided_at": now},
            {"gate_reuse": "miss:deps-not-covered", "gate_reuse_full_record_seen": True, "gate_reuse_decided_at": now},
            {"gate_reuse": "miss:deps-not-covered", "gate_reuse_full_record_seen": True, "gate_reuse_decided_at": now},
            {"gate_reuse": "miss:dirty-tree", "gate_reuse_full_record_seen": True, "gate_reuse_decided_at": now},
        ]
        for i, row in enumerate(rows):
            (results / f"r{i}.json").write_text(json.dumps(row))
        lines = merge_queue._gate_reuse_status_lines(state, None)
        expected = "Opportunity: 2/2 runs had a full record for the tested tree (unknown: 0) (excluded, cannot hit: 2)"
        h.test_result("status: deps-not-covered runs are left out of the opportunity numerator and denominator",
                      lines[1] == expected, f"lines={lines}")

        for i, row in enumerate(rows):
            row["gate_reuse"] = "miss:deps-not-covered"
            (results / f"r{i}.json").write_text(json.dumps(row))
        only = merge_queue._gate_reuse_status_lines(state, None)
        expected_empty = "Opportunity: 0/0 runs had a full record for the tested tree (unknown: 0) (excluded, cannot hit: 4)"
        h.test_result("status: with only deps-not-covered runs the opportunity line reports 0/0 and the excluded count",
                      only[1] == expected_empty, f"lines={only}")


def test_status_warning_line_is_prefix_plus_detail():
    """The status warning line is exactly 'Gate reuse config warning: <reason>: <detail>'."""
    import contextlib
    import io
    from workflow import merge_queue
    from workflow.gate_reuse import StepMatchProblem
    names = ("load_and_validate_config", "resolve_config_path", "_worktree_root_or_cwd",
             "_main_worktree_of", "diagnose_gate_step")
    saved = {name: getattr(merge_queue, name) for name in names}
    try:
        merge_queue.load_and_validate_config = lambda path: object()
        merge_queue.resolve_config_path = lambda: Path("unused")
        merge_queue._worktree_root_or_cwd = lambda: Path("/unused")
        merge_queue._main_worktree_of = lambda cwd: None
        merge_queue.diagnose_gate_step = lambda config, worktree, main: [
            StepMatchProblem("deps-unstamped", "DETAIL-TEXT"),
        ]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            merge_queue._print_gate_reuse_config_lines()
    finally:
        for name, value in saved.items():
            setattr(merge_queue, name, value)
    warning_lines = [line for line in buf.getvalue().splitlines() if line.startswith("Gate reuse config warning")]
    h.test_result("status warning line is exactly 'Gate reuse config warning: <reason>: <detail>'",
                  warning_lines == ["Gate reuse config warning: deps-unstamped: DETAIL-TEXT"], f"lines={warning_lines}")


def _write_stamp(work, text):
    from workflow import deps as deps_module
    git_dir = Path(_git(work, "rev-parse", "--absolute-git-dir"))
    stamp_dir = git_dir / deps_module.STAMP_DIR_NAME
    stamp_dir.mkdir(parents=True, exist_ok=True)
    (stamp_dir / deps_module.STAMP_FILE_NAME).write_text(text)


def _status_output(config, work):
    """What `merge_queue status` prints for the gate reuse config, with the real diagnosis on `work` as a PR worktree."""
    import contextlib
    import io
    from workflow import merge_queue
    names = ("load_and_validate_config", "resolve_config_path", "_worktree_root_or_cwd", "_main_worktree_of")
    saved = {name: getattr(merge_queue, name) for name in names}
    try:
        merge_queue.load_and_validate_config = lambda path: config
        merge_queue.resolve_config_path = lambda: Path("unused")
        merge_queue._worktree_root_or_cwd = lambda: work
        merge_queue._main_worktree_of = lambda cwd: None
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            merge_queue._print_gate_reuse_config_lines()
    finally:
        for name, value in saved.items():
            setattr(merge_queue, name, value)
    return buf.getvalue()


def test_pr_worktree_diagnosis_uses_the_guard_rule():
    """r2-22: for a PR worktree, the diagnosis reports every stamp state the guard refuses, deps ensure or not."""
    import json
    from types import SimpleNamespace
    current = None
    cases = [
        ("stale manifest stamp", "stale", "deps-unstamped"),
        ("unreadable stamp", "{not json", "deps-not-covered"),
        ("stamp with lockfile_sha256 none", "none", "deps-not-covered"),
        ("deps ensure in gate_setup but no stamp", None, "deps-unstamped"),
    ]
    for label, stamp, reason in cases:
        with tempfile.TemporaryDirectory() as tmp:
            work = _repo(Path(tmp), NPM)
            from workflow.deps import manifest_sha
            current = manifest_sha(work)
            if stamp == "stale":
                _write_stamp(work, json.dumps({"command": "npm ci", "lockfile_sha256": "x", "manifest_sha256": "0" * 64}))
            elif stamp == "none":
                _write_stamp(work, json.dumps({"command": "npm ci", "lockfile_sha256": None, "manifest_sha256": current}))
            elif stamp is not None:
                _write_stamp(work, stamp)
            config = SimpleNamespace(gate_reuse_disabled=False, steps=[], steps_dropped=0,
                                     gate_setup=[GATE_SETUP_DEPS_ENSURE])
            guard = gate_reuse._deps_guard(work)
            problems = gate_reuse.diagnose_gate_step(config, work, None)
            matching = [p for p in problems if p.reason == reason]
            h.test_result(f"{label}: the guard refuses with {reason}",
                          isinstance(guard, Miss) and guard.reason == reason, f"guard={guard}")
            h.test_result(f"{label}: diagnose_gate_step reports {reason}", len(matching) == 1, f"problems={problems}")
            if reason == "deps-unstamped":
                h.test_result(f"{label}: the detail contains GATE_SETUP_DEPS_ENSURE",
                              len(matching) == 1 and GATE_SETUP_DEPS_ENSURE in matching[0].detail,
                              f"problems={problems}")
            else:
                h.test_result(f"{label}: the detail does not mention deps ensure",
                              len(matching) == 1 and "deps ensure" not in matching[0].detail, f"problems={problems}")
            out = _status_output(config, work)
            h.test_result(f"{label}: status does not print 'reuse can hit'",
                          "reuse can hit" not in out and f"warning: {reason}:" in out, f"out={out!r}")


def test_unstamped_detail_is_a_pasteable_gate_setup_entry():
    """r2-34: the deps-unstamped detail gives a JSON list entry to paste into gate_setup, and the raw command."""
    import json
    from types import SimpleNamespace
    with tempfile.TemporaryDirectory() as tmp:
        work = _repo(Path(tmp), NPM)
        _write_stamp(work, '{"command": "npm ci", "lockfile_sha256": "x", "manifest_sha256": "y"}\n')
        config = SimpleNamespace(gate_reuse_disabled=False, steps=[], steps_dropped=0, gate_setup=["npm test"])
        for label, main in (("main checkout", work), ("PR worktree", None)):
            if main is None:
                _write_stamp(work, json.dumps({"command": "npm ci", "lockfile_sha256": "x", "manifest_sha256": "0" * 64}))
            details = [p.detail for p in gate_reuse._diagnose(config, work, main) if p.reason == "deps-unstamped"]
            entry = json.dumps(GATE_SETUP_DEPS_ENSURE)
            ok = len(details) == 1 and f"add this entry to the gate_setup list in merge-queue.json: {entry}" in details[0]
            h.test_result(f"{label}: the detail says 'add this entry to the gate_setup list' with the JSON entry",
                          ok, f"details={details}")
            h.test_result(f"{label}: the JSON entry parses back to GATE_SETUP_DEPS_ENSURE",
                          json.loads(f"[{entry}]") == [GATE_SETUP_DEPS_ENSURE], entry)
            h.test_result(f"{label}: the detail still contains the raw command",
                          len(details) == 1 and f"(shell command: {GATE_SETUP_DEPS_ENSURE})" in details[0],
                          f"details={details}")


for test in (test_absent_stamp_detail_says_run_deps_ensure, test_deps_ensure_ignores_pr_worktree_scripts_package,
             test_stamped_main_checkout_without_deps_ensure_warns,
             test_queued_merge_doc_publishes_the_shipped_deps_ensure_string,
             test_status_opportunity_excludes_deps_not_covered_runs, test_status_warning_line_is_prefix_plus_detail,
             test_pr_worktree_diagnosis_uses_the_guard_rule, test_unstamped_detail_is_a_pasteable_gate_setup_entry):
    try:
        test()
    except Exception:
        h.test_result(test.__name__, False, traceback.format_exc())

h.summarize_and_exit()
