#!/usr/bin/env python3
"""`flow3 recheck` (#1398): a stopped flow's fast check runs again with no model call, and its result lands on the
stop's card until a later stop replaces it. The flow is never resumed and its stop is unchanged."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-recheck-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import checks, cli, hold, inbox, recheck, repoconfig  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import CheckRun, FlowState, make_stop  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402

h = Harness("flow3 recheck")


def sh(args, cwd):
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


PROJECT = TMP / "project"
PROJECT.mkdir()
sh(["git", "init", "-q", "-b", "main"], PROJECT)
sh(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty",
    "-m", "init"], PROJECT)
WORKTREE = TMP / "worktree"
WORKTREE.mkdir()

CFG = SimpleNamespace(check_fast="just check-fast", check_timeout_secs=120)


def load_config(_root):
    return CFG


class FakeRunner:
    """Stands in for checks.run: records each call and writes `output` where the real run would."""

    def __init__(self, ok, output, timed_out=False):
        self.ok, self.output, self.timed_out, self.calls = ok, output, timed_out, []

    def __call__(self, command, cwd, mode, timeout_secs, out_path, **kw):
        self.calls.append({"command": command, "cwd": cwd, "mode": mode, "timeout": timeout_secs, **kw})
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_text(self.output, encoding="utf-8")
        return CheckRun(ok=self.ok, command=command, mode=mode, exit_code=0 if self.ok else 1,
                        timed_out=self.timed_out, duration_secs=1.25, tree="t" * 40, output_path=str(out_path),
                        trimmed="")


def stopped_flow(repo, issue=1, status="stopped", worktree=WORKTREE):
    flow = FlowDir.create(repo, issue, "Ticket %d" % issue, PROJECT)
    stop = make_stop("check", "check failed", "implement", "resume")
    flow.set_flow_state(FlowState(stage="implement", status=status, stop=stop if status == "stopped" else None))
    flow.set("worktree", str(worktree))
    flow.event("stop", cls="check", reason="check failed", stage="implement")
    return flow


def state_of(flow):
    st = flow.flow_state()
    return st.status, (st.stop.cls if st.stop else None)


# ---- first_errors --------------------------------------------------------------------------------
out = "\n".join(["collecting", "\x1b[31mFAIL test_widget\x1b[0m", "ok line", "error: name not found",
                 "Suites failed: 0 failed", "", "done"])
h.test_result("first_errors picks failure lines, strips colour and skips a '0 failed' summary",
              recheck.first_errors(out) == ["FAIL test_widget", "error: name not found"],
              repr(recheck.first_errors(out)))
h.test_result("first_errors falls back to the last lines when none reports a failure",
              recheck.first_errors("a\nb\n\nc", limit=2) == ["b", "c"])
long_line = "error " + "x" * 400
cut = recheck.first_errors(long_line)[0]
h.test_result("first_errors cuts a long line", len(cut) == recheck.LINE_CHARS and cut.endswith("…"))

# ---- a failing recheck is recorded, with no model call and no resume -----------------------------
flow = stopped_flow("failing")
before = state_of(flow)
runner = FakeRunner(False, "building\nFAIL test_widget\nerror: boom\n")
rec = recheck.run(flow, load_config=load_config, runner=runner)
call = runner.calls[0] if runner.calls else {}
h.test_result("recheck runs the repo's fast check in the flow's worktree, queued as a fast check",
              len(runner.calls) == 1 and call["command"] == "just check-fast" and call["cwd"] == WORKTREE
              and call["mode"] == "fast" and call["timeout"] == 120 and call.get("flow") is flow, repr(call))
h.test_result("the result is recorded with its tree and first errors",
              rec["ok"] is False and rec["tree"] == "t" * 40 and rec["first_errors"] == ["FAIL test_widget", "error: boom"]
              and flow.data("recheck") == rec, repr(rec))
h.test_result("the flow is not resumed and its stop is unchanged", state_of(flow) == before == ("stopped", "check"),
              repr(state_of(flow)))
kinds = [e.get("kind") for e in flow.events()]
h.test_result("a recheck event is logged, and no model call or resume event",
              "recheck" in kinds and not {"model-call", "agent-call", "resume", "resumed"} & set(kinds), repr(kinds))
h.test_result("describe says still failing, lists the errors and says the flow was not resumed",
              "Recheck: still failing." in recheck.describe(rec) and "error: boom" in recheck.describe(rec)
              and "not resumed" in recheck.describe(rec))

# ---- the inbox shows it on this stop, and drops it after a new stop -----------------------------
items = [s for s in inbox.collect("failing")["stops"] if s["issue"] == 1]
view = items[0].get("recheck") if items else None
h.test_result("the stop's card carries the recheck and the flow folder",
              bool(view) and view["summary"] == recheck.FAILS and view["first_errors"] == ["FAIL test_widget", "error: boom"]
              and items[0].get("flow_dir") == str(flow.path), repr(items))
flow.event("stop", cls="check", reason="check failed again", stage="implement")
items = [s for s in inbox.collect("failing")["stops"] if s["issue"] == 1]
h.test_result("a later stop makes the old recheck stale", bool(items) and items[0].get("recheck") is None, repr(items))

# ---- a passing recheck --------------------------------------------------------------------------
flow = stopped_flow("passing")
rec = recheck.run(flow, load_config=load_config, runner=FakeRunner(True, "all good\n"))
h.test_result("a pass says ready to resume and keeps no errors",
              rec["ok"] and rec["first_errors"] == [] and recheck.summary(rec) == recheck.PASSES)
h.test_result("a timeout says so", recheck.summary({"ok": False, "timed_out": True}).endswith("(the check timed out)"))

h.test_result("no running mark is left, and the card shows none",
              not recheck.running_marked(flow) and "recheck_running" not in [
                  s for s in inbox.collect("passing")["stops"]][0])


class Probe(FakeRunner):
    """Reads the card while the check runs."""

    def __call__(self, command, cwd, mode, timeout_secs, out_path, **kw):
        self.seen = inbox.collect("midrun")["stops"][0].get("recheck_running")
        self.resume = cli_refusal(["resume", "midrun", "1", "--check-only"])
        return super().__call__(command, cwd, mode, timeout_secs, out_path, **kw)


def cli_refusal(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            rc = cli.main(argv, stages={})
        except SystemExit as exc:
            rc = int(exc.code or 0)
    return rc, out.getvalue()


stopped_flow("midrun")
probe = Probe(True, "")
orig_load, repoconfig.load = repoconfig.load, load_config
try:
    recheck.run(FlowDir.find("midrun", 1), load_config=load_config, runner=probe)
finally:
    repoconfig.load = orig_load
h.test_result("while a recheck runs the card says so and a resume is refused as busy",
              probe.seen is True and probe.resume[0] != 0 and "already running" in probe.resume[1],
              "%r %r" % (probe.seen, probe.resume))

# a pass stops saying "ready to resume" once the worktree changes
TREE = TMP / "gitworktree"
sh(["git", "clone", "-q", str(PROJECT), str(TREE)], TMP)
flow = stopped_flow("moved", worktree=TREE)
recheck.run(flow, load_config=load_config, runner=FakeRunner(True, ""))
stop_at = str(flow.data("recheck").get("stop_at"))
fresh = recheck.current(flow, stop_at) or {}
(TREE / "new.txt").write_text("x", encoding="utf-8")
moved = recheck.current(flow, stop_at) or {}
h.test_result("a pass is marked changed once the worktree differs, and not before",
              bool(fresh) and not fresh.get("changed") and recheck.summary(fresh) == recheck.PASSES
              and moved.get("changed") is True and recheck.summary(moved) == recheck.CHANGED, "%r %r" % (fresh, moved))

# ---- refusals -----------------------------------------------------------------------------------
def refused(fn):
    try:
        fn()
    except recheck.RecheckRefused as exc:
        return str(exc)
    return None


running = stopped_flow("running", status="running")
spy = FakeRunner(True, "")
msg = refused(lambda: recheck.run(running, load_config=load_config, runner=spy))
h.test_result("a flow that is not stopped is refused and nothing runs",
              msg is not None and "only a stopped flow" in msg and spy.calls == [], repr(msg))
gone = stopped_flow("gone", worktree=TMP / "no-such-worktree")
msg = refused(lambda: recheck.run(gone, load_config=load_config, runner=spy))
h.test_result("a flow whose worktree is gone is refused", msg is not None and "no worktree" in msg, repr(msg))

busy = stopped_flow("busy")
try:
    with nonblocking_flock(busy.path / ".run.lock"):
        recheck.run(busy, load_config=load_config, runner=spy)
    busy_raised = False
except recheck.RecheckBusy:
    busy_raised = True
h.test_result("a held run lock means busy, and nothing runs", busy_raised and spy.calls == [])


# ---- the CLI -----------------------------------------------------------------------------------
def cli_run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cli.main(argv, stages={})
        except SystemExit as exc:
            rc = int(exc.code or 0)
    return rc, out.getvalue() + err.getvalue()


flow = stopped_flow("clirepo")
orig_load, orig_run = repoconfig.load, checks.run
cli_runner = FakeRunner(False, "error: still broken\n")
repoconfig.load, checks.run = load_config, cli_runner
try:
    rc, text = cli_run(["recheck", "1", "--repo", "clirepo"])
finally:
    repoconfig.load, checks.run = orig_load, orig_run
h.test_result("flow3 recheck prints the verdict and first errors", rc == 0 and "still failing" in text
              and "error: still broken" in text and len(cli_runner.calls) == 1, text)

hold.place("clirepo", "ticket", 1, "testing")
cli_runner = FakeRunner(True, "")
repoconfig.load, checks.run = load_config, cli_runner
try:
    rc, text = cli_run(["recheck", "1", "--repo", "clirepo"])
finally:
    repoconfig.load, checks.run = orig_load, orig_run
h.test_result("a held ticket is refused, as resume is, and nothing runs",
              rc == 1 and "held" in text and cli_runner.calls == [], text)

stopped_flow("clirunning", status="running")
rc, text = cli_run(["recheck", "1", "--repo", "clirunning"])
h.test_result("the CLI refuses a flow that is not stopped in one line", rc == 1 and "only a stopped flow" in text, text)

h.summarize_and_exit()
