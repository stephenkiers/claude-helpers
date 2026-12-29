#!/usr/bin/env python3
"""
The worktree is never dirty between steps: a dirty tree stops and asks "should this be committed?",
and nothing dirty before a model call is ever reverted. The implement stage here is the real one,
driven by the fake claude binary.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, context, engine, gitops, heal, inbox, questions, record, runner  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import implement, work  # noqa: E402
from scripts.flow3.types import CallSpec, Event, FlowStop, StageResult  # noqa: E402
from scripts.tower import flow3cli, needs  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
h = Harness("flow3 clean tree")
SPEC = "tests/test_a.py"
HAND = "def test_one():\n    assert 2 == 2  # fixed by hand\n"
PLAN = {"goal": "g", "non_goals": [], "acceptance_criteria": [{"id": "ac1", "text": "it works"}],
        "units": [{"id": "u1", "title": "first", "files": ["src/a.py"], "steps": ["write a"], "acceptance": ["ac1"]}],
        "interfaces": [], "test_spec": [], "untestable_reason": "", "existing_test_edits": []}
BLOCKED = {"status": "blocked", "summary": "s",
           "blocked": {"reason": "cannot finish", "needs": "other_file", "what": "the test in %s is wrong" % SPEC}}
DONE = {"status": "done", "summary": "did it"}
_n = {"n": 0}


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def box(name: str) -> Tuple[Path, FlowDir]:
    origin, clone = TMP / (name + "-origin.git"), TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    yml = ("provider: local\ncheck:\n  fast: 'true'\n  tests: 'true {files}'\n  full: 'true'\n  timeout_secs: 60\n"
           "budget:\n  soft_usd: 15.0\n  hard_usd: 40.0\n")
    for rel, text in {".claude/flow.yaml": yml, SPEC: "def test_one():\n    assert True\n",
                      "src/keep.py": "k = 1\n"}.items():
        (clone / rel).parent.mkdir(parents=True, exist_ok=True)
        (clone / rel).write_text(text)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    flow = FlowDir.create(name, 1, "Ticket " + name, clone)
    flow.set("worktree", str(clone))
    flow.set("base", "main")
    flow.set("protected", [SPEC])
    flow.set_data("worktree", {"base_sha": gitops.head_sha(clone)})
    flow.set_data("plan", {"phase": "done", "plan": PLAN})
    flow.set_data("spec_tests", {"files": [], "commit": None, "skipped": "none"})
    return clone, flow


def script(calls: List[Dict[str, Any]]) -> Path:
    _n["n"] += 1
    path = TMP / ("script%d.json" % _n["n"])
    path.write_text(json.dumps({"calls": calls}))
    log = TMP / ("log%d.jsonl" % _n["n"])
    os.environ["FLOW3_FAKE_SCRIPT"] = str(path)
    os.environ["FLOW3_FAKE_LOG"] = str(log)
    return log


def launches(log: Path) -> int:
    return len(log.read_text().splitlines()) if log.exists() else 0


def stages() -> Dict[str, Any]:
    """Every stage but implement is a stub; implement is the real one."""
    out: Dict[str, Any] = {s: (lambda c: StageResult("done", {"fix_needed": False}))
                           for s in ("worktree", "plan", "spec_tests", "review", "fix", "ship", "merge")}
    out["implement"] = implement.run
    return out


def blocked_stages() -> Dict[str, Any]:
    """implement raises a plain blocked stop (no card)."""
    def impl(c: Any) -> StageResult:
        raise heal.blocked_stop(c, "implementer", BLOCKED, None, [])
    return dict(stages(), implement=impl)


def run_cli(argv: List[str]) -> Tuple[int, str]:
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        rc = cli.main(argv, stages=stages(), build_ctx=context.build)
    return rc, err.getvalue()


# -- the bug: hand fix, left uncommitted, resume ----------------------------------------------------
clone, flow = box("handfix")
script([{"output": BLOCKED}])
engine.run_flow(flow, Event("start"), stages(), context.build)
h.test_result("setup: the implementer's blocked report parks a card", flow.flow_state().status == "waiting_human",
              str(flow.flow_state()))
(clone / SPEC).write_text(HAND)
(clone / "src" / "hand.py").write_text("h = 1\n")
questions.apply_reply(context.build(flow), "blocked-spec-files: fixed")
log = script([{"write_files": {SPEC: "model\n"}, "output": DONE}])
engine.run_flow(flow, Event("answered"), stages(), context.build)
state = flow.flow_state()
h.test_result("answering the card with a dirty tree stops and asks, running no model",
              state.status == "stopped" and state.stop is not None and "should they be committed" in state.stop.reason
              and launches(log) == 0 and (clone / SPEC).read_text() == HAND, str(state))

screen = record.stop_screen(flow)
h.test_result("stop screen lists the uncommitted files and the --commit command",
              SPEC in screen and "src/hand.py" in screen and "--commit" in screen, screen)

# a worker that touches the hand-fixed file again, as the one that destroyed it did
log = script([{"write_files": {SPEC: "model\n"}, "output": DONE},
              {"write_files": {SPEC: "model\n"}, "output": DONE}])
rc, err = run_cli(["resume", "handfix", "1"])
h.test_result("resume on a dirty tree is refused, lists the files and offers --commit",
              rc == 1 and SPEC in err and "src/hand.py" in err and "--commit" in err, "%s %r" % (rc, err))
h.test_result("the refused resume ran no model and kept the hand fix",
              launches(log) == 0 and (clone / SPEC).read_text() == HAND and (clone / "src" / "hand.py").exists())

log = script([{"write_files": {"src/a.py": "a = 1\n"}, "output": DONE}])
rc, err = run_cli(["resume", "handfix", "1", "--commit"])
h.test_result("resume --commit commits the hand fix and the stage runs (unchanged-tree rule is satisfied)",
              rc == 0 and launches(log) == 1 and sh(["git", "show", "HEAD:" + SPEC], clone) == HAND.strip()
              and sh(["git", "show", "HEAD:src/hand.py"], clone) == "h = 1" and gitops.changed_files(clone) == [],
              "%s %r %s" % (rc, err, flow.flow_state()))

# -- --commit does not get round the unchanged-tree refusal ------------------------------------------
clone, flow = box("unchanged")
engine.run_flow(flow, Event("start"), blocked_stages(), context.build)
rc, err = run_cli(["resume", "unchanged", "1", "--commit"])
h.test_result("--commit on an unchanged tree is still refused", rc == 1 and "nothing changed" in err, err)

# -- the step boundary, not only `resume` ------------------------------------------------------------
clone, flow = box("boundary")
(clone / SPEC).write_text(HAND)
log = script([{"write_files": {SPEC: "model\n"}, "output": DONE}])
engine.run_flow(flow, Event("start"), stages(), context.build)
state = flow.flow_state()
h.test_result("a dirty tree stops before any stage runs and asks",
              state.status == "stopped" and state.stop is not None and "should they be committed" in state.stop.reason
              and launches(log) == 0 and (clone / SPEC).read_text() == HAND, str(state))

# -- write_call itself (any caller, including one continuing after a card) ---------------------------
clone, flow = box("call")
(clone / SPEC).write_text(HAND)
log = script([{"write_files": {SPEC: "model\n"}, "output": DONE}])
spec = CallSpec(role="implementer", prompt="p", schema={"type": "object"}, model="haiku", cwd=clone,
                tools=("Edit",), label="u")
try:
    heal.write_call(context.build(flow), spec, ["src/"], [SPEC], "unit")
    stopped: Optional[FlowStop] = None
except FlowStop as exc:
    stopped = exc
h.test_result("write_call refuses a dirty tree before launching and keeps the file",
              stopped is not None and stopped.cls == "human" and launches(log) == 0
              and (clone / SPEC).read_text() == HAND, str(stopped))

# -- the driver commits its own work when a call stops ----------------------------------------------
clone, flow = box("salvage")
log = script([{"write_files": {"src/a.py": "half\n", SPEC: "model\n"}, "mode": "api_error"}])
spec = CallSpec(role="implementer", prompt="p", schema={"type": "object"}, model="haiku", cwd=clone,
                tools=("Edit",), label="u")
try:
    heal.write_call(context.build(flow), spec, ["src/"], [SPEC], "unit")
except FlowStop:
    pass
h.test_result("a stopped call leaves a clean tree: in-bounds work committed, protected edit dropped",
              gitops.changed_files(clone) == [] and sh(["git", "show", "HEAD:src/a.py"], clone) == "half"
              and "model" not in (clone / SPEC).read_text(), str(gitops.changed_files(clone)))

# -- a base merge never resets over dirty files ------------------------------------------------------
clone, flow = box("base")
sh(["git", "checkout", "-q", "-b", "work"], clone)
sh(["git", "checkout", "-q", "main"], clone)
(clone / "upstream.txt").write_text("u\n")
sh(["git", "add", "-A"], clone)
sh(["git", "commit", "-q", "-m", "upstream"], clone)
sh(["git", "push", "-q", "origin", "main"], clone)
sh(["git", "checkout", "-q", "work"], clone)
(clone / SPEC).write_text(HAND)
head = gitops.head_sha(clone)
try:
    heal.sync_base(context.build(flow))
    asked = False
except FlowStop as exc:
    asked = "committed" in exc.reason
h.test_result("sync_base stops on a dirty tree without merging",
              asked and gitops.head_sha(clone) == head and (clone / SPEC).read_text() == HAND)

# -- stop screen and inbox: release only where it is accepted, and the stale warning -----------------
clone, flow = box("screen")
engine.run_flow(flow, Event("start"), blocked_stages(), context.build)
at_implement = record.stop_screen(flow)
doc = record.read_stop(flow) or {}
(flow.path / "stop.json").write_text(json.dumps(dict(doc, stage="fix")))
at_fix = record.stop_screen(flow)
h.test_result("the stop screen offers --release at implement only",
              "--release" in at_implement and "--release" not in at_fix, at_fix)
h.test_result("no stale note while HEAD has not moved", record.STALE_NOTE not in at_implement)
sh(["git", "commit", "-q", "--allow-empty", "-m", "later", "--date=2099-01-01T00:00:00Z"], clone)
os.environ["GIT_COMMITTER_DATE"] = "2099-01-01T00:00:00Z"
sh(["git", "commit", "-q", "--allow-empty", "-m", "later still"], clone)
os.environ.pop("GIT_COMMITTER_DATE")
h.test_result("the stop screen carries the same stale-evidence note as inbox",
              record.STALE_NOTE in record.stop_screen(flow)
              and record.STALE_NOTE in inbox.render(inbox.collect("screen")), record.stop_screen(flow))

# -- Tower -------------------------------------------------------------------------------------------
gateway = flow3cli.Gateway(dry_run=True)
argv = gateway.commit_resume("alpha", 7)["argv"]
h.test_result("tower's commit_resume runs `resume --commit --detach`",
              argv[-5:] == ["resume", "alpha", "7", "--commit", "--detach"], str(argv))
stop = {"repo": "alpha", "issue": 7, "title": "T", "since": "2026-01-01T00:00:00+00:00", "stage": "fix", "cls": "human", "reason": "r", "flow": "f",
        "blocked": {"needs": "other_file", "what": "w", "files": [SPEC]}, "worktree": "/w", "dirty": [SPEC]}
snap = {"repo": "alpha", "flows": [], "questions": [], "stops": [stop], "merge_gates": []}
queued = needs.queue({"alpha": snap}, {}, {}, datetime(2026, 1, 2, tzinfo=timezone.utc), top=3, with_entries=True)
text = json.dumps(queued)
h.test_result("Needs you keeps a stop's blocked, worktree and dirty fields",
              '"blocked"' in text and '"worktree": "/w"' in text and '"dirty": ["%s"]' % SPEC in text, text[:600])

# -- protected file marking in stop screen  -------------------------------------------------------
clone, flow = box("protected")
flow.set("protected", [SPEC, "src/keep.py"])
engine.run_flow(flow, Event("start"), blocked_stages(), context.build)
# Dirty with one protected and one unprotected file
(clone / SPEC).write_text("protected edit\n")
(clone / "src" / "unprotected.py").write_text("u = 1\n")
screen = record.stop_screen(flow)
h.test_result("stop screen marks protected dirty files with (protected) suffix",
              SPEC + " (protected)" in screen and "src/unprotected.py" in screen
              and "src/unprotected.py (protected)" not in screen, screen)
# #922: the always-protected driver config is marked too, with no entry in the flow's protected list.
(clone / ".claude").mkdir(exist_ok=True)
(clone / ".claude" / "flow.yaml").write_text((clone / ".claude" / "flow.yaml").read_text()
                                             if (clone / ".claude" / "flow.yaml").exists() else "")
with open(clone / ".claude" / "flow.yaml", "a") as fh:
    fh.write("# hand edit\n")
screen = record.stop_screen(flow)
h.test_result("#922: the stop screen marks a dirty driver config as protected",
              ".claude/flow.yaml (protected)" in screen, screen)
h.test_result("#922: protected_dirty includes the always-protected driver config",
              ".claude/flow.yaml" in record.protected_dirty(flow, [".claude/flow.yaml", "src/unprotected.py"]))

# -- --commit at the merge stage creates a commit, re-ships it and asks the merge gate again ---------
clone, flow = box("merge-commit")
ship_runs = {"n": 0}


def counting_ship(c: Any) -> StageResult:
    ship_runs["n"] += 1
    return StageResult("done", {"fix_needed": False})


merge_stages = dict(stages(), ship=counting_ship)
log = script([{"write_files": {"src/a.py": "a = 1\n"}, "output": DONE}])
engine.run_flow(flow, Event("start"), merge_stages, context.build)
h.test_result("setup: the flow reaches the merge gate with one ship run",
              flow.flow_state().status == "merge_gate" and ship_runs["n"] == 1 and launches(log) == 1,
              "%s ships=%d" % (flow.flow_state().status, ship_runs["n"]))
(clone / "src" / "hand.py").write_text("h = 1\n")
engine.run_flow(flow, Event("merge_decision", decision="merge"), merge_stages, context.build)
state = flow.flow_state()
h.test_result("the merge decision on a dirty tree stops at the merge stage, running no ship",
              state.status == "stopped" and state.stage == "merge" and ship_runs["n"] == 1, str(state))
engine.run_flow(flow, Event("resume", commit=True), merge_stages, context.build)
h.test_result("resume --commit at the merge stage commits the change and re-runs ship exactly once more",
              ship_runs["n"] == 2 and flow.flow_state().status == "merge_gate"
              and sh(["git", "show", "HEAD:src/hand.py"], clone) == "h = 1" and gitops.changed_files(clone) == [],
              "ships=%d status=%s" % (ship_runs["n"], flow.flow_state().status))

# -- on a dirty tree a release is refused until --commit; with --commit it is accepted on that stop -----
clone, flow = box("release-dirty")
engine.run_flow(flow, Event("start"), blocked_stages(), context.build)
h.test_result("setup: the blocked implement stop names the spec file",
              flow.flow_state().status == "stopped" and (flow.flow_state().stop.blocked or {}).get("files") == [SPEC],
              str(flow.flow_state().stop))
(clone / "src" / "hand.py").write_text("h = 1\n")
refused, _notice = engine.resume_refusal(flow, Event("resume", release=True, release_paths=(SPEC,)), context.build)
h.test_result("--release on that dirty stop is refused until the tree is committed",
              refused is not None and "uncommitted" in refused and "--commit" in refused, str(refused))
accepted, _notice = engine.resume_refusal(flow, Event("resume", release=True, release_paths=(SPEC,), commit=True),
                                          context.build)
h.test_result("--release with --commit is accepted on that dirty stop",
              accepted is None, str(accepted))

# -- no --release hint in a refusal outside the implement stage ---------------------------------
clone, flow = box("no-hint")


def fix_blocks(c: Any) -> StageResult:
    raise heal.blocked_stop(c, "fixer", BLOCKED, None, [])


fix_stages = dict(stages(), implement=lambda c: StageResult("done", {}),
                  review=lambda c: StageResult("done", {"fix_needed": True}), fix=fix_blocks)
engine.run_flow(flow, Event("start"), fix_stages, context.build)
state = flow.flow_state()
h.test_result("setup: the blocked stop is at the fix stage", state.status == "stopped" and state.stage == "fix",
              str(state))
rc, err = run_cli(["resume", "no-hint", "1"])
h.test_result("an unchanged-tree refusal at fix offers no --release hint",
              rc == 1 and "nothing changed" in err and "--release" not in err, "%s %r" % (rc, err))

# -- an answered park with a release, on a dirty tree, ends the release and keeps its role ------------
clone, flow = box("release-park")
script([{"output": BLOCKED}])
engine.run_flow(flow, Event("start"), stages(), context.build)
work.set_released(flow, [SPEC], owner="resume", role="implementer")
(clone / "src" / "hand.py").write_text("h = 1\n")
questions.apply_reply(context.build(flow), "blocked-spec-files: fixed")
engine.run_flow(flow, Event("answered"), stages(), context.build)
state = flow.flow_state()
blocked = (state.stop.blocked or {}) if state.stop is not None else {}
h.test_result("the dirty stop ends the release and records its files and role for a new --release",
              state.status == "stopped" and not work.resume_release_active(flow)
              and blocked.get("files") == [SPEC] and blocked.get("role") == "implementer",
              "%s %s" % (state.status, blocked))


def git_rc(args: List[str], cwd: Path) -> int:
    return subprocess.run(["git"] + args, cwd=str(cwd), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE).returncode


def refused_resume(flow: FlowDir, stages_: Dict[str, Any], event: Event) -> str:
    try:
        engine.run_flow(flow, event, stages_, context.build)
    except engine.ResumeRefused as exc:
        return str(exc)
    return ""


# -- a card release that parks, then meets a dirty tree, does not leave the files released ------------
clone, flow = box("card-release-dirty")
script([{"output": BLOCKED}])
engine.run_flow(flow, Event("start"), stages(), context.build)
flow.set_data("card_release", {"files": [SPEC]})
work.set_released(flow, [SPEC], owner="resume", role="implementer")
(clone / "src" / "hand.py").write_text("h = 1\n")
questions.apply_reply(context.build(flow), "blocked-spec-files: fixed")
engine.run_flow(flow, Event("answered"), stages(), context.build)
state = flow.flow_state()
screen = record.stop_screen(flow)
refusal_rel, _notice = engine.resume_refusal(
    flow, Event("resume", release=True, release_paths=(SPEC,)), context.build)
h.test_result("a card release that parks then meets a dirty tree: stop.released is empty and --release is offered",
              state.status == "stopped" and state.stop is not None and tuple(state.stop.released) == ()
              and "--release" in screen and "already applied" not in screen
              and (refusal_rel is None or "already applied" not in refusal_rel), "%s %s" % (state.status, screen))

# -- a legacy `released_by: resume` park, answered on a dirty tree, ends the release and keeps an other_file stop
clone, flow = box("legacy-release")
script([{"output": BLOCKED}])
engine.run_flow(flow, Event("start"), stages(), context.build)
fix = dict(flow.data("fix_progress") or {})
fix.update({"released": [SPEC], "released_by": "resume"})
flow.set_data("fix_progress", fix)
(clone / "src" / "hand.py").write_text("h = 1\n")
questions.apply_reply(context.build(flow), "blocked-spec-files: fixed")
engine.run_flow(flow, Event("answered"), stages(), context.build)
state = flow.flow_state()
blocked = (state.stop.blocked or {}) if state.stop is not None else {}
h.test_result("a legacy released_by resume park answered on a dirty tree ends the release and keeps other_file files",
              state.status == "stopped" and not work.resume_release_active(flow)
              and blocked.get("needs") == "other_file" and blocked.get("files") == [SPEC],
              "%s %s" % (state.status, blocked))

# -- a dirty other_file stop recorded with its dirty tree: a plain resume names the files and --commit ------
clone, flow = box("dirty-stop")


def _edits_then_blocks(c: Any) -> StageResult:
    (clone / "src" / "hand.py").write_text("h = 1\n")
    raise heal.blocked_stop(c, "implementer", BLOCKED, None, [])


engine.run_flow(flow, Event("start"), dict(stages(), implement=_edits_then_blocks), context.build)
refusal_plain, _notice = engine.resume_refusal(flow, Event("resume"), context.build)
h.test_result("a plain resume on an unchanged dirty blocked stop names the uncommitted files and --commit",
              flow.flow_state().status == "stopped" and refusal_plain is not None and "--commit" in str(refusal_plain)
              and "src/hand.py" in str(refusal_plain) and "nothing changed" not in str(refusal_plain),
              str(refusal_plain))

# -- resume --commit in the middle of a merge is refused, and HEAD does not move -------------------------
clone, flow = box("merge-conflict")
engine.run_flow(flow, Event("start"), blocked_stages(), context.build)
sh(["git", "checkout", "-q", "-b", "side"], clone)
(clone / SPEC).write_text("side\n")
sh(["git", "commit", "-qam", "side"], clone)
sh(["git", "checkout", "-q", "main"], clone)
(clone / SPEC).write_text("main\n")
sh(["git", "commit", "-qam", "main"], clone)
head = gitops.head_sha(clone)
git_rc(["merge", "--no-edit", "side"], clone)
h.test_result("setup: the merge conflicted and left MERGE_HEAD", git_rc(["rev-parse", "-q", "--verify", "MERGE_HEAD"], clone) == 0)
refused = refused_resume(flow, blocked_stages(), Event("resume", commit=True))
h.test_result("resume --commit in the middle of a merge is refused and HEAD does not move",
              "merge is in progress" in refused and gitops.head_sha(clone) == head
              and flow.flow_state().status == "stopped", refused)

# -- a cherry-pick conflict (no MERGE_HEAD) is refused too -----------------------------------------------
clone, flow = box("cherry-conflict")
engine.run_flow(flow, Event("start"), blocked_stages(), context.build)
sh(["git", "checkout", "-q", "-b", "side"], clone)
(clone / SPEC).write_text("side\n")
sh(["git", "commit", "-qam", "side"], clone)
side = gitops.head_sha(clone)
sh(["git", "checkout", "-q", "main"], clone)
(clone / SPEC).write_text("main\n")
sh(["git", "commit", "-qam", "main"], clone)
head = gitops.head_sha(clone)
git_rc(["cherry-pick", side], clone)
h.test_result("setup: the cherry-pick conflicted with CHERRY_PICK_HEAD and no MERGE_HEAD",
              git_rc(["rev-parse", "-q", "--verify", "CHERRY_PICK_HEAD"], clone) == 0
              and git_rc(["rev-parse", "-q", "--verify", "MERGE_HEAD"], clone) != 0)
refused = refused_resume(flow, blocked_stages(), Event("resume", commit=True))
h.test_result("resume --commit in the middle of a cherry-pick is refused and HEAD does not move",
              "cherry-pick is in progress" in refused and gitops.head_sha(clone) == head, refused)

# -- a rejecting pre-commit hook refuses --commit, keeps the stop, and is journaled and evented --------
clone, flow = box("hook-reject")
engine.run_flow(flow, Event("start"), blocked_stages(), context.build)
(clone / "src" / "hand.py").write_text("h = 1\n")
hook = clone / ".git" / "hooks" / "pre-commit"
hook.write_text("#!/bin/sh\necho 'rejected by hook' >&2\nexit 1\n")
hook.chmod(0o755)
head = gitops.head_sha(clone)
refused = refused_resume(flow, blocked_stages(), Event("resume", commit=True))
kinds = [(r.get("kind"), r.get("stage")) for r in flow.events()]
stop_now = flow.flow_state().stop
h.test_result("a rejecting pre-commit hook refuses --commit, keeps the stop, and journals it and writes an event",
              "could not commit" in refused and flow.flow_state().status == "stopped"
              and gitops.head_sha(clone) == head and ("error", "resume_commit") in kinds
              and "could not commit" in (flow.path / "journal.md").read_text()
              and stop_now is not None and any("could not commit" in t for t in stop_now.tried),
              refused)

# -- a file still dirty after the commit refuses the resume, and the commit's sha is journaled ------------
clone, flow = box("hook-dirty")
engine.run_flow(flow, Event("start"), blocked_stages(), context.build)
(clone / "src" / "hand.py").write_text("h = 1\n")
hook = clone / ".git" / "hooks" / "pre-commit"
hook.write_text("#!/bin/sh\necho touched >> src/keep.py\n")
hook.chmod(0o755)
head = gitops.head_sha(clone)
refused = refused_resume(flow, blocked_stages(), Event("resume", commit=True))
sha = gitops.head_sha(clone)
h.test_result("a file still dirty after --commit refuses the resume, names the commit, and journals its sha",
              sha != head and ("a commit %s was made" % sha) in refused and sha in (flow.path / "journal.md").read_text()
              and flow.flow_state().status == "stopped", refused)

# -- at the merge stage, a commit made by hand is re-shipped on a plain resume, not merged unjudged -------
clone, flow = box("merge-hand-commit")
ship_runs = {"n": 0}
merge_runs = {"n": 0}


def ship_recording_head(c: Any) -> StageResult:
    ship_runs["n"] += 1
    c.flow.set_data("ship", {"head": gitops.head_sha(clone)})
    return StageResult("done", {"fix_needed": False})


def merge_counting(c: Any) -> StageResult:
    merge_runs["n"] += 1
    return StageResult("done", {"fix_needed": False})


hand_stages = dict(stages(), ship=ship_recording_head, merge=merge_counting)
script([{"write_files": {"src/a.py": "a = 1\n"}, "output": DONE}])
engine.run_flow(flow, Event("start"), hand_stages, context.build)
(clone / "src" / "hand.py").write_text("h = 1\n")
engine.run_flow(flow, Event("merge_decision", decision="merge"), hand_stages, context.build)
sh(["git", "add", "-A"], clone)
sh(["git", "commit", "-qm", "hand commit"], clone)
engine.run_flow(flow, Event("resume"), hand_stages, context.build)
h.test_result("a commit made by hand at the merge stage is re-shipped on a plain resume, and merge does not run",
              ship_runs["n"] == 2 and merge_runs["n"] == 0 and flow.flow_state().status == "merge_gate",
              "ships=%d merges=%d status=%s" % (ship_runs["n"], merge_runs["n"], flow.flow_state().status))

h.summarize_and_exit()
