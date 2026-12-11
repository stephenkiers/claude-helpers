#!/usr/bin/env python3
"""Runs the shell that commands/cleanup.md steps 2.5 and 2.5b use to close a flow3 record."""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

h = Harness("cleanup flow3 shell")
TMP = Path(tempfile.mkdtemp(prefix="cleanup-flow3-shell-")).resolve()
DOC = (ROOT / "commands" / "cleanup.md").read_text(encoding="utf-8")
BLOCKS = re.findall(r"^```bash\n(.*?)^```", DOC, re.M | re.S)

# A stand-in helpers checkout whose flow3 only echoes its arguments.
HELPERS = TMP / "helpers"
(HELPERS / "scripts" / "flow3").mkdir(parents=True)
(HELPERS / "scripts" / "__init__.py").write_text("")
(HELPERS / "scripts" / "flow3" / "__init__.py").write_text("")
(HELPERS / "scripts" / "flow3" / "__main__.py").write_text("import sys\nprint('ARGS ' + ' '.join(sys.argv[1:]))\n")
(TMP / "home" / ".claude" / "scripts").mkdir(parents=True)
(TMP / "home" / ".claude" / "scripts" / "resolve-claude-helpers-dir.sh").write_text(
    "CLAUDE_HELPERS_DIR='%s'\n" % HELPERS)


def fill(script, issue="12", state="merged", pr="7"):
    for old, new in (("<ISSUE_NUM or empty>", issue),
                     ("<CURRENT_BRANCH printed by Step 1>", "my-branch"),
                     ("<MAIN_WORKTREE printed by Step 1>", "/tmp/main"),
                     ("<HEAD-SHA check state from step 2.5: merged, not_merged or unknown>", state),
                     ("<the number after 'Verified merged PR:' from step 2.5, or empty when it says none>", pr)):
        script = script.replace(old, new)
    return script


def sh(script, shell="bash"):
    done = subprocess.run([shell, "-c", script], capture_output=True, text=True, timeout=60,
                          env={"HOME": str(TMP / "home"), "PATH": "/usr/bin:/bin:/usr/local/bin"})
    return done.stdout + done.stderr


ZSH = next((p for p in ("/bin/zsh", "/usr/bin/zsh", "/usr/local/bin/zsh") if Path(p).exists()), None)


step25 = next(b for b in BLOCKS if "flow3_later()" in b)
head = step25.split('source "$HOME/.claude/scripts/resolve-claude-helpers-dir.sh"')[0]
head = "\n".join(ln for ln in head.splitlines() if "run-metrics.py" not in ln)
out = sh(fill(head) + "\nPR_SIGNAL_PR=7\nflow3_later\n")
h.test_result("step 2.5 sets ISSUE_NUM, so the later command is printed",
              "merged-elsewhere 12 --repo-root /tmp/main --branch my-branch --pr 7" in out, out)
h.test_result("with a PR number there is no add-a-PR note", "add: --pr" not in out, out)
out = sh(fill(head) + "\nPR_SIGNAL_PR=\nflow3_later\n")
h.test_result("without a PR number the output says to add one", "add: --pr" in out, out)

step25b = next(b for b in BLOCKS if "FLOW3_OUT=" in b)
out = sh(fill(step25b))
h.test_result("step 2.5b merged passes issue, branch and PR to merged-elsewhere",
              "ARGS merged-elsewhere 12 --repo-root /tmp/main --branch my-branch --pr=7 --quiet" in out, out)
out = sh(fill(step25b, state="unknown", pr=""))
h.test_result("step 2.5b without a merge never runs merged-elsewhere and says how to close later",
              "ARGS" not in out and "could not check the flow3 record" in out and "add: --pr" in out, out)
out = sh(fill(step25b, issue=""))
h.test_result("step 2.5b with no issue number does nothing", out == "", out)
# zsh does not word-split unquoted parameter expansions, so the PR flag must stay one word there too.
if ZSH:
    out = sh(fill(step25b), shell=ZSH)
    h.test_result("step 2.5b merged passes the PR flag as one word under zsh",
                  "ARGS merged-elsewhere 12 --repo-root /tmp/main --branch my-branch --pr=7 --quiet" in out, out)
    out = sh(fill(step25b, state="unknown", pr=""), shell=ZSH)
    h.test_result("step 2.5b without a PR number passes no PR flag under zsh",
                  "ARGS" not in out and "could not check the flow3 record" in out, out)
else:
    print("skip: zsh not installed; step 2.5b zsh checks not run")

h.summarize_and_exit()
