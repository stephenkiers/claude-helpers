#!/usr/bin/env python3
"""`tests-command` checks the one command it saved (never the full check) and keeps the entry either way."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import fcntl  # noqa: F401
import io
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-testscheck-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, detach, repoconfig  # noqa: E402
from scripts.flow3.paths import repo_dir  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

MARKER = TMP / "full-check-ran"
HINT = ("The command has not been run yet. Try `%s doctor --checks` to validate it, "
        "then resume the flow." % cli.DRIVER)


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
    # A tracked file matching "*.sh", so a saved `*.sh` command really runs on the base (it is skipped when none matches).
    (clone / "t.sh").write_text("#!/bin/sh\n")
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
real_launch = detach.launch_detached
detach.launch_detached = lambda args, log: launched.append(list(args)) or 1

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
detach.launch_detached = real_launch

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

# Skip path: the base has only *.sh files, so *.rs matches nothing and the tests step must be skipped.
SKIP_MARK = TMP / "skip-command-ran"
SKIP_MARK.unlink(missing_ok=True)
SKIP_CMD = "touch %s {files}" % SKIP_MARK  # needs {files}: the config rejects a command without a placeholder
rc, out, err = call(["tests-command", "*.rs", SKIP_CMD, "--repo-root", str(proj)])
h.test_result("a pattern that matches no base file exits 0 and prints a 'skip tests' line",
              rc == 0 and any(line.startswith("skip tests") for line in out.splitlines()), out + err)
h.test_result("the skipped command was not run", not SKIP_MARK.exists(), out + err)
h.test_result("the skipped command stays saved", ("*.rs", SKIP_CMD) in repoconfig.load(proj).check_tests_by_pattern,
              str(repoconfig.load(proj).check_tests_by_pattern))
h.test_result("the full check did not run for the skip", not MARKER.exists())

# ---- T12 install step and error paths -----------------------------------------------------------------
INST_MARK = TMP / "install-ran"


def flow_yaml(install=None, base="main", timeout=None):
    lines = ['provider: "local"', 'base: "%s"' % base]
    if install is not None:
        lines.append('install: "%s"' % install)
    lines += ["check:", '  full: "touch %s"' % MARKER]
    if timeout is not None:
        lines.append("  timeout_secs: %d" % timeout)
    return "\n".join(lines) + "\n"


def add_spec(clone):
    # One base file that matches *.sh, so the tests step has a sample to run on.
    (clone / "spec.sh").write_text("#!/bin/sh\n")
    sh(["git", "add", "spec.sh"], clone)
    sh(["git", "commit", "-q", "-m", "spec"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)


def scenario(name, install=None, base="main", timeout=None, tests="true {files}"):
    clone = make_repo(name)
    add_spec(clone)
    (clone / ".claude" / "flow.yaml").write_text(flow_yaml(install, base, timeout))
    rc, out, err = call(["tests-command", "*.sh", tests, "--repo-root", str(clone)])
    return rc, out + err, clone


def line_index(text, prefix):
    return next((i for i, line in enumerate(text.splitlines()) if line.startswith(prefix)), None)


SAVED = (("*.sh", "true {files}"),)

rc, text, clone = scenario("inst-fail", install="false")
h.test_result("a failing install prints FAIL install, the tests step never runs, and the command stays saved",
              rc == 1 and line_index(text, "FAIL install") is not None
              and line_index(text, "ok   tests") is None and line_index(text, "FAIL tests") is None
              and repoconfig.load(clone).check_tests_by_pattern == SAVED, text)

INST_MARK.unlink(missing_ok=True)
rc, text, clone = scenario("inst-order", install="touch %s" % INST_MARK,
                           tests="test -f %s && true {files}" % INST_MARK)
i_inst, i_tests = line_index(text, "ok   install"), line_index(text, "ok   tests")
h.test_result("install runs before the tests command: both ok lines, install first, exit 0",
              rc == 0 and INST_MARK.exists() and i_inst is not None and i_tests is not None and i_inst < i_tests,
              text)

rc, text, clone = scenario("inst-nobase", base="no-such-branch")
h.test_result("a missing base branch prints FAIL base, exits 1, and keeps the command saved",
              rc == 1 and line_index(text, "FAIL base") is not None
              and repoconfig.load(clone).check_tests_by_pattern == SAVED, text)

rc, text, clone = scenario("inst-timeout", install="sleep 5", timeout=1)
h.test_result("an install that times out prints 'timed out' on its FAIL line and exits 1",
              rc == 1 and "FAIL install" in text and "timed out after 1s" in text, text)

real_check = repoconfig.check_tests_command


def boom(root, pattern):
    raise RuntimeError("boom")


repoconfig.check_tests_command = boom
try:
    clone = make_repo("inst-raise")
    rc, out, err = call(["tests-command", "*.sh", "true {files}", "--repo-root", str(clone)])
    text = out + err
finally:
    repoconfig.check_tests_command = real_check
h.test_result("a check that cannot run exits 1, says so, and keeps the command saved",
              rc == 1 and "could not run" in text and "boom" in text
              and repoconfig.load(clone).check_tests_by_pattern == SAVED, text)

h.summarize_and_exit()
