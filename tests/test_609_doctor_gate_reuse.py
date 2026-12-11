#!/usr/bin/env python3
"""#609: `flow3 doctor` notes when gate reuse can never hit in a repo, and the note never changes the result.

Also: `deps ensure` refuses an empty --main-worktree (it would otherwise resolve to the PR worktree).
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="doctor-gate-reuse-")).resolve()
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
os.environ.pop("CLAUDE_CHECK_MAX_CONCURRENT", None)
os.environ.pop("CLAUDE_CHECK_QUEUE_HELD", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import repoconfig  # noqa: E402

h = Harness("Doctor gate reuse note")

NEVER_HIT = "never hit"  # the deps-not-covered detail says reuse can never hit (T13 in test_609_step_match)


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_repo(name, branch="main"):
    """A bare origin plus a clone with `branch` pushed, a local-provider flow.yaml and no JavaScript lockfile."""
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    sh(["git", "init", "--bare", "-q", "-b", branch, str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    cfg = clone / ".claude" / "flow.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(f'base: {branch}\nprovider: local\ncheck:\n  full: "true"\n')
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", branch], clone)
    sh(["git", "remote", "set-head", "origin", branch], clone)
    return clone


def write_queue_config(name, present=True, base="main"):
    """Point MERGE_QUEUE_CONFIG at a merge-queue.json outside the repo; return its path."""
    path = TMP / name / "merge-queue.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if present:
        path.write_text(json.dumps({"base": base, "steps": ["true"]}))
    os.environ["MERGE_QUEUE_CONFIG"] = str(path)
    return path


# (a) merge-queue.json present, no JavaScript lockfile: a gate-reuse note, and doctor still passes.
repo_a = make_repo("with-queue")
write_queue_config("with-queue-cfg", present=True)
report_a = repoconfig.doctor(repo_a)
notes_a = [line for line in report_a.lines if line.startswith("note gate reuse:") and NEVER_HIT in line]
h.test_result("(a) doctor notes that reuse can never hit when there is no JavaScript lockfile",
              len(notes_a) >= 1, "\n".join(report_a.lines))
h.test_result("(a) the note carries the deps-not-covered detail and does not mention deps ensure",
              all("deps ensure" not in line for line in notes_a), repr(notes_a))
h.test_result("(a) doctor still passes with the gate-reuse note", report_a.ok, "\n".join(report_a.lines))

# (b) no merge-queue.json: no gate-reuse note, and doctor passes.
repo_b = make_repo("without-queue")
write_queue_config("without-queue-cfg", present=False)
report_b = repoconfig.doctor(repo_b)
h.test_result("(b) with no merge-queue.json there is no gate-reuse note",
              not any(line.startswith("note gate reuse:") for line in report_b.lines),
              "\n".join(report_b.lines))
h.test_result("(b) doctor passes with no merge-queue.json", report_b.ok, "\n".join(report_b.lines))

# (c) diagnose_gate_step raises: doctor still completes, passes, and gives no gate-reuse note.
repo_c = make_repo("raising")
write_queue_config("raising-cfg", present=True)
with patch("scripts.workflow.gate_reuse.diagnose_gate_step", side_effect=RuntimeError("boom")):
    report_c = repoconfig.doctor(repo_c)
h.test_result("(c) doctor completes and passes when the diagnosis raises",
              report_c.ok and not any(line.startswith("note gate reuse:") for line in report_c.lines),
              "\n".join(report_c.lines))

# (d) `deps ensure --main-worktree ""` is refused before anything runs.
proc = subprocess.run(
    [sys.executable, "-m", "scripts.workflow.cli", "deps", "ensure", "--worktree", str(repo_a),
     "--main-worktree", ""],
    cwd=str(ROOT), capture_output=True, text=True, timeout=120,
)
h.test_result("(d) deps ensure with an empty --main-worktree exits non-zero and says it is empty",
              proc.returncode != 0 and "empty" in proc.stderr and "DEPS: failed" in proc.stderr,
              f"rc={proc.returncode} stderr={proc.stderr!r}")

# (e) `merge_queue status` run from a subdirectory of a JavaScript repo diagnoses the worktree root, so the
# lockfile at the root is found and no deps-not-covered (never hit) warning is printed.
repo_e = make_repo("js-subdir")
(repo_e / "package-lock.json").write_text("{}\n")
sub_e = repo_e / "src"
sub_e.mkdir()
write_queue_config("js-subdir-cfg", present=True)
proc_e = subprocess.run(
    [sys.executable, "-c", "import sys; from scripts.workflow.merge_queue import main; sys.exit(main(['status']))"],
    cwd=str(sub_e), env={**os.environ, "PYTHONPATH": str(ROOT)},
    capture_output=True, text=True, timeout=120,
)
h.test_result("(e) status from a subdirectory reports the worktree root, not the subdirectory",
              f"resolved from: worktree {repo_e.resolve()};" in proc_e.stdout,
              f"rc={proc_e.returncode} stdout={proc_e.stdout!r} "
              f"stderr={proc_e.stderr!r}")
h.test_result("(e) status from a subdirectory of a JavaScript repo has no never-hit (deps-not-covered) warning",
              NEVER_HIT not in proc_e.stdout, f"stdout={proc_e.stdout!r}")

# (f) Each `Gate reuse config warning` line is the prefix, the problem's reason token, then its detail. A repo with no lockfile gives a deps-not-covered problem, so a warning line is printed.
repo_f = make_repo("no-lock-warning-shape")
write_queue_config("no-lock-warning-shape-cfg", present=True)
proc_f = subprocess.run(
    [sys.executable, "-c", "import sys; from scripts.workflow.merge_queue import main; sys.exit(main(['status']))"],
    cwd=str(repo_f), env={**os.environ, "PYTHONPATH": str(ROOT)},
    capture_output=True, text=True, timeout=120,
)
PREFIX_F = "Gate reuse config warning: "
REASONS_F = ("disabled", "steps-unmappable", "no-resolved-check", "command-mismatch", "tracked-state",
             "timeout-skew", "deps-not-covered", "deps-unstamped", "resolution-error")
warn_f = [line for line in proc_f.stdout.splitlines() if line.startswith(PREFIX_F)]
h.test_result("(f) status prints at least one warning line for a repo with no lockfile",
              len(warn_f) >= 1, f"rc={proc_f.returncode} stdout={proc_f.stdout!r} stderr={proc_f.stderr!r}")
h.test_result("(f) each warning line is the prefix, a reason token, then the detail",
              all(line[len(PREFIX_F):].startswith(tuple(f"{r}: " for r in REASONS_F)) for line in warn_f),
              f"warn_lines={warn_f!r}")

# (g) r2-14: doctor validates the queue config against the target repo, not the process cwd. The target's default
# branch is `master`; doctor runs from a repo whose default branch is `main`. The notes must still print.
repo_g = make_repo("master-target", branch="master")
write_queue_config("master-target-cfg", present=True, base="master")
saved_cwd = os.getcwd()
try:
    os.chdir(str(repo_a))
    report_g = repoconfig.doctor(repo_g)
finally:
    os.chdir(saved_cwd)
notes_g = [line for line in report_g.lines if line.startswith("note gate reuse:") and NEVER_HIT in line]
h.test_result("(g) doctor on a `master` repo from a `main` cwd still prints the installs-outside-deps.py note",
              len(notes_g) >= 1, "\n".join(report_g.lines))

h.summarize_and_exit()
