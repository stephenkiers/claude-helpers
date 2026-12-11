#!/usr/bin/env python3
"""`flow3 merged-elsewhere` review fixes: hints, --pr validation, the flow moving mid-close, the fresh re-check."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-merged-elsewhere-review-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState  # noqa: E402

h = Harness("flow3 merged-elsewhere review fixes")
cli.LOCK_RETRY_SECS = 0


def make_flow(repo, issue=1, stage="merge_gate", status="merge_gate", pr=5, branch="flow3/1-a"):
    flow = FlowDir.create(repo, issue, "Ticket %d" % issue, TMP / (repo + "-root"))
    flow.set_flow_state(FlowState(stage=stage, status=status, stop=None))
    flow.set("pr", pr)
    flow.set("branch", branch)
    flow.set("worktree", str(TMP / "no-such-worktree" / repo) if branch else "")
    return flow


def run(argv, states=None, on_pr_state=None):
    """Run the command with a fake provider. `states` maps PR number -> state; `on_pr_state` runs first."""
    states = {5: "merged"} if states is None else states

    def pr_state(number):
        if on_pr_state is not None:
            on_pr_state()
        return states[number]

    def build_ctx(flow):
        return SimpleNamespace(flow=flow, repo_root=Path(str(flow.get("repo_root"))),
                               provider=SimpleNamespace(pr_state=pr_state),
                               cfg=SimpleNamespace(post_merge=()))

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(["merged-elsewhere"] + argv, stages={}, build_ctx=build_ctx)
    return rc, out.getvalue(), err.getvalue()


def raw(flow):
    return (flow.path / "state.json").read_bytes()


# ---- r0-3 / r3-1: a mismatch against a recorded PR prints no command that could skip the check ------
flow = make_flow("r3", branch="a")
before = raw(flow)
rc, out, err = run(["1", "--repo", "r3", "--branch", "b", "--pr", "7"])
h.test_result("r0-3 branch mismatch exits 3 and changes nothing", rc == 3 and raw(flow) == before,
              "%s %s" % (rc, out + err))
h.test_result("r3-1 no close command is printed", "merged-elsewhere" not in out, out + err)

# ---- r3-26: taken over before a PR was recorded, finished on the caller's own branch ----------------
flow = make_flow("r26", pr=None, branch="a")
before = raw(flow)
rc, out, err = run(["1", "--repo", "r26", "--branch", "b"], {})
h.test_result("r3-26 no PR given: left in place, and the hint keeps --branch",
              rc == 3 and raw(flow) == before and "merged-elsewhere 1 --repo r26 --branch b" in out, out + err)
rc, out, err = run(["1", "--repo", "r26", "--branch", "b", "--pr", "7"], {7: "open"})
h.test_result("r3-26 an unmerged PR does not close it", rc == 3 and raw(flow) == before, out + err)
rc, out, err = run(["1", "--repo", "r26", "--branch", "b", "--pr", "7"], {7: "merged"})
h.test_result("r3-26 a merged PR closes it", rc == 0 and flow.flow_state().status == "done", out + err)

# ---- r0-36: no PR known says to pass --pr, and the printed command carries no placeholder ----------
make_flow("r36", pr=None)
rc, out, err = run(["1", "--repo", "r36"], {})
h.test_result("r0-36 no PR known: exit 3, says to pass --pr, and the hint has no <N> placeholder",
              rc == 3 and "pass --pr" in out and "merged-elsewhere 1 --repo r36" in out and "<N>" not in out,
              "%s %s" % (rc, out + err))

# ---- r0-14: --pr 0 and negative numbers are refused by the parser -----------------------------------
flow = make_flow("r14", pr=5)
before = raw(flow)
rc, out, err = run(["1", "--repo", "r14", "--pr", "0"], {5: "merged"})
h.test_result("r0-14 --pr 0 is refused (argparse error, exit 1 as every CLI parse error) and changes nothing",
              rc == 1 and raw(flow) == before and "positive" in err, "%s %s" % (rc, out + err))
rc, out, err = run(["1", "--repo", "r14", "--pr", "-3"], {5: "merged"})
h.test_result("r0-14 a negative --pr is refused and changes nothing",
              rc == 1 and raw(flow) == before, "%s %s" % (rc, out + err))

# ---- r0-6 / r0-51 / r0-55 / r0-59: the flow moves away during the close --------------------------
flow = make_flow("r6")
real_lock = cli.nonblocking_flock


def vanish(path):
    shutil.rmtree(flow.path)
    raise FileNotFoundError("flow directory moved")


cli.nonblocking_flock = vanish
try:
    rc, out, err = run(["1", "--repo", "r6"])
finally:
    cli.nonblocking_flock = real_lock
h.test_result("r0-6 flow moved away during the close: exit 0 and the 'no flow' line is printed",
              rc == 0 and "no flow for #1 in r6; nothing to do" in out and err == "", "%s %s" % (rc, out + err))

# ---- r0-6 / r0-51: an unrelated missing file while the flow still exists is an error, not a close ---
flow = make_flow("r6b")


def unrelated(path):
    raise FileNotFoundError("some other file")


cli.nonblocking_flock = unrelated
try:
    rc, out, err = run(["1", "--repo", "r6b"])
finally:
    cli.nonblocking_flock = real_lock
h.test_result("r0-51 an unrelated FileNotFoundError with the flow in place exits 1 with one error line",
              rc == 1 and "merged-elsewhere failed" in err and not flow.data("merged_elsewhere"),
              "%s %s" % (rc, out + err))

# ---- r0-20: the branch recorded during the provider call is checked again under the lock -------------
flow = make_flow("r20", branch="")


def record_other_branch():
    flow.set("branch", "flow3/1-other")


rc, out, err = run(["1", "--repo", "r20", "--branch", "flow3/1-mine"], {5: "merged"}, record_other_branch)
h.test_result("r0-20 a branch recorded during the check is refused under the lock: exit 3, flow not closed",
              rc == 3 and not flow.data("merged_elsewhere") and flow.flow_state().status == "merge_gate",
              "%s %s" % (rc, out + err))

# ---- r1-3 / r1-13 / r1-17 / r1-21 / r1-25 / r1-32 / r1-35: a PR recorded during the check is named in the hint
flow = make_flow("r1pr", pr=5)


def record_new_pr():
    flow.set("pr", 6)


rc, out, err = run(["1", "--repo", "r1pr"], {5: "merged", 6: "open"}, record_new_pr)
h.test_result("r1-3 a PR recorded during the check: exit 3, flow status and stage unchanged, no merged_elsewhere",
              rc == 3 and flow.flow_state().status == "merge_gate" and flow.flow_state().stage == "merge_gate"
              and not flow.data("merged_elsewhere"), "%s %s" % (rc, out + err))
h.test_result("r1-3 the hint names the newly recorded PR (--pr 6) and not the old one (--pr 5)",
              "--pr 6" in out and "--pr 5" not in out, out + err)

cleanup_doc = (ROOT / "commands" / "cleanup.md").read_text(encoding="utf-8")
h.test_result("r2-7 step 2.5 prints the verified PR number ('Verified merged PR:') so step 2.5b can receive it",
              'echo "  Verified merged PR: ${PR_SIGNAL_PR:-none}"' in cleanup_doc, "")

h.summarize_and_exit()
