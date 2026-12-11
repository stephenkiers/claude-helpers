#!/usr/bin/env python3
"""`flow3 doctor` explains which check limit is in force and where it came from (#605)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-doctor-limit-")).resolve()
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
os.environ.pop("CLAUDE_CHECK_MAX_CONCURRENT", None)
os.environ.pop("CLAUDE_CHECK_QUEUE_HELD", None)

from _test_harness import Harness  # noqa: E402

from scripts.workflow import check_queue as cq  # noqa: E402

h = Harness("Flow v3 doctor check limit")


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_repo(name, max_concurrent=None):
    """A bare origin plus a clone with main pushed and a local-provider flow.yaml. Returns the clone."""
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    cfg = clone / ".claude" / "flow.yaml"
    cfg.parent.mkdir(parents=True)
    text = 'provider: local\ncheck:\n  full: "true"\n'
    if max_concurrent is not None:
        text += "  max_concurrent: %d\n" % max_concurrent
    cfg.write_text(text)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    return clone


def write_repo_file(repo, value):
    path = cq.repo_limit_file(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"check": {"max_concurrent": value}}))
    return path


def doctor(repo):
    r = subprocess.run([sys.executable, "-m", "scripts.flow3", "doctor", "--repo-root", str(repo)], cwd=str(ROOT),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=300)
    return r.returncode, r.stdout, r.stderr


# flow.yaml 2, repo file 3: flow.yaml wins, and the note says so.
both = make_repo("both", max_concurrent=2)
path = write_repo_file(both, 3)
rc, out, err = doctor(both)
notes = [line for line in out.splitlines() if "flow.yaml wins" in line]
h.test_result("doctor passes with both a flow.yaml limit and a repo file", rc == 0, out + err)
h.test_result("doctor notes both limits, names the file and says flow.yaml wins",
              any("2" in line and "3" in line and str(path) in line for line in notes), out)

# repo file 0, flow.yaml 2: the file would turn queueing off, but flow.yaml wins so checks still queue.
zero = make_repo("zero", max_concurrent=2)
write_repo_file(zero, 0)
rc, out, err = doctor(zero)
h.test_result("with a repo file of 0 and flow.yaml 2, the note says checks still queue",
              rc == 0 and "still queue" in out, out + err)

# Neither set: the default.
plain = make_repo("plain")
rc, out, err = doctor(plain)
h.test_result("with neither set, doctor says the limit is 1 from the default",
              rc == 0 and "check limit is 1 (from default)" in out, out + err)

h.summarize_and_exit()
