#!/usr/bin/env python3
"""
Tests for issue #955: search-claude.sh validates SEARCH_CLAUDE_LIMIT.

A valid limit matches ^[1-9][0-9]{0,8}$ (unset or empty means 10). Anything else
exits 1 with an error on stderr and nothing on stdout, before the usage check and
before the CLAUDE_PROJECTS_DIR check.

Run with: python3 tests/test_search_claude_955.py
"""

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from _tempdirs import temp_dir
from _test_harness import REPO_ROOT, Harness

SCRIPT = REPO_ROOT / "scripts" / "search-claude.sh"
MESSAGE = "SEARCH_CLAUDE_LIMIT must be a positive integer"

h = Harness("SEARCH-CLAUDE LIMIT VALIDATION TEST SUITE (#955)")
t = h.test_result

ROOT = Path(temp_dir(prefix="sc955-"))
atexit.register(lambda: shutil.rmtree(ROOT, ignore_errors=True))


def new_dir(name):
    return Path(tempfile.mkdtemp(prefix=f"{name}-", dir=ROOT))


def transcript(directory, text, when=None):
    """Write a one-record transcript; return its path."""
    directory.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(when or time.time()))
    record = {"type": "user", "message": {"content": text}, "timestamp": stamp}
    path = directory / f"{uuid.uuid4()}.jsonl"
    path.write_text(json.dumps(record, separators=(",", ":")) + "\n", encoding="utf-8")
    if when:
        os.utime(path, (when, when))
    return path


def run(args, projects, limit=None):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("SEARCH_CLAUDE_") and k not in ("CLAUDE_CODE_SESSION_ID", "BASH_ENV")}
    env["ZDOTDIR"] = str(ROOT)
    env["CLAUDE_PROJECTS_DIR"] = str(projects)
    if limit is not None:
        env["SEARCH_CLAUDE_LIMIT"] = limit
    return subprocess.run(["/bin/bash", str(SCRIPT), *args], env=env, capture_output=True,
                          text=True, errors="replace", timeout=60, stdin=subprocess.DEVNULL)


def describe(result):
    return f"exit={result.returncode}, stdout={result.stdout[:300]!r}, stderr={result.stderr[:300]!r}"


def records(result):
    return [ln for ln in result.stdout.splitlines() if ln]


def rejected(label, result, value):
    t(f"{label}: exit code is 1", result.returncode == 1, describe(result))
    t(f"{label}: stdout is empty", result.stdout == "", describe(result))
    t(f"{label}: names the variable", MESSAGE in result.stderr, describe(result))
    t(f"{label}: echoes the raw value", f"(got '{value}')" in result.stderr, describe(result))


def test_t1_bad_values():
    projects = new_dir("t1")
    for i in range(5):
        transcript(projects / f"s{i}", "needle recent")
    for value in ["abc", "0", "-1", "1.5", "5x", " 10", "010",
                  "99999999999999999999", "1000000000"]:
        rejected(f"T1 {value!r}", run(["needle"], projects, value), value)


def test_t2_bad_value_before_dir_checks():
    empty = new_dir("t2-empty")
    rejected("T2 no .jsonl files", run(["needle"], empty, "abc"), "abc")

    missing = ROOT / "does-not-exist"
    rejected("T2 missing projects dir", run(["needle"], missing, "abc"), "abc")

    old_dir = new_dir("t2-old")
    transcript(old_dir, "needle old", when=time.time() - 100 * 86400)
    rejected("T2 only old transcripts", run(["needle", "--days", "1"], old_dir, "abc"), "abc")


def test_t3_bad_value_before_usage():
    projects = new_dir("t3")
    result = run([], projects, "abc")
    t("T3: exit code is 1", result.returncode == 1, describe(result))
    t("T3: limit error shown, not only usage", MESSAGE in result.stderr, describe(result))


def test_t4_valid_values():
    projects = new_dir("t4")
    for i in range(15):
        transcript(projects / f"s{i}", f"needle number {i}")

    def check(label, limit, expected):
        result = run(["needle"], projects, limit)
        t(f"T4 {label}: exit code is 0", result.returncode == 0, describe(result))
        t(f"T4 {label}: prints {expected} records", len(records(result)) == expected,
          describe(result))
        t(f"T4 {label}: no limit error", "SEARCH_CLAUDE_LIMIT" not in result.stderr,
          describe(result))

    check("unset", None, 10)
    check("empty", "", 10)
    check("3", "3", 3)
    check("999999999", "999999999", 15)


for test in (test_t1_bad_values, test_t2_bad_value_before_dir_checks,
             test_t3_bad_value_before_usage, test_t4_valid_values):
    try:
        test()
    except Exception as exc:  # one broken test must not hide the others
        t(test.__name__, False, f"{type(exc).__name__}: {exc}")

h.summarize_and_exit()
