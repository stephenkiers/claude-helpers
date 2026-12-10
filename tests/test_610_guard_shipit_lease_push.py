#!/usr/bin/env python3
"""
#610 T22: the guard allows /shipit's explicit-SHA lease push and denies bare force pushes.

Runs the real scripts/flow-bash-guard.py as a PreToolUse hook (JSON payload on stdin).

Run with: python3 tests/test_610_guard_shipit_lease_push.py
"""

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import Harness, REPO_ROOT


BASH_GUARD = REPO_ROOT / "scripts" / "flow-bash-guard.py"

BRANCH = "flow3/610-freshen-example"
LEASE_SHA = "0123456789abcdef0123456789abcdef01234567"
HEAD_SHA = "89abcdef0123456789abcdef0123456789abcdef"

LEASE_PUSH = (
    f"git push --force-with-lease={BRANCH}:{LEASE_SHA} "
    f"origin {HEAD_SHA}:refs/heads/{BRANCH}"
)


def run_guard(command, agent):
    """Send one Bash tool call to the hook. Returns (exit_code, stderr)."""
    payload = {"tool_name": "Bash", "tool_input": {"command": command}}
    result = subprocess.run(
        [sys.executable, str(BASH_GUARD), "--agent", agent],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(REPO_ROOT),
    )
    return result.returncode, result.stderr


def main():
    h = Harness("#610 GUARD: SHIPIT LEASE PUSH FORM")

    for agent in ("flow-ship", "flow-merge"):
        rc, err = run_guard(LEASE_PUSH, agent)
        h.test_result(
            f"{agent} allows the explicit-SHA lease push with a matching branch",
            rc == 0,
            f"rc={rc} stderr={err[:200]}",
        )

        for command in (
            f"git push --force origin {BRANCH}",
            f"git push -f origin {BRANCH}",
        ):
            rc, err = run_guard(command, agent)
            h.test_result(
                f"{agent} denies `{command}` under the push-form rule",
                rc == 2 and "push-form" in err,
                f"rc={rc} stderr={err[:200]}",
            )

    h.summarize_and_exit()


if __name__ == "__main__":
    main()
