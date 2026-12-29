"""
The spec_tests stage (PLAN.md section 7.3): before any implementation exists, a test author gets the
test spec and the interface signatures only, and writes the tests. The driver commits them and records
their paths as protected. The check is not run here: the tests are meant to be red until the units land.

The author works one spec test file per call. A file whose call runs out of turns gets one short confirm
call. Progress is persisted after every change, so a re-entry skips the files already recorded as done.
"""

import dataclasses
from pathlib import PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

from scripts.flow3 import (config, entries, gitops, heal, north_star, plan_interfaces, prompts, questions, record,
                           repoconfig, voice)
from scripts.flow3.context import Ctx
from scripts.flow3.steps import implement, work
from scripts.flow3.types import CallResult, FlowStop, StageResult

STAGE = "spec_tests"
MAX_QUESTION_ROUNDS = 3
CONFIRM_NOTE = (
    "The file %s was written by an attempt that ran out of turns. Check that every behaviour listed above "
    "has a test in it, add only what is missing, and do not rewrite tests that are already there.")


def _plan(ctx: Ctx) -> Dict[str, Any]:
    plan = ctx.flow.data("plan").get("plan")
    return plan if isinstance(plan, dict) else {}


def _in_base(ctx: Ctx, path: str) -> bool:
    # The live merge base, not the sha recorded when the worktree was made: after the base branch is
    # merged into the ticket branch, a file the base added since then is an existing file too.
    base = north_star.merge_base(ctx) or str(ctx.flow.data("worktree").get("base_sha") or "HEAD")
    return heal.in_head(ctx.worktree, path, rev=base)


def _target(ctx: Ctx, path: str) -> str:
    """Where a spec test goes. Spec tests are new files: a test file the base already has is never
    handed to the test author (that would be an unjudged edit to an existing test), so its spec tests
    go in a sibling file instead."""
    if not path or not _in_base(ctx, path):
        return path
    pure = PurePosixPath(path)
    for tag in ("_spec", "_spec_%d" % ctx.issue):
        sibling = str(pure.with_name(pure.stem + tag + pure.suffix))
        if not _in_base(ctx, sibling):
            return sibling
    raise FlowStop("implement", "no free file name for the spec tests beside %s" % path)


def _test_files(ctx: Ctx, plan: Dict[str, Any]) -> List[str]:
    """The spec test files the author writes. A protected file (the driver's config, the principles file, or
    under the repo's protected_paths, in any case) is never handed to the author, whatever the plan names."""
    files: List[str] = []
    tracked = entries.tracked_files(ctx.worktree, 'HEAD')
    for item in plan.get("test_spec") or []:
        named = str(item.get("test_file") or "") if isinstance(item, dict) else ""
        # A test_file must be a tracked path or one plain repo-relative path, checked before the author is called.
        err = entries.shape_error(named, tracked) if named else None
        if err:
            raise FlowStop("implement", "the plan's test_spec test_file %s %s" % (named, err),
                           tried=["no test author call"],
                           evidence="Each test_file must be one repo-relative path. A plain resume reads the same "
                                    "stored plan: abandon this flow (flow3 abandon %d) and run the ticket again so the "
                                    "plan is rewritten." % ctx.issue)
        # Check the name the plan gave before _target moves it: .claude/flow.yaml exists in the base, so
        # _target would hand the author .claude/flow_spec.yaml, which no protected pattern matches.
        if named and implement.is_protected(named, ctx):
            continue
        path = _target(ctx, named)
        if path and implement.is_protected(path, ctx):
            continue
        if path and path not in files:
            files.append(path)
    return files


def _protected_rows(ctx: Ctx, plan: Dict[str, Any]) -> List[dict]:
    """The test spec rows whose test file is always protected (the driver config, the principles file). No
    author is given them, so their behaviours are recorded as left untested rather than dropped silently."""
    out: List[dict] = []
    for item in plan.get("test_spec") or []:
        if not isinstance(item, dict):
            continue
        named = str(item.get("test_file") or "")
        if not named:
            continue
        if implement.is_protected(named, ctx) or implement.is_protected(_target(ctx, named), ctx):
            out.append(item)
    return out


def _rows_for(ctx: Ctx, plan: Dict[str, Any], f: str) -> List[dict]:
    """The test spec rows whose spec test goes in file `f`, plus rows with no test file. A row with no test
    file goes only to the first file's author, so it is written once."""
    files = _test_files(ctx, plan)
    first_file = files[0] if files else ""
    out: List[dict] = []
    for item in plan.get("test_spec") or []:
        if not isinstance(item, dict):
            continue
        target = _target(ctx, str(item.get("test_file") or ""))
        if target == f or (not target and f == first_file):
            out.append(item)
    return out


def _spec_text(ctx: Ctx, rows: List[dict]) -> str:
    lines = []
    for item in rows:
        path = _target(ctx, str(item.get("test_file") or ""))
        suffix = " (write it in %s)" % path if path else ""
        lines.append("- %s: %s%s" % (item.get("id"), item.get("behaviour"), suffix))
    return "\n".join(lines) or "(none)"


def _add_untested(untested: List[Dict[str, str]], answers: Dict[str, Any]) -> List[Dict[str, str]]:
    """Add the behaviours a human or the driver left out of the spec tests (leave_untested), once each."""
    for a in questions.left_untested(answers):
        if not any(u["question_id"] == a.question_id for u in untested):
            untested.append({"question_id": a.question_id, "text": a.text})
    return untested


def _prompt(ctx: Ctx, plan: Dict[str, Any], f: str) -> str:
    # Spec-blind by construction: only this file's test spec rows, interfaces, how tests run, and the
    # human's directions. Never units, steps, the goal, or expert advice.
    return prompts.render(
        "test_author",
        test_spec=_spec_text(ctx, _rows_for(ctx, plan, f)),
        interfaces=plan_interfaces.interfaces_text(plan_interfaces.plan_of(ctx)),
        test_command=_how_run(ctx, [f]),
        files=work.list_text([f]),
        directions=voice.directions_text(ctx.flow))


def _how_run(ctx: Ctx, files: List[str]) -> str:
    """
    What the test author is told about running tests: the `check.tests` commands for these files. The fast
    check is never named, because it need not run a ticket's own tests.
    """
    commands = [c for c in dict.fromkeys(repoconfig.tests_command_for(ctx.cfg, f) for f in files) if c]
    return "\n".join(commands) or "(the driver runs these tests with check.tests)"


def _save(ctx: Ctx, state: Dict[str, Any]) -> None:
    ctx.flow.set_data(STAGE, state)


def _per_file_summaries(files: List[str], done: Optional[Dict[str, Any]]) -> List[Tuple[str, str]]:
    """(file, the author's own summary) for each written file whose author call returned one."""
    out: List[Tuple[str, str]] = []
    for f in files:
        text = str((done or {}).get(f, {}).get("summary") or "")
        if text:
            out.append((f, text))
    return out


def _finish(ctx: Ctx, files: List[str], commit: Optional[str], skipped: str, summary: str,
            done: Optional[Dict[str, Any]] = None, unconfirmed: Optional[List[str]] = None,
            untested: Optional[List[Dict[str, str]]] = None) -> StageResult:
    existing = [str(p) for p in ctx.flow.get("protected") or []]
    if files:
        ctx.flow.set("protected", sorted(set(existing + files)))
    left = list(untested or [])
    data: Dict[str, Any] = {"files": files, "commit": commit, "skipped": skipped, "untested": left}
    if done is not None:
        data["done"] = done
    ctx.flow.set_data(STAGE, data)
    per_file = _per_file_summaries(files, done)
    rows = [
        ("Spec tests", summary),
        ("Files", work.list_text(files)),
        ("Commit", commit or "(none)"),
    ]
    rows.append(("Left untested", work.list_text(["%s: %s" % (u["question_id"], u["text"]) for u in left], "(none)")))
    if per_file:
        rows.append(("Per file", "\n".join("- %s: %s" % p for p in per_file)))
    if unconfirmed is not None:
        rows.append(("Unconfirmed", work.list_text(unconfirmed)))
    record.write_step_record(ctx.flow, STAGE, rows)
    detail = "; ".join("%s: %s" % p for p in per_file)
    record.journal(ctx.flow, "Spec tests: %s%s" % (summary, " (%s)" % detail if detail else ""))
    return StageResult("done", {})


def _summary_of(result: Optional[CallResult]) -> str:
    """
    The author's own one-line summary from a call's output, or "" when the call gave none. When the author says the
    test budget left something out (`over_budget_reason`), that is appended, so the record never hides it.
    """
    if result is None or not isinstance(result.output, dict):
        return ""
    said = str(result.output.get("summary") or "").strip()
    over = str(result.output.get("over_budget_reason") or "").strip()
    return "%s Over budget: %s" % (said, over) if over else said


def _author_file(ctx: Ctx, plan: Dict[str, Any], i: int, f: str, state: Dict[str, Any],
                 protected_base: List[str], message: str) -> Optional[StageResult]:
    """
    Write one spec test file: its author call (or the answers to its parked question round), the question
    rounds, and the confirm call when the author ran out of turns. Records it done. Returns a needs_human
    result when it parks on a question round, else None.
    """
    prompt = _prompt(ctx, plan, f)
    protected = protected_base + list(state["done"])
    tried = ["one test author call"]
    result: Optional[CallResult]

    def written() -> bool:
        # Judged on committed HEAD: heal.write_call consults it only after the partial work is committed.
        # Checks only that the file is in HEAD, not that it changed since start. That is safe because _target
        # makes every spec test file a new file, so an existing test file never reaches this check.
        return heal.in_head(ctx.worktree, f)

    # D1: the partial marker is saved before any call for this file, so a crash, a kill or a non-FlowStop error
    # anywhere in its calls leaves it set. It is cleared only when the file is recorded as done (below).
    earlier = (heal.in_head(ctx.worktree, f) and not heal.in_head(ctx.worktree, f, rev=str(state["start_head"]))
               and state.get("partial") != f)
    state["partial"] = f
    _save(ctx, state)

    if state.get("phase") == "capped" and state.get("file") == f:
        # The last run stopped at the question-round cap with these still open: ask them, on a fresh budget. The
        # held questions stay saved until they are asked or answered, so a crash here loses none.
        state["rounds"] = 0
        result = work.held_result("test_author", state.get("session"), state.get("questions") or [])
    elif state.get("phase") == "waiting" and state.get("file") == f:
        answers = questions.take_answers(ctx, STAGE)
        state["untested"] = _add_untested(list(state.get("untested") or []), answers)
        result = work.resume_worker(ctx, "test_author", state.get("session"), prompt,
                                    questions.answers_for_prompt(answers), [f], message, "spec-tests-answers",
                                    done_when=written)
        state.pop("phase", None)
        state.pop("file", None)
        state.pop("session", None)
        _save(ctx, state)
    elif earlier:
        # Written by an earlier attempt that did not get recorded: go straight to the confirm step.
        # D1: a file whose author call stopped may be half-written, so it is not treated as written.
        result = None
    else:
        result = heal.write_call(ctx, work.worker_spec(ctx, "test_author", prompt, "spec-tests-%d" % i), [f],
                                 protected, message, done_when=written)

    while result is not None and work.needs_answers(result):
        state["rounds"] = int(state.get("rounds") or 0) + 1
        _save(ctx, state)
        qs = work.asked_questions(result)
        if state["rounds"] > MAX_QUESTION_ROUNDS:
            state.update(phase="capped", file=f, session=result.session_id, questions=qs)
            _save(ctx, state)
            raise work.question_cap_stop("implement", "the test author kept asking questions instead of writing tests",
                                         qs, state["rounds"] - 1)
        auto, cards = questions.resolve(
            ctx, STAGE, qs, propose=True,
            repair=implement.worker_repair(ctx, "test_author", result.session_id, prompt, [f], message,
                                           "spec-tests-repair"))
        state["untested"] = _add_untested(list(state.get("untested") or []), auto)
        for key in ("phase", "file", "session", "questions"):
            state.pop(key, None)
        if cards:
            state.update(phase="waiting", file=f, session=result.session_id)
            _save(ctx, state)
            return StageResult("needs_human", {})
        # Not saved until the worker returns: a stop in between asks any held questions again, and loses none.
        result = work.resume_worker(ctx, "test_author", result.session_id, prompt,
                                    questions.answers_for_prompt(auto), [f], message, "spec-tests-answers",
                                    done_when=written)

    said = _summary_of(result)
    confirmed = True
    if result is None or heal.ran_out_of_turns(result):
        base = work.worker_spec(ctx, "test_author", prompt + "\n\n" + CONFIRM_NOTE % f, "spec-tests-confirm-%d" % i)
        confirm_spec = dataclasses.replace(base, max_turns=config.CONFIRM_TURNS)
        confirm = heal.write_call(ctx, confirm_spec, [f], protected, message, done_when=written)
        confirmed = not heal.ran_out_of_turns(confirm)
        tried.append("one confirm call")
        said = _summary_of(confirm) or said

    if not written():
        raise FlowStop("implement", "the test author did not write the spec test file %s" % f, tried=tried)
    entry: Dict[str, Any] = {"confirmed": confirmed}
    if said:
        entry["summary"] = said
    state["done"][f] = entry
    state.pop("partial", None)
    state["rounds"] = 0
    _save(ctx, state)
    return None


def run(ctx: Ctx) -> StageResult:
    """Write and commit the spec tests one file at a time, or record why there are none. Safe to re-enter."""
    data = ctx.flow.data(STAGE)
    if "skipped" in data:
        return StageResult("done", {})
    plan = _plan(ctx)
    files = _test_files(ctx, plan)
    if not plan.get("test_spec"):
        reason = str(plan.get("untestable_reason") or "").strip() or "the plan has no test spec"
        return _finish(ctx, [], None, reason, "skipped, the plan says it cannot be tested: %s" % reason)
    if not files:
        protected = sorted(set(str(r.get("test_file")) for r in _protected_rows(ctx, plan)))
        if protected:
            raise FlowStop("implement", "every spec test file the plan names is protected (%s), so no spec test can be "
                           "written" % ", ".join(protected), tried=["no test author call"],
                           evidence="No author is given a protected file, so this flow cannot write its spec tests. Run "
                                    "`%s abandon %d`, then `%s run %d` to replan the ticket; the plan must name a spec "
                                    "test file that no protected path covers. The protected files are not handed to the "
                                    "author, so write those behaviours' tests by hand only if you want them."
                                    % (repoconfig.DRIVER, ctx.issue, repoconfig.DRIVER, ctx.issue))
        raise FlowStop("implement", "the plan names no spec test file", tried=["no test author call"])

    # Before a test is written: every spec test file must have a command that can run it. No model call.
    work.require_tests_command(ctx, files)

    wt = ctx.worktree
    message = "flow3 #%d: spec tests" % ctx.issue
    state: Dict[str, Any] = dict(data)
    state["start_head"] = str(data.get("start_head") or gitops.head_sha(wt))
    state["done"] = dict(data.get("done") or {})
    state["rounds"] = int(data.get("rounds") or 0)
    state["untested"] = list(data.get("untested") or [])
    # A behaviour whose test file is protected gets no author. Record it as left untested, once, so the step
    # record and the merge gate show it instead of the stage reporting it covered.
    for item in _protected_rows(ctx, plan):
        qid = str(item.get("id"))
        if any(u["question_id"] == qid for u in state["untested"]):
            continue
        behaviour = str(item.get("behaviour"))
        named = str(item.get("test_file"))
        record.journal(ctx.flow, "Test spec %s: its test file %s is protected, so no spec test was written for: %s"
                       % (qid, named, behaviour))
        state["untested"].append({"question_id": qid, "text": "%s (its test file %s is protected)" % (behaviour, named)})
    if state.get("phase") == "waiting" and "file" not in state:
        # Parked on a question round under the old single-call layout, which kept no `file`. The parked file is
        # the first one not yet done, so its session and answers resume instead of being dropped.
        pending = [f for f in files if f not in state["done"]]
        if pending:
            state["file"] = pending[0]
        else:
            # Nothing is left to resume: drop the parked state rather than park on no file.
            state.pop("phase", None)
            state.pop("session", None)
    _save(ctx, state)  # persisted before the first call, so a re-entry sees the same start
    start = str(state["start_head"])
    protected_base = repoconfig.always_protected(ctx.cfg) + list(ctx.cfg.protected_paths)

    for i, f in enumerate(files, 1):
        if f in state["done"]:
            continue
        parked = _author_file(ctx, plan, i, f, state, protected_base, message)
        if parked is not None:
            return parked

    head = gitops.head_sha(wt)
    commit = head if head != start else None
    written = [f for f in files if f in state["done"]]
    unconfirmed = [f for f in written if not state["done"][f].get("confirmed")]
    if unconfirmed:
        ctx.flow.event("spec-tests-unconfirmed", files=unconfirmed)
    summary = "%d spec test files written, %d left unconfirmed" % (len(written), len(unconfirmed))
    return _finish(ctx, written, commit, "", summary, done=state["done"], unconfirmed=unconfirmed,
                   untested=state["untested"])
