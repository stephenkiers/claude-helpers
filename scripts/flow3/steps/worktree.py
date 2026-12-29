"""
The worktree stage (PLAN.md section 7.1).

Order: the ticket's requirements are met (origin is fetched first only when a closed requirement needs its merge
checked), the human steps are synced, the suitability check and the human-steps panel are applied, then origin is
fetched, the ticket worktree and branch are cut from the fetched base, and the install runs. The base is assumed green (FEEDBACK.md entry 1). A repo that sets `check.base: true` also runs its fast check
once on the untouched base, and a red base is then a stop before any model is spent.

A steps-only ticket (confirmed on the panel as "Only these steps") never reaches the worktree: it is finished once
no step is open, by closing its issue.
"""

import time
from typing import Any, Dict, List, Optional, cast

from scripts.flow3 import (deps, gitops, heal, human_steps, main_red, merge_evidence, questions, record,
                           suitability)
from scripts.flow3.context import Ctx
from scripts.flow3.provider import Issue, ProviderError
from scripts.flow3.steps import common
from scripts.flow3.types import HUMAN_ANSWER, FlowStop, StageResult


# The id of the suitability card, and the two options it offers.
SUITABILITY_CARD = "suitability"
BUILD = "build"
DONT_BUILD = "dont_build"


def _read_issue(ctx: Ctx) -> Issue:
    """The ticket's issue from the provider; a failed read is a dependency stop, as it always was."""
    try:
        return ctx.provider.get_issue(ctx.issue)
    except ProviderError as exc:
        raise FlowStop("dependency", "issue #%d could not be read (%s)" % (ctx.issue, exc),
                       tried=["read issue #%d from the provider" % ctx.issue])


def _check_dependencies(ctx: Ctx, issue: Issue) -> List[deps.Verdict]:
    """Raise FlowStop("dependency") for the first requirement that is not met. Returns the verdicts checked, each
    with its `why`, so the step record says how a requirement was met (merged, closed, override).

    Uses the same verdicts as Tower (deps.met), over the union of every requirement source. Origin is fetched only
    when a merge check is needed, so a ticket that waits on a person costs no fetch.
    """
    near = tuple(getattr(issue, "near_misses", ()) or ())
    if near:
        record.journal(ctx.flow, "Warning: these dependency lines were NOT read as dependencies, so the order "
                       "they name is not enforced: %s. Write each as 'Depends on #N' with nothing else on the "
                       "line. The flow continues." % "; ".join(near))
    gathered = merge_evidence.gather(ctx.repo, ctx.issue, ctx.provider, ctx.repo_root, ctx.cfg.base,
                                     ctx.cfg.deps_strict_closed, body=issue.body,
                                     refresh=lambda: gitops.fetch(ctx.repo_root))
    if gathered["unread"]:
        raise FlowStop("dependency", "; ".join(gathered["unread"]) + "; retry once the provider answers",
                       tried=["read the blocked-by links of #%d from the provider" % ctx.issue])
    edges = gathered["edges"]["edges"]
    conflicts = {c["issue"]: c for c in gathered["edges"]["conflicts"]}
    evidence = gathered["evidence"]
    verdicts = deps.verdicts([e["issue"] for e in edges], evidence)
    for edge, verdict in zip(edges, verdicts):
        if verdict["met"]:
            continue
        n = edge["issue"]
        provenance = edge["provenance"]
        where = ""
        conflict = conflicts.get(n)
        if conflict is not None and conflict["kind"] == "source-only":
            where = " (in %s, not in the stored requirements)" % ", ".join(conflict["sources"])
        raise FlowStop("dependency", "issue #%d requires #%d (%s): %s%s"
                       % (ctx.issue, n, provenance, verdict["message"], where),
                       tried=["read #%d and its merge evidence" % n])
    return verdicts


# -- human steps ------------------------------------------------------------------------------

_corrupt = common.corrupt
_guard = common.guard


# -- the suitability gate --------------------------------------------------------------------

def _judgement_of(rec: Dict[str, Any]) -> suitability.Judgement:
    """The judgement a stored record holds (no cause: a stored verdict is not a failed check)."""
    kind = rec.get("ticket_kind")
    return suitability.Judgement(verdict=cast(suitability.Verdict, rec.get("verdict")), ticket_kind=kind if kind else None,
                                 reason=str(rec.get("reason") or ""),
                                 steps=tuple(s if isinstance(s, dict) else {"do": str(s), "bring_back": "", "when": "before_build"}
                                             for s in rec.get("steps") or []), cause="", more=bool(rec.get("more")))


def _record_of(text_sha: str, j: suitability.Judgement, state: str) -> Dict[str, Any]:
    return {"state": state, "text_sha": text_sha, "verdict": j.verdict, "ticket_kind": j.ticket_kind,
            "reason": j.reason, "steps": [dict(s) for s in j.steps], "more": bool(j.more), "override_sha": ""}


def _check_card(ctx: Ctx, j: suitability.Judgement) -> Dict[str, Any]:
    """The human-only card for an unsure or has_human_steps verdict. Built in code, never by a model."""
    decision = "Should flow3 build this?"
    if j.verdict == "has_human_steps":
        why = ("This ticket mixes work flow3 can do with steps only a person can do. The steps:\n"
               + "\n".join("- %s" % s["do"] for s in j.steps))
        recommended = BUILD
    elif j.verdict == "unsure":
        why = ("The check could not tell what kind of work this ticket asks for. The reason given: \"%s\"."
               % (j.reason or "none given"))
        recommended = DONT_BUILD
    else:
        raise ValueError("a %s verdict has no suitability card" % j.verdict)
    title = str(ctx.flow.get("title") or "")
    return {
        "id": SUITABILITY_CARD,
        "stage": "worktree",
        "kind": "behaviour",
        "reversible": True,
        "ticket": {"issue": ctx.issue, "title": title, "purpose": title, "stage": "worktree"},
        "decision": decision,
        "why": why,
        "options": [
            {"id": BUILD, "label": "Build it", "consequence": "flow3 continues this ticket as normal."},
            {"id": DONT_BUILD, "label": "Don't build it",
             "consequence": "flow3 stops this ticket as not for flow3; you can still run it anyway later."},
        ],
        "experts": [{"who": "suitability check", "favours": recommended, "why": why}],
        "before": {"principles": [], "decisions": []},
        "recommended": recommended,
        "while_waiting": "This ticket is parked at worktree; other tickets continue.",
        "risk": "", "outcome": "", "impact": "", "covers": [], "open_point": "",
        "panel": False, "reasoning": None, "revisit": None, "principle_pick": None,
        "themes": ["suitability"], "from_fact": False, "proposal": None, "no_proposal": "",
        "must_ask": True, "human_only": True, "status": "open", "answer": None,
    }


def _park(ctx: Ctx, j: suitability.Judgement) -> StageResult:
    """Save the human-only card for this verdict and wait for the answer."""
    human_steps.leave_gate(ctx.flow, "before_build")  # the flow now waits on the card, not on its steps
    questions.save_human_cards(ctx, "worktree", [_check_card(ctx, j)])
    return StageResult("needs_human")


def _act(ctx: Ctx, j: suitability.Judgement, issue: Issue, listed: int) -> Optional[StageResult]:
    """
    Carry out a verdict: None to continue, a stop for not_fit, a parked card for unsure or has_human_steps.
    The panel comes first: a ticket with listed or found steps to confirm is asked on the steps panel, not stopped.
    A checklist-only ticket never reaches here (it returns early in _suitability_gate), so checklist_only is False.
    """
    found = [dict(s) for s in j.steps]
    if human_steps.needs_panel(j.verdict, j.ticket_kind, listed=listed, found=len(found), checklist_only=False):
        _guard(human_steps.propose, ctx.flow, found, preselect_build=j.ticket_kind == "mixed",
               text_sha=suitability.steps_sha(issue), more=j.more)
        return None
    if j.verdict == "fit":
        return None
    if j.verdict == "not_fit":
        raise FlowStop("not_fit", "Not something to run in flow3: looks like %s. %s"
                       % (suitability.LOOKS_LIKE[str(j.ticket_kind)], j.reason))
    return _park(ctx, j)


def _fresh_check(ctx: Ctx, issue: Issue, text: str, truncated: bool, text_sha: str) -> suitability.Judgement:
    """One check on this text; the record is stored before the verdict is acted on."""
    j = suitability.judge(ctx, text, truncated, listed=suitability.listed_count(issue))
    suitability.write(ctx.flow, _record_of(text_sha, j, "judged"), cause=j.cause, error=j.error)
    return j


def _answered(ctx: Ctx, issue: Issue, rec: Dict[str, Any], text: str, truncated: bool, text_sha: str,
              answer: Any, listed: int) -> Optional[StageResult]:
    """The card was answered. The answer counts only for the text that was judged."""
    if rec.get("text_sha") != text_sha:
        ctx.flow.event("suitability", note="answer discarded: ticket changed", text_sha=text_sha,
                       judged_sha=rec.get("text_sha"))
        return _act(ctx, _fresh_check(ctx, issue, text, truncated, text_sha), issue, listed)
    option = str(getattr(answer, "option_id", "") or "")
    if option == BUILD:
        suitability.write(ctx.flow, dict(rec, state="overridden", override_sha=text_sha))
        ctx.flow.event(HUMAN_ANSWER, stage="worktree", question=SUITABILITY_CARD, option=BUILD)
        return None
    if option == DONT_BUILD:
        suitability.write(ctx.flow, dict(rec, state="declined"))
        ctx.flow.event(HUMAN_ANSWER, stage="worktree", question=SUITABILITY_CARD, option=DONT_BUILD)
        raise FlowStop("not_fit", "Not something to run in flow3: you chose not to build this.")
    note = str(getattr(answer, "text", "") or "").strip() if not option else ""
    if not note:
        return _act(ctx, _judgement_of(rec), issue, listed)  # no written answer: the card is asked again
    j = suitability.judge(ctx, text, truncated, note=note, listed=suitability.listed_count(issue))
    suitability.write(ctx.flow, _record_of(text_sha, j, "judged"), cause=j.cause, error=j.error)
    ctx.flow.event(HUMAN_ANSWER, stage="worktree", question=SUITABILITY_CARD, option="", note=note[:200])
    if j.verdict == "fit":
        return None
    return _act(ctx, j, issue, listed)


def _suitability_gate(ctx: Ctx, issue: Issue, listed: int) -> Optional[StageResult]:
    """
    The one check a new flow gets (docs/tower/USING.md "not for flow3"). Returns None to continue, or the parked
    result when a human-only card waits. Raises FlowStop("not_fit") for a not-fit ticket. Old flows (no record) skip it.
    A checklist-only ticket is never judged: it goes to the steps panel, and the check is not called.
    """
    text, truncated = suitability.ticket_text(issue, ctx.cfg.comments_trust_org_members)
    text_sha = suitability.text_sha(text)
    if human_steps.checklist_only(issue.body or ""):
        _guard(human_steps.propose, ctx.flow, [], preselect_build=False, text_sha=suitability.steps_sha(issue))
        return None
    rec = suitability.read(ctx.flow)
    if rec is None:
        return None
    state = rec.get("state")
    if state == "overridden" and rec.get("override_sha") == text_sha:
        return None
    batch = questions.open_batch(ctx.flow)
    if batch is not None and batch.get("stage") == "worktree" and any(
            c.get("id") == SUITABILITY_CARD for c in batch.get("cards") or []):
        if any(c.get("status") == "open" for c in batch["cards"]):
            return StageResult("needs_human")
        answer = questions.take_answers(ctx, "worktree").get(SUITABILITY_CARD)
        return _answered(ctx, issue, rec, text, truncated, text_sha, answer, listed)
    if state in ("judged", "declined") and rec.get("text_sha") == text_sha:
        if state == "declined":
            raise FlowStop("not_fit", "Not something to run in flow3: you chose not to build this.")
        return _act(ctx, _judgement_of(rec), issue, listed)
    return _act(ctx, _fresh_check(ctx, issue, text, truncated, text_sha), issue, listed)


# -- the steps gate ---------------------------------------------------------------------------

def _write_steps_record(ctx: Ctx) -> None:
    """The audit record of a steps-only ticket: each step and how it ended (never a pasted result)."""
    sections = record.human_steps_sections(ctx.flow)
    if sections:
        record.write_step_record(ctx.flow, "worktree", sections)


def _finish_steps_only(ctx: Ctx, issue: Issue, book: human_steps.Book) -> StageResult:
    """A steps-only ticket with no open step is finished by closing its issue. Never a worktree, never a model."""
    finished = book.outcome == "finished" or any(s.status == "done" for s in book.steps)
    if not finished:
        raise FlowStop("human", "no step was done, so this ticket is not met and nothing was built (outcome: %s)"
                       % (book.outcome or "none"),
                       tried=["left the ticket open for the steps to be done"])
    if (issue.state or "").lower() == "closed":
        _write_steps_record(ctx)
        return StageResult("done", {"steps_only": True})
    try:
        ctx.provider.close_issue(ctx.issue)
    except ProviderError as exc:
        try:
            state = ctx.provider.get_issue(ctx.issue).state
        except ProviderError:
            state = ""
        if (state or "").lower() != "closed":
            raise FlowStop("environment", "could not close issue #%d (%s); resume will try again" % (ctx.issue, exc),
                           tried=["close issue #%d" % ctx.issue], resumable=True)
    _write_steps_record(ctx)
    return StageResult("done", {"steps_only": True})


def _steps_gate(ctx: Ctx, issue: Issue, text_sha: str) -> Optional[StageResult]:
    """
    The human-steps gate before the worktree. None to continue to the fetch; needs_human while steps block or the
    panel waits; done for a steps-only ticket that is finished.

    The panel's fingerprint (`suitability.steps_sha`) covers the title and body only (F11): a new comment does not make the panel ask again or clear
    a "don't build" answer. `text_sha` is the suitability check's own fingerprint (comments included), used only for
    the check's records.
    """
    steps_sha = suitability.steps_sha(issue)
    book = _guard(human_steps.load, ctx.flow)
    if book.steps_only and book.asked_sha != steps_sha:
        # The answer was given for other text: ask again for this text.
        book = _guard(human_steps.propose, ctx.flow, [], preselect_build=False, text_sha=steps_sha)
    if book.build == DONT_BUILD and book.asked_sha == steps_sha:
        rec = dict({"verdict": None, "ticket_kind": None, "reason": "", "steps": [], "override_sha": ""},
                   **(suitability.read(ctx.flow) or {}))
        if not (rec.get("state") == "overridden" and rec.get("override_sha") == text_sha):
            rec.update(state="declined", text_sha=text_sha)
            if rec.get("verdict") not in suitability.VERDICTS:
                rec["verdict"] = "not_fit"  # never judged: a declined record still needs a readable verdict
            suitability.write(ctx.flow, rec)
            ctx.flow.event(HUMAN_ANSWER, stage="worktree", question=SUITABILITY_CARD, option=DONT_BUILD)
            raise FlowStop("not_fit", "Not something to run in flow3: you chose not to build this.")
        # Run anyway overrode the answer: store 'build', not None, so the panel is not asked again for this text.
        book = _guard(human_steps.replace_dont_build, ctx.flow, BUILD)
    elif book.build == DONT_BUILD:
        # The ticket text changed after the answer, so the decline does not apply: clear the answer, so the open
        # steps block the gate again and the flow is not resumable as a turned-down ticket.
        book = _guard(human_steps.replace_dont_build, ctx.flow, None)
    blocked = _guard(human_steps.enter_gate, ctx.flow, "before_build")
    book = _guard(human_steps.load, ctx.flow)
    if blocked or book.proposal is not None:
        return StageResult("needs_human")
    if book.steps_only:
        return _finish_steps_only(ctx, issue, book)
    return None


def run(ctx: Ctx) -> StageResult:
    """Prepare the ticket worktree. Safe to re-enter: a finished stage returns at once."""
    done = ctx.flow.data("worktree")
    if done.get("base_check") in ("passed", "skipped", "red") and ctx.flow.get("worktree"):
        return StageResult("done", {})

    fetched_at = time.time()  # taken before the issue is read, so a stale read cannot overwrite a newer sync
    issue = _read_issue(ctx)
    deps_checked = _check_dependencies(ctx, issue)
    _guard(human_steps.sync, ctx.flow, issue, fetched_at=fetched_at)  # adds newly listed steps; the gates below read the record again
    listed = len(human_steps.parse(issue.body or "")[0])
    parked = _suitability_gate(ctx, issue, listed)
    if parked is not None:
        return parked
    text, _truncated = suitability.ticket_text(issue, ctx.cfg.comments_trust_org_members)
    steps_result = _steps_gate(ctx, issue, suitability.text_sha(text))
    if steps_result is not None:
        return steps_result

    base = ctx.cfg.base
    base_ref = "origin/%s" % base
    gitops.fetch(ctx.repo_root)
    slug = str(ctx.flow.get("slug") or "flow")
    path = gitops.worktree_path_for(ctx.repo_root, ctx.issue, slug)
    branch = "flow3/%d-%s" % (ctx.issue, slug)
    try:
        gitops.create_worktree(ctx.repo_root, path, branch, base_ref)
    except gitops.GitError as exc:
        raise FlowStop("environment", "could not create the ticket worktree: %s" % exc,
                       tried=["git worktree add %s from %s" % (path, base_ref)])
    ctx.flow.set("worktree", str(path))
    ctx.flow.set("branch", branch)
    ctx.flow.set("base", base)
    base_sha = gitops.git(["merge-base", base_ref, "HEAD"], path)

    installed = False
    if ctx.cfg.install:
        # heal.install settles what the install writes (a rewritten lockfile is committed), so the tree is clean
        # for the next stage and the base check.
        run = heal.install(ctx, [])
        ctx.flow.event("install", ok=run.ok, exit_code=run.exit_code, timed_out=run.timed_out,
                       output=run.output_path)
        if not run.ok:
            raise FlowStop("environment", "the install command failed (%s)" % ctx.cfg.install,
                           evidence=run.output_path, tried=["ran `%s` (exit %d)" % (ctx.cfg.install, run.exit_code)])
        installed = True

    # The base is assumed green. Only a repo that sets `check.base: true` pays for a check here.
    base_line = "- Check on the untouched base: not run (the base is assumed green)."
    base_check = "passed" if ctx.cfg.check_base else "skipped"
    if ctx.cfg.check_base:
        check = heal.check(ctx, "fast", fixer=None, raise_on_fail=False)
        if check.ok:
            base_line = "- Fast check on the untouched base: passed%s." % (
                " (reused a recorded pass)" if check.reused and check.ok else "")
        elif main_red.is_fix_ticket(ctx):
            # #1509: the fix ticket is the one flow that builds on a red main, to repair it.
            base_check = "red"
            base_line = ("- Fast check on the untouched base: failed. The base is red, and this ticket is fixing it "
                         "(main is frozen until it is green).")
        else:
            frozen = main_red.frozen_line(ctx)
            raise FlowStop("base-red", "%s fails its own check before any change%s" % (base, " " + frozen if frozen else ""),
                           evidence=check.output_path or None,
                           tried=["ran `%s` on the untouched base" % check.command]
                           + (["ran the install command first"] if installed else []))

    value: Dict[str, Any] = {"base_sha": base_sha, "installed": installed, "base_check": base_check}
    ctx.flow.set_data("worktree", value)
    sections = [
        ("Given", "Issue #%d: %s" % (ctx.issue, ctx.flow.get("title"))),
        ("Did", "\n".join([
            "- Dependencies: %s" % (", ".join("#%d (%s)" % (v["issue"], v["why"]) for v in deps_checked) if deps_checked else "none"),
            "- Fetched origin and created branch `%s` at `%s` from `%s` (%s)." % (branch, path, base_ref, base_sha[:12]),
            "- Install: %s." % ("ran `%s`" % ctx.cfg.install if installed else "none configured"),
            base_line,
        ])),
    ]
    record.write_step_record(ctx.flow, "worktree", sections)
    record.journal(ctx.flow, "Worktree ready at %s on branch %s; %s." % (
        path, branch, "the base passes its own check" if ctx.cfg.check_base else "the base was not checked"))
    return StageResult("done", {})
