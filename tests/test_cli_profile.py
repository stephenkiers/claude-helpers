#!/usr/bin/env python3
"""CLI checks for `flow3 profile add`: --session or --date without --quote is refused, not dropped.

No network: HOME and FLOW3_CONFIG_HOME point into a temp directory.
"""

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

TMP = Path(temp_dir(prefix="flow3-cli-profile-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
os.environ["GIT_TERMINAL_PROMPT"] = "0"
for _who in ("AUTHOR", "COMMITTER"):
    os.environ["GIT_%s_NAME" % _who] = "Test"
    os.environ["GIT_%s_EMAIL" % _who] = "test@example.com"

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, profile  # noqa: E402

h = Harness("Flow v3 profile CLI")


def git(root, *args):
    return subprocess.run(["git", "-C", str(root)] + list(args), check=True,
                          capture_output=True, text=True).stdout.strip()


def configured_profile():
    base = TMP / "cli"
    home, config, root = base / "userhome", base / "config", base / "profile"
    for d in (home / ".claude", config, root):
        d.mkdir(parents=True, exist_ok=True)
    os.environ["HOME"] = str(home)
    os.environ["FLOW3_CONFIG_HOME"] = str(config)
    git(root, "init", "-q")
    profile.init_layout(root)
    git(root, "commit", "-q", "--allow-empty", "-m", "seed")
    profile.set_profile_path(root, home / ".claude" / "preferences.yaml")
    return root


def run_add(extra):
    argv = ["profile", "add", "--id", "P-cli", "--title", "T", "--statement", "S", "--spirit", "S",
            "--revisit-if", "R", "--key", "o.n"] + extra
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


def main():
    root = configured_profile()
    head = git(root, "rev-parse", "HEAD")
    rc, out, err = run_add(["--session", "sess-1"])
    h.test_result("--session without --quote exits 1", rc == 1, "rc=%r err=%r" % (rc, err))
    h.test_result("--session without --quote names --quote", "needs --quote" in err, repr(err))
    rc, out, err = run_add(["--date", "2026-01-02"])
    h.test_result("--date without --quote exits 1", rc == 1, "rc=%r err=%r" % (rc, err))
    h.test_result("refused adds write nothing", git(root, "rev-parse", "HEAD") == head)
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
