#!/usr/bin/env python3
"""
Tests that install.sh registers the check-route-guard.py PreToolUse hook next to the flow Bash guard.

Covers: two Bash-matcher groups after install, no duplicates on a second run, and `--check`
reporting hook-missing for check-route-guard.py when only the original three hooks are present.

Run with: python3 tests/test_check_route_install.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import Harness, REPO_ROOT

INSTALL_SH = REPO_ROOT / "install.sh"


def run_install(home, *args):
    env = dict(os.environ)
    env["HOME"] = str(home)
    result = subprocess.run(
        ["bash", str(INSTALL_SH), "--from-worktree", *args],
        capture_output=True, text=True, env=env, cwd=str(REPO_ROOT), timeout=300,
    )
    return result.returncode, result.stdout + result.stderr


def load_settings(home):
    return json.loads((Path(home) / ".claude" / "settings.json").read_text())


def bash_groups(settings):
    return [g for g in settings.get("hooks", {}).get("PreToolUse", []) if g.get("matcher") == "Bash"]


def commands_of(group):
    return [hook.get("command", "") for hook in group.get("hooks", [])]


def main():
    h = Harness("CHECK ROUTE INSTALL")
    if shutil.which("jq") is None:
        print("SKIP: jq not installed; install.sh does not register hooks without it")
        h.summarize_and_exit()

    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp) / "home"
        home.mkdir()

        code, out = run_install(home)
        h.test_result("install succeeds", code == 0, out)
        groups = bash_groups(load_settings(home))
        h.test_result("two Bash PreToolUse groups", len(groups) == 2, f"got {len(groups)}: {groups}")
        has_flow = [g for g in groups if any("flow-bash-guard.py --agent auto" in c for c in commands_of(g))]
        has_route = [g for g in groups if any("check-route-guard.py" in c for c in commands_of(g))]
        h.test_result("one group runs flow-bash-guard.py --agent auto", len(has_flow) == 1, f"{groups}")
        h.test_result("one group runs check-route-guard.py", len(has_route) == 1, f"{groups}")
        h.test_result(
            "the two commands are in separate groups",
            bool(has_flow) and bool(has_route) and has_flow[0] is not has_route[0],
            f"{groups}",
        )

        code, out = run_install(home)
        h.test_result("second install succeeds", code == 0, out)
        groups = bash_groups(load_settings(home))
        h.test_result("second run adds no group", len(groups) == 2, f"got {len(groups)}: {groups}")

        code, out = run_install(home, "--check")
        h.test_result("--check after a full install reports no hook-missing", "hook-missing" not in out, out)

        # Back to the original three entries only.
        settings = load_settings(home)
        settings["hooks"]["PreToolUse"] = [
            g for g in settings["hooks"]["PreToolUse"]
            if not any("check-route-guard.py" in c for c in commands_of(g))
        ]
        (home / ".claude" / "settings.json").write_text(json.dumps(settings))
        code, out = run_install(home, "--check")
        missing = [line for line in out.splitlines() if "hook-missing" in line]
        h.test_result("--check exits 1 with only the original three hooks", code == 1, f"exit {code}: {out}")
        h.test_result(
            "--check prints hook-missing naming check-route-guard.py",
            any("check-route-guard.py" in line for line in missing),
            out,
        )

    print()
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
