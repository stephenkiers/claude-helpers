"""
The spec_tests stage (PLAN.md section 7.3): before any implementation exists, a test author gets the
test spec and the interface signatures only, and writes the tests. The driver commits them and records
their paths as protected. The check is not run here: the tests are meant to be red until the units land.
"""

from pathlib import PurePosixPath
from typing import Any, Dict, List, Optional

from scripts.flow3 import gitops, heal, plan_interfaces, prompts, questions, record, repoconfig, voice
from scripts.flow3.context import Ctx
from scripts.flow3.steps import implement, work
from scripts.flow3.types import FlowStop, StageResult

STAGE = "spec_tests"
MAX_QUESTION_ROUNDS = 3


def _plan(ctx: Ctx) -> Dict[str, Any]:
    plan = ctx.flow.data("plan").get("plan")
    return plan if isinstance(plan, dict) else {}


def _in_base(ctx: Ctx, path: str) -> bool:
    base = str(ctx.flow.data("worktree").get("base_sha") or "HEAD")
    try:
        gitops.git(["cat-file", "-e", "%s:%s" % (base, path)], ctx.worktree)
        return True
    except gitops.GitError:
        return False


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
    files: List[str] = []
    for item in plan.get("test_spec") or []:
        path = _target(ctx, str(item.get("test_file") or "") if isinstance(item, dict) else "")
        if path and path not in files:
            files.append(path)
    return files


def _spec_text(ctx: Ctx, plan: Dict[str, Any]) -> str:
    rows = []
    for item in plan.get("test_spec") or []:
        if isinstance(item, dict):
            rows.append("- %s: %s (write it in %s)" % (
                item.get("id"), item.get("behaviour"), _target(ctx, str(item.get("test_file") or ""))))
    return "\n".join(rows) or "(none)"


def _add_untested(untested: List[Dict[str, str]], answers: Dict[str, Any]) -> List[Dict[str, str]]:
    """Add the behaviours a human or the driver left out of the spec tests (leave_untested), once each."""
    for a in questions.left_untested(answers):
        if not any(u["question_id"] == a.question_id for u in untested):
            untested.append({"question_id": a.question_id, "text": a.text})
    return untested


def _prompt(ctx: Ctx, plan: Dict[str, Any], files: List[str]) -> str:
    # Spec-blind by construction: only the test spec, interfaces, how tests run, and the human's
    # directions. Never units, steps, the goal, or expert advice.
    return prompts.render(
        "test_author",
        test_spec=_spec_text(ctx, plan),
        interfaces=plan_interfaces.interfaces_text(plan_interfaces.plan_of(ctx)),
        test_command=_how_run(ctx, files),
        files=work.list_text(files),
        directions=voice.directions_text(ctx.flow))


def _how_run(ctx: Ctx, files: List[str]) -> str:
    """What the test author is told about running tests: the commands for these files, else the fast check."""
    commands = [c for c in dict.fromkeys(repoconfig.tests_command_for(ctx.cfg, f) for f in files) if c]
    return "\n".join(commands) or ctx.cfg.check_fast


def _finish(ctx: Ctx, files: List[str], commit: Optional[str], skipped: str, summary: str,
            untested: List[Dict[str, str]]) -> StageResult:
    existing = [str(p) for p in ctx.flow.get("protected") or []]
    if files:
        ctx.flow.set("protected", sorted(set(existing + files)))
    ctx.flow.set_data(STAGE, {"files": files, "commit": commit, "skipped": skipped, "untested": untested})
    record.write_step_record(ctx.flow, STAGE, [
        ("Spec tests", summary),
        ("Files", work.list_text(files)),
        ("Commit", commit or "(none)"),
        ("Left untested", work.list_text(["%s: %s" % (u["question_id"], u["text"]) for u in untested], "(none)")),
    ])
    record.journal(ctx.flow, "Spec tests: %s" % summary)
    return StageResult("done", {})


def run(ctx: Ctx) -> StageResult:
    """Write and commit the spec tests, or record why there are none. Safe to re-enter."""
    data = ctx.flow.data(STAGE)
    if "skipped" in data:
        return StageResult("done", {})
    plan = _plan(ctx)
    files = _test_files(ctx, plan)
    if not plan.get("test_spec"):
        reason = str(plan.get("untestable_reason") or "").strip() or "the plan has no test spec"
        return _finish(ctx, [], None, reason, "skipped, the plan says it cannot be tested: %s" % reason, [])

    # Before a test is written: every spec test file must have a command that can run it. No model call.
    work.require_spec_commands(ctx, files)

    wt = ctx.worktree
    prompt = _prompt(ctx, plan, files)
    message = "flow3 #%d: spec tests" % ctx.issue
    start = str(data.get("start_head") or gitops.head_sha(wt))
    protected = list(ctx.cfg.protected_paths)
    rounds = int(data.get("rounds") or 0)
    untested: List[Dict[str, str]] = list(data.get("untested") or [])

    if data.get("phase") == "waiting":
        answers = questions.take_answers(ctx, STAGE)
        untested = _add_untested(untested, answers)
        result = work.resume_worker(ctx, "test_author", data.get("session"), prompt,
                                    questions.answers_for_prompt(answers), files, message, "spec-tests-answers")
    else:
        spec = work.worker_spec(ctx, "test_author", prompt, "spec-tests")
        result = heal.write_call(ctx, spec, files, protected, message)

    while work.needs_answers(result):
        rounds += 1
        if rounds > MAX_QUESTION_ROUNDS:
            raise FlowStop("implement", "the test author kept asking questions instead of writing tests",
                           tried=["answered %d rounds of questions" % (rounds - 1)])
        qs = [q for q in (result.output or {}).get("questions") or [] if isinstance(q, dict)]
        auto, cards = questions.resolve(
            ctx, STAGE, qs, propose=True,
            repair=implement.worker_repair(ctx, "test_author", result.session_id, prompt, files, message,
                                           "spec-tests-repair"))
        untested = _add_untested(untested, auto)
        if cards:
            ctx.flow.set_data(STAGE, {"phase": "waiting", "session": result.session_id,
                                      "start_head": start, "rounds": rounds, "untested": untested})
            return StageResult("needs_human", {})
        result = work.resume_worker(ctx, "test_author", result.session_id, prompt,
                                    questions.answers_for_prompt(auto), files, message, "spec-tests-answers")

    head = gitops.head_sha(wt)
    commit = head if head != start else None
    written = [f for f in files if (wt / f).is_file()]
    if not written:
        raise FlowStop("implement", "the test author wrote none of the spec test files: %s" % ", ".join(files),
                       tried=["one test author call"])
    summary = str((result.output or {}).get("summary") or "tests written")
    return _finish(ctx, written, commit, "", summary, untested)

