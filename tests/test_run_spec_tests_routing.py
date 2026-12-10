#!/usr/bin/env python3
"""scripts/run-spec-tests.sh routes python spec files through run_all.py and tower-web files to vitest (#794)."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

SCRIPT = ROOT / "scripts" / "run-spec-tests.sh"

# Records "<tool> <cwd> <args...>" (tab-separated), and fails when an argument mentions "fail".
STUB = """#!/bin/bash
{
  printf '%s\\t%s' "${0##*/}" "$PWD"
  printf '\\t%s' "$@"
  printf '\\n'
} >> "$STUB_LOG"
case "$*" in *fail*) exit 1 ;; esac
exit 0
"""


def run_script(files, absolute=False):
    """Run the script in a scratch project with stubbed python3 and npx; return (rc, calls, project)."""
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp).resolve() / "project"
        for name in ["tests/run_all.py", "tests/_test_harness.py", *files]:
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        bin_dir = Path(tmp) / "bin"
        bin_dir.mkdir()
        for tool in ("python3", "npx"):
            (bin_dir / tool).write_text(STUB)
            (bin_dir / tool).chmod(0o755)
        log = Path(tmp) / "calls.log"
        log.touch()
        env = {**os.environ,
               "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
               "STUB_LOG": str(log)}
        args = [str(project / f) if absolute else f for f in files]
        result = subprocess.run(["bash", str(SCRIPT), *args], cwd=str(project), env=env,
                                capture_output=True, text=True, timeout=60)
        calls = []
        for line in log.read_text().splitlines():
            tool, cwd, *argv = line.split("\t")
            calls.append((tool, Path(cwd).resolve(), argv))
        return result.returncode, calls, project


def is_run_all_call(call, project, basename):
    """True when the call is `python3 <project>/tests/run_all.py <basename>`."""
    tool, cwd, argv = call
    return (tool == "python3" and len(argv) == 2
            and (cwd / argv[0]).resolve() == project / "tests" / "run_all.py"
            and argv[1] == basename)


h = Harness("run-spec-tests.sh routing")

# T9
for label, absolute in (("relative", False), ("absolute", True)):
    rc, calls, project = run_script(["tests/test_sample.py"], absolute=absolute)
    h.test_result(f"a {label} tests/test_*.py path runs the sibling run_all.py with the basename",
                  rc == 0 and len(calls) == 1 and is_run_all_call(calls[0], project, "test_sample.py"),
                  f"rc={rc} calls={calls}")

# T10
rc, calls, project = run_script(["tower-web/src/a.test.ts"])
h.test_result("a tower-web spec file runs under vitest from the tower-web directory",
              rc == 0 and calls == [("npx", project / "tower-web", ["vitest", "run", "src/a.test.ts"])],
              f"rc={rc} calls={calls}")

rc, calls, project = run_script(["tower-web/src/a.test.ts"], absolute=True)
h.test_result("an absolute tower-web path also runs under vitest",
              rc == 0 and calls == [("npx", project / "tower-web", ["vitest", "run", "src/a.test.ts"])],
              f"rc={rc} calls={calls}")

rc, calls, _ = run_script(["tower-web/src/fail.test.ts", "tests/test_after.py"])
h.test_result("a failing vitest file stops the run with a non-zero exit",
              rc != 0 and len(calls) == 1 and calls[0][0] == "npx",
              f"rc={rc} calls={calls}")

rc, calls, _ = run_script(["tests/test_fail.py", "tower-web/src/after.test.ts"])
h.test_result("a failing python file stops the run with a non-zero exit",
              rc != 0 and len(calls) == 1 and calls[0][0] == "python3",
              f"rc={rc} calls={calls}")

h.summarize_and_exit()
