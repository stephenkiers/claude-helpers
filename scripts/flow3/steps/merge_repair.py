"""
The merge repair step (#1509). The merge stage hands off here when the full check fails at merge.

It never takes the merge line, never merges, never approves a head and never changes `merge_expect`. It does at
most one fixer round per run and returns {'again': True} when more work is left, so holds and shutdowns apply
between rounds. It returns {'merged': True} when the PR is already merged, and {} when the branch is green and the
merge gate should ask again. Main's own failures are not repaired here: they stop the flow as `base-red`.

The order on every entry: the PR state, a waiting check-file question, any round not yet judged, then the phase
(`compare`, `base_red`, or `repair`).
"""

from pathlib import Path
from typing import Any, Dict, List, Optional

from scripts.flow3 import (check_files, failing_files, gitops, heal, main_red, mainsweep, questions, record,
                           repair_record, repoconfig, suite_scan)
from scripts.flow3.context import Ctx
from scripts.flow3.steps import work
from scripts.flow3.types import CheckRun, FlowStop, StageResult
from scripts.workflow import check_queue

STAGE = "merge_repair"
MERGED_EDITS_MESSAGE = "Uncommitted repair edits, kept because the PR was already merged"
NOT_RECORDED = ("The hold on merges was not recorded, so other tickets can still try to merge. Resume this ticket "
                "to record it.")
HOLD_OFF = "This repo does not hold merges for a red main (check.sweep_every is 0)."
MAIN_MOVED = ("Main has moved past that commit, so no hold on merges was recorded for it. Resume this ticket to merge "
              "main in and check again.")
FORCE_CHECK = "`python3 -m scripts.flow3 main-check --force` checks main again."
WHILE_RED = ("`--while-red` skips only the hold on merges: the full check must still pass, so a ticket whose full "
             "check fails on main's failure cannot merge until main is fixed.")


# -- the PR -----------------------------------------------------------------------------------

def _pr_merged(ctx: Ctx) -> bool:
    """True when the PR is merged, False when open. A closed PR and an unreadable state stop the flow."""
    number = int(ctx.flow.get("pr") or ctx.flow.data("ship").get("pr") or 0)
    if not number:
        return False
    try:
        state = ctx.provider.pr_state(number)
    except Exception as exc:  # noqa: BLE001 - any failure to read it is the same: do not guess
        raise FlowStop("environment", "could not read the state of PR #%d, so the merge repair did not go on" % number,
                       evidence=str(exc)[:300], resumable=True)
    if state == "merged":
        return True
    if state == "closed":
        raise FlowStop("merge", "PR #%d is closed and not merged. Reopen the PR and resume, or put the ticket away."
                       % number)
    if state != "open":
        raise FlowStop("environment", "PR #%d has an unknown state: %s" % (number, state), resumable=True)
    return False


def _merged(ctx: Ctx) -> StageResult:
    """
    The PR is already merged: hand to the merge stage for its post-merge work. Uncommitted edits are committed on
    the branch first, so that stage counts them as never judged and keeps the branch.
    """
    wt = ctx.worktree
    if Path(wt).is_dir():
        try:
            if gitops.changed_files(wt):
                gitops.commit_all(wt, MERGED_EDITS_MESSAGE, hooks=ctx.cfg.commit_hooks)
        except (gitops.GitError, OSError) as exc:
            raise FlowStop("merge", "the PR is already merged, and the uncommitted edits in the worktree %s could not "
                                    "be committed; keep or remove them by hand, then resume" % wt,
                           evidence=str(exc)[:300])
    record.journal(ctx.flow, "The PR is already merged; the merge repair stopped working on it.")
    return StageResult("done", {"merged": True})


# -- checks -----------------------------------------------------------------------------------

def _fresh(ctx: Ctx) -> CheckRun:
    """Run the full check now, ignoring any recorded result, and record what it said."""
    run = heal.run_once(ctx, "full", ctx.cfg.check_full)
    if run.ok:
        return run if run.reused else heal._passed(ctx, run)
    heal._record_red(ctx, run)
    return run


def _base_synced(ctx: Ctx) -> bool:
    """False when the branch is still behind base (as ship._base_synced); read for the repaired head."""
    try:
        return not gitops.is_behind(ctx.worktree, "origin/" + ctx.cfg.base)
    except gitops.GitError:
        return False


def _record_tests(ctx: Ctx, proof: Optional[Dict[str, Any]]) -> None:
    """
    Refresh `gate_checks` for the repaired tree: the new tree and head, base_synced recomputed for that head, and the
    ticket's tests entry when they ran. The old tree's tests and fast entries are dropped. The uncollected list is
    carried forward (only files that still exist), so the merge scan gives the same answer before and after a repair;
    a collect entry is kept as "not checked again after the merge repair", with no pass claimed for the new tree.
    ship_fix is kept.
    """
    old = dict(ctx.flow.data("gate_checks") or {})
    wt = ctx.worktree
    checks: Dict[str, Any] = {}
    if proof is not None:
        files = [str(f) for f in proof.get("files") or []]
        tests: Dict[str, Any] = {"ok": True, "command": str(proof.get("command") or ""), "files": files,
                                 "reused": bool(proof.get("reused"))}
        # Ticket files wholly skipped on the repaired tree stay reported as skipped (ship does the same).
        skipped = suite_scan.ticket_skips(files, str(gitops.tree_id(wt)), ctx.flow.events())
        if skipped:
            tests["skipped_files"] = skipped
        checks["tests"] = tests
    kept = [str(f) for f in old.get("uncollected") or [] if (Path(wt) / str(f)).exists()]
    old_collect = (old.get("checks") or {}).get("collect")
    if isinstance(old_collect, dict):
        checks["collect"] = {"ok": None, "summary": "not checked again after the merge repair",
                             "unknown": [str(f) for f in old_collect.get("unknown") or []
                                         if (Path(wt) / str(f)).exists()]}
    record_out = {**old, "tree": str(gitops.tree_id(wt)), "head": gitops.head_sha(wt),
                  "base_synced": _base_synced(ctx), "checks": checks, "uncollected": kept}
    ctx.flow.set_data("gate_checks", record_out)


def _green_end(ctx: Ctx) -> StageResult:
    """
    The check is green. A change to a check file needs a person's approval for this head; then the ticket's own
    tests are proven on the repaired tree; then back to the merge gate. A file that only the merged-in main changed
    is not the repair's, so it is not asked about.
    """
    rec = repair_record.load(ctx.flow)
    wt = ctx.worktree
    head = gitops.head_sha(wt)
    # Only what a fixer round changed (both sides of a rename): a merged-in main change is never the repair's.
    # A file that is back to what it was before the first round that changed it is not asked about.
    first_pre: Dict[str, str] = {}
    for row in rec["rounds"]:
        for path in repair_record.round_files(ctx, row["n"]):
            first_pre.setdefault(path, row["pre"])
    files = [f for f, pre in first_pre.items()
             if gitops._git_rc(["diff", "--quiet", pre, head, "--", f], wt)[0] != 0]
    touched = check_files.changed(files, ctx.cfg)
    answered = rec["check_files"]
    if touched and not (answered["state"] == "allowed" and answered["head"] == head):
        return check_files.ask(ctx, touched)
    if _pr_merged(ctx):
        return _merged(ctx)
    before = gitops.head_sha(wt)
    proof: Any = None
    if repoconfig.has_tests(ctx.cfg):
        proof = work.prove_ticket_tests(ctx)  # a red stops as `check`; a resume reaches here again safely
    else:
        record.journal(ctx.flow, "The ticket's own tests were not run: check.tests is not set in flow.yaml.")
    if gitops.head_sha(wt) != before:
        return StageResult("done", {"again": True})  # the next pass checks the new head
    _record_tests(ctx, proof)
    repair_record.save(ctx.flow, phase="repaired", repaired_head=gitops.head_sha(wt))
    return StageResult("done", {})


# -- rounds -----------------------------------------------------------------------------------

def _commit_leftovers(ctx: Ctx, n: int) -> None:
    """Commit what a round left uncommitted; edits to protected paths are dropped first."""
    heal._salvage(ctx, [], work.protected_paths(ctx, role="fixer"),
                  "flow3 #%d: repair the full check (round %d)" % (ctx.issue, n))
    heal.require_clean(ctx.worktree)  # a commit that failed must not let unjudged edits pass


def _judged(flow: Any, n: int) -> bool:
    return any(row["n"] == n and row["judged"] for row in repair_record.load(flow)["rounds"])


def _post(flow: Any, n: int) -> str:
    return next((row["post"] for row in repair_record.load(flow)["rounds"] if row["n"] == n), "")


def _keep_post(ctx: Ctx, n: int) -> str:
    """
    The commit round `n` ended on, saved the first time it is known: a commit made by hand after it is then never
    judged or reverted as the round's.
    """
    post = _post(ctx.flow, n)
    if not post:
        post = gitops.head_sha(ctx.worktree)
        repair_record.end_round(ctx.flow, n, post, "")
    return post


def _judge_round(ctx: Ctx, n: int, pre: str) -> None:
    """Commit and judge round `n`'s test edits, `pre` to `post`. A weakening edit is reverted and stops the flow."""
    _commit_leftovers(ctx, n)
    post = _keep_post(ctx, n)
    at_post = gitops.head_sha(ctx.worktree) == post
    try:
        work.judge_fixer_test_edits(ctx, pre, "full", n, post=post)
    except FlowStop as stop:
        if stop.cls == "protected":  # judged: the edit is already reverted
            if at_post:  # no later commit, so the revert belongs to the round
                repair_record.end_round(ctx.flow, n, gitops.head_sha(ctx.worktree), "")
            repair_record.mark_judged(ctx.flow, n)
        raise
    repair_record.mark_judged(ctx.flow, n)


def _round(ctx: Ctx, current: CheckRun) -> StageResult:
    """One fixer round on the red `current`."""
    flow = ctx.flow
    wt = ctx.worktree
    if _pr_merged(ctx):
        return _merged(ctx)
    heal.require_clean(wt)  # before the round is counted
    number = repair_record.MAX_ROUNDS - repair_record.rounds_left(flow) + 1
    record.journal(flow, "Not merged. Repairing the full check, round %d of %d; merge line released"
                   % (number, repair_record.MAX_ROUNDS))
    pre = gitops.head_sha(wt)
    n = repair_record.begin_round(flow, pre)
    tried = list(repair_record.load(flow)["tried"])
    try:
        current, _ = heal.fixer_round(
            ctx, "full", ctx.cfg.check_full, current, work.check_fixer(ctx, [], judge=False), n, tried,
            check_queue.PRIORITY_NORMAL, False, False, verify=lambda: _judge_round(ctx, n, pre))
    except heal.Blocked:
        # The round stays unjudged: the resume judges its edits before anything else runs on the tree.
        _commit_leftovers(ctx, n)
        _keep_post(ctx, n)
        raise
    except Exception:
        if not _judged(flow, n):
            try:
                _judge_round(ctx, n, pre)
            except FlowStop as stop:
                if stop.cls == "protected":
                    raise
                # The judge could not run: the round stays unjudged, and the first error is the one to report.
        raise
    finally:
        repair_record.save(flow, tried=tried)
    repair_record.end_round(flow, n, gitops.head_sha(wt), "green" if current.ok else "still red")
    if not current.ok:
        return StageResult("done", {"again": True})
    if not current.reused:
        heal._passed(ctx, current)
    return _green_end(ctx)


def _pause_if_main_red(ctx: Ctx, current: CheckRun) -> None:
    """
    Before each round: another flow may have recorded main red since the comparison. A failure main already has stops
    this flow as base-red, and the resume goes on as after any base-red stop. Rounds already used stay counted.
    """
    try:
        main_red.pause_if_affected(ctx, current, list(repair_record.load(ctx.flow)["tried"]))
    except FlowStop as stop:
        red = mainsweep.current_red(Path(ctx.repo_root), int(ctx.cfg.check_sweep_every))
        if stop.cls == "base-red" and red is not None:
            repair_record.save(ctx.flow, phase="base_red", hold_recorded=True, base_sha=str(red.get("tip") or ""),
                               files=[str(f) for f in red.get("files") or []],
                               comparison={"verdict": "base", "reason": "main is recorded red with the same failure",
                                           "names": {}, "own": []})
        raise


def _repair(ctx: Ctx) -> StageResult:
    """Phase `repair`: green goes on to the gate; a red gets one more round, while one is left."""
    flow = ctx.flow
    rec = repair_record.load(flow)
    unfinished = [row for row in rec["rounds"] if not row["result"]]
    if unfinished or rec["phase"] == "gave_up":
        current = _fresh(ctx)
        for row in unfinished:
            repair_record.end_round(flow, row["n"], row["post"] or gitops.head_sha(ctx.worktree), "did not finish")
    else:
        current = heal._measure(ctx, "full", ctx.cfg.check_full)
        if current.ok and not current.reused:
            heal._passed(ctx, current)
    if current.ok:
        return _green_end(ctx)
    if repair_record.rounds_left(flow) <= 0:
        repair_record.save(flow, phase="gave_up")
        raise FlowStop("check", "the full check still fails at merge after %d repair rounds" % repair_record.MAX_ROUNDS,
                       evidence=current.output_path or None, tried=list(repair_record.load(flow)["tried"]))
    repair_record.save(flow, phase="repair")
    _pause_if_main_red(ctx, current)
    return _round(ctx, current)


# -- main's failures --------------------------------------------------------------------------

def _base_red_stop(ctx: Ctx) -> FlowStop:
    rec = repair_record.load(ctx.flow)
    found: Dict[str, Any] = rec["comparison"] or {}
    parts = ["main is red: these fail on main at %s too: %s" % (rec["base_sha"][:12], ", ".join(rec["files"]))]
    if found.get("own"):
        parts.append("this ticket's own failures, not on main: %s" % ", ".join(found["own"]))
    reason = "%s. Nothing was repaired and nothing was merged." % ". ".join(parts)
    every = int(ctx.cfg.check_sweep_every)
    if every <= 0:
        reason += " " + HOLD_OFF
    elif not rec["hold_recorded"]:
        reason += " " + (MAIN_MOVED if _main_moved(ctx, rec["base_sha"]) else NOT_RECORDED)
    red = mainsweep.current_red(Path(ctx.repo_root), every)
    if red is not None:
        reason += " " + mainsweep.fix_line(red)
    reason += " A resume after main is green goes on."
    if red is None:
        reason += " " + FORCE_CHECK
    reason += " " + WHILE_RED
    return FlowStop("base-red", reason, evidence=rec["output_path"] or None,
                    tried=list(rec["tried"]) + ["compared the failing files with main"])


def _report(ctx: Ctx) -> None:
    """Record main's red, so merges are held, and remember whether that worked."""
    rec = repair_record.load(ctx.flow)
    saved = mainsweep.report_red(Path(ctx.repo_root), ctx.cfg.base, rec["base_sha"], rec["files"],
                                 (rec["comparison"] or {}).get("names") or {}, rec["output_path"],
                                 "flow3 #%d" % ctx.issue)
    repair_record.save(ctx.flow, hold_recorded=saved)


def _main_at(ctx: Ctx, sha: str) -> bool:
    try:
        gitops.fetch(ctx.worktree)
        return gitops.git(["rev-parse", "origin/" + ctx.cfg.base], ctx.worktree) == sha
    except (gitops.GitError, OSError) as exc:
        raise FlowStop("environment", "could not read the main branch", evidence=str(exc)[:300], resumable=True)


def _main_moved(ctx: Ctx, sha: str) -> bool:
    """True when origin's base is readable and is no longer `sha`."""
    try:
        return not _main_at(ctx, sha)
    except FlowStop:
        return False


def _note_merged_main(ctx: Ctx) -> None:
    """Save `synced_head` when the branch now holds more of main than the approved head did."""
    wt = ctx.worktree
    base = "origin/" + ctx.cfg.base
    approved = repair_record.load(ctx.flow)["approved_head"]
    if gitops.git(["merge-base", "HEAD", base], wt) != gitops.git(["merge-base", approved, base], wt):
        repair_record.save(ctx.flow, synced_head=gitops.head_sha(wt))


def _resume_base_red(ctx: Ctx) -> StageResult:
    """Resume of a base-red stop: give the same stop while nothing changed, else merge main in and check again."""
    flow = ctx.flow
    rec = repair_record.load(flow)
    unmoved = _main_at(ctx, rec["base_sha"])
    if not rec["hold_recorded"] and unmoved:
        _report(ctx)
        rec = repair_record.load(flow)
    mainsweep.start_if_due(ctx)
    every = int(ctx.cfg.check_sweep_every)
    still_red = mainsweep.current_red(Path(ctx.repo_root), every) is not None and not main_red.is_fix_ticket(ctx)
    if still_red or (unmoved and (every <= 0 or not rec["hold_recorded"])):
        raise _base_red_stop(ctx)
    if _pr_merged(ctx):
        return _merged(ctx)
    heal.sync_base(ctx)
    _note_merged_main(ctx)
    run = _fresh(ctx)
    if run.ok:
        return _green_end(ctx)
    repair_record.save(flow, phase="compare", comparison=None, output_path=run.output_path, rerun_done=False)
    return _compare(ctx)


def _own_failures(found: Any) -> List[str]:
    """The ticket's own failures, by test name where known."""
    out: List[str] = []
    for f in found.branch_files:
        names = found.branch_only_names.get(f) or []
        if names:
            out.extend(failing_files.test_key(n) if "::" in n else "%s: %s" % (f, failing_files.test_key(n)) for n in names)
        elif f not in found.base_files:
            out.append(f)
    return out


def _compare(ctx: Ctx) -> StageResult:
    """Phase `compare`: whose failure is it? Main's stops the flow; everything else is repaired."""
    flow = ctx.flow
    wt = ctx.worktree
    repair_record.save(flow, phase="compare")
    record.journal(flow, "Not merged. Finding out whose failure it is; merge line released")
    path = repair_record.load(flow)["output_path"]
    if not path or not Path(path).is_file():
        run = _fresh(ctx)
        if run.ok:
            return _green_end(ctx)
        path = run.output_path
        repair_record.save(flow, output_path=path)
    saved = CheckRun(ok=False, command=ctx.cfg.check_full, mode="full", exit_code=1, timed_out=False,
                     duration_secs=0.0, tree="", output_path=path, trimmed="")
    named = failing_files.name_files(failing_files._text(saved), failing_files._truncated(saved), wt, ctx.cfg)
    try:
        gitops.fetch(wt)
        base_sha = gitops.git(["merge-base", "HEAD", "origin/" + ctx.cfg.base], wt)
    except (gitops.GitError, OSError) as exc:
        raise FlowStop("environment", "could not find the main commit the branch holds", evidence=str(exc)[:300],
                       resumable=True)
    repair_record.save(flow, base_sha=base_sha, unnameable=[] if named.files else [named.reason])

    if named.reason:
        verdict, reason = "unknown", named.reason
        found = None
    else:
        found = failing_files.compare(ctx, named.files, base_sha)
        verdict, reason = found.verdict, found.reason
    repair_record.save(flow, comparison={"verdict": verdict, "reason": reason}, files=list(named.files))

    if verdict == "not_reproduced" and not repair_record.load(flow)["rerun_done"]:
        repair_record.save(flow, rerun_done=True)
        if _fresh(ctx).ok:
            return _green_end(ctx)
    elif found is not None and verdict in ("base", "mixed") and not main_red.is_fix_ticket(ctx):
        repair_record.save(flow, phase="base_red", files=list(found.base_files), hold_recorded=False,
                           comparison={"verdict": verdict, "reason": reason, "names": found.base_names,
                                       "own": _own_failures(found) if verdict == "mixed" else []})
        _report(ctx)
        raise _base_red_stop(ctx)

    repair_record.save(flow, phase="repair")
    return _repair(ctx)


# -- the step ---------------------------------------------------------------------------------

def run(ctx: Ctx) -> StageResult:
    """One pass of the merge repair. At most one fixer round."""
    flow = ctx.flow
    if _pr_merged(ctx):
        return _merged(ctx)

    rec = repair_record.load(flow)
    if not rec["approved_head"]:
        repair_record.start(flow, gitops.head_sha(ctx.worktree), "the full check failed at merge", [], "")
        rec = repair_record.load(flow)

    if rec["check_files"]["state"] == "waiting":
        check_files.settle(ctx)
        # Still waiting with its card open: nothing goes on. With no card left, the green end asks again.
        if repair_record.load(flow)["check_files"]["state"] == "waiting" and questions.open_batch(flow) is not None:
            return StageResult("needs_human", {})

    for row in repair_record.load(flow)["rounds"]:
        if not row["judged"]:
            _judge_round(ctx, row["n"], row["pre"])

    rec = repair_record.load(flow)
    if rec["phase"] == "base_red":
        return _resume_base_red(ctx)
    if rec["phase"] == "compare" or rec["comparison"] is None:
        return _compare(ctx)
    return _repair(ctx)
