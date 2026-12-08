#!/usr/bin/env python3
"""
Phase 4-Q stop paths of commands/merge-and-cleanup.md, executed (#359, plan Step 6).

flow-merge relies on a queue kickback, refusal, or unusable outcome ending the step with a
nonzero exit and a FAILED receipt Reason, never reaching /cleanup. (Whether the worktree survives
is not asserted here; run_case only reports it.)
This extracts the real Phase 4-Q bash block, stubs only `gh`, and drives it with fixture
result files.

Exit codes pinned: kickback 2, pushed_not_merged 2, refused 3, and a missing / unparsable /
unknown outcome 1 (its own case; it does NOT collapse into the refusal exit 3).

Run with: python3 tests/test_merge_queue_stop_paths.py
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from _test_harness import REPO_ROOT, Harness

DOC = (REPO_ROOT / "commands" / "merge-and-cleanup.md").read_text()
# Unique PR number per process to avoid collision in parallel test runs
PR_NUM = f"{os.getpid()}"
# Repo-scoped state dir: /tmp/merge-and-cleanup.<MC_REPO_SLUG>.pr-<PR_NUM>
MC_REPO_SLUG = "stoptest"
STATE_PATH = f"/tmp/merge-and-cleanup.{MC_REPO_SLUG}.pr-{PR_NUM}"


def phase_block(heading):
    start = DOC.index(heading)
    m = re.search(r"```bash\n(.*?)\n```", DOC[start:], re.DOTALL)
    assert m, f"{heading} bash block not found"
    return m.group(1)


def phase_4q_block(state_literal=STATE_PATH):
    block = phase_block("### Phase 4-Q").replace("PR_NUM=<PR number from Phase 1>", f"PR_NUM={PR_NUM}")
    # Only the printed-literal placeholder is substituted; the block's own state-dir handling is left as written.
    return block.replace("<state dir printed in Phase 1>", state_literal)


def run_case(result, pr_state):
    """result: None (no file), a str (raw file body) or a dict. Returns (rc, out, wt_intact)."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        wt = tmp / "wt"
        wt.mkdir()
        subprocess.run(["git", "init", "-q", str(wt)], check=True)
        bindir = tmp / "bin"
        bindir.mkdir()
        gh = bindir / "gh"
        gh.write_text(f"#!/bin/sh\nprintf '%s\\n' '{pr_state}'\n")
        gh.chmod(0o755)

        state = Path(STATE_PATH)
        state.mkdir(exist_ok=True)
        started = time.time() - 60
        (state / "pr_num").write_text(PR_NUM)
        (state / "route").write_text("queue")
        (state / "wt").write_text(str(wt))
        (state / "queue_started_at").write_text(str(started))
        try:
            qdir = wt / ".git" / "merge-queue"
            qdir.mkdir()
            if result is not None:
                body = result if isinstance(result, str) else json.dumps({**result, "timestamp": time.time()})
                (qdir / f"result-{PR_NUM}.json").write_text(body)
            env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}")
            proc = subprocess.run(["bash", "-c", phase_4q_block()], capture_output=True, text=True,
                                  env=env, timeout=30)
            return proc.returncode, proc.stdout + proc.stderr, wt.exists()
        finally:
            shutil.rmtree(state, ignore_errors=True)


def check_phase4q_uses_phase1_state_dir(h):
    """Run the unmodified Phase 1 block, take the MC_STATE_DIR literal it prints, and check that the
    Phase 4-Q block (only its placeholder substituted) reads pr_num, route and wt from that directory."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        home, helpers, bindir, wt = tmp / "home", tmp / "helpers", tmp / "bin", tmp / "wt"
        for d in (home / ".claude" / "scripts", helpers, bindir, wt):
            d.mkdir(parents=True)
        (home / ".claude" / "scripts" / "resolve-claude-helpers-dir.sh").write_text(
            f'export CLAUDE_HELPERS_DIR="{helpers}"\n')
        subprocess.run(["git", "init", "-q", str(wt)], check=True)
        plan = tmp / "plan.json"
        plan.write_text(json.dumps({
            "pr_number": int(PR_NUM), "head_ref": "stop-test", "target_worktree": str(wt),
            "blocking_failures": [],
            "queue": {"decision": "merge", "detection": {"state": "configured"}},
        }))
        # Stub only the plan call (python3) and gh; every other command is real.
        (bindir / "python3").write_text(f"#!/bin/sh\ncat '{plan}'\n")
        (bindir / "gh").write_text("#!/bin/sh\nprintf '%s\\n' 'OPEN'\n")
        for name in ("python3", "gh"):
            (bindir / name).chmod(0o755)
        env = dict(os.environ, HOME=str(home), ARGUMENTS="",
                   PATH=f"{bindir}:{os.environ['PATH']}")

        p1 = subprocess.run(["bash", "-c", phase_block("### Phase 0 & 1")], capture_output=True,
                            text=True, env=env, cwd=wt, timeout=60)
        m = re.search(r"^MC_STATE_DIR=(\S+)$", p1.stdout, re.MULTILINE)
        h.test_result("Phase 1 runs and prints MC_STATE_DIR", p1.returncode == 0 and m is not None,
                      f"rc={p1.returncode}\n{(p1.stdout + p1.stderr)[-400:]}")
        if not m:
            return
        literal = m.group(1)
        state = Path(literal)
        try:
            # Phase 1 does not write route/wt for a direct route, so write them as Phase 2Q would.
            (state / "pr_num").write_text(PR_NUM)
            (state / "route").write_text("queue\n")
            (state / "wt").write_text(str(wt) + "\n")
            (state / "queue_started_at").write_text(str(time.time() - 60))
            qdir = wt / ".git" / "merge-queue"
            qdir.mkdir()
            (qdir / f"result-{PR_NUM}.json").write_text(
                json.dumps({"outcome": "refused", "reason": "dirty base", "timestamp": time.time()}))
            p4 = subprocess.run(["bash", "-c", phase_4q_block(literal)], capture_output=True,
                                text=True, env=env, timeout=30)
            out = p4.stdout + p4.stderr
            h.test_result("Phase 4-Q reads pr_num, route and wt from the Phase 1 state dir",
                          p4.returncode == 3 and "Outcome: refused" in out,
                          f"rc={p4.returncode}\n{out[-400:]}")
        finally:
            shutil.rmtree(state, ignore_errors=True)


def main():
    h = Harness("MERGE QUEUE STOP PATHS (Phase 4-Q, #359)")
    check_phase4q_uses_phase1_state_dir(h)

    cases = [
        ("kickback", {"outcome": "kickback", "reason": "gate failed"}, 2),
        ("pushed_not_merged", {"outcome": "pushed_not_merged", "reason": "push landed"}, 2),
        ("refused", {"outcome": "refused", "reason": "dirty base"}, 3),
        ("unknown outcome string", {"outcome": "something-new"}, 1),
        ("unparsable result file", "{not json", 1),
        ("missing result file", None, 1),
    ]
    for label, result, want in cases:
        rc, out, intact = run_case(result, "OPEN")
        h.test_result(f"{label}: exits {want}", rc == want, f"rc={rc}\n{out[-400:]}")
        h.test_result(f"{label}: /cleanup not reached on stop paths",
                      "invoking /cleanup" not in out, out[-400:])

    rc, out, _ = run_case({"outcome": "merged"}, "MERGED")
    h.test_result("merged: exits 0 and proceeds to /cleanup", rc == 0 and "invoking /cleanup" in out,
                  f"rc={rc}\n{out[-400:]}")

    # The receipt template documents each stop with a FAILED Reason.
    tail = DOC[DOC.index("`Decision: OK` only when the PR is merged"):]
    for needle in ("queue kickback (exit 2)", "queue refused (exit 3)",
                   "queue outcome unknown (exit 1)"):
        h.test_result(f"receipt Reason template names '{needle}'", needle in tail)
    h.test_result("doc states unknown outcome is its own case, not a refusal",
                  "its own case (exit 1, not a refusal)" in tail)

    h.summarize_and_exit()


if __name__ == "__main__":
    main()
