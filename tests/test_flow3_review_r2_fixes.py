#!/usr/bin/env python3
"""Review r2 fixes: a non-UTF-8 or non-object watch.json is moved aside and recovered (r2-1, r2-8), and a
skipped tests-command check says it was not run and what to do next (r2-5)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-r2fixes-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, repoconfig, watch  # noqa: E402
from scripts.flow3.paths import watch_file  # noqa: E402

h = Harness("Flow v3 review r2 fixes")
REPO = "r2repo"


def corrupt_asides():
    return sorted(watch_file().parent.glob("watch.json.corrupt.*"))


# ---- r2-1 and r2-8: an undecodable watch.json is moved aside, and later touches are kept ---------------
watch_file().parent.mkdir(parents=True, exist_ok=True)
RAW = b"\xff\xfe{\x00 not utf-8"
watch_file().write_bytes(RAW)
h.test_result("a non-UTF-8 watch.json reads as no entry", watch.read_entry(REPO, "one") is None)

err = io.StringIO()
with contextlib.redirect_stderr(err):
    watch.touch(REPO, "one", 1, "call", "plan", "running")
asides = corrupt_asides()
h.test_result("a non-UTF-8 watch.json is moved aside with its bytes kept",
              len(asides) == 1 and asides[0].read_bytes() == RAW, str(asides))
entry = watch.read_entry(REPO, "one")
h.test_result("the touch after a non-UTF-8 watch.json lands in a new watch.json",
              entry is not None and entry["kind"] == "call", str(entry))
h.test_result("the move-aside prints one stderr line saying so",
              "moved it to" in err.getvalue() and err.getvalue().count("\n") == 1, repr(err.getvalue()))

watch_file().write_bytes(b"[1, 2]")
with contextlib.redirect_stderr(io.StringIO()):
    watch.touch(REPO, "two", 2, "call", "plan", "running")
asides = corrupt_asides()
h.test_result("a valid JSON non-object watch.json is also moved aside and recovered",
              len(asides) == 2 and (watch.read_entry(REPO, "two") or {}).get("kind") == "call", str(asides))

with contextlib.redirect_stderr(io.StringIO()):
    watch.touch(REPO, "one", 1, "call", "plan", "running")  # the [1, 2] recovery started a new file
    watch.touch(REPO, "two", 2, "stage_start", "plan", "running")
h.test_result("a healthy watch.json is not moved aside again, and its entries are kept",
              len(corrupt_asides()) == 2
              and (watch.read_entry(REPO, "two") or {}).get("kind") == "stage_start"
              and (watch.read_entry(REPO, "one") or {}).get("kind") == "call",
              str(corrupt_asides()))


# ---- r2-5: a skipped tests-command check is not a pass and says what to do next ----------------------
def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_repo(name):
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    # Only a README: no *.rs file on the base, so a `*.rs` tests command is skipped.
    (clone / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    cfg = clone / ".claude" / "flow.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('provider: "local"\ncheck:\n  full: "true"\n')
    return clone


def call(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


proj = make_repo("proj")
SKIP_CMD = "touch %s {files}" % (TMP / "skip-ran")
call(["tests-command", "*.rs", SKIP_CMD, "--repo-root", str(proj), "--no-check"])

report = repoconfig.check_tests_command(proj, "*.rs")
skip_lines = [line for line in report.lines if line.startswith("skip tests")]
h.test_result("a skipped check is ok and marked skipped, with a skip line that says NOT run and Next:",
              report.ok and report.tests_skipped and len(skip_lines) == 1
              and "NOT run" in skip_lines[0] and "Next:" in skip_lines[0], str(report))
h.test_result("the skipped command was still not run", not (TMP / "skip-ran").exists())

rc, out, err = call(["tests-command", "*.rs", SKIP_CMD, "--repo-root", str(proj)])
h.test_result("tests-command on a skip never says the check passed", "passed" not in out + err
              and "ok   tests" not in out, out + err)
h.test_result("tests-command on a skip says the command was NOT run and what to do next",
              "NOT run" in out and "Next:" in out and "*.rs" in out, out + err)

h.summarize_and_exit()
