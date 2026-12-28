"""
The merge repair step. The merge stage hands off here when the full check fails at merge. This step repairs the
branch, one fixer round per run, and returns to merge with {'merged': True} only when the PR is already merged,
or {} when the branch is green and the merge gate should take over. It never merges, never approves a head, and
never changes `merge_expect`. Main-branch reds are not repaired here: they stop the flow as `base-red`.
"""

from typing import Any, List

from scripts.flow3 import check_files, failing_files, gitops, heal, mainsweep, repair_record
from scripts.flow3.context import Ctx
from scripts.flow3.provider import ProviderError
from scripts.flow3.steps import work
from scripts.flow3.types import FlowStop, StageResult

STAGE = "merge_repair"


def _pr_number(ctx: Ctx) -> int:
    return int(ctx.flow.get("pr") or ctx.flow.data("ship").get("pr") or 0)


def _pr_merged(ctx: Ctx) -> bool:
    """True when the PR is already merged. A provider failure stops the flow rather than guessing."""
    number = _pr_number(ctx)
    if not number:
        return False
    try:
        return ctx.provider.pr_state(number) == "merged"
    except ProviderError as exc:
        raise FlowStop("runner", "could not read the PR state before the merge repair went on", evidence=str(exc)[:300])


def _keep_uncommitted_if_merged(ctx: Ctx) -> None:
    """The PR is already merged: keep any uncommitted repair edits in a commit rather than lose them."""
    if not gitops.changed_files(ctx.worktree):
        return
    gitops.commit_all(ctx.worktree, "flow3 #%d: Uncommitted repair edits, kept because the PR was already merged"
                      % ctx.issue)


def _green_end(ctx: Ctx, rec: dict) -> StageResult:
    """The check is green. Ask a person before a repair may keep a change to a check file, then hand back to merge."""
    approved = rec["approved_head"]
    head = gitops.head_sha(ctx.worktree)
    files: List[str] = gitops.diff_names(ctx.worktree, approved, head) if approved and approved != head else []
    touched = check_files.changed(files, ctx.cfg)
    if touched:
        if _pr_merged(ctx):
            _keep_uncommitted_if_merged(ctx)
            return StageResult("done", {"merged": True})
        repair_record.save(ctx.flow, phase="repaired")
        return check_files.ask(ctx, touched)
    repair_record.save(ctx.flow, phase="repaired")
    return StageResult("done", {})


def _compare_with_main(ctx: Ctx, run: Any) -> Any:
    """Name the failing test files and compare them with main's failure at the base."""
    base_sha = str(ctx.flow.data("worktree").get("base_sha") or "")
    output = failing_files._text(run)
    named = failing_files.name_files(output, failing_files._truncated(run), ctx.worktree, ctx.cfg)
    return failing_files.compare(ctx, named.files, base_sha), named


def run(ctx: Ctx) -> StageResult:
    """One step of the merge repair. Returns {'again': True} after one fixer round, so the next run re-checks."""
    wt = ctx.worktree
    flow = ctx.flow

    if _pr_merged(ctx):
        _keep_uncommitted_if_merged(ctx)
        return StageResult("done", {"merged": True})

    rec = repair_record.load(flow)
    state = rec.get("check_files", {}).get("state") if isinstance(rec.get("check_files"), dict) else None
    if state == "waiting":
        check_files.settle(ctx)
        rec = repair_record.load(flow)
        if rec.get("check_files", {}).get("state") == "waiting":
            return StageResult("needs_human", {})
    if state == "undone":
        raise FlowStop("protected", "the person undid the merge repair's change to check files; nothing merges")

    if not rec.get("approved_head"):
        head = gitops.head_sha(wt)
        repair_record.start(flow, head, "the full check failed at merge", [], "")
        rec = repair_record.load(flow)

    tried: List[str] = []
    run_full = heal.check(ctx, "full", fixer=None, raise_on_fail=False, tried=tried)
    if run_full.ok:
        if rec.get("phase") == "repair" and not repair_record.load(flow)["rounds"]:
            repair_record.save(flow, phase="repaired", rerun_done=True)
            return StageResult("done", {})
        return _green_end(ctx, repair_record.load(flow))

    verdict, named = _compare_with_main(ctx, run_full)
    repair_record.save(flow, phase="compare", comparison=str(verdict.verdict), files=list(named.files),
                       unnameable=bool(getattr(named, "reason", "") and not named.files))

    if verdict.verdict == "base":
        base_sha = str(flow.data("worktree").get("base_sha") or "")
        mainsweep.report_red(ctx.repo_root, base_sha, gitops.head_sha(wt), list(named.files), list(named.names),
                             run_full.output_path, "merge repair")
        repair_record.save(flow, phase="base_red", hold_recorded=True)
        raise FlowStop("base-red", "main is red on the same tests: the branch did not cause this failure and the "
                                   "merge repair does not fix main",
                       evidence=run_full.output_path, resumable=True)

    if repair_record.rounds_left(flow) <= 0:
        repair_record.save(flow, phase="gave_up")
        raise FlowStop("check", "the full check still fails at merge after %d repair rounds"
                       % repair_record.MAX_ROUNDS, evidence=run_full.output_path,
                       tried=list(tried) + ["%d merge repair rounds" % repair_record.MAX_ROUNDS])

    pre = gitops.head_sha(wt)
    n = repair_record.begin_round(flow, pre)
    fixer = work.check_fixer(ctx, [])
    fixer(run_full, n)
    post = gitops.head_sha(wt)
    repair_record.end_round(flow, n, post, "fixed" if post != pre else "no change")
    repair_record.save(flow, phase="repair")
    return StageResult("done", {"again": True})
