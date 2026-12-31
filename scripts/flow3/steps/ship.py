"""
The ship stage (PLAN.md section 7.7): commit, check, push, and open the pull request.

The push is a normal push. The PR text comes from one cheap call, with a plain rendering of the plan as
the fallback, so shipping never fails for want of prose. A re-ship after a send-back finds the PR that
already exists and reuses it.
"""

import time
from typing import Any, Dict, List, Optional, Set, Tuple

from scripts.flow3 import (checks, collection, finding_summary, gitops, heal, human_steps, main_red, prompts, questions,
                           record, schemas, suite_scan, ticket_metrics)
from scripts.flow3.context import Ctx
from scripts.flow3.provider import PullRequest
from scripts.flow3.steps import implement, review, work
from scripts.flow3.types import CallSpec, CheckRun, FlowStop, StageResult

STAGE = "ship"
MAX_QUESTION_ROUNDS = 3
# How many times the ticket's tests and the fast check are proved and run, as the code may still move under them.
MAX_PASSES = 3
_MAX_TITLE = 100
_SAME_COMMAND_REASON = "the same command as the full check, which runs right before merging"
_OPENED_BEFORE_FULL = ("This pull request was opened before the full suite ran. The full suite must pass right before "
                       "merging.")


def _plan(ctx: Ctx) -> Dict[str, Any]:
    plan = ctx.flow.data("plan").get("plan")
    return plan if isinstance(plan, dict) else {}


def _units(plan: Dict[str, Any]) -> List[str]:
    return [str(u.get("title") or u.get("id") or "") for u in plan.get("units") or [] if isinstance(u, dict)]


_MAX_FIELD = 400


def _clean(value: Any, cap: int = _MAX_FIELD) -> str:
    """
    A model-written field made safe for a pull request body: one line, no @mentions, no links or HTML, and
    cut at `cap` characters. The words are kept; only the markup that would ping people, link out or inject
    HTML is escaped.
    """
    text = " ".join(str(value if value is not None else "").split())
    if len(text) > cap:  # cut before escaping, so an escape sequence is never split
        text = text[:cap - 1].rstrip() + "…"
    text = text.replace("\\", "\\\\").replace("<", "\\<").replace(">", "\\>").replace("[", "\\[")
    text = text.replace("]", "\\]").replace("`", "\\`").replace("@", "\\@")
    text = text.replace("://", "\\://")
    return text or "(none)"


def _left(ctx: Ctx) -> List[str]:
    """
    Every review finding this change does not fix, across all rounds, one line each with its full title and
    reason: the open ones (not fixed, or a measurement nobody ran) and the deferred ones with their reason.
    Built from the records, never by a model, so the PR text cannot claim nothing is left when something is.
    Every model-written field goes through _clean, so the list cannot ping people or inject markup.
    """
    lines: List[str] = []
    private = _private_ids(ctx)
    for f in review.open_findings(ctx.flow):
        if str(f.get("id")) in private:
            lines.append(_held_line(f.get("id")))
            continue
        lines.append("- %s (%s, %s): %s" % (_clean(f.get("title")), _clean(f.get("id"), 80),
                                             _clean(f.get("severity"), 40), _clean(f.get("reason"))))
    for rnd in ctx.flow.data("review").get("rounds") or []:
        if not isinstance(rnd, dict):
            continue
        titles = {str(f.get("id")): str(f.get("title")) for f in rnd.get("findings") or [] if isinstance(f, dict)}
        triage = rnd.get("triage")
        for d in (triage.get("deferred") or []) if isinstance(triage, dict) else []:
            if isinstance(d, dict):
                fid = str(d.get("finding_id"))
                if fid in private:
                    lines.append(_held_line(fid))
                    continue
                lines.append("- %s (%s): deferred, %s" % (_clean(titles.get(fid, fid)), _clean(fid, 80),
                                                          _clean(d.get("reason"))))
    return lines


def _held_line(fid: Any) -> str:
    return "- a security finding held for private handling (%s)" % _clean(fid, 80)


def _private_ids(ctx: Ctx) -> Set[str]:
    """The ids of security findings held for private handling (#1117): the PR text names them by id only, since the
    repository is not private and the finding is not fixed. The merge gate (local) shows the full text."""
    out: Set[str] = set()
    for rnd in ctx.flow.data("review").get("rounds") or []:
        triage = rnd.get("triage") if isinstance(rnd, dict) else None
        if not isinstance(triage, dict):
            continue
        for bucket in ("deferred", "needs_you", "doing_it"):
            for d in triage.get(bucket) or []:
                if not isinstance(d, dict):
                    continue
                if d.get("private_security") or d.get("kind") == "private_security" \
                        or (d.get("deferral") or {}).get("private_security"):
                    out.add(str(d.get("finding_id")))
    return out


def _review_summary(ctx: Ctx) -> str:
    """
    The counts from the review record, for the pr_text prompt. The unfixed list is not part of this input: the
    driver appends it to the body itself (_with_left), so the model is not asked to repeat it.
    """
    if not ctx.flow.data("review").get("rounds"):
        return "No review record."
    sm = review.summary(ctx.flow)
    return ("%d review round(s). %d finding(s) stood, %d were fixed, %d are still open and %d were deferred." % (
        sm["rounds"], sm["findings"], sm["fixed"], sm["open"], sm["deferred"]))


def _with_left(ctx: Ctx, body: str) -> str:
    """The body with the driver's own list of review findings this change does not fix."""
    left = _left(ctx)
    if not left:
        return body
    listed = "\n".join(left)
    short: List[str] = []
    for n, p in enumerate(finding_summary.problems(ctx.flow), 1):
        short.append("%d. **%s**" % (n, _clean(p["headline"])))
        short += ["   - " + _clean(point) for point in p["points"]]
    if short:
        listed = "\n".join(short) + "\n\n<details><summary>Every finding</summary>\n\n" + listed + "\n\n</details>"
    return body.rstrip() + "\n\n## Review findings not fixed in this change\n\n" + listed + "\n"


def _diff_stat(ctx: Ctx) -> str:
    try:
        return gitops.git(["diff", "--stat", "origin/%s...HEAD" % ctx.cfg.base], ctx.worktree) or "(no changes)"
    except gitops.GitError as exc:
        return "(diff stat unavailable: %s)" % exc


def _fallback(ctx: Ctx, plan: Dict[str, Any], diff_stat: str) -> Dict[str, str]:
    title = str(ctx.flow.get("title") or "Issue #%d" % ctx.issue)
    lines = [str(plan.get("goal") or title), ""]
    units = [u for u in _units(plan) if u]
    if units:
        lines += ["Changes:"] + ["- " + u for u in units] + [""]
    lines += ["Files changed:", "", "```", diff_stat, "```"]
    return {"title": title, "body": "\n".join(lines)}


def _write_text(ctx: Ctx, plan: Dict[str, Any], diff_stat: str, note: str = "") -> Dict[str, Any]:
    """The title and body, from one pr_text call; the rendered fallback on any failure."""
    try:
        units = _units(plan)
        prompt = prompts.render(
            "pr_text", issue_number=str(ctx.issue), issue_title=str(ctx.flow.get("title") or ""),
            goal=str(plan.get("goal") or "(no plan recorded)"),
            units="\n".join("- " + u for u in units) if units else "(no units recorded)",
            diff_stat=diff_stat, review_summary=_review_summary(ctx))
        if note:
            prompt += "\n\n" + note
        spec = CallSpec(role="pr_text", prompt=prompt, schema=schemas.PR_TEXT, cwd=ctx.worktree,
                        label="pr-text")
        out = heal.call(ctx, spec).output or {}
        title, body = str(out.get("title") or "").strip(), str(out.get("body") or "").strip()
        if not title or not body:
            raise ValueError("the pr_text call returned an empty title or body")
        return {"title": title, "body": body, "source": "model"}
    except Exception as exc:  # noqa: BLE001 - shipping must not fail for want of prose
        ctx.flow.event("pr_text_fallback", reason=str(exc)[:300])
        record.journal(ctx.flow, "The PR text call failed (%s); the PR text is rendered from the plan." % exc)
        fb = _fallback(ctx, plan, diff_stat)
        fb["source"] = "fallback"
        return {k: v for k, v in fb.items()}


def _final_text(ctx: Ctx, plan: Dict[str, Any], diff_stat: str, note: str = "") -> Dict[str, Any]:
    """The PR text exactly as it will be opened: the model's or the fallback's text, with the review list and the closing line."""
    text = _write_text(ctx, plan, diff_stat, note)
    body = _with_left(ctx, text["body"])
    if not _full_passed_on_tree(ctx):
        body = body.rstrip() + "\n\n" + _OPENED_BEFORE_FULL + "\n"
    text["body"] = _closes(body, ctx.issue)
    return text


def _full_passed_on_tree(ctx: Ctx) -> bool:
    """True when the full check has a recorded pass on the tree of HEAD (then the PR text says nothing about it)."""
    try:
        tree = gitops.tree_id(ctx.worktree)
    except gitops.GitError:
        return False
    return bool(checks.pass_on_record(ctx.repo, tree, [ctx.cfg.check_full]))


def _checked_text(ctx: Ctx, plan: Dict[str, Any], diff_stat: str) -> Dict[str, Any]:
    """
    The PR text, checked for a stored human-step result. A hit asks for the text once more, naming only the step
    ids; a second hit stops the ship (resumable) without opening anything. The value itself is never named.
    """
    text = _final_text(ctx, plan, diff_stat)
    hits = human_steps.private_hits(ctx.flow, "%s\n%s" % (text["title"], text["body"]))
    if not hits:
        return text
    ctx.flow.event("private_hit", where="pr_text", steps=list(hits))
    note = ("The text you wrote carried a stored result from human step %s. Write the title and body again without "
            "any pasted result or value that came from a person." % ", ".join(hits))
    text = _final_text(ctx, plan, diff_stat, note)
    hits = human_steps.private_hits(ctx.flow, "%s\n%s" % (text["title"], text["body"]))
    if hits:
        raise FlowStop("environment", "the pull request text still carries a stored result for human step %s; no "
                       "pull request was opened" % ", ".join(hits), tried=["asked for the text once more"],
                       resumable=True)
    return text


def _refresh_steps(ctx: Ctx) -> None:
    """
    Read the issue again and add its new checklist steps, so they show at the merge gate. A failed read, or a
    record that cannot be read, changes nothing: the store is left as it is and the merge line checks again.
    """
    fetched_at = time.time()  # before the read, so the stale-read guard works
    try:
        human_steps.sync(ctx.flow, ctx.provider.get_issue(ctx.issue), fetched_at=fetched_at)
    except Exception as exc:  # noqa: BLE001 - a refresh never fails the ship
        ctx.flow.event("human_steps_sync_failed", reason=str(exc)[:300])


def _closes(body: str, issue: int) -> str:
    line = "Closes #%d" % issue
    return body if line.lower() in body.lower() else body.rstrip() + "\n\n" + line + "\n"


def _set_aside(ctx: Ctx, base: str, held: List[Dict[str, Any]], files: List[str], decisions: List[str]) -> None:
    """
    Record the held conflict questions and the answer rounds not used, once the branch is no longer behind base.
    `base_ask` only holds questions `heal.Undecided` raised about a base merge, so with the branch not behind
    nothing would read an answer; `base_set_aside` survives a later stop until the ship step record is written.
    This drop must be revisited if `base_ask` ever stores another kind of question.
    """
    answer_rounds = sum(1 for d in decisions if d.strip())
    if not held and answer_rounds == 0:
        return
    reason = "branch no longer behind origin/%s" % base
    ctx.flow.event("base_questions_set_aside", ids=[str(q.get("id")) for q in held],
                   questions=[str(q.get("question") or "") for q in held], files=files,
                   answer_rounds=answer_rounds, reason=reason)
    parts: List[str] = []
    if held:
        parts.append("Held conflict questions set aside: %s. Files: %s. Reason: %s, so there is no conflict left "
                     "for them to steer." % (work.named_questions(held), ", ".join(files), reason))
    if answer_rounds > 0:
        parts.append("Rounds of conflict answers not used: %d. Reason: %s." % (answer_rounds, reason))
    record.journal(ctx.flow, " ".join(parts))
    if held:
        ids = list(ctx.flow.data("base_set_aside").get("ids") or [])
        ids += [str(q.get("id")) for q in held if str(q.get("id")) not in ids]
        ctx.flow.set_data("base_set_aside", {"ids": ids})


def _used_in_own_merge(ctx: Ctx, merging_from: Any) -> bool:
    """True when the flow's own resolved base merge was committed after `merging_from` (the head before it)."""
    if not merging_from:
        return False
    subjects = gitops.git(["log", "--first-parent", "--merges", "--format=%s", str(merging_from) + "..HEAD"],
                          ctx.worktree, check=False) or ""
    want = "Merge origin/%s into the branch (conflicts resolved)" % ctx.cfg.base
    return want in [s.strip() for s in subjects.splitlines()]


def _merge_base_in(ctx: Ctx, base: str) -> Optional[bool]:
    """
    Merge the base into the branch, asking the human where the two sides disagree. True when something was
    merged in, False when the branch was not behind (anything held or answered in `base_ask` was then recorded
    as set aside; answers already used by the flow's own committed merge are not recorded as set aside), None
    when the stage parked on a question card.
    """
    state = ctx.flow.data("base_ask")
    decisions = list(state.get("decisions") or [])
    rounds = int(state.get("rounds") or 0)
    if state.get("waiting"):
        implement.check_revisit(STAGE, questions.peek_answers(ctx, STAGE))
        decisions.append(questions.answers_for_prompt(questions.take_answers(ctx, STAGE)))
        ctx.flow.set_data("base_ask", {"rounds": rounds, "decisions": decisions})
    # Questions the last run held back at the question-round cap: they are asked before the resolver runs again.
    held = [q for q in state.get("questions") or [] if isinstance(q, dict)]
    synced = False
    looped = False
    while gitops.is_behind(ctx.worktree, "origin/" + base):
        looped = True  # the branch is behind base, so nothing held or answered is set aside
        if main_red.hold_sync(ctx):
            # #1509: a red main is not merged in here; the merge stage merges it in once main is green.
            record.journal(ctx.flow, "Did not merge %s in, because %s is red; the merge stage merges it in once it "
                                     "is green." % (base, base))
            break
        try:
            if held:
                raise heal.Undecided(held, [str(f) for f in state.get("files") or []])
            if decisions:
                # Saved before the merge, so a stop after the merge commit shows the answers were used.
                ctx.flow.set_data("base_ask", {"rounds": rounds, "decisions": decisions,
                                               "merging_from": gitops.head_sha(ctx.worktree)})
            # No check after resolved conflicts: the pass loop in run proves the merged code before the push.
            synced = heal.sync_base(ctx, decisions="\n\n".join(decisions), check_after=False)
            break
        except heal.Undecided as ask:
            held = []
            rounds += 1
            if rounds > MAX_QUESTION_ROUNDS:
                # A resume gets a fresh budget and asks the questions still open first.
                ctx.flow.set_data("base_ask", {"decisions": decisions, "questions": ask.questions, "files": ask.files})
                raise work.question_cap_stop("conflict", "the conflicts in %s kept raising questions"
                                             % ", ".join(ask.files), ask.questions, rounds - 1,
                                             unless="base has been merged into the branch by then")
            auto, cards = questions.resolve(ctx, STAGE, ask.questions,
                                            repair=implement._local_repair(ask.questions))
            if cards:
                ctx.flow.set_data("base_ask", {"waiting": True, "rounds": rounds, "decisions": decisions})
                return None
            decisions.append(questions.answers_for_prompt(auto))
            # The held questions are answered now: a stop further on must not ask them again.
            ctx.flow.set_data("base_ask", {"rounds": rounds, "decisions": decisions})
    if not looped and not _used_in_own_merge(ctx, state.get("merging_from")):
        _set_aside(ctx, base, held, [str(f) for f in state.get("files") or []], decisions)
    ctx.flow.set_data("base_ask", {})
    return synced


def _is_ancestor(ctx: Ctx, older: str, newer: str) -> bool:
    try:
        gitops.git(["merge-base", "--is-ancestor", older, newer], ctx.worktree)
    except gitops.GitError:
        return False
    return True


def _mark(ctx: Ctx, **values: Any) -> None:
    """Set some keys of the ship fixer's record, keeping the rest."""
    ctx.flow.set_data("ship_fix", {**ctx.flow.data("ship_fix"), **values})


def _in_commit(ctx: Ctx, sha: str, path: str) -> bool:
    return bool(gitops.git(["ls-tree", sha, "--", path], ctx.worktree, check=False))


def _record_fix_try(ctx: Ctx, start: str, stopped: bool, judged: bool = True) -> None:
    """
    Keep the ship fixer's record in `ship_fix`, over every try on this flow. The record is accumulated, never
    replaced: `before` stays the earliest commit the unreviewed changes sit on (while the earlier `after` is an
    ancestor of this try's start), `files` is the union of every try's files, and `after` and `stopped` move
    forward. A try that changed nothing never clears what an earlier try changed. `start` is this try's own start
    commit (`try_before`); `judged` says its test edits went to the edit judge.
    """
    wt = ctx.worktree
    after = gitops.head_sha(wt)
    try:
        files = [f for f in gitops.git(["diff", "--name-only", start, after], wt).splitlines() if f]
    except gitops.GitError:
        files = ["(the changed files could not be listed)"] if start != after else []
    before = start
    prior = ctx.flow.data("ship_fix")
    prior_files = [str(f) for f in prior.get("files") or [] if str(f)]
    if prior_files:
        prior_before, prior_after = str(prior.get("before") or ""), str(prior.get("after") or "")
        if prior_before and prior_after and _is_ancestor(ctx, prior_after, start):
            before = prior_before
        files = sorted(set(prior_files) | set(files))
    ctx.flow.set_data("ship_fix", {"before": before, "after": after, "files": files, "stopped": stopped,
                                   "try_before": start, "judged": judged, "recorded": True})


def _undo_try(ctx: Ctx, start: str) -> None:
    """
    Put back every file the fixer changed since `start`, and commit that. A blocked fixer's partial edits are not
    shipped: the fix the fixer said would break the limits is not part of the code.
    """
    wt = ctx.worktree
    changed = [f for f in gitops.git(["diff", "--name-only", "--no-renames", start, "HEAD"], wt).splitlines() if f]
    if not changed:
        return
    for f in changed:
        if _in_commit(ctx, start, f):
            gitops.git(["checkout", start, "--", f], wt)
        else:
            gitops.git(["rm", "-q", "-f", "--", f], wt, check=False)
    heal.commit(ctx, "flow3 #%d: undo the ship fixer's partial edits, which did not finish the fix" % ctx.issue)


def _judge_pending(ctx: Ctx) -> None:
    """
    Judge the test edits of a ship fixer try that did not reach its judge (a judge with no usable result, a stop
    after the fixer's commit, or a run killed mid-try). `run` calls this before the base merge, so main's commits are
    never in the judged range, and before any test run or push, so an edit to a test is judged first (#928). A try
    that was not recorded (the run died mid-try) is recorded first at the current HEAD: its `after`, `files` and
    `stopped` are pinned, so the gate shows its files, a second fix is refused when it stopped, and a judge that
    fails and is resumed later still judges the same end commit.
    """
    rec = ctx.flow.data("ship_fix")
    start = str(rec.get("try_before") or "")
    if rec.get("judged") is not False or not start:
        return
    if not rec.get("recorded"):
        _record_fix_try(ctx, start, stopped=gitops.head_sha(ctx.worktree) != start, judged=False)
        rec = ctx.flow.data("ship_fix")
    after = str(rec.get("after") or "")
    post = after if (after and _is_ancestor(ctx, start, after)) else ""
    try:
        work.judge_fixer_test_edits(ctx, start, "tests", 1, post=post, include_new=True)
    except FlowStop as stop:
        if stop.cls == "protected":
            _mark(ctx, judged=True, recorded=True, after=gitops.head_sha(ctx.worktree), stopped=True)
        raise
    _mark(ctx, judged=True)


def _ship_fixer(ctx: Ctx, changed: List[str], used: Dict[str, bool]) -> Any:
    """
    The ship fixer: the check fixer over the ticket's changed files, with one try recorded either way. The check
    fixer does not judge its edits (judge=False): ship judges them over this try's commits, with the test files the
    ticket added included. A try that spent the one fix is recorded as stopped; one that failed before the model
    changed anything is not, so a resume may call the fixer again. A `protected` stop counts as judged only when it
    came from the edit judge. One raised by the fixer's write call (heal.write_call salvages the in-bounds edits
    first) is recorded unjudged, at the salvaged commit, so the next run judges those edits before any test or push.
    """
    inner = work.check_fixer(ctx, changed, judge=False, limits=work.fixer_limits(ctx))

    def fix(run: CheckRun, rnd: int) -> None:
        used["fixer"] = True
        start = gitops.head_sha(ctx.worktree)
        _mark(ctx, try_before=start, judged=False, recorded=False)  # recorded=False: 'after' is not this try's yet
        state = {"spent": False, "judged": False, "judging": False}
        try:
            inner(run, rnd)
            state["spent"] = True
            state["judging"] = True
            work.judge_fixer_test_edits(ctx, start, run.mode, rnd, include_new=True)
            state["judged"] = True
        except heal.Blocked:
            state["spent"] = True
            _undo_try(ctx, start)
            state["judged"] = True
            raise
        except FlowStop as stop:
            if stop.cls == "protected":
                state["spent"] = True
                state["judged"] = state["judging"]
            elif gitops.head_sha(ctx.worktree) != start:
                state["spent"] = True
            raise
        except BaseException:
            state["spent"] = gitops.head_sha(ctx.worktree) != start  # a runner or budget failure with no edit is not a try
            raise
        finally:
            _record_fix_try(ctx, start, state["spent"], state["judged"])

    return fix


def _spent_already(ctx: Ctx, prior: Dict[str, Any], head_now: str) -> bool:
    """
    True when an earlier stopped try has already used the one automatic fix on this code: HEAD is where it left the
    branch, or only base merges were added since (a base move gives no new try). A hand commit allows a new try.
    """
    if not prior.get("stopped"):
        return False
    after = str(prior.get("after") or "")
    if not after:
        return False
    if after == head_now:
        return True
    try:
        if not _is_ancestor(ctx, after, head_now):
            return False
        extra = gitops.git(["log", "--first-parent", "--no-merges", "--format=%H", after + "..HEAD"], ctx.worktree)
    except gitops.GitError:
        return True
    return not extra.strip()


def _prove_and_check(ctx: Ctx, same: bool) -> Dict[str, Any]:
    """
    The passes that stand between the merged code and the push. Each pass proves the ticket's own tests (with the
    ship fixer's one try while it is unused), notes the tree of HEAD, then runs the fast check unless it is the same
    command as the full check. A fast check that merged base in moves the tree, so the next pass proves that code.
    Returns the ticket-tests result, the fast run (None when skipped) and the tree that was proven.
    """
    wt = ctx.worktree
    changed = work.changed_since_base(ctx)
    used = {"fixer": False}
    for number in range(1, MAX_PASSES + 1):
        head_now = gitops.head_sha(wt)
        # A resume on code the stopped try left, or on that code plus base merges only, gives no second try.
        stuck = _spent_already(ctx, ctx.flow.data("ship_fix"), head_now)
        fixer = None if (not changed or used["fixer"] or stuck) else _ship_fixer(ctx, changed, used)
        # The fixer's own record (_ship_fixer) says whether its one try was spent, so a failed call is not.
        tests = work.prove_ticket_tests(ctx, fixer=fixer)
        if tests is not None and tests.get("fixed"):
            # The fixer's try made the ticket's tests green, so it did not leave the code stuck: a later red ship
            # on this code may call the fixer again. A red after the try raises above and keeps `stopped`.
            _mark(ctx, stopped=False)
        noted = gitops.tree_id(wt)
        fast: Optional[CheckRun] = None
        if not same:
            try:
                fast = heal.check(ctx, "fast")
            except FlowStop as stop:
                if stop.cls != "check" or number == MAX_PASSES or gitops.tree_id(wt) == noted:
                    raise
                record.journal(ctx.flow, "The fast check moved the code (pass %d); the ticket's tests are proved again "
                                         "on the new code." % number)
                continue
        if gitops.tree_id(wt) == noted:
            return {"tests": tests, "fast": fast, "tree": noted}
        if number == MAX_PASSES:
            raise FlowStop("check", "the code kept changing through %d passes of the ticket's tests and the fast "
                           "check, so nothing was pushed" % MAX_PASSES, tried=["ran %d passes" % MAX_PASSES],
                           resumable=True)
        record.journal(ctx.flow, "The code changed during pass %d; the ticket's tests are proved again on it."
                       % number)
    raise FlowStop("check", "the code kept changing, so nothing was pushed", resumable=True)  # not reached


def _collect(ctx: Ctx) -> Tuple[Optional[Dict[str, Any]], List[str], str]:
    """
    check.collect over the collection candidates, when it is set and there are some. Returns the gate entry, the
    files the runner does not collect, and the step-record line. Never stops the ship: a failure is recorded as not
    checked, with its reason.
    """
    if not ctx.cfg.check_collect:
        return None, [], ""
    try:
        candidates = work.collection_candidates(ctx)
        if not candidates:
            return None, [], ""
        # Bounded: one file runs at most two minutes, and the whole pass at most one check timeout, so a slow
        # check.collect cannot hold the ship for files x timeout. Files not reached are reported as unknown.
        result = collection.run_collect(ctx.cfg, ctx.worktree, candidates,
                                        timeout_secs=min(120, ctx.cfg.check_timeout_secs),
                                        deadline_secs=ctx.cfg.check_timeout_secs)
    except (FlowStop, OSError, ValueError, gitops.GitError) as exc:
        reason = "not checked: %s" % (getattr(exc, "reason", "") or str(exc) or type(exc).__name__)
        return {"ok": None, "summary": reason, "unknown": []}, [], "- Collection: %s" % reason
    uncollected = list(result.uncollected)
    unknown = list(result.unknown)
    ok = False if uncollected else (True if result.how == "check.collect" and not unknown else None)
    summary = " ".join(result.summary.split())
    return {"ok": ok, "summary": summary, "unknown": unknown}, uncollected, "- Collection: %s" % summary


def _base_synced(ctx: Ctx) -> bool:
    """False when the branch is still behind base, which happens only when main is red and the merge was held back."""
    try:
        return not gitops.is_behind(ctx.worktree, "origin/" + ctx.cfg.base)
    except gitops.GitError:
        return False


def _fast_line(fast: Optional[CheckRun], same: bool, conflicted: bool) -> str:
    if same:
        line = "- Fast check: not run (%s)." % _SAME_COMMAND_REASON
        if conflicted:
            line += (" The merged base was judged by the ticket's tests only, or by no check when the ticket has none.")
        return line
    return "- Fast check: passed%s." % (" (reused a recorded pass)" if fast is not None and fast.reused else "")


def _tests_line(tests: Optional[Dict[str, Any]]) -> str:
    if tests is None:
        return "- Ticket tests: this ticket has no test files of its own."
    how = " after one fixer try" if tests.get("fixed") else (" (reused a recorded pass)" if tests.get("reused") else "")
    return "- Ticket tests passed%s: %s (`%s`)." % (how, heal.files_summary(tests.get("files") or []),
                                                  tests.get("command") or "")


def _ship_fix(ctx: Ctx, head: str) -> Optional[Dict[str, Any]]:
    """The fixer try's record for the gate, when its commit is part of the shipped head and it changed files."""
    data = ctx.flow.data("ship_fix")
    after = str(data.get("after") or "")
    files = [str(f) for f in data.get("files") or []]
    if not after or not files or not _is_ancestor(ctx, after, head):
        return None
    return {"before": str(data.get("before") or ""), "after": after, "files": files}


def _gate_record(ctx: Ctx, *, tree: str, head: str, proof: Dict[str, Any], same: bool,
                 collect: Optional[Dict[str, Any]], uncollected: List[str],
                 ship_fix: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    tests = proof["tests"]
    checks_rec: Dict[str, Any] = {}
    if tests is not None:
        checks_rec["tests"] = {"ok": True, "command": str(tests.get("command") or ""),
                               "files": [str(f) for f in tests.get("files") or []],
                               "reused": bool(tests.get("reused"))}
        skipped = suite_scan.ticket_skips(checks_rec["tests"]["files"], tree, ctx.flow.events())
        if skipped:
            checks_rec["tests"]["skipped_files"] = skipped
    if same:
        checks_rec["fast"] = {"ok": None, "command": ctx.cfg.check_fast, "skipped": _SAME_COMMAND_REASON}
    else:
        checks_rec["fast"] = {"ok": True, "command": ctx.cfg.check_fast, "skipped": ""}
    if collect is not None:
        checks_rec["collect"] = collect
    out: Dict[str, Any] = {"tree": tree, "head": head, "base_synced": _base_synced(ctx), "checks": checks_rec,
                           "uncollected": uncollected}
    if ship_fix is not None:
        out["ship_fix"] = ship_fix
    return out


def run(ctx: Ctx) -> StageResult:
    """Ship the branch. Safe to re-enter and to repeat after a send-back."""
    wt = ctx.worktree
    branch = str(ctx.flow.get("branch"))
    base = ctx.cfg.base
    gitops.fetch(wt)
    # Cleared first: the evidence below is for this run's tree, and an old record never survives into it.
    ctx.flow.set_data("gate_checks", {})
    # commit first: a base merge is never started over uncommitted files
    committed = heal.commit(ctx, "Issue #%d: %s" % (ctx.issue, ctx.flow.get("title")))
    # Before the base merge: an unjudged fixer try is judged up to its own end, never over main's commits.
    _judge_pending(ctx)
    merging_from = gitops.head_sha(wt)
    synced = _merge_base_in(ctx, base)
    if synced is None:
        return StageResult("needs_human", {})
    conflicted = _used_in_own_merge(ctx, merging_from)
    same = ctx.cfg.check_fast == ctx.cfg.check_full
    proof = _prove_and_check(ctx, same)
    fast = proof["fast"]
    gitops.push(wt, branch)
    head = gitops.head_sha(wt)
    finding_summary.ensure(ctx)  # for the PR text and the merge card; a failure never stops the ship

    pr: Optional[PullRequest] = ctx.provider.find_pr(branch)
    reused = pr is not None
    title, source = "", ""
    if pr is None:
        plan = _plan(ctx)
        text = _checked_text(ctx, plan, _diff_stat(ctx))
        title, source = text["title"][:_MAX_TITLE], text["source"]
        pr = ctx.provider.open_pr(branch, base, title, text["body"])
    else:
        if pr.state != "open":
            raise FlowStop("merge", "the pull request #%d for %s is already %s" % (pr.number, branch, pr.state),
                           tried=["looked the branch's pull request up through the provider"])
        title = str((ctx.flow.data("ship")).get("title") or ctx.flow.get("title") or "")
        source = "existing"

    ctx.flow.set("pr", pr.number)
    ctx.flow.set_data("ship", {"pr": pr.number, "url": pr.url, "title": title, "head": head})
    ticket_metrics.record_changed_lines(ctx.flow, ctx.worktree, "origin/%s" % ctx.cfg.base, head, "ship")
    collect, uncollected, collect_line = _collect(ctx)
    ship_fix = _ship_fix(ctx, head)
    did = [
        "- Base merged in first: %s." % ("yes" if synced else "not needed"),
        "- Committed leftovers: %s." % (committed[:12] if committed else "nothing to commit"),
        _fast_line(fast, same, conflicted),
        _tests_line(proof["tests"]),
        "- Pushed `%s` (a normal push)." % branch,
        "- Pull request #%d %s (%s): %s" % (pr.number, "reused" if reused else "opened", source, pr.url),
    ]
    if ship_fix is not None:
        did.insert(4, "- Ship fixer changed code at ship, which was not reviewed: %s."
                   % heal.files_summary(ship_fix["files"]))
    if collect_line:
        did.insert(4, collect_line)
    if proof["tests"] is not None:
        skipped = suite_scan.ticket_skips(proof["tests"].get("files") or [], str(proof["tree"]), ctx.flow.events())
        if skipped:
            did.insert(4, "- Ticket test files skipped, so their tests did not run: %s." % ", ".join(skipped))
    # Read from the stored data, not from this run's _merge_base_in: a ship that stopped after the questions were
    # set aside still names them on the run that finishes.
    set_aside = [str(i) for i in ctx.flow.data("base_set_aside").get("ids") or []]
    if set_aside:
        did.insert(1, "- Held conflict questions set aside: %s (base was already in the branch)." % ", ".join(set_aside))
    record.write_step_record(ctx.flow, "ship", [
        ("Given", "Branch `%s` at `%s`, base `%s`." % (branch, head[:12], base)),
        ("Did", "\n".join(did)),
    ])
    if set_aside:  # cleared only once the record is written, so a stop before it keeps the ids
        ctx.flow.set_data("base_set_aside", {})
    record.journal(ctx.flow, "Shipped: %s PR #%d (%s)." % ("reused" if reused else "opened", pr.number, pr.url))
    _refresh_steps(ctx)
    # The last write: the evidence for the tree that was shipped, which the merge gate reads.
    ctx.flow.set_data("gate_checks", _gate_record(ctx, tree=str(proof["tree"]), head=head, proof=proof, same=same,
                                                  collect=collect, uncollected=uncollected, ship_fix=ship_fix))
    return StageResult("done", {})
