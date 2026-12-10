#!/usr/bin/env python3
"""`flow3 merged-elsewhere`: close a flow whose PR was merged outside flow3 (fake provider, no network)."""
import contextlib
import io
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-merged-elsewhere-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, fleet  # noqa: E402
from scripts.flow3.provider import ProviderError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowState, make_stop  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402

h = Harness("flow3 merged-elsewhere")
cli.LOCK_RETRY_SECS = 0


def make_flow(repo, issue=1, stage="merge_gate", status="merge_gate", pr=5, branch=None):
    flow = FlowDir.create(repo, issue, "Ticket %d" % issue, TMP / (repo + "-root"))
    stop = make_stop("human", "taken over by hand", stage, "resume") if status == "stopped" else None
    flow.set_flow_state(FlowState(stage=stage, status=status, stop=stop))
    flow.set("pr", pr)
    branch = "flow3/%d-gone" % issue if branch is None else branch
    flow.set("branch", branch)
    flow.set("worktree", str(TMP / "no-such-worktree" / repo) if branch else "")
    return flow


def run(argv, states=None, post_merge=()):
    """Run the command with a fake context. `states` maps PR number -> state, or an exception to raise."""
    states = {5: "merged"} if states is None else states

    def pr_state(number):
        value = states[number]
        if isinstance(value, Exception):
            raise value
        return value

    def build_ctx(flow):
        return SimpleNamespace(flow=flow, repo_root=Path(str(flow.get("repo_root"))),
                               provider=SimpleNamespace(pr_state=pr_state),
                               cfg=SimpleNamespace(post_merge=tuple(post_merge)))

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(["merged-elsewhere"] + argv, stages={}, build_ctx=build_ctx)
    return rc, out.getvalue(), err.getvalue()


def raw(flow):
    return (flow.path / "state.json").read_bytes()


def closed(flow):
    state = flow.flow_state()
    return state.status == "done" and state.stage == "done" and state.stop is None


# ---- T2: merged PR closes a flow at the gate ---------------------------------------------------
flow = make_flow("t2")
rc, out, err = run(["1", "--repo", "t2"])
record = flow.data("merged_elsewhere")
h.test_result("T2 exits 0 and the flow is done", rc == 0 and closed(flow), "%s %s" % (rc, out + err))
h.test_result("T2 records the PR, previous status and that flow3 did not check the work",
              record.get("pr") == 5 and record.get("recorded_pr") == 5
              and record.get("previous_status") == "merge_gate" and record.get("previous_stage") == "merge_gate"
              and record.get("checked_by_flow3") is False, str(record))
try:
    utc = datetime.fromisoformat(str(record.get("at"))).utcoffset() == timedelta(0)
except ValueError:
    utc = False
h.test_result("T2 records the time in UTC", utc, str(record))
events = [e for e in flow.events() if e.get("kind") == "merged_elsewhere"]
h.test_result("T2 writes one merged_elsewhere event",
              len(events) == 1 and events[0].get("pr") == 5 and events[0].get("recorded_pr") == 5
              and events[0].get("previous_status") == "merge_gate"
              and events[0].get("previous_stage") == "merge_gate", str(events))
h.test_result("T2 output names the PR and previous status, and says there is no undo",
              "PR #5" in out and "was merge_gate" in out and "there is no undo command" in out, out + err)
h.test_result("T2 does not claim a flow3 merge", flow.data("merge") == {}, str(flow.data("merge")))

# ---- T3: not known to be merged: left in place --------------------------------------------------
for repo, label, pr, states in (
        ("t3open", "an open PR", 5, {5: "open"}),
        ("t3closed", "a closed PR", 5, {5: "closed"}),
        ("t3error", "a provider error", 5, {5: ProviderError("provider is down")}),
        ("t3nopr", "no recorded PR and no --pr", None, {})):
    flow = make_flow(repo, pr=pr)
    before = raw(flow)
    rc, out, err = run(["1", "--repo", repo], states)
    text = out + err
    h.test_result("T3 %s exits 3 and changes nothing" % label, rc == 3 and raw(flow) == before,
                  "%s %s" % (rc, text))
    h.test_result("T3 %s says left in place and how to close it later" % label,
                  "left in place" in text and "scripts.flow3 merged-elsewhere 1 --repo %s" % repo in text, text)

# ---- T4: --pr, including a flow taken over early ------------------------------------------------
for stage in ("worktree", "plan"):
    repo = "t4" + stage
    flow = make_flow(repo, stage=stage, status="running", pr=None, branch="")
    rc, out, err = run(["1", "--repo", repo, "--pr", "7"], {7: "merged"})
    record = flow.data("merged_elsewhere")
    h.test_result("T4 a flow taken over at %s is closed with --pr" % stage,
                  rc == 0 and closed(flow) and record.get("pr") == 7 and "recorded_pr" in record
                  and record["recorded_pr"] is None, "%s %s %s" % (rc, record, out + err))

flow = make_flow("t4other", pr=5)
rc, out, err = run(["1", "--repo", "t4other", "--pr", "7"], {5: "open", 7: "merged"})
record = flow.data("merged_elsewhere")
h.test_result("T4 --pr wins over the recorded PR, and both are kept",
              rc == 0 and closed(flow) and record.get("pr") == 7 and record.get("recorded_pr") == 5,
              "%s %s %s" % (rc, record, out + err))

# ---- T5: a different branch ----------------------------------------------------------------------
flow = make_flow("t5", branch="flow3/1-mine")
before = raw(flow)
rc, out, err = run(["1", "--repo", "t5", "--branch", "flow3/1-other"])
h.test_result("T5 a different --branch exits 3 and changes nothing", rc == 3 and raw(flow) == before,
              "%s %s" % (rc, out + err))

# ---- T6: a driver holds the run lock ---------------------------------------------------------------
flow = make_flow("t6", status="running", stage="plan")
before = raw(flow)
with nonblocking_flock(flow.path / ".run.lock"):
    rc, out, err = run(["1", "--repo", "t6"])
text = (out + err).lower()
h.test_result("T6 a held run lock exits 3, says a driver is running, and changes nothing",
              rc == 3 and "driver" in text and "running" in text and raw(flow) == before,
              "%s %s" % (rc, text))

# ---- T7: the flow is only in another repo ------------------------------------------------------------
flow = make_flow("t7other", issue=42)
before = raw(flow)
empty = TMP / "t7empty"
subprocess.run(["git", "init", "-q", str(empty)], check=True)
rc, out, err = run(["42", "--repo-root", str(empty), "--quiet"])
h.test_result("T7 no flow in this repo: exit 0, silent, other repo untouched",
              rc == 0 and out == "" and err == "" and raw(flow) == before, "%s %s" % (rc, out + err))

# ---- T8: already done --------------------------------------------------------------------------------
flow = make_flow("t8", stage="done", status="done")
before = raw(flow)
rc, out, err = run(["1", "--repo", "t8", "--quiet"])
h.test_result("T8 a done flow: exit 0, silent, unchanged",
              rc == 0 and out == "" and err == "" and raw(flow) == before, "%s %s" % (rc, out + err))

flow = make_flow("t8twice")
rc1, out1, err1 = run(["1", "--repo", "t8twice"])
before, events_before = raw(flow), flow.events()
rc2, out2, err2 = run(["1", "--repo", "t8twice", "--quiet"])
h.test_result("T8 a second run after a close exits 0 and changes nothing",
              rc1 == 0 and closed(flow) and rc2 == 0 and out2 == "" and raw(flow) == before
              and flow.events() == events_before, "%s %s %s" % (rc1, rc2, out1 + err1 + out2 + err2))

# ---- T9: other statuses ------------------------------------------------------------------------------
for status in ("stopped", "waiting_human", "running"):
    repo = "t9" + status
    flow = make_flow(repo, stage="implement", status=status)
    rc, out, err = run(["1", "--repo", repo])
    record = flow.data("merged_elsewhere")
    h.test_result("T9 a %s flow is closed and its old status recorded" % status,
                  rc == 0 and closed(flow) and record.get("previous_status") == status
                  and record.get("previous_stage") == "implement", "%s %s %s" % (rc, record, out + err))

# ---- T10: post-merge commands are listed, not run ----------------------------------------------------
marks = [TMP / "ran-one", TMP / "ran-two"]
commands = ["touch %s" % m for m in marks]
flow = make_flow("t10")
rc, out, err = run(["1", "--repo", "t10"], post_merge=commands)
lines = out.splitlines()
h.test_result("T10 both post-merge commands are listed, indented, under the heading",
              rc == 0 and "Post-merge commands flow3 did not run:" in lines
              and [ln.strip() for ln in lines[lines.index("Post-merge commands flow3 did not run:") + 1:]] == commands
              and all(ln.startswith(" ") for ln in lines[-2:]), out + err)
h.test_result("T10 the commands are recorded and were not run",
              flow.data("merged_elsewhere").get("post_merge_not_run") == commands
              and not any(m.exists() for m in marks), str(flow.data("merged_elsewhere")))

flow = make_flow("t10none")
rc, out, err = run(["1", "--repo", "t10none"])
h.test_result("T10 with none configured it says so",
              rc == 0 and "No post-merge commands are configured." in out
              and flow.data("merged_elsewhere").get("post_merge_not_run") == [], out + err)

# ---- T11: the fleet moves on --------------------------------------------------------------------------
make_flow("t11", issue=1)
doc = {"id": "t11-fleet", "repo": "t11", "launched": {},
       "tickets": [{"issue": 1, "after": []}, {"issue": 2, "after": [1]}]}
rc, out, err = run(["1", "--repo", "t11"])
states = fleet.classify(doc)
h.test_result("T11 after the close, A is done and B is ready",
              rc == 0 and states == {1: "done", 2: "ready"}, "%s %s %s" % (rc, states, out + err))

h.summarize_and_exit()
