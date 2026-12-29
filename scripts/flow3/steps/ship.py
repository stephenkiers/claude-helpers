"""
The ship stage (PLAN.md section 7.7): commit, check, push, and open the pull request.

The push is a normal push. The PR text comes from one cheap call, with a plain rendering of the plan as
the fallback, so shipping never fails for want of prose. A re-ship after a send-back finds the PR that
already exists and reuses it.

Nothing is pushed until the fast check and the ticket's own tests are both green on the exact tree pushed
(`_checks_green`). The full suite never runs here: it runs once per merge attempt, in the merge stage. What did
run is written last, for the pushed tree, in the flow's `gate_checks` data; the merge gate reads it.
"""

import time
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from scripts.flow3 import (check_attempts, collection, finding_summary, gitops, heal, human_steps, main_red, prompts,
                           questions, record, schemas, ticket_metrics)
from scripts.flow3.context import Ctx
from scripts.flow3.provider import PullRequest
from scripts.flow3.steps import implement, review, work
from scripts.flow3.types import CallSpec, CheckRun, FlowStop, StageResult

STAGE = "ship"
MAX_QUESTION_ROUNDS = 3
# How often the fast check and the ticket's own tests are repeated until both are green on one tree. A fixer's
# commit makes the other result stale, so one repeat is normal; more means the two keep undoing each other.
MAX_CHECK_PASSES = 3
GATE_CHECKS = "gate_checks"
_MAX_TITLE = 100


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
    text["body"] = _closes(_with_left(ctx, text["body"]), ctx.issue)
    return text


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
            synced = heal.sync_base(ctx, decisions="\n\n".join(decisions))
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


def _tests_not_green(files: Sequence[str], why: str, run: Optional[CheckRun], tried: List[str]) -> FlowStop:
    """The `check` stop of a ship whose ticket tests are not green. Nothing was pushed."""
    return FlowStop("check", "the ticket's own tests are not green on the tree to ship (%s), so nothing was pushed: %s"
                    % (why, ", ".join(files)),
                    evidence=(run.output_path or None) if run is not None else None, tried=tried,
                    failing_tests=heal.failing_tests(run) if run is not None else [])


def _ticket_tests(ctx: Ctx, files: Sequence[str]) -> None:
    """
    Run the ticket's own tests with the fixer round the fix stage uses; the fixer may edit any file the ticket
    changed.

    Raises:
        FlowStop: `check`, naming the files, when they stay red.
    """
    try:
        run = work.check_ticket_tests(ctx, work.changed_since_base(ctx))
    except FlowStop as stop:
        if stop.cls != "check":
            raise
        raise FlowStop("check", "the ticket's own tests fail on the tree to ship, so nothing was pushed: %s"
                       % ", ".join(files), evidence=stop.evidence, tried=stop.tried, resumable=stop.resumable,
                       failing_tests=stop.failing_tests) from stop
    if run is not None and not run.ok:
        raise _tests_not_green(files, "the fixer reported that it is blocked", run,
                               [check_attempts.ran_red(run.command), "asked a fixer, which reported that it is blocked"])


def _checks_green(ctx: Ctx) -> Tuple[CheckRun, Optional[Dict[str, Any]]]:
    """
    Repeat the fast check and the ticket's own tests until both are green on HEAD's tree. A recorded green for
    the same clean tree counts and is not run again. Returns the fast run and the evidence entry of the ticket's
    tests (None when the ticket has no test files, which leaves the fast check alone).

    Raises:
        FlowStop: `check`, when either is red or they never meet on one tree; `config`, when check.tests cannot
            run the ticket's test files.
    """
    ran = False
    for _ in range(MAX_CHECK_PASSES):
        work.require_tests_command(ctx, work.ticket_test_files(ctx))  # before a check is paid for
        fast = heal.check(ctx, "fast")
        files = work.ticket_test_files(ctx)  # read again: healing the check may have merged the base in
        if not files:
            return fast, None
        if work.ticket_tests_state(ctx, files) != "green":
            _ticket_tests(ctx, files)
            ran = True
        tree = gitops.tree_id(ctx.worktree)
        if fast.tree == tree and work.ticket_tests_state(ctx) == "green":
            command = str(work.recorded_ticket_tests(ctx, tree).get("command") or "")
            return fast, {"ok": True, "tree": tree, "reused": not ran, "command": command}
    why = "the worktree has uncommitted changes, so no result counts for it" if gitops.changed_files(ctx.worktree) \
        else "the fast check and these tests were not both green on one tree"
    raise _tests_not_green(work.ticket_test_files(ctx), why, None,
                           ["ran the fast check and the ticket's own tests %d times" % MAX_CHECK_PASSES])


def _collect(ctx: Ctx, tree: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """
    Ask `check.collect` whether the full suite runs the ticket's test files. Returns the evidence entry (None when
    it is not set or the ticket has no test files) and the files it does not run. `ok` is None when that could not
    be checked for a file, which is never read as "all collected". Reports only: it never stops the ship.
    """
    if ctx.cfg.check_collect is None:
        return None, []
    entry: Dict[str, Any] = {"ok": None, "tree": tree, "reused": False, "command": ctx.cfg.check_collect,
                             "unknown": []}
    try:
        files = work.ticket_test_files(ctx)
        if not files:
            return None, []
        result = collection.run_collect(ctx.cfg, ctx.worktree, files)
    except (FlowStop, OSError, ValueError, gitops.GitError) as exc:
        entry["summary"] = "could not check: %s" % exc
        return entry, []
    entry["ok"] = False if result.uncollected else (None if result.unknown else True)
    entry["unknown"] = list(result.unknown)
    entry["summary"] = ("could not check: " if entry["ok"] is None else "") + result.summary
    return entry, list(result.uncollected)


def run(ctx: Ctx) -> StageResult:
    """Ship the branch. Safe to re-enter and to repeat after a send-back."""
    wt = ctx.worktree
    branch = str(ctx.flow.get("branch"))
    base = ctx.cfg.base
    gitops.fetch(wt)
    # commit first: a base merge is never started over uncommitted files
    committed = heal.commit(ctx, "Issue #%d: %s" % (ctx.issue, ctx.flow.get("title")))
    synced = _merge_base_in(ctx, base)
    if synced is None:
        return StageResult("needs_human", {})

    check, tests = _checks_green(ctx)
    gitops.push(wt, branch)
    head = gitops.head_sha(wt)
    tree = gitops.tree_id(wt, head)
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
    did = [
        "- Base merged in first: %s." % ("yes" if synced else "not needed"),
        "- Committed leftovers: %s." % (committed[:12] if committed else "nothing to commit"),
        "- Fast check: passed%s." % (" (reused a recorded pass)" if check.reused and check.ok else ""),
        "- Ticket's own tests: %s." % ("this ticket has no test files" if tests is None else
                                       "passed" + (" (reused a recorded pass)" if tests["reused"] else "")),
        "- Pushed `%s` (a normal push)." % branch,
        "- Pull request #%d %s (%s): %s" % (pr.number, "reused" if reused else "opened", source, pr.url),
    ]
    collected, uncollected = _collect(ctx, tree)
    if collected is not None:
        did.append("- Does the full suite run the ticket's test files: %s" % collected["summary"])
        if collected["ok"] is not True:
            record.journal(ctx.flow, "Does the full suite run the ticket's test files: %s" % collected["summary"])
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
    done: Dict[str, Any] = {"fast": {"ok": check.ok, "tree": check.tree, "reused": check.reused,
                                     "command": check.command}}
    if tests is not None:
        done["tests"] = tests
    if collected is not None:
        done["collect"] = collected
    ctx.flow.set_data(GATE_CHECKS, {"tree": tree, "head": head, "checks": done, "uncollected": uncollected})
    return StageResult("done", {})
