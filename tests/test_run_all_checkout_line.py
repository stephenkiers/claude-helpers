#!/usr/bin/env python3
"""tests/run_all.py says which checkout it ran in, without disturbing the parsers of its output.

Run with: python3 tests/test_run_all_checkout_line.py
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

# Ambient GIT_* variables (set inside git hooks) would point git away from the temp directories.
for _key in [k for k in os.environ if k.startswith("GIT_")]:
    del os.environ[_key]

import run_all  # noqa: E402
from _test_harness import Harness  # noqa: E402

from scripts.flow3 import checks, heal  # noqa: E402

_spec = importlib.util.spec_from_file_location("_heal_check", ROOT / "scripts" / "heal-check.py")
heal_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(heal_check)


def _git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
         "-c", "core.hooksPath=/dev/null", *args],
        cwd=str(cwd), check=True, capture_output=True, text=True,
    ).stdout.strip()


def _call_checkout_line(root):
    """(line, "") on success, (None, reason) if it is missing or raises."""
    try:
        return run_all.checkout_line(root), ""
    except Exception as exc:
        return None, "%s: %s" % (type(exc).__name__, exc)


def test_t5(h):
    with tempfile.TemporaryDirectory() as tmp:
        plain = Path(tmp).resolve() / "plain"
        plain.mkdir()
        expected = "Checkout: %s (HEAD unknown)" % plain

        line, why = _call_checkout_line(plain)
        h.test_result("T5: not a git repo gives HEAD unknown", line == expected, why or repr(line))

        no_git = Path(tmp) / "empty-bin"
        no_git.mkdir()
        old_path = os.environ.get("PATH")
        os.environ["PATH"] = str(no_git)
        try:
            line, why = _call_checkout_line(plain)
        finally:
            if old_path is None:
                del os.environ["PATH"]
            else:
                os.environ["PATH"] = old_path
        h.test_result("T5: git not on PATH gives HEAD unknown", line == expected, why or repr(line))

        repo = Path(tmp).resolve() / "repo"
        sub = repo / "sub"
        sub.mkdir(parents=True)
        _git(repo, "init", "-q")
        _git(repo, "commit", "-q", "--allow-empty", "-m", "first")
        full = _git(repo, "rev-parse", "HEAD")

        line, why = _call_checkout_line(sub)
        h.test_result("T5: real repo names the toplevel",
                      line is not None and line.startswith("Checkout: %s " % repo) and str(sub) not in line,
                      why or repr(line))
        h.test_result("T5: real repo gives a short sha",
                      line is not None and full[:7] in line and full not in line and "unknown" not in line,
                      why or repr(line))


def _captured_run():
    """Real output of a copy of run_all.py over one passing and one failing suite."""
    with tempfile.TemporaryDirectory() as tmp:
        tests = Path(tmp).resolve() / "tests"
        tests.mkdir()
        shutil.copy(str(ROOT / "tests" / "run_all.py"), str(tests / "run_all.py"))
        shutil.copy(str(ROOT / "tests" / "_tempdirs.py"), str(tests / "_tempdirs.py"))  # run_all imports it
        (tests / "test_bad.py").write_text("raise SystemExit(1)\n")
        (tests / "test_good.py").write_text("print('fine')\n")
        return subprocess.run(
            [sys.executable, str(tests / "run_all.py"), "--jobs", "1"],
            cwd=str(tests.parent), stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", errors="replace", timeout=120,
        ).stdout


def test_t6_t7(h):
    output = _captured_run()
    lines = output.splitlines()
    checkout = [i for i, line in enumerate(lines) if line.startswith("Checkout: ")]
    # Failure messages stay short: echoing the captured summary would confuse the outer run's parsers.
    seen = "Checkout lines at %r of %d lines" % (checkout, len(lines))

    parsed = heal_check._parse_run_all(lines)
    h.test_result("T6: heal-check parses counts and names with Checkout lines present",
                  bool(checkout) and parsed == (["test_bad.py"], {"run": 2, "failed": 1}),
                  "%s; parsed %r" % (seen, parsed))
    names = heal._failing_tests(output)
    h.test_result("T6: flow3 heal names only the failed suite",
                  bool(checkout) and names == ["test_bad.py"], "%s; names %r" % (seen, names))
    h.test_result("T6: no Checkout line matches checks.FAILED_TEST",
                  bool(checkout) and not any(checks.FAILED_TEST.search(lines[i]) for i in checkout), seen)

    first_block = next((i for i, line in enumerate(lines) if line.startswith("[1/2] ")), None)
    h.test_result("T7: Checkout line comes before the first suite block",
                  first_block is not None and any(i < first_block for i in checkout), seen)
    banner = next((i for i, line in enumerate(lines) if line == "AGGREGATE SUMMARY"), None)
    suites_run = next((i for i, line in enumerate(lines) if line.startswith("Suites run:")), None)
    h.test_result("T7: Checkout line repeats between the summary banner and Suites run",
                  banner is not None and suites_run is not None
                  and any(banner < i < suites_run for i in checkout), seen)


def main():
    h = Harness("RUN_ALL CHECKOUT LINE TEST SUITE")
    test_t5(h)
    test_t6_t7(h)
    h.test_result("T7: the worktree isolation suite is serial-only",
                  "test_run_all_worktree_isolation.py" in run_all.SERIAL_ONLY)
    print()
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
