#!/usr/bin/env python3
"""`tests-command` checks the one command it saved (never the full check) and keeps the entry either way."""
import contextlib
import fcntl  # noqa: F401
import io
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="flow3-testscheck-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, fleet, repoconfig  # noqa: E402
from scripts.flow3.paths import repo_dir  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

MARKER = TMP / "full-check-ran"
HINT = ("The command has not been run yet. Try `flow3 doctor --checks` to validate it, "
        "then resume the flow.")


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
    (clone / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    cfg = clone / ".claude" / "flow.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text('provider: "local"\ncheck:\n  full: "touch %s"\n' % MARKER)
    return clone


def call(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


h = Harness("Flow v3 tests-command check")

proj = make_repo("proj")
REPO = repoconfig.repo_name(proj)
call(["doctor", "--repo-root", str(proj)])
h.test_result("setup: doctor passed without running the full check",
              repoconfig.doctor_passed(proj) and not MARKER.exists())

launched = []
real_launch = fleet.launch_detached
fleet.launch_detached = lambda args, log: launched.append(list(args)) or 1

# ---- T10 ---------------------------------------------------------------------------------------------
rc, out, err = call(["tests-command", "*.sh", "false {files}", "--repo-root", str(proj)])
h.test_result("a failing command stays saved, prints FAIL, says so, and exits 1",
              rc == 1 and repoconfig.load(proj).check_tests_by_pattern == (("*.sh", "false {files}"),)
              and any(line.startswith("FAIL") for line in out.splitlines())
              and "saved, but the check FAILED" in out + err, out + err)
h.test_result("the full check never ran for it", not MARKER.exists())

rc, out, err = call(["tests-command", "*.sh", "true {files}", "--repo-root", str(proj)])
h.test_result("a passing command exits 0 and says the check passed",
              rc == 0 and "passed" in out and "FAILED" not in out + err, out + err)
h.test_result("the full check did not run for the pass either", not MARKER.exists())

rc, out, err = call(["tests-command", "*.sh", "false {files}", "--repo-root", str(proj), "--no-check"])
h.test_result("--no-check exits 0 and ends with the existing hint",
              rc == 0 and out.rstrip("\n").splitlines()[-1] == HINT and "FAIL" not in out, out + err)
h.test_result("--no-check ran nothing", not MARKER.exists())
h.test_result("no flow was launched or driven", not launched and FlowDir.all(REPO) == [], str(launched))
fleet.launch_detached = real_launch

# ---- T11 ---------------------------------------------------------------------------------------------
doctor_json = repo_dir(REPO) / "doctor.json"
call(["tests-command", "*.sh", "true {files}", "--repo-root", str(proj), "--no-check"])
before_passed = repoconfig.doctor_passed(proj)
before_bytes = doctor_json.read_bytes() if doctor_json.exists() else None
report = repoconfig.check_tests_command(proj, "*.rs")
h.test_result("a pattern that is not in check.tests is not ok and is named",
              not report.ok and any("*.rs" in line for line in report.lines), str(report))
h.test_result("it does not write doctor.json",
              repoconfig.doctor_passed(proj) == before_passed
              and (doctor_json.read_bytes() if doctor_json.exists() else None) == before_bytes)
good = repoconfig.check_tests_command(proj, "*.sh")
h.test_result("a pattern that is there and passes is ok, and still leaves doctor.json alone",
              good.ok and (doctor_json.read_bytes() if doctor_json.exists() else None) == before_bytes
              and not MARKER.exists(), str(good))

h.summarize_and_exit()
