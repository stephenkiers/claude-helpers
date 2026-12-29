#!/usr/bin/env python3
"""
Tests for scripts/flow3/mergegate.py (PLAN.md section 7.8): the screen and the merge stage, on the
local provider with a temp bare origin. No network.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-mgtest-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import config, context, gitops, heal, mergegate, runner  # noqa: E402
from scripts.flow3 import finding_summary  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402
from scripts.workflow.fsutil import nonblocking_flock  # noqa: E402
from scripts.workflow.merge_line import state_dir_for  # noqa: E402
from scripts.workflow import merge as merge_mod  # noqa: E402
from scripts.workflow import merge_line  # noqa: E402
from scripts.workflow.merge_line import DuplicateTicket  # noqa: E402

h = Harness("flow3 mergegate")
_REAL_SLEEPS = (heal._sleep, runner._sleep, mergegate._sleep)  # restored before the summary
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
mergegate._sleep = lambda s: None  # type: ignore[assignment]


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


CHECK_PY = '''
import sys
d, mode = sys.argv[1], sys.argv[2]
open(d + "/runs", "a").write(mode + "\\n")
'''


class Box:
    def __init__(self, name: str, merge_yaml: Optional[List[str]] = None) -> None:
        self.name = name
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        yml = ["provider: local", "check:",
               "  fast: 'python3 %s/check.py %s fast'" % (self.ctl, self.ctl),
               "  full: 'python3 %s/check.py %s full'" % (self.ctl, self.ctl)]
        if merge_yaml:
            yml += ["merge:"] + ["  " + ln for ln in merge_yaml]
        self.origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        fresh_repo(TMP, self.origin, self.clone, {".claude/flow.yaml": "\n".join(yml) + "\n", "README.md": "hi\n"},
                   set_head=True)  # flow.yaml embeds this case's ctl path
        # The merge gate reads the issue again for its checklist, so the issue has to exist.
        (self.origin / "flow3" / "issues").mkdir(parents=True, exist_ok=True)
        (self.origin / "flow3" / "issues" / "1.md").write_text("# Add feature X\n\nbody\n")
        self.flow = FlowDir.create(name, 1, "Add feature X", self.clone)
        self.branch = "flow3/1-add-feature-x"
        self.wt = TMP / (name + "-wt")
        gitops.create_worktree(self.clone, self.wt, self.branch, "origin/main")
        self.flow.set("worktree", str(self.wt))
        self.flow.set("branch", self.branch)
        self.flow.set("base", "main")
        (self.wt / "x.txt").write_text("x\n")
        gitops.commit_all(self.wt, "Issue #1: Add feature X")
        gitops.push(self.wt, self.branch)
        self.ctx = context.build(self.flow)
        pr = self.ctx.provider.open_pr(self.branch, "main", "Add feature X", "body\n\nCloses #1")
        self.flow.set("pr", pr.number)
        self.flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": "Add feature X",
                                    "head": gitops.head_sha(self.wt)})
        self.other = TMP / (name + "-other")
        self.moves = 0

    def move_base(self) -> None:
        """Someone else lands a commit on origin/main."""
        if self.moves == 0:
            sh(["git", "clone", "-q", str(self.origin), str(self.other)], TMP)
            for k, v in (("user.name", "t"), ("user.email", "t@example.invalid")):
                sh(["git", "config", k, v], self.other)
        self.moves += 1
        sh(["git", "fetch", "-q", "origin"], self.other)
        sh(["git", "checkout", "-q", "-B", "main", "origin/main"], self.other)
        (self.other / ("moved%d.txt" % self.moves)).write_text("m\n")
        sh(["git", "add", "-A"], self.other)
        sh(["git", "commit", "-q", "-m", "base %d" % self.moves], self.other)
        sh(["git", "push", "-q", "origin", "main"], self.other)

    def runs(self, mode: str) -> int:
        p = self.ctl / "runs"
        return p.read_text().split().count(mode) if p.exists() else 0

    def main_files(self) -> List[str]:
        return sh(["git", "ls-tree", "-r", "--name-only", "main"], self.origin).split()

    def journal(self) -> str:
        p = self.flow.path / "journal.md"
        return p.read_text() if p.exists() else ""


def ticket_files(repo: Path) -> List[Path]:
    """The merge-line ticket files for this repo (<git-common-dir>/merge-queue/tickets/)."""
    d = state_dir_for(repo) / "tickets"
    return sorted(d.iterdir()) if d.exists() else []


def stops(fn: Any) -> Optional[FlowStop]:
    try:
        fn()
    except FlowStop as exc:
        return exc
    return None


# -- 1. screen: every section from seeded records, and rendering with nothing recorded
b = Box("g1")
b.flow.set_data("plan", {"plan": {"goal": "g", "units": [{"id": "u1", "title": "Write the X module"}]}})
b.flow.set_data("review", {"rounds": [{"findings": [{"id": "F1", "title": "Null deref"},
                                                    {"id": "F2", "title": "Slow loop"}],
                                       "triage": {"doing_it": [{"finding_id": "F1"}],
                                                  "deferred": [{"finding_id": "F2", "reason": "not this ticket"}]},
                                       "measurements": [{"finding_id": "F2", "command": "bench.sh", "ran": False}]}]})
b.flow.set_data("fix", {"rounds": [{"fixed": ["F1"], "open": []}]})
b.flow.set_data("implement", {"test_edits": [{"file": "tests/a.py", "verdict": "tightened",
                                              "reason": "stricter assert", "applied": True}]})
b.flow.event("check", mode="full", ok=True, tree=gitops.tree_id(b.wt))
(b.flow.path / "decisions").mkdir(parents=True, exist_ok=True)
(b.flow.path / "decisions" / "q1.json").write_text(json.dumps({
    "question_id": "q1", "card": {"decision": "Use retries?"},
    "answer": {"source": "principle", "principle_id": "P3", "text": "yes", "reason": "cheap"}}))
text = mergegate.screen(b.ctx)
for needle, label in [("local://g1-origin/pr/1", "PR url"), ("Write the X module", "unit title"),
                      ("x.txt", "diff stat"), ("full check passed", "check line"),
                      ("F1 (Null deref)", "fixed finding with title"), ("not this ticket", "deferred reason"),
                      ("bench.sh", "measurement not run"), ("tests/a.py", "test edit"),
                      ("merge  |  send back with notes  |  stop", "the three choices"),
                      ("Cost:", "cost line")]:
    h.test_result("screen shows " + label, needle in text, needle)
h.test_result("screen shows the principle decision and how to overrule it",
              "P3" in text and "Use retries?" in text and "overrule" in text)

b = Box("g1s")  # #1117: items whose scope the driver inferred are listed at the gate with what became of them
b.flow.set_data("review", {"rounds": [{
    "findings": [{"id": "r0-1", "title": "Tidy loop", "file": "src/a.py"},
                 {"id": "r0-2", "title": "Old helper", "file": "lib/b.py"},
                 {"id": "r0-3", "title": "Stated scope", "file": "src/a.py"}],
    "triage": {"doing_it": [{"finding_id": "r0-1", "scope": "own_change", "scope_inferred": True},
                            {"finding_id": "r0-3", "scope": "own_change"}],
               "deferred": [{"finding_id": "r0-2", "reason": "R", "scope": "beyond", "scope_inferred": True}]},
    "filed": {"r0-2": {"issue": 77}}}]})
b.flow.set_data("fix", {"rounds": [{"fixed": ["r0-1"], "open": []}]})
si = mergegate.screen(b.ctx)
part = si.split("Scope inferred by the driver (2)")[-1].split("\n\n")[0] if "Scope inferred by the driver (2)" in si else ""
h.test_result("gate: a section lists each item whose scope the driver inferred, with its files and outcome",
              "r0-1 (Tidy loop): inferred own_change from the files it names (src/a.py); fixed" in part
              and "r0-2 (Old helper): inferred beyond from the files it names (lib/b.py); filed as #77" in part
              and "r0-3" not in part, si)
h.test_result("gate: no scope-inferred section when nothing was inferred",
              "Scope inferred" not in mergegate.screen(Box("g1t").ctx))

b = Box("g1b")
b.flow.set_data("review", {"rounds": [
    {"findings": [{"id": "F1", "title": "Null deref", "bucket": "doing_it"}]},
    {"last_round": True, "answers": {"L2": {"option_id": "fix", "source": "human", "text": "fix it"}},
     "findings": [{"id": "L1", "title": "Late one", "bucket": "doing_it"},
                  {"id": "L2", "title": "Asked one", "bucket": "doing_it"},
                  {"id": "L3", "title": "Put off", "bucket": "deferred"}]}]})
b.flow.set_data("fix", {"rounds": [{"fixed": ["F1"], "open": ["L1"]}]})
late = mergegate.screen(b.ctx)
h.test_result("gate: unfixed findings are listed open, a human `fix` answer is marked, no round-cap sentence",
              "Open (2), not fixed" in late and "Fixed: F1" in late and "L3 (Put off)" not in late.split("Deferred")[0]
              and "L2 (Asked one): YOU ANSWERED `fix`" in late and "last review round" not in late
              and "no fix was run" not in late and "- F1" not in late, late)
b = Box("g1d")  # #1053: a keeper carries the duplicates merged into it; they are never listed on their own
b.flow.set_data("review", {"rounds": [{"findings": [
    {"id": "r0-1", "title": "Null deref", "bucket": "doing_it", "merged": ["r0-3", "r0-5"]},
    {"id": "r0-2", "title": "Slow loop", "bucket": "doing_it"},
    {"id": "r0-4", "title": "Bad name", "bucket": "doing_it", "merged": ["r0-6"]}]}]})
b.flow.set_data("fix", {"rounds": [{"fixed": ["r0-4"], "open": ["r0-1", "r0-3"]}]})
dd = mergegate.screen(b.ctx)
h.test_result("gate: open count is distinct items and a keeper shows its merged ids once",
              "Open (2), not fixed" in dd and dd.count("(also r0-3, r0-5)") == 1
              and "Fixed: r0-4 (Bad name) (also r0-6)" in dd
              and "- r0-3" not in dd and "- r0-5" not in dd and "- r0-6" not in dd, dd)
b = Box("g1n")  # #1117: a fix that did not land is raised again as a later finding; only that one is listed
b.flow.set_data("review", {"rounds": [
    {"findings": [{"id": "r0-1", "title": "Leak", "bucket": "doing_it"}]},
    {"findings": [{"id": "r1-1", "title": "Not fixed yet: Leak", "bucket": "doing_it", "repeat_of": "r0-1",
                   "source": "not_landed"}]}]})
b.flow.set_data("fix", {"rounds": [{"fixed": [], "open": ["r0-1"]}, {"fixed": ["r1-1"], "open": []}]})
nl = mergegate.screen(b.ctx)
h.test_result("gate: a not-landed original fixed through its carrier is not listed open",
              "Open: none" in nl and "- r0-1" not in nl, nl)
b = Box("g1g")  # a regression the last fix check found is listed open by its id, with where it is
b.flow.set_data("review", {"rounds": [{"last_round": True,
                                       "findings": [{"id": "r1-1", "title": "Leak", "bucket": "doing_it"}]}]})
b.flow.set_data("fix", {"rounds": [{"fixed": ["r1-1"], "open": [], "regressions": [
    {"id": "g1-1", "title": "Caller now passes None", "severity": "high", "file": "src/a.py"}]}]})
gr = mergegate.screen(b.ctx)
h.test_result("gate: a regression the last fix check found is listed open by id, title and file",
              "Open (1), not fixed" in gr and "- g1-1 (Caller now passes None)" in gr
              and "fix introduced" in gr and "src/a.py" in gr, gr)
b2 = Box("g1r")  # #1117 F2: a send-back fix round records no regressions; the earlier one's stay open until fixed
b2.flow.set_data("review", {"rounds": [{"findings": [{"id": "r1-1", "title": "Leak", "bucket": "doing_it"}]}]})
reg = {"id": "g1-1", "title": "Caller now passes None", "severity": "high", "file": "src/a.py"}
b2.flow.set_data("fix", {"rounds": [{"fixed": ["r1-1"], "open": [], "regressions": [reg]},
                                    {"fixed": [], "open": [], "regressions": []}]})
sb = mergegate.screen(b2.ctx)
h.test_result("gate: a regression an earlier fix check found stays open after a send-back fix round",
              "Open (1), not fixed" in sb and "- g1-1 (Caller now passes None)" in sb and "fix round 0" in sb, sb)
b2.flow.set_data("fix", {"rounds": [{"fixed": ["r1-1"], "open": [], "regressions": [reg]},
                                    {"fixed": ["g1-1"], "open": [], "regressions": []}]})
sf = mergegate.screen(b2.ctx)
h.test_result("gate: a regression a later fix round fixed is not open", "Open: none" in sf and "- g1-1" not in sf, sf)
b2 = Box("g1o")  # #1117 F3: the round after a not-landed fix has no doing_it (its carrier was refuted)
b2.flow.set_data("review", {"rounds": [
    {"findings": [{"id": "r0-1", "title": "Leak", "bucket": "doing_it"}]},
    {"findings": [{"id": "r1-1", "title": "Not fixed yet: Leak", "status": "refuted", "repeat_of": "r0-1",
                   "source": "not_landed"}]}]})
b2.flow.set_data("fix", {"rounds": [{"fixed": [], "open": ["r0-1"], "not_landed": ["r0-1"]}]})
cr = mergegate.screen(b2.ctx)
h.test_result("gate: a carried original is not listed again through the last fix round's open list",
              "Open: none" in cr and "- r0-1" not in cr, cr)
h.test_result("gate: an open finding the last fix round recorded says why",
              "L1 (Late one): " + finding_summary.open_reason("L1", {"open": ["L1"]}) in late, late)
for fid, rnd, want in [("L1", {"open": ["L1"]}, True), ("L1", {"open": ["L2"]}, False), ("L1", {}, False),
                       ("L1", {"open": None}, False), ("7", {"open": [7]}, True)]:
    h.test_result("open_reason(%r, %r) %s" % (fid, rnd, "gives a reason" if want else "is empty"),
                  bool(finding_summary.open_reason(fid, rnd)) == want, finding_summary.open_reason(fid, rnd))

bare = mergegate.screen(b.ctx)
h.test_result("screen renders with no records", "MERGE GATE" in bare and "(nothing recorded)" in bare)
b.ctx.flow.set_data("ship", {})
try:
    again = mergegate.screen(b.ctx)
    h.test_result("screen renders with no ship record", "(none recorded)" in again)
except Exception as exc:  # noqa: BLE001
    h.test_result("screen renders with no ship record", False, repr(exc))
h.test_result("screen shows no must-do section when the list is empty", "Must-do list" not in bare)
b.ctx.flow.set_data("mustdo", {"items": [
    {"id": "sb1-1", "source": "sendback", "text": "Rename the helper", "severity": "", "status": "fixed", "reason": "",
     "disposition": "", "issue": None},
    {"id": "r0-2", "source": "answer", "text": "Close the file", "severity": "high", "status": "dispositioned",
     "reason": "", "disposition": "followup", "issue": 41},
    {"id": "r0-3", "source": "cap", "text": "Guard the input", "severity": "critical", "status": "open", "reason": "",
     "disposition": "", "issue": None}]})
md = mergegate.screen(b.ctx).split("Must-do list\n", 1)[-1].split("\n\n", 1)[0].splitlines()
h.test_result("screen lists each must-do item on one line: open, then dispositioned, then fixed",
              len(md) == 3 and md[0].startswith("  - OPEN: Guard the input") and "filed as a follow-up #41" in md[1]
              and md[2].startswith("  - FIXED: Rename the helper"), str(md))

# -- 2. the happy path
b = Box("g2")
res = mergegate.run(b.ctx)
h.test_result("merge returns done", res.kind == "done")
h.test_result("squash landed x.txt on origin main", "x.txt" in b.main_files(), str(b.main_files()))
h.test_result("worktree removed", not b.wt.exists())
m = b.flow.data("merge")
h.test_result("data.merge records attempts and merged", m.get("merged") is True and m.get("attempts") == 1
              and m.get("warnings") == [], str(m))
h.test_result("merged_sha is origin main", m.get("merged_sha") == sh(["git", "rev-parse", "main"], b.origin))
h.test_result("local branch deleted", subprocess.run(
    ["git", "rev-parse", "--verify", "--quiet", "refs/heads/" + b.branch], cwd=str(b.clone),
    stdout=subprocess.PIPE).returncode != 0)
h.test_result("the PR is merged and the issue closed", b.ctx.provider.pr_state(1) == "merged")
h.test_result("no ticket file remains in merge_line.state_dir_for(b.ctx.repo_root)/tickets",
              not ticket_files(b.clone))
h.test_result("one full check ran", b.runs("full") == 1, str(b.runs("full")))

# -- 2a. the merge stage starts the regression sweep through mainsweep.start_if_due (#792)
from scripts.flow3 import mainsweep  # noqa: E402
_real_start = mainsweep.start_if_due
_sweep_calls: List[Any] = []
mainsweep.start_if_due = lambda ctx, spawner=None: _sweep_calls.append(ctx)  # type: ignore[assignment]
try:
    b = Box("g2sweep")
    res = mergegate.run(b.ctx)
    h.test_result("merge stage calls the sweep trigger once, after the merge landed",
                  res.kind == "done" and len(_sweep_calls) == 1 and "x.txt" in b.main_files(), str(_sweep_calls))
finally:
    mainsweep.start_if_due = _real_start  # type: ignore[assignment]
b = Box("g2sweep2")
_real_spawn = mainsweep._spawn
mainsweep._spawn = lambda args, log: (_ for _ in ()).throw(OSError("no spawn"))  # type: ignore[assignment]
try:
    import dataclasses  # noqa: E402
    b.ctx.cfg = dataclasses.replace(b.ctx.cfg, check_sweep_every=1)
    mainsweep.write_state(mainsweep.state_path(b.clone),  # type: ignore[arg-type]
                          {"last_green": sh(["git", "rev-parse", "main"], b.origin)})
    res = mergegate.run(b.ctx)
    jtext = (b.flow.path / "journal.md").read_text()
    h.test_result("a sweep spawner fault does not fail the merge stage",
                  res.kind == "done" and "was not started: no spawn" in jtext, jtext[-400:])
finally:
    mainsweep._spawn = _real_spawn  # type: ignore[assignment]

# -- 2b. the screen shows the red-sweep hold only while it applies (#792 part 3)
b = Box("g1hold")
h.test_result("screen has no Default branch section with no sweep state",
              "Default branch" not in mergegate.screen(b.ctx))
_hold_path = mainsweep.state_path(b.clone)
assert _hold_path is not None
mainsweep.write_state(_hold_path, {"last_green": "a" * 40, "red": {"tip": "b" * 40, "suspects": ["x 1", "y 2"],
                                                                  "merges": 2}})
held = mergegate.screen(b.ctx)
h.test_result("screen shows the hold after the pull request line while the newest sweep is red",
              "\nDefault branch\n  The default branch is red: the full check failed on bbbbbbbbbbbb (2 merges since "
              "the last green sweep).\n  Merges are held until a sweep is green, or use --while-red." in held
              and held.index("Pull request:") < held.index("Default branch") < held.index("What changed"), held)
_cfg_before = b.ctx.cfg
b.ctx.cfg = dataclasses.replace(b.ctx.cfg, check_sweep_every=0)
h.test_result("screen shows no hold when check.sweep_every is 0 (an old red is ignored)",
              "Default branch" not in mergegate.screen(b.ctx))
b.ctx.cfg = _cfg_before
_hold_path.write_text("{not json")
h.test_result("screen shows no hold when the sweep state cannot be read",
              "Default branch" not in mergegate.screen(b.ctx))

# -- 3. the exact tree already passed the full check: it is reused
b = Box("g3")
heal.check(b.ctx, "full")
before = b.runs("full")
mergegate.run(b.ctx)
h.test_result("full check reused for the same tree", b.runs("full") == before == 1, str(b.runs("full")))
h.test_result("a check_reused event was recorded", any(e.get("kind") == "check_reused" for e in b.flow.events()))

# -- 4. lock: wait for a live holder, then proceed
b = Box("g4")
lock_path = state_dir_for(b.clone) / "merge.lock"
lock_path.parent.mkdir(parents=True, exist_ok=True)
stack = contextlib.ExitStack()
stack.enter_context(nonblocking_flock(lock_path))
waits: List[float] = []


def release_after_wait(secs: float) -> None:
    waits.append(secs)
    stack.close()


mergegate._sleep = release_after_wait  # type: ignore[assignment]
mergegate.run(b.ctx)
mergegate._sleep = lambda s: None  # type: ignore[assignment]
h.test_result("waited once for the holder, then merged", waits == [mergegate.LOCK_POLL_SECS]
              and "x.txt" in b.main_files(), str(waits))
h.test_result("the wait was journaled", "Waiting for the merge line" in b.journal())

# -- 5. lock: bounded wait ends in merge-contended
b = Box("g5")
lock_path = state_dir_for(b.clone) / "merge.lock"
lock_path.parent.mkdir(parents=True, exist_ok=True)
holder = contextlib.ExitStack()
holder.enter_context(nonblocking_flock(lock_path))
old_wait = mergegate.LOCK_WAIT_SECS
mergegate.LOCK_WAIT_SECS = 3 * mergegate.LOCK_POLL_SECS
stop = stops(lambda: mergegate.run(b.ctx))
mergegate.LOCK_WAIT_SECS = old_wait
holder.close()
h.test_result("contended lock stops merge-contended", stop is not None and stop.cls == "merge-contended", str(stop))
h.test_result("nothing merged while contended", "x.txt" not in b.main_files())

# -- 6. lock: a dead holder's info is taken over, with a journal line
b = Box("g6")
dead = subprocess.Popen([sys.executable, "-c", "pass"])
dead.wait()
ticket = state_dir_for(b.clone) / "tickets" / ("%012d" % 1)
ticket.parent.mkdir(parents=True, exist_ok=True)
ticket.write_text(json.dumps({"pid": dead.pid, "flow": "old-flow", "since": "2026-01-01T00:00:00+00:00"}))
mergegate.run(b.ctx)
h.test_result("takeover is journaled", "Took over the merge line from a dead process" in b.journal()
              and "old-flow" in b.journal())
h.test_result("merge proceeded after takeover", "x.txt" in b.main_files())

# -- 7. base moved during the check: merged in, re-checked, then merged
b = Box("g7")
real_moved = mergegate._base_moved
state = {"n": 0}


def moved_once(ctx: Any) -> bool:
    state["n"] += 1
    if state["n"] == 1:
        b.move_base()
    return real_moved(ctx)


mergegate._base_moved = moved_once  # type: ignore[assignment]
mergegate.run(b.ctx)
mergegate._base_moved = real_moved  # type: ignore[assignment]
h.test_result("two attempts", b.flow.data("merge").get("attempts") == 2, str(b.flow.data("merge")))
h.test_result("full check ran again on the new tree", b.runs("full") == 2, str(b.runs("full")))
h.test_result("main has both the moved file and ours", {"x.txt", "moved1.txt"} <= set(b.main_files()),
              str(b.main_files()))

# -- 8. base keeps moving: stop merge-contended after MAX_MERGE_ATTEMPTS, nothing merged
b = Box("g8")


def always_moved(ctx: Any) -> bool:
    b.move_base()
    return real_moved(ctx)


mergegate._base_moved = always_moved  # type: ignore[assignment]
stop = stops(lambda: mergegate.run(b.ctx))
mergegate._base_moved = real_moved  # type: ignore[assignment]
h.test_result("keeps moving stops merge-contended", stop is not None and stop.cls == "merge-contended", str(stop))
h.test_result("tried MAX_MERGE_ATTEMPTS times", b.runs("full") == config.MAX_MERGE_ATTEMPTS, str(b.runs("full")))
h.test_result("our file never landed", "x.txt" not in b.main_files())
h.test_result("the lock was released after the stop", not ticket_files(b.clone))
try:
    with nonblocking_flock(state_dir_for(b.clone) / "merge.lock"):
        again = True
except Exception:  # noqa: BLE001
    again = False
h.test_result("the lock can be taken again", again)

# -- 9. pre_merge failure stops and nothing merges
b = Box("g9", ["pre_merge: [\"echo checking-deploy-gate; echo FAILED tests/test_a.py::test_one; exit 3\"]"])
stop = stops(lambda: mergegate.run(b.ctx))
h.test_result("pre_merge failure stops with class check", stop is not None and stop.cls == "check", str(stop))
h.test_result("pre_merge failure stop names the failing test",
              stop is not None and stop.failing_tests == ["tests/test_a.py::test_one"], str(stop and stop.failing_tests))
h.test_result("nothing merged after a failed pre_merge", "x.txt" not in b.main_files()
              and b.ctx.provider.pr_state(1) == "open")

# -- 9b. a pre_merge command that writes files, then base moves: the next round still merges (#822)
b = Box("g9b", ["pre_merge: [\"echo gen > generated.txt; echo changed >> README.md\"]"])
state = {"n": 0}
mergegate._base_moved = moved_once  # type: ignore[assignment]
stop = stops(lambda: mergegate.run(b.ctx))
mergegate._base_moved = real_moved  # type: ignore[assignment]
h.test_result("#822: pre_merge changes do not stop the next merge round as uncommitted work", stop is None, str(stop))
h.test_result("#822: the merge went round again and landed without the pre_merge command's changes",
              (b.flow.data("merge") or {}).get("attempts") == 2 and "x.txt" in b.main_files()
              and "generated.txt" not in b.main_files(), "%s %s" % (b.flow.data("merge"), b.main_files()))

# -- 10. method: command runs under the lock with the env, and the provider must still confirm
envfile = TMP / "g10-env.json"
script = TMP / "g10-merge.py"
script.write_text("import json, os, sys\n"
                  "keys = ['FLOW3_PR', 'FLOW3_BRANCH', 'FLOW3_BASE', 'FLOW3_HEAD']\n"
                  "open(sys.argv[1], 'w').write(json.dumps({k: os.environ.get(k) for k in keys}))\n"
                  "tickets = sys.argv[2]\n"
                  "open(sys.argv[1] + '.lockseen', 'w').write(str(os.path.isdir(tickets) and bool(os.listdir(tickets))))\n")
# the Box clone is TMP/g10, so its git common dir (and the merge-queue state dir) is TMP/g10/.git/merge-queue
b = Box("g10", ["method: command", "command: \"python3 %s %s %s {pr}\"" % (
    script, envfile, TMP / "g10" / ".git" / "merge-queue" / "tickets")])
stop = stops(lambda: mergegate.run(b.ctx))
seen = json.loads(envfile.read_text()) if envfile.exists() else {}
h.test_result("command got the FLOW3_ env", seen.get("FLOW3_PR") == "1" and seen.get("FLOW3_BRANCH") == b.branch
              and seen.get("FLOW3_BASE") == "main" and len(seen.get("FLOW3_HEAD") or "") == 40, str(seen))
h.test_result("command ran while the lock info existed",
              Path(str(envfile) + ".lockseen").read_text() == "True" if Path(str(envfile) + ".lockseen").exists()
              else False)
h.test_result("exit 0 from the command is not enough: provider says open, so stop merge",
              stop is not None and stop.cls == "merge", str(stop))

# the same command, but this time it really merges (it marks the PR merged through the provider's record)
pr_file = b.origin / "flow3" / "prs" / "1.json"
b = Box("g10b", ["method: command", "command: \"true\""])
orig = b.ctx.provider.merge_pr


def _command_merges() -> None:
    b.ctx.provider.merge_pr(1, gitops.head_sha(b.wt), "t")


run_cmd = mergegate._run_command


def merging_command(ctx: Any, command: str, cwd: Path, mode: str, env: Optional[Dict[str, str]] = None) -> Any:
    res = run_cmd(ctx, command, cwd, mode, env=env)
    if mode == "merge":
        _command_merges()
    return res


mergegate._run_command = merging_command  # type: ignore[assignment]
res = mergegate.run(b.ctx)
mergegate._run_command = run_cmd  # type: ignore[assignment]
h.test_result("command method merges once the provider confirms", res.kind == "done"
              and b.flow.data("merge").get("merged") is True)

# a resumed merge whose PR is already merged never runs the merge command again
marker = TMP / "g10d-ran"
b = Box("g10d", ["method: command", "command: \"touch %s\"" % marker])
b.ctx.provider.merge_pr(1, gitops.head_sha(b.wt), "t")
res = mergegate.run(b.ctx)
h.test_result("already merged PR: done without running the merge command", res.kind == "done"
              and not marker.exists() and b.flow.data("merge").get("merged") is True, str(res))

# a failing merge command is a merge stop
b = Box("g10c", ["method: command", "command: \"exit 4\""])
stop = stops(lambda: mergegate.run(b.ctx))
h.test_result("non-zero merge command stops merge", stop is not None and stop.cls == "merge", str(stop))

# -- 11. the provider never reports merged: stop (after retrying)
b = Box("g11")
b.ctx.provider.pr_state = lambda n: "open"  # type: ignore[assignment]
polls = {"n": 0}
mergegate._sleep = lambda s: polls.__setitem__("n", polls["n"] + 1)  # type: ignore[assignment]
stop = stops(lambda: mergegate.run(b.ctx))
mergegate._sleep = lambda s: None  # type: ignore[assignment]
h.test_result("unconfirmed merge stops with class merge", stop is not None and stop.cls == "merge", str(stop))
h.test_result("it polled before giving up", polls["n"] == mergegate.CONFIRM_TRIES - 1, str(polls))

# -- 12. post-merge problems are warnings
b = Box("g12", ["post_merge: [\"exit 1\"]"])
real_remove = gitops.remove_worktree


def broken_remove(repo_root: Path, path: Path) -> None:
    raise RuntimeError("worktree is busy")


gitops.remove_worktree = broken_remove  # type: ignore[assignment]
res = mergegate.run(b.ctx)
gitops.remove_worktree = real_remove  # type: ignore[assignment]
warns = res.info.get("warnings") if isinstance(res.info, dict) else None
h.test_result("stage still returns done", res.kind == "done")
h.test_result("two warnings returned", isinstance(warns, list) and len(warns) >= 2, str(warns))
h.test_result("warnings name the failures", isinstance(warns, list)
              and any("post-merge" in w for w in warns) and any("worktree" in w for w in warns), str(warns))
h.test_result("data.merge keeps the warnings and merged is true",
              b.flow.data("merge").get("merged") is True and b.flow.data("merge").get("warnings") == warns)
h.test_result("the merge itself landed", "x.txt" in b.main_files())

# -- 13. merge line invariants, exercised through merge_line directly:
#   - merge_line does not leak fds on failure
#   - on_reap runs after alloc.lock is released
#   - a duplicate PR is refused (DuplicateTicket / "already in the merge line")
# TODO: move these tests to tests/test_merge_line.py; they live here for now.
def open_fds() -> int:
    return len(os.listdir("/dev/fd"))


def make_ticket_file(state: Path, num: int, pr: int) -> Path:
    """An unlocked (dead) ticket file for pr, at tickets/<num>."""
    tdir = state / "tickets"
    tdir.mkdir(parents=True, exist_ok=True)
    p = tdir / ("%012d" % num)
    p.write_text(json.dumps({"pr": pr, "branch": "b%d" % pr, "worktree": "w", "enqueued_at": 0}))
    return p


class _AllowGuard:
    decision = "allow"
    message = ""


# 13a. a second acquire for the same PR raises DuplicateTicket
b = Box("g13a")
st = state_dir_for(b.clone)
merge_line.ensure_dirs(st)
alloc = st / "alloc.lock"
n1, fd1 = merge_line.acquire_ticket(st, alloc, 7, "b7", "w7")
dup: Optional[DuplicateTicket] = None
try:
    merge_line.acquire_ticket(st, alloc, 7, "b7", "w7")
except DuplicateTicket as exc:
    dup = exc
merge_line.release_ticket(st, alloc, n1, -1, fd1)
h.test_result("second acquire for the same PR raises DuplicateTicket", dup is not None and dup.ticket == n1
              and dup.pr == 7, str(dup))

# 13b. mergegate.run maps a live duplicate to merge-contended
b = Box("g13b")
st = state_dir_for(b.clone)
merge_line.ensure_dirs(st)
live = contextlib.ExitStack()
live.enter_context(nonblocking_flock(make_ticket_file(st, 1, 1)))  # a live ticket naming PR 1
stop = stops(lambda: mergegate.run(b.ctx))
live.close()
h.test_result("mergegate maps DuplicateTicket to merge-contended", stop is not None
              and stop.cls == "merge-contended", str(stop))
h.test_result("the duplicate refusal runs no merge", "x.txt" not in b.main_files())

# 13c. apply_merge maps DuplicateTicket to a refusal (real hold(), no seam)
b = Box("g13c")
st = state_dir_for(b.clone)
merge_line.ensure_dirs(st)
live = contextlib.ExitStack()
real_guard = merge_mod.queue_guard
try:
    live.enter_context(nonblocking_flock(make_ticket_file(st, 1, 42)))
    merge_mod.queue_guard = lambda pr, wt: _AllowGuard()  # type: ignore[assignment]
    plan = json.dumps({"pr_number": 42, "head_ref": "b42", "target_worktree": str(b.clone)})
    _, unk = merge_mod.apply_merge(plan)
finally:
    merge_mod.queue_guard = real_guard  # type: ignore[assignment]
    live.close()
h.test_result("apply_merge refuses a duplicate PR with 'already in the merge line'", unk is not None
              and "already in the merge line" in unk.reason, str(unk))

# 13c2. a token in the fetch URL is redacted from the git fetch error text
SECRET = "SECRETTOKEN123"
real_run_git = merge_mod.git.run_git_command


def _fail_fetch(args: Any, cwd: Any = None, *a: Any, **k: Any) -> Any:
    raise RuntimeError(f"fatal: unable to access 'https://x-access-token:{SECRET}@github.com/acme/w.git/': 401")


merge_mod.git.run_git_command = _fail_fetch  # type: ignore[assignment]
try:
    fetch_err = merge_mod._fetch_base(Path("."), "main")
finally:
    merge_mod.git.run_git_command = real_run_git  # type: ignore[assignment]
h.test_result("git fetch error redacts the token in the URL", fetch_err is not None and SECRET not in fetch_err
              and "github.com" in fetch_err, str(fetch_err))

# 13d. on_reap runs after alloc.lock is released (a probe takes alloc.lock non-blocking)
b = Box("g13d")
st = state_dir_for(b.clone)
merge_line.ensure_dirs(st)
alloc = st / "alloc.lock"
make_ticket_file(st, 1, 9)  # dead: no lock held
seen: List[str] = []


def on_reap_probe(data: Dict[str, Any]) -> None:
    try:
        with nonblocking_flock(alloc):
            seen.append("free")
    except Exception as exc:  # noqa: BLE001
        seen.append("held: " + type(exc).__name__)


n2, fd2 = merge_line.acquire_ticket(st, alloc, 2, "b2", "w2", on_reap=on_reap_probe)
merge_line.release_ticket(st, alloc, n2, -1, fd2)
h.test_result("on_reap runs after alloc.lock is released", seen == ["free"], str(seen))

# 13e. unbounded wait: a sleep that raises closes the merge.lock fd
b = Box("g13e")
st = state_dir_for(b.clone)
merge_line.ensure_dirs(st)
alloc = st / "alloc.lock"
blocker = contextlib.ExitStack()
blocker.enter_context(nonblocking_flock(make_ticket_file(st, 1, 3)))  # live lower ticket
me, me_fd = merge_line.acquire_ticket(st, alloc, 4, "b4", "w4")  # ticket 2


def boom(_secs: float) -> None:
    raise RuntimeError("sleep interrupted")


fds_before = open_fds()
raised: Optional[RuntimeError] = None
try:
    merge_line.wait_turn(st, alloc, st / "merge.lock", me, sleep=boom)
except RuntimeError as exc:
    raised = exc
fds_after = open_fds()
blocker.close()
merge_line.release_ticket(st, alloc, me, -1, me_fd)
h.test_result("unbounded wait: sleep error propagates", raised is not None and "sleep interrupted" in str(raised))
h.test_result("unbounded wait: merge.lock fd is closed on the raise", fds_after == fds_before,
              "before %d after %d" % (fds_before, fds_after))

# 13f. a forced os.write failure while writing ticket metadata leaves no ticket and no fd
b = Box("g13f")
st = state_dir_for(b.clone)
merge_line.ensure_dirs(st)
alloc = st / "alloc.lock"
real_write = os.write


def failing_write(fd: int, data: bytes) -> int:
    raise OSError(28, "forced write failure")


fds_before = open_fds()
werr: Optional[OSError] = None
os.write = failing_write  # type: ignore[assignment]
try:
    merge_line.acquire_ticket(st, alloc, 5, "b5", "w5")
except OSError as exc:
    werr = exc
finally:
    os.write = real_write  # type: ignore[assignment]
h.test_result("forced write failure propagates", werr is not None, str(werr))
h.test_result("failed metadata write leaves no ticket file", not ticket_files(b.clone), str(ticket_files(b.clone)))
h.test_result("failed metadata write closes the ticket fd", open_fds() == fds_before,
              "before %d after %d" % (fds_before, open_fds()))

# -- approved head: a merge decision for one commit never merges another
b = Box("ghead-moved")
b.flow.set_data("merge_expect", {"head": gitops.head_sha(b.wt)})
(b.wt / "late.txt").write_text("late\n")
gitops.commit_all(b.wt, "added after approval")
res = mergegate.run(b.ctx)
h.test_result("a branch moved since approval is not merged and goes back to ship",
              res.info.get("reship") is True and "x.txt" not in b.main_files() and b.runs("full") == 0,
              str((res, b.main_files())))

b = Box("ghead-same")
b.flow.set_data("merge_expect", {"head": gitops.head_sha(b.wt)[:7]})
b.move_base()
mergegate.run(b.ctx)
h.test_result("the approved head still merges when the driver itself merged the base in",
              "x.txt" in b.main_files() and b.flow.data("merge").get("merged") is True, str(b.main_files()))

b = Box("ghead-during")
b.flow.set_data("merge_expect", {"head": gitops.head_sha(b.wt)})
real_check = heal.check


def check_then_commit(ctx: Any, *a: Any, **k: Any) -> Any:
    out = real_check(ctx, *a, **k)
    (b.wt / "during.txt").write_text("during\n")
    gitops.commit_all(b.wt, "committed while the check ran")
    return out


heal.check = check_then_commit  # type: ignore[assignment]
res = mergegate.run(b.ctx)
heal.check = real_check  # type: ignore[assignment]
h.test_result("a commit made during the check is not merged",
              res.info.get("reship") is True and "x.txt" not in b.main_files(), str((res, b.main_files())))

heal._sleep, runner._sleep, mergegate._sleep = _REAL_SLEEPS

# -- Consensus tests (#693) --
# Test 33: merge gate screen lists each consensus answer under "Decided by the panel"
# with an overrule command naming the issue, the question id and the other option ids

# This test verifies that:
# - The merge gate screen includes "Decided by the panel" section for consensus rows
# - Consensus answers are not dropped by the source filter
# - Consensus answers are not repeated under "Decisions made without you"
# - The overrule command is formatted correctly

from scripts.flow3 import record  # noqa: E402
from scripts.flow3.types import Answer  # noqa: E402

b_consensus = Box("g-consensus")
# Record a consensus answer through the real decision writer
card_consensus = {"id": "q_consensus", "decision": "Should we use consensus?", "kind": "architecture",
                  "options": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]}
record.write_decision(b_consensus.flow, card_consensus,
                      Answer(question_id="q_consensus", option_id="yes", text="Yes", source="consensus",
                             reason="Panel agrees 3/3", consensus_experts=("alice", "bob", "carol")), "plan")

screen_text = mergegate.screen(b_consensus.ctx)
panel_part, _, generic_part = screen_text.partition("Decisions made without you")
h.test_result("Test 33: merge gate lists consensus answer under 'Decided by the panel'",
              "Decided by the panel" in panel_part and "q_consensus" in panel_part
              and "alice, bob, carol" in panel_part, screen_text)
h.test_result("Test 33: the overrule command names the issue, the question id and the other option ids",
              "overrule %s q_consensus no " % b_consensus.flow.get("issue") in panel_part, screen_text)
h.test_result("Test 33: consensus answer not repeated in 'Decisions made without you'",
              "q_consensus" not in generic_part, screen_text)

# Test 33b: an overruled panel answer is not listed as standing, and the section count drops with it
from scripts.flow3 import panel_decided, principles  # noqa: E402

card_over = {"id": "q_over", "decision": "Overrule me?", "kind": "architecture",
             "options": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]}
record.write_decision(b_consensus.flow, card_over,
                      Answer(question_id="q_over", option_id="yes", text="Yes", source="consensus",
                             reason="Panel agrees 3/3", consensus_experts=("alice", "bob", "carol")), "plan")
h.test_result("Test 33b: before the overrule both panel answers are listed",
              "Decided by the panel (2)" in mergegate.screen(b_consensus.ctx), mergegate.screen(b_consensus.ctx))
principles.mark_overruled(b_consensus.ctx.repo, b_consensus.flow.name, "q_over", "no", "Need a different approach")
screen_over = mergegate.screen(b_consensus.ctx)
panel_over = screen_over.partition("Decisions made without you")[0]
h.test_result("Test 33b: the overruled answer is gone from 'Decided by the panel' and the count is 1",
              "Decided by the panel (1)" in panel_over and "q_over" not in panel_over
              and "q_consensus" in panel_over, screen_over)

# Test 33c: when the decision log cannot be read, the gate says so instead of silently listing every answer
_real_overruled_ids = panel_decided.overruled_ids
panel_decided.overruled_ids = lambda repo, flow_name: (set(), "the decision log could not be read, so overrules "
                                                       "are not reflected here: boom")
try:
    screen_err = mergegate.screen(b_consensus.ctx)
finally:
    panel_decided.overruled_ids = _real_overruled_ids
h.test_result("Test 33c: the gate shows the read-error note in the panel section",
              "Note: the decision log could not be read" in screen_err.partition("Decisions made without you")[0],
              screen_err)

# #915 (4, 9): after the merge, the worktree and branch are removed only when they hold nothing unjudged.
def _branches(b: Box) -> List[str]:
    return sh(["git", "branch", "--list", b.branch], b.clone).split()


def _extra_commit(b: Box) -> None:
    (b.wt / "late.txt").write_text("late\n")
    gitops.commit_all(b.wt, "after the gate")


b = Box("g915-keep")
judged = gitops.head_sha(b.wt)
_extra_commit(b)
warns = mergegate._post_merge(b.ctx, b.wt, b.branch, judged)
h.test_result("#915: a worktree holding a commit the gate never judged is kept with its branch, and the warning says so",
              b.wt.is_dir() and b.branch in _branches(b) and len(warns) == 1 and "kept the worktree" in warns[0]
              and "after the gate" in warns[0], str(warns))

b = Box("g915-gone")
judged = gitops.head_sha(b.wt)
gitops.remove_worktree(b.clone, b.wt)
warns = mergegate._post_merge(b.ctx, b.wt, b.branch, judged)
h.test_result("#915: with the worktree already gone and nothing unjudged, the local branch is deleted and nothing warns",
              warns == [] and _branches(b) == [], "%s %s" % (warns, _branches(b)))

b = Box("g915-gone-extra")
judged = gitops.head_sha(b.wt)
_extra_commit(b)
gitops.remove_worktree(b.clone, b.wt)
warns = mergegate._post_merge(b.ctx, b.wt, b.branch, judged)
h.test_result("#915: with the worktree gone but the branch past the judged commit, the branch is kept and the warning "
              "does not claim a worktree was kept",
              b.branch in _branches(b) and len(warns) == 1 and "already gone" in warns[0]
              and "kept the worktree" not in warns[0] and "after the gate" in warns[0], str(warns))

# -- #648: the Check section says which checks ran on the tree the gate shows
def check_part(box: Any) -> str:
    return mergegate.screen(box.ctx).split("\nCheck\n", 1)[1].split("\n\n", 1)[0]


b = Box("g648-fast")
tree = gitops.tree_id(b.wt)
b.flow.event("check", mode="fast", ok=True, tree=tree)
check_text = check_part(b)
h.test_result("#648: a gate whose only check was the fast check says the full check has not run on this tree "
              "and that it runs when you choose merge",
              "fast check passed on tree %s" % tree[:12] in check_text
              and check_text.startswith("  NOT TESTED: the full suite (`python3 %s/check.py %s full`) has not passed on "
                                        "this tree" % (b.ctl, b.ctl))
              and "full check not run on this tree" in check_text
              and "It runs when you choose merge" in check_text and "means no merge" in check_text
              and "This ticket has no spec tests of its own." in check_text, check_text)

b = Box("g648-reused-red")
tree = gitops.tree_id(b.wt)
b.flow.event("check", mode="full", ok=False, tree=tree)
b.flow.event("check_reused", mode="full", ok=False, tree=tree)
check_text = check_part(b)
h.test_result("#648: a reused failing full check reads FAILED on the gate, never passed",
              "full check FAILED (recorded result reused) on tree %s" % tree[:12] in check_text
              and "passed" not in check_text and check_text.startswith("  NOT TESTED:")
              and "FAILED on this tree" in check_text.splitlines()[0], check_text)

# -- #1166: the shown tree is the tree of the pull request's head, whatever ran last
b = Box("g1166-tree")
shipped_tree, shipped_head = gitops.tree_id(b.wt), gitops.head_sha(b.wt)
b.flow.set_data("gate_checks", {"tree": shipped_tree, "head": shipped_head, "uncollected": [], "checks": {
    "fast": {"ok": True, "tree": shipped_tree, "reused": False, "command": "x"},
    "tests": {"ok": True, "tree": shipped_tree, "reused": True, "command": "y"}}})
b.flow.event("check", mode="full", ok=True, tree="c" * 40)  # the newest event is for another tree
other = check_part(b)
h.test_result("#1166: a full pass on another tree does not read as a pass for the pull request's tree",
              other.startswith("  NOT TESTED:") and "full check passed" not in other
              and "full check not run on this tree; on an earlier tree, cccccccccccc, it passed" in other
              and "tests check passed (recorded result reused) on tree %s" % shipped_tree[:12] in other
              and "fast check passed on tree %s" % shipped_tree[:12] in other, other)
b.flow.event("check", mode="full", ok=True, tree=shipped_tree)
h.test_result("#1166: no NOT TESTED line once the full suite passed on the shown tree",
              "NOT TESTED" not in check_part(b), check_part(b))
(b.wt / "x.txt").write_text("changed\n")
gitops.commit_all(b.wt, "Later commit")
b.flow.set_data("ship", {**b.flow.data("ship"), "head": gitops.head_sha(b.wt)})
moved = check_part(b)
h.test_result("#1166: after the pull request moved, the record of the old head counts for no check",
              moved.startswith("  NOT TESTED:") and "check passed" not in moved
              and all("%s check not run on this tree" % k in moved for k in ("tests", "fast", "full")), moved)

b = Box("g1166-old")  # a flow that shipped before the evidence record existed: events only, no `ok` on a reuse
b.flow.event("check_reused", mode="fast", tree=gitops.tree_id(b.wt))
old = check_part(b)
h.test_result("#1166: a flow with no evidence record still draws its gate, and an unproven reuse is not a pass",
              "fast check not run on this tree" in old and "passed on tree" not in old
              and old.startswith("  NOT TESTED:"), old)

# -- #1166: the gate names what a send-back takes, from the fix step's own selection, and writes nothing
from scripts.flow3.steps import fix  # noqa: E402
b = Box("g1166-back")


def back_round(n: int, items: List[Any]) -> Dict[str, Any]:
    found = [{"id": i, "title": "Title " + i, "detail": "d", "file": f, "bucket": "doing_it", "severity": "high"}
             for i, f in items]
    return {"round": n, "findings": found, "answers": {}, "triage": {
        "doing_it": [{"finding_id": i, "fix": "do it", "files": [f]} for i, f in items]}}


b.flow.set_data("review", {"rounds": [back_round(0, [("r0-1", "x.txt")]),
                                      back_round(1, [("r1-1", "x.txt"), ("r1-2", "README.md")])]})
b.flow.set_data("fix", {"rounds": [{"review_round": 1, "fixed": [], "open": ["r1-1", "r1-2"]}]})
b.flow.set_data("sendback", {"notes": "- Rename the helper", "handled": False})  # _fresh would split and save this
mergegate.screen(b.ctx)  # the first drawing records the test guard's event, never flow data
stored = b.flow.load()
back = mergegate.screen(b.ctx).split("\nFindings\n", 1)[1].split("\n\n", 1)[0].splitlines()
h.test_result("#1166: drawing the card leaves the flow's data unchanged", b.flow.load() == stored)
taken = [i for i, item in fix._fresh(b.ctx)["items"].items() if not item.get("sendback")]
h.test_result("#1166: the gate names the findings a send-back takes, the same as the fix step then takes",
              taken == ["r1-1", "r1-2"] and "  A send-back takes, besides what your notes say: "
              + ", ".join("%s (Title %s)" % (i, i) for i in taken) in back, "%s\n%s" % (taken, back))
h.test_result("#1166: an open finding a send-back leaves is named as not taken",
              "  A send-back does not take, unless your notes ask for it: r0-1 (Title r0-1)" in back, str(back))
h.test_result("#1166: the exact send-back command is printed",
              back[-1] == "  Send back with: python3 -m scripts.flow3 merge 1 --repo g1166-back --send-back \"NOTES\"",
              str(back[-1:]))
b.flow.set_data("fix", {"rounds": [{"review_round": 1, "fixed": ["r1-1", "r1-2"], "open": []}]})
b.flow.set_data("mustdo", {})
only = mergegate.screen(b.ctx)
h.test_result("#1166: with nothing a send-back would take, the gate says that it needs notes",
              "A send-back takes no finding by itself: it needs notes" in only and "does not take" in only, only)

# -- #1077: the inform-only test guard at the gate
b = Box("g1077")
(b.wt / "tests").mkdir()
(b.wt / "tests" / "test_feature_x.py").write_text(
    "import subprocess\n\n\ndef test_runs():\n    assert subprocess.run(['true']).returncode == 0\n\n\n"
    "def test_small():\n    assert 1 + 1 == 2\n")
gitops.commit_all(b.wt, "Issue #1: tests")
guard_text = mergegate.screen(b.ctx).split("\nTests added (inform only)\n", 1)[1].split("\n\n", 1)[0]
h.test_result("#1077: the gate shows what the ticket adds to the tests, against the ticket's base",
              "2 new test unit(s): 1 small, 1 large; 0 changed" in guard_text
              and "large  ok (1 <= 2 large units)" in guard_text
              and "large: tests/test_feature_x.py::test_runs" in guard_text, guard_text)
mergegate.screen(b.ctx)
guard_events = [ev for ev in b.flow.events() if ev.get("kind") == "test_guard"]
h.test_result("#1077: one test_guard event holds the numbers, not repeated for the same base and head",
              len(guard_events) == 1 and guard_events[0].get("new_units") == 2 and guard_events[0].get("large") == 1
              and guard_events[0].get("caps", {}).get("large") == "ok", json.dumps(guard_events))
(b.flow.path / "test_budget.json").write_text(json.dumps({"large": {
    "reason": "the feature runs a real child process and needs one end to end test", "by": "agent"}}))
b.ctx.cfg = dataclasses.replace(b.ctx.cfg, tests_guard={"caps": {"large": 0}})
reasoned = mergegate.screen(b.ctx)
h.test_result("#1077: the flow.yaml tests: caps apply, and a reason in <flow dir>/test_budget.json shows on the "
              "over cap, marked as the agent's",
              "large  OVER, reason: the feature runs a real child process" in reasoned
              and "(written by the agent)" in reasoned, reasoned)
real_run = mergegate.test_guard.run_guard


def broken_guard(*a: Any, **k: Any) -> Any:
    raise RuntimeError("index\nlocked")


mergegate.test_guard.run_guard = broken_guard  # type: ignore[assignment]
try:
    crashed = mergegate.screen(b.ctx)
finally:
    mergegate.test_guard.run_guard = real_run  # type: ignore[assignment]
section = crashed.split("\nTests added (inform only)\n", 1)[1].split("\n\n", 1)[0]
h.test_result("#1077: a guard crash is one line and the gate still renders its choices",
              section == "  test guard: unavailable (RuntimeError: index locked)"
              and "merge  |  send back with notes  |  stop" in crashed, section)

# #1117: a high finding filed as a follow-up is an alert at the top of the merge gate, before what changed.
b = Box("g-alert")
b.flow.event(record.FOLLOWUP_ALERT, finding="r0-1", issue=42, severity="critical", title="Secret in the log",
             how="filed")
alert_text = mergegate.screen(b.ctx)
h.test_result("#1117: the merge gate opens with the follow-up alert section",
              "ALERTS: high/critical findings filed as follow-up issues" in alert_text
              and "[critical] Secret in the log -> #42 (filed)" in alert_text
              and alert_text.index("ALERTS") < alert_text.index("What changed"), alert_text[:600])
h.test_result("#1117: with no alert the section is absent", "ALERTS" not in mergegate.screen(Box("g-noalert").ctx))

h.summarize_and_exit()
