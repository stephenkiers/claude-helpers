#!/usr/bin/env python3
"""`flow3 doctor` warns, without failing, when check.tests is not set (#1164)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-doctor-tests-warn-")).resolve()
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import repoconfig  # noqa: E402

h = Harness("Flow v3 doctor warns when check.tests is not set")

BASE_CFG = 'provider: local\ncheck:\n  full: "true"\n'


def sh(args, cwd):
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def make_repo():
    """A bare origin plus a clone with one Python test file pushed to main."""
    origin = TMP / "origin.git"
    clone = TMP / "clone"
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / "tests").mkdir()
    (clone / "tests" / "test_a.py").write_text("x = 1\n")
    (clone / ".claude").mkdir()
    (clone / ".claude" / "flow.yaml").write_text(BASE_CFG)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    return clone


def doctor(repo, tests_yaml):
    (repo / ".claude" / "flow.yaml").write_text(BASE_CFG + tests_yaml)
    return repoconfig.doctor(repo)


def warnings(report):
    return [line for line in report.lines if line.startswith("WARN tests:")]


repo = make_repo()

unset = doctor(repo, "")
text = "\n".join(unset.lines)
# The command may be on the warning line itself or directly under it.
after = text[text.find("WARN tests:"):].split("\n")[:3] if warnings(unset) else []
h.test_result("doctor prints a WARN tests: line when check.tests is not set", len(warnings(unset)) == 1, text)
h.test_result("the warning gives the tests-command line for this repo",
              any(" tests-command " in line and "--repo-root" in line and str(repo) in line for line in after), text)
h.test_result("the warning does not fail the doctor", unset.ok, text)

for form, tests_yaml in (("one command", '  tests: "true {files}"\n'),
                         ("per-pattern mapping", '  tests:\n    "*.py": "true {files}"\n')):
    rep = doctor(repo, tests_yaml)
    h.test_result("no WARN tests: line when check.tests is %s, and the doctor passes" % form,
                  rep.ok and not warnings(rep), "\n".join(rep.lines))

h.summarize_and_exit()
