"""Shared harness for this repo's invariant test scripts (no pytest dependency).

Ordering rule: a suite must import _test_harness before any side effect. Code above the import
runs in the un-isolated parent (real HOME, ambient env) and runs again in the child, so temp dirs
made there leak. Put the import first and any env setup after it.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NoReturn, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent


def needs_isolation() -> bool:
    """True when a tests/test_*.py file is started directly and is not already isolated."""
    main_file = getattr(sys.modules.get("__main__"), "__file__", None)
    if not main_file:
        return False
    path = Path(main_file).resolve()
    is_suite = path.parent.name == "tests" and re.fullmatch(r"test_.*\.py", path.name) is not None
    return is_suite and os.environ.get("CLAUDE_TESTS_ISOLATED") != "1"


_FORWARDED_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)


def run_isolated(argv: list[str]) -> int:
    """Re-run the test file in argv[0] as a child under run_all.suite_env(tmp); return its exit code.

    Signal behaviour: handlers are installed before the child starts, so no signal can kill the
    parent with its default action and orphan the child. Signals that arrive before Popen returns
    are kept and delivered once the child exists. A SIGINT while stdin is a TTY is not forwarded,
    because the terminal already sent it to the child's process group; forwarding it again would
    give the child two interrupts. Other forwarded signals (SIGINT without a TTY, SIGTERM, SIGHUP,
    SIGQUIT) go to the child once. If the child dies by a signal, the parent restores handlers,
    removes the temp dir, then dies by that same signal, so callers see it was signalled.
    If the parent is interrupted while the child is alive, the child is killed and reaped
    before the temp HOME is removed.
    Signals the parent inherited as ignored (nohup, background jobs) stay ignored: no handler is
    installed for them, so the exec'd child inherits the ignore and the parent never forwards it.
    """
    from _tempdirs import temp_dir  # tests/ is on sys.path when a suite is run directly
    from run_all import suite_env

    main_file = str(Path(argv[0]).resolve())
    tmp = Path(temp_dir(prefix="claude-test-iso-"))
    child = None
    pending: list = []

    def handler(signum, _frame):
        if child is None:
            pending.append(signum)
            return
        stdin = sys.stdin
        if signum == signal.SIGINT and stdin is not None and stdin.isatty():
            return
        try:
            child.send_signal(signum)
        except OSError:
            pass

    previous: dict = {}
    try:
        try:
            for sig in _FORWARDED_SIGNALS:
                if signal.getsignal(sig) is signal.SIG_IGN:
                    continue
                previous[sig] = signal.signal(sig, handler)
            env = suite_env(tmp)
            child = subprocess.Popen([sys.executable, main_file, *argv[1:]], env=env)
            for signum in pending:
                try:
                    child.send_signal(signum)
                except OSError:
                    pass
            pending.clear()
            code = child.wait()
        finally:
            if child is not None and child.poll() is None:
                child.kill()
                child.wait()
            for sig, old in previous.items():
                signal.signal(sig, old)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    if code < 0:
        # Die by the child's signal so callers and shells see it was signalled.
        # SIGKILL and SIGSTOP cannot have their disposition changed; skip those and still re-raise.
        with contextlib.suppress(OSError, ValueError):
            signal.signal(-code, signal.SIG_DFL)
        os.kill(os.getpid(), -code)
        return 128 - code
    return code


if needs_isolation():
    sys.exit(run_isolated(sys.argv))

SCRIPT = REPO_ROOT / "scripts" / "run-metrics.py"


def repo_has_merge_queue() -> bool:
    """Whether the bash guard will see a merge-queue.json when run with cwd=REPO_ROOT.

    The guard locates the config through ``git rev-parse --git-common-dir`` from its cwd, which
    differs from a path derived from this file's location in scratch worktrees (merge-queue
    bootstrap/verify) and other non-standard layouts. Tests must ask the same question the guard
    asks, and run the guard with cwd=REPO_ROOT, or they flake outside the standard layout.
    """
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_flow_bash_guard_for_tests", REPO_ROOT / "scripts" / "flow-bash-guard.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return bool(mod.has_merge_queue_config(str(REPO_ROOT)))

# Shared constants for slug and flag-loop tests
SLUG_PREFIX = "SLUG=$(printf"
FALLBACK_LINE = '[ -n "$SLUG" ] || SLUG="plan"'
FLAG_LOOP_HEAD = "while [ $# -gt 0 ]; do"

EXPERT_PLAN = REPO_ROOT / "commands" / "expert-plan.md"
EXPERT_PLAN_V2 = REPO_ROOT / "commands" / "expert-plan-deprecated-v2.md"
EXPECTED_SITES = {EXPERT_PLAN_V2: 1}
SLUGIFY_SCRIPT = REPO_ROOT / "scripts" / "slugify.sh"
EXPECTED_SLUGIFY_SITES = {EXPERT_PLAN: 2}

USR_BIN_SED = Path("/usr/bin/sed")


def detect_sed_flavor() -> Tuple[str, Optional[str]]:
    """
    Detect sed flavor and return (sed_type, notice).
    - sed_type: "gnu" or "bsd" based on /usr/bin/sed or system detection
    - notice: informational message if native sed is used instead of /usr/bin/sed
    """
    if sys.platform == "darwin":
        # macOS has BSD sed
        if USR_BIN_SED.exists():
            return "bsd", None
        else:
            return "bsd", (
                "NOTICE: /usr/bin/sed not found; testing this host's native sed "
                "(not the BSD-first PATH the test normally enforces)"
            )
    else:
        # On Linux, check if /usr/bin/sed is available and test it
        if USR_BIN_SED.exists():
            result = subprocess.run(
                ["/usr/bin/sed", "--version"],
                capture_output=True,
                text=True,
            )
            if result.returncode == 0:
                return "gnu", None
            else:
                return "bsd", None
        else:
            # Try to detect with the native sed
            result = subprocess.run(
                ["sed", "--version"],
                capture_output=True,
                text=True,
            )
            if result.returncode == 0:
                return "gnu", (
                    "NOTICE: /usr/bin/sed not found; testing this host's native sed "
                    "(which is GNU, not the BSD-first PATH the test normally enforces)"
                )
            else:
                return "bsd", (
                    "NOTICE: /usr/bin/sed not found; testing this host's native sed "
                    "(not the BSD-first PATH the test normally enforces)"
                )


def sed_path_env() -> Tuple[dict, Optional[str]]:
    """Return (env, notice). PATH puts /usr/bin and /bin first when /usr/bin/sed exists."""
    env = dict(os.environ)
    if USR_BIN_SED.exists():
        path_parts = ["/usr/bin", "/bin", os.environ.get("PATH", "")]
        env["PATH"] = ":".join(part for part in path_parts if part)
        return env, None
    return env, (
        "NOTICE: /usr/bin/sed not found; testing this host's native sed "
        "(not the BSD-first PATH the test normally enforces)"
    )


def extract_slug_sites(path: Path) -> list:
    """
    Return [(line_number, slug_line, following)] for each inline-pipeline SLUG=$( line in path.
    An inline site contains both SLUG=$( and tr '[:upper:]' in the same line.
    Does not filter by fallback line; all inline SLUG= lines are returned.
    """
    lines = path.read_text().splitlines()
    sites = []
    for index, line in enumerate(lines):
        if line.startswith(SLUG_PREFIX) and "tr '[:upper:]'" in line:
            following = lines[index + 1] if index + 1 < len(lines) else ""
            sites.append((index + 1, line, following))
    return sites


def extract_slugify_sites(path: Path) -> list:
    """
    Return [(line_number, slug_line, following)] for each SLUG=$( line invoking bash ~/.claude/scripts/slugify.sh in path.
    """
    lines = path.read_text().splitlines()
    sites = []
    for index, line in enumerate(lines):
        if 'SLUG=$(' in line and 'bash ~/.claude/scripts/slugify.sh' in line:
            following = lines[index + 1] if index + 1 < len(lines) else ""
            sites.append((index + 1, line, following))
    return sites


def extract_slug_sites_edge_cases() -> list:
    """
    Return [(doc relative path, SLUG line)] for every inline SLUG line in EXPECTED_SITES.
    For each doc in EXPECTED_SITES, includes an entry with None if no SLUG line is found.
    """
    sites = []
    for doc in EXPECTED_SITES.keys():
        doc_sites = []
        lines = doc.read_text().splitlines()
        for line_no, slug_line, following in extract_slug_sites(doc):
            # Check if fallback line exists within 5 lines after this SLUG site
            has_fallback = False
            for i in range(line_no, min(line_no + 5, len(lines))):
                if FALLBACK_LINE in lines[i]:
                    has_fallback = True
                    break
            if has_fallback:
                sites.append((doc.relative_to(REPO_ROOT), slug_line))
                doc_sites.append((doc.relative_to(REPO_ROOT), slug_line))
        if not doc_sites:
            sites.append((doc.relative_to(REPO_ROOT), None))
    return sites


def run_slugify(title: str, env: dict) -> Tuple[int, str, str]:
    """Run the script with title on stdin. Returns (returncode, stdout, stderr)."""
    if not SLUGIFY_SCRIPT.exists():
        return 127, "", f"slugify.sh not found at {SLUGIFY_SCRIPT}"

    # Do not force LC_ALL so the script's internal handling is tested
    run_env = dict(os.environ)
    if env:
        run_env.update(env)
    result = subprocess.run(
        ["bash", str(SLUGIFY_SCRIPT)],
        input=title.encode(),
        capture_output=True,
        cwd=tempfile.gettempdir(),
        env=run_env,
    )
    return result.returncode, result.stdout.decode(), result.stderr.decode()


def run_slug(site_line: str, title: str, env: dict) -> Tuple[int, str, str]:
    """Run the extracted SLUG line plus fallback under bash. Returns (returncode, stdout, stderr)."""
    script = site_line + "\n" + FALLBACK_LINE + '\nprintf "%s" "$SLUG"\n'
    run_env = dict(env)
    run_env["TICKET_TITLE"] = title
    run_env["LC_ALL"] = "C"
    result = subprocess.run(
        ["bash", "-c", script],
        env=run_env,
        capture_output=True,
        text=True,
    )
    return result.returncode, result.stdout, result.stderr


def run_pipeline(slug_line: str, fallback_line: str, title: str, env: dict) -> Tuple[int, str, str]:
    """Run the extracted two lines with the title passed only via env, never interpolated."""
    script = f"{slug_line}\n{fallback_line}\nprintf '%s' \"$SLUG\""
    run_env = dict(env)
    run_env["TICKET_TITLE"] = title
    run_env["LC_ALL"] = "C"
    result = subprocess.run(
        ["bash", "-c", script],
        env=run_env,
        capture_output=True,
        text=True,
    )
    return result.returncode, result.stdout, result.stderr


def extract_step1_slug_block(doc_text):
    """
    Extract the Step 1 slug block from the doc.
    Starts at the TITLE_FILE= line and ends at the fallback line.
    Returns the extracted text or None if not found.
    """
    lines = doc_text.splitlines()
    start_idx = None
    end_idx = None

    for i, line in enumerate(lines):
        if 'TITLE_FILE=' in line and 'ticket-title.txt' in line:
            start_idx = i
        if start_idx is not None and '[ -n "$SLUG" ] || SLUG="plan"' in line:
            end_idx = i
            break

    if start_idx is not None and end_idx is not None:
        return "\n".join(lines[start_idx:end_idx + 1])

    return None


def extract_flag_loop(text: str) -> Optional[str]:
    """
    Return the `while [ $# -gt 0 ]; do` ... matching `done` block (indent-aware),
    or None if not exactly one found.
    """
    lines = text.splitlines()
    blocks = []
    for i, line in enumerate(lines):
        if line.strip() == FLAG_LOOP_HEAD:
            indent = line[: len(line) - len(line.lstrip())]
            for j in range(i + 1, len(lines)):
                if lines[j] == indent + "done":
                    blocks.append("\n".join(lines[i : j + 1]))
                    break
    return blocks[0] if len(blocks) == 1 else None


def run_flag_loop(flag_block: str, args: list, home: str) -> Tuple[int, str, str]:
    """
    Run the extracted loop under bash with args as positional parameters and HOME in the given directory.
    Returns (returncode, stdout, stderr).
    """
    preamble = (
        "EFFORT=''\n"
        "MODELS=''\n"
        "FLOW_FLAG_DIR=''\n"
        "EPIC_MODE=''\n"
        "ALLOW_DEGRADED=''\n"
    )
    script = "set -euo pipefail\n" + preamble + flag_block + '\nprintf "MODELS=%s\\n" "$MODELS"\n'
    env = dict(os.environ)
    env["HOME"] = home
    result = subprocess.run(
        ["bash", "-c", script, "_", *args],
        env=env,
        capture_output=True,
        text=True,
    )
    return result.returncode, result.stdout, result.stderr


def run_script_helper(args, stdin_text=None, env=None):
    """Run the run-metrics.py script as a subprocess. Returns (returncode, stdout, stderr)."""
    cmd = [sys.executable, str(SCRIPT)] + args
    result = subprocess.run(
        cmd,
        input=stdin_text,
        capture_output=True,
        text=True,
        env=env,
    )
    return result.returncode, result.stdout, result.stderr


class Harness:
    def __init__(self, title):
        """Initialise a named test suite and print its banner."""
        self.pass_count = 0
        self.fail_count = 0
        self.failures = []
        print("=" * len(title))
        print(title)
        print("=" * len(title))
        print()

    def test_result(self, test_name, passed, message=""):
        """Record one test result, printing a checkmark or failure line."""
        if passed:
            print(f"✓ {test_name}")
            self.pass_count += 1
        else:
            error_msg = f"✗ {test_name}"
            if message:
                error_msg += f": {message}"
            print(error_msg)
            self.failures.append(error_msg)
            self.fail_count += 1

    def summarize_and_exit(self) -> NoReturn:
        """Print the pass/fail summary and exit with an appropriate status code."""
        print()
        print("=" * 60)
        print("TEST SUMMARY")
        print("=" * 60)
        print(f"Passed: {self.pass_count}")
        print(f"Failed: {self.fail_count}")
        print()

        if self.failures:
            print("FAILURES:")
            for failure in self.failures:
                print(f"  {failure}")
            print()

        if self.fail_count == 0:
            print("✓ All tests PASSED")
            sys.exit(0)
        else:
            print("✗ Some tests FAILED")
            sys.exit(1)
