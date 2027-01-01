"""
Shared machinery for stages that have a model edit files (implement now, fix later).

The split of duties for a worker's questions: `run_unit` and `run_unit_checked` make ONE write call and
(unless the worker asked questions, or the stage passed `check=False` because it checks once after its
last unit) run the check. They never swallow a `needs_answers` result. The
returned CallResult still carries it, the check is not run (the tree is mid-unit), and the calling
stage owns what happens next: resolve the questions through `questions.resolve`, park for the human if
a card is open, and resume the worker with `resume_worker`. After the answers are in, the stage calls
`check_unit` to run the check for the finished unit.
"""

import dataclasses
import re
import shlex
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, cast

from scripts.flow3 import (check_attempts, config, gitops, heal, human_steps, main_red, north_star, prompts, record,
                           repoconfig, schemas, testpaths, voice)
from scripts.flow3.context import Ctx
from scripts.flow3 import plan_interfaces
from scripts.flow3.paths import is_test_path  # noqa: F401  (re-exported: implement.py and tests use work.is_test_path)
from scripts.flow3.state import FlowDir
from scripts.flow3.types import CallResult, CallSpec, CheckRun, FlowStop

# Tools a worker that edits files may use. Reads and edits only: the driver runs the check itself.
WRITE_TOOLS: Tuple[str, ...] = ("Read", "Edit", "Write", "Grep", "Glob")
# Tools for a call that only looks.
READ_TOOLS: Tuple[str, ...] = ("Read", "Grep", "Glob")
# The flow data key of the ticket's own tests: {"trees": {tree: {ok, files, command}}, "collection": {...}}.
TICKET_TESTS = "ticket_tests"


def protected_paths(ctx: Ctx, role: Optional[str] = None) -> List[str]:
    """
    The repo's protected paths plus the spec tests recorded by the spec_tests stage and every existing test
    the human answered "keep" for at the implement edit gate (`data.implement.test_edits[].kept`), less any
    the human released for the unit or the stage attempt now running (`data.fix_progress.released`, set
    and cleared by the fix stage and by a `resume --release` attempt). `.claude/flow.yaml` and the
    principles file are always protected and never released. A path from the repo's flow.yaml is never
    released.

    Callers pass the worker's role, both for the prompt listing and for enforcement: a `resume --release` file
    stays protected for every role but the one it was released to (N1); a fix-owned release applies to any
    role. The role-less form leaves out every released file, so it is not what a worker prompt should use.
    """
    out: List[str] = []
    for always in repoconfig.always_protected(ctx.cfg):
        if always not in out:
            out.append(always)
    for path in ctx.cfg.protected_paths:
        if path not in out:
            out.append(path)
    progress = ctx.flow.data("fix_progress")
    released = set(released_paths(ctx.flow))
    resume_role = progress.get("resume_released_role")
    if role is not None and resume_role and role != resume_role:
        released -= {str(x) for x in progress.get("resume_released") or []} - {str(x) for x in progress.get("released") or []}
    for path in ctx.flow.get("protected") or []:
        if str(path) not in out and str(path) not in released:
            out.append(str(path))
    for edit in ctx.flow.data("implement").get("test_edits") or []:
        # An existing test the human answered "keep" for stays as it is for the rest of the flow (#812).
        path = str(edit.get("file") or "") if isinstance(edit, dict) and edit.get("kept") else ""
        if path and path not in out and path not in released:
            out.append(path)
    return out


def guarded_paths(ctx: Ctx) -> List[str]:
    """
    The repo's protected paths plus every path in flow.yaml's `protected`, with nothing subtracted for
    releases. Used to decide plan contents (which files a unit may name), not enforcement: a released
    spec test reaches a worker only through `allowed_with_released` for its role, and `protected_paths`
    is the list enforcement reads.
    """
    out: List[str] = list(ctx.cfg.protected_paths)
    for path in ctx.flow.get("protected") or []:
        if str(path) not in out:
            out.append(str(path))
    return out


def released_paths(flow: FlowDir) -> List[str]:
    """The spec test files released now: the fix unit's release (`fix_progress.released`) and the one-attempt
    `resume --release` (`fix_progress.resume_released`), as a union. Owned here, so no other stage reads the
    fix stage's record by its key."""
    progress = flow.data("fix_progress")
    out: List[str] = []
    for key in ("released", "resume_released"):
        for x in progress.get(key) or []:
            if str(x) not in out:
                out.append(str(x))
    return out


# The keys of `fix_progress` that hold the release. set_released owns these keys: no other writer may set
# them in a stage's working state, and a stage that saves its state keeps them only from the stored record.
RELEASE_KEYS: Tuple[str, ...] = ("released", "released_by", "resume_released", "resume_released_role")


def set_released(flow: FlowDir, paths: Sequence[str], owner: str = "fix", role: Optional[str] = None) -> None:
    """
    Record the released spec test files (an empty list ends the release). Two writers: the fix stage
    (owner "fix", the default, which persists across a park) and a `resume --release` attempt (owner
    "resume", which lasts one stage attempt). The fix release is stored as `fix_progress.released` with
    `released_by` "fix"; the resume release is stored under its own key, `fix_progress.resume_released`, so
    neither writer clobbers the other.

    A resume-owned release that ends (`set_released(flow, [], owner="resume")`) removes only its own key,
    and the whole `fix_progress` record when nothing else is left in it, so the fix stage's fresh start is
    not skipped. A fix-owned release is never cleared by this path. A record a previous version wrote with
    `released_by` "resume" is still ended by this path.

    When owner="resume", an optional `role` parameter (N1) restricts the release to that role only.
    """
    progress = dict(flow.data("fix_progress"))
    if not paths and owner == "resume":
        if "resume_released" not in progress and progress.get("released_by") != "resume":
            return
        progress.pop("resume_released", None)
        progress.pop("resume_released_role", None)
        if progress.get("released_by") == "resume":
            # A record written before the separate key: its `released` list was the resume release.
            progress.pop("released", None)
            progress.pop("released_by", None)
        # An empty record reads as "no fix progress": the fix stage then starts fresh.
        flow.set_data("fix_progress", progress)
        return
    if owner == "resume":
        progress["resume_released"] = [str(p) for p in paths]
        if role:
            progress["resume_released_role"] = role
        elif "resume_released_role" in progress:
            progress.pop("resume_released_role")
        flow.set_data("fix_progress", progress)
        return
    progress["released"] = [str(p) for p in paths]
    progress["released_by"] = owner
    flow.set_data("fix_progress", progress)


def resume_release_active(flow: FlowDir) -> bool:
    """True when a `resume --release` attempt left its release on the record (not yet ended or swept)."""
    progress = flow.data("fix_progress")
    return "resume_released" in progress or progress.get("released_by") == "resume"


def allowed_with_released(ctx: Ctx, allowed: Sequence[str], role: Optional[str] = None) -> List[str]:
    """
    The files a write call may edit: `allowed` plus the released spec test files, so a released spec file
    is not reverted as out of bounds. An empty `allowed` (a unit with no file limit) stays empty.

    N1: When a role is passed, only include the resume release if it matches the role that released them.
    When role is None, never include the resume release (least privilege).
    """
    out = [str(f) for f in allowed]
    if not out:
        return out
    # A path from flow.yaml `protected_paths`, or an always-protected one, is never released, whatever the
    # record says: a hand-edited or stale record must not widen what a worker may edit.
    cfg_protected = list(ctx.cfg.protected_paths)

    def never_released(path: str) -> bool:
        return repoconfig.is_always_protected(path, ctx.cfg) or gitops.match_protected(path, cfg_protected)

    # Include fix-stage released files unconditionally
    progress = ctx.flow.data("fix_progress")
    for path in progress.get("released") or []:
        if str(path) not in out and not never_released(str(path)):
            out.append(str(path))
    # Include resume release only when role is passed and it matches or is not recorded (N1: least privilege)
    resume_released = progress.get("resume_released") or []
    resume_role = progress.get("resume_released_role")
    if resume_released and role is not None and (not resume_role or role == resume_role):
        for path in resume_released:
            if str(path) not in out and not never_released(str(path)):
                out.append(str(path))
    return out


def list_text(items: Sequence[Any], empty: str = "(none)") -> str:
    """A dash list, or `empty` when there is nothing to list."""
    lines = ["- %s" % str(i) for i in items if str(i).strip()]
    return "\n".join(lines) if lines else empty


def worker_spec(ctx: Ctx, role: str, prompt: str, label: str, model: Optional[str] = None,
                resume_session: Optional[str] = None) -> CallSpec:
    """A CallSpec for a call that edits files in the ticket worktree."""
    return CallSpec(role=role, prompt=prompt, schema=schemas.BY_ROLE[role], cwd=ctx.worktree, model=model,
                    tools=WRITE_TOOLS, allowed_tools=WRITE_TOOLS, resume_session=resume_session,
                    writes=True, label=label)


def needs_answers(result: CallResult) -> bool:
    """True when the worker stopped to ask questions instead of finishing."""
    return isinstance(result.output, dict) and result.output.get("status") == "needs_answers"


def asked_questions(result: CallResult) -> List[Dict[str, Any]]:
    """The questions a worker returned, in its order."""
    return asked_questions_in(result.output or {})


def asked_questions_in(output: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The questions in one call's output, in its order."""
    return [q for q in output.get("questions") or [] if isinstance(q, dict)]


def named_questions(qs: Sequence[Dict[str, Any]]) -> str:
    """The questions on one line, each by its id and its text, for a stop that leaves them open."""
    return "; ".join("%s (%s)" % (q.get("id"), " ".join(str(q.get("question") or "").split())) for q in qs) \
        or "(it gave no question)"


def held_result(role: str, session: Optional[str], qs: Sequence[Dict[str, Any]]) -> CallResult:
    """
    The questions a question-round cap held back, as the call result that carried them, so a resume asks them
    without calling the worker again.
    """
    return CallResult(ok=True, role=role, model="", session_id=session,
                      output={"status": "needs_answers", "summary": "", "questions": list(qs)})


def question_cap_stop(cls: str, reason: str, qs: Sequence[Dict[str, Any]], rounds: int, unless: str = "") -> FlowStop:
    """
    The stop at a stage's question-round cap. It names every question still open: one of them may be the agent's
    doubt about an answer in the person's own words, so none is dropped. The caller saves `qs` first and asks
    them on the next resume, before any other call. A caller passes `unless` to name the case where a resume does
    not ask the questions, and must then record them as set aside.
    """
    return FlowStop(cls, "%s. Still open: %s. A plain resume asks %s%s"
                    % (reason, named_questions(qs), "it" if len(qs) == 1 else "them",
                       ", unless " + unless if unless else ""),
                    tried=["answered %d rounds of questions" % rounds], resumable=True)


def check_fixer(ctx: Ctx, allowed: Sequence[str], judge: bool = True, limits: str = "") -> Callable[[CheckRun, int], None]:
    """
    The fixer heal.check calls on a red check. Round 1 is one `fixer` call on the role's configured
    model with the trimmed failure; round 2 is the same on the next model up. Both edit only `allowed`
    and never protected paths, and are committed by heal.write_call.

    For the full check, an empty `allowed` means any file except protected ones (the merge repair).
    With `judge` false the caller judges the test edits itself, with judge_fixer_test_edits.
    A non-empty `limits` text (see fixer_limits) is appended to the task after the check output.
    """
    allowed_list = allowed_with_released(ctx, allowed, role="fixer")

    def fix(run: CheckRun, rnd: int) -> None:
        base = config.model_for("fixer", ctx.cfg.models)
        model = base if rnd <= 1 else config.stronger(base)
        task = ("The %s check failed. Fix the code so it passes. This is fixer round %d."
                "\n\nCheck output (trimmed):\n%s" % (run.mode, rnd, run.trimmed or "(no output was captured)"))
        if limits:
            task += "\n\n" + limits
        protected = protected_paths(ctx, role="fixer")
        shown = allowed_list
        if run.mode == "full" and not allowed_list:
            shown = ["any file except the protected ones"]  # an empty list would read as "(none)"
        prompt = fixer_prompt(ctx, task, shown, protected)
        spec = worker_spec(ctx, "fixer", prompt, "fix-r%d" % rnd, model=model)
        pre = gitops.head_sha(ctx.worktree)
        heal.write_call(ctx, spec, allowed_list, protected,
                        "flow3 #%d: fix the %s check (round %d)" % (ctx.issue, run.mode, rnd))
        if judge:
            judge_fixer_test_edits(ctx, pre, run.mode, rnd)

    return fix


FIXER_TEST_EDITS = "fixer_test_edits"


def _existed_before(ctx: Ctx, path: str) -> bool:
    """True when `path` is in the flow's base commit or on the base branch: a test the flow did not write."""
    refs = [str(ctx.flow.data("worktree").get("base_sha") or ""), "origin/%s" % (ctx.flow.get("base") or "")]
    return any(ref and not ref.endswith("/")
               and gitops.git(["rev-parse", "-q", "--verify", "%s:%s" % (ref, path)], ctx.worktree, check=False)
               for ref in refs)


def _text_at(ctx: Ctx, sha: str, path: str) -> Optional[str]:
    """The text of `path` at commit `sha`, or None when the file is not in that commit."""
    if not gitops.git(["ls-tree", sha, "--", path], ctx.worktree, check=False):
        return None
    return gitops.git(["show", "%s:%s" % (sha, path)], ctx.worktree, check=False)


LOST_TEST_FILES = "lost"  # key in the ticket tests record: test files a fixer removed or emptied


def _lost_reason(ctx: Ctx, path: str, had_tests: bool) -> str:
    """
    Why a test file proves nothing at HEAD (deleted or renamed, or, when it defined tests before, no longer
    defines one); "" when it does.
    """
    now = _text_at(ctx, "HEAD", path)
    if now is None:
        return "deleted or renamed"
    return "no longer defines a test" if had_tests and not testpaths.defines_tests(now) else ""


def _gutted(ctx: Ctx, pre: str, files: Sequence[str]) -> List[Tuple[str, str]]:
    """
    The (file, reason) pairs for test files that existed at `pre` and are gone at HEAD, or defined a test at `pre`
    and define none at HEAD. Read from the commits, so it judges what will be shipped.
    """
    out: List[Tuple[str, str]] = []
    for f in files:
        before = _text_at(ctx, pre, f)
        if before is None:
            continue
        why = _lost_reason(ctx, f, testpaths.defines_tests(before))
        if why:
            out.append((f, why))
    return out


def _saved_lost(ctx: Ctx) -> Dict[str, bool]:
    """The test files on record as lost, each with whether it defined tests before the fixer."""
    saved = ctx.flow.data(TICKET_TESTS).get(LOST_TEST_FILES)
    return {str(f): bool(had) for f, had in saved.items()} if isinstance(saved, dict) else {}


def _note_lost(ctx: Ctx, pre: str, gone: Sequence[Tuple[str, str]]) -> None:
    """Keep the lost test files on record, so a resume still stops until each is back."""
    if not gone:
        return
    found = {f: testpaths.defines_tests(_text_at(ctx, pre, f) or "") for f, _ in gone}
    _save_ticket_tests(ctx, LOST_TEST_FILES, {**_saved_lost(ctx), **found})


def _check_lost(ctx: Ctx) -> None:
    """
    Stop, resumably, while a test file a fixer removed or emptied is still lost. Without this a resume would not
    see the file (a deleted one drops out of the ticket's list) and could read the rest as green. A file restored
    by a person is no longer lost and is dropped from the record.
    """
    saved = _saved_lost(ctx)
    if not saved:
        return
    still = [(f, _lost_reason(ctx, f, had)) for f, had in saved.items()]
    still = [(f, why) for f, why in still if why]
    if len(still) != len(saved):
        _save_ticket_tests(ctx, LOST_TEST_FILES, {f: saved[f] for f, _ in still})
    if still:
        raise FlowStop("check", "the ticket's own test files were removed or emptied by a fixer, so they prove nothing "
                       "and nothing was merged: %s" % "; ".join("%s (%s)" % fw for fw in still),
                       tried=["looked for the test files a fixer removed or emptied"], resumable=True)


def judge_fixer_test_edits(ctx: Ctx, pre: str, mode: str, rnd: int, post: str = "", include_new: bool = False) -> None:
    """
    A check fixer may not quietly weaken a test that already existed to turn a red check green (#928). The
    existing tests changed from `pre` to `post` (the current head by default) go to the edit judge. An edit that
    keeps or tightens the test is kept and recorded (`data.fixer_test_edits`, shown at the merge gate). Any other
    edit is reverted and the flow stops, naming what the test would no longer prove. A file changed again after
    `post` is left as it is and named in the stop.

    With `include_new` the test files the ticket added are judged too (any test file that exists at `pre`), so a
    fixer cannot gut a test the ticket wrote. The stop then says 'tests' rather than 'existing tests'.
    """
    wt = ctx.worktree
    post = post or gitops.head_sha(wt)
    if post == pre:
        return
    spec = {str(x) for x in ctx.flow.get("protected") or []}
    changed = [f for f in gitops.git(["diff", "--name-only", "--no-renames", pre, post], wt).splitlines()
               if f and f not in spec and is_test_path(f)
               and (_existed_before(ctx, f) or (include_new and _text_at(ctx, pre, f) is not None))]
    if include_new:
        # A test the ticket added that is now gone or emptied is not an edit to weigh: it is recorded as lost, and
        # the ticket-tests proof stops as `check` until it is back.
        added = [f for f in changed if testpaths.is_test_case_path(f) and not _existed_before(ctx, f)]
        gone = _gutted(ctx, pre, added)
        _note_lost(ctx, pre, gone)
        lost_now = {f for f, _ in gone}
        changed = [f for f in changed if f not in lost_now]
    if not changed:
        return
    kind = "tests" if include_new else "existing tests"
    diff = cap(gitops.git(["diff", "--no-renames", pre, post, "--"] + changed, wt))
    why = list_text(["%s: edited by a check fixer while fixing a red %s check (round %d); the plan did not ask for it"
                     % (f, mode, rnd) for f in changed])
    call = CallSpec(role="edit_judge", prompt=prompts.render("edit_judge", edits=why, diff=diff),
                    schema=schemas.EDIT_JUDGE, cwd=wt, tools=(), label="fixer-edit-judge-r%d" % rnd)
    result = heal.call(ctx, call)
    if not result.ok or not isinstance(result.output, dict):
        raise FlowStop("runner", "the test-edit judge returned no usable result",
                       evidence=(result.result_text or result.subtype or "")[:300] or None)
    verdicts = {str(e.get("file")): e for e in result.output.get("edits") or [] if isinstance(e, dict)}
    kept = ctx.flow.data(FIXER_TEST_EDITS).get("edits") or []
    weak: List[str] = []
    left: List[str] = []  # weak, but changed again after `post`, so not reverted
    for f in changed:
        v = verdicts.get(f) or {}
        if v.get("verdict") == "keeps_or_tightens":
            kept.append({"file": f, "verdict": "keeps_or_tightens", "reason": str(v.get("reason") or ""),
                         "applied": True, "by": "check fixer round %d" % rnd})
            continue
        lost = str(v.get("no_longer_proven") or v.get("reason") or "the edit judge did not classify this edit")
        weak.append("%s (%s)" % (f, lost.strip()))
        if gitops.git(["diff", "--name-only", "--no-renames", post, "HEAD", "--", f], wt):
            left.append(f)
        elif gitops.git(["ls-tree", pre, "--", f], wt):
            gitops.git(["checkout", pre, "--", f], wt)
        else:
            gitops.git(["rm", "-q", "-f", "--", f], wt, check=False)
    ctx.flow.set_data(FIXER_TEST_EDITS, {"edits": kept})
    if weak:
        heal.commit(ctx, "flow3 #%d: revert check-fixer edits that may weaken existing tests" % ctx.issue)
        outcome = ("the edits were reverted" if not left else "the edits were reverted, except where a later commit "
                   "changed the file again (left as it is: %s)" % ", ".join(left))
        raise FlowStop("protected", "a check fixer edited %s in a way that may weaken them, to turn a red "
                       "check green; %s: %s" % (kind, outcome, "; ".join(weak)),
                       evidence="Fix the red check by hand, or approve the test change, then resume.")


def fixer_prompt(ctx: Ctx, task: str, allowed: Sequence[str], protected: Sequence[str]) -> str:
    """The fixer prompt for a task written by the driver."""
    return prompts.render("fixer",
                          task=task,
                          allowed=list_text(allowed),
                          protected=list_text(protected),
                          interfaces=plan_interfaces.interfaces_text(plan_interfaces.plan_of(ctx)),
                          directions=voice.directions_text(ctx.flow),
                          human_results=human_steps.results_block(ctx.flow))


def check_unit(ctx: Ctx, fixer_allowed: Sequence[str], raise_on_fail: bool = True,
               use_fixer: bool = True) -> CheckRun:
    """Run the fast check for a unit with the two fixer rounds (or none when `use_fixer` is false)."""
    fixer = check_fixer(ctx, fixer_allowed) if use_fixer else None
    return heal.check(ctx, "fast", fixer=fixer, raise_on_fail=raise_on_fail)


def check_unit_or_blocked(ctx: Ctx, fixer_allowed: Sequence[str], raise_on_fail: bool = True,
                          use_fixer: bool = True) -> Tuple[CheckRun, Optional["heal.Blocked"]]:
    """
    check_unit with a blocked check fixer handled in one place. A fixer that reports it cannot finish
    from here is not retried: the red check is returned as it stands (never raised), together with the
    Blocked that ended the fixing. The caller decides what the red means: implement raises the Blocked
    as a plain stop; fix leaves the finding open.
    """
    run, blocked = guard_blocked(check_unit, ctx, fixer_allowed, raise_on_fail=raise_on_fail,
                                 use_fixer=use_fixer)
    if blocked is not None:
        run = heal.check(ctx, "fast", fixer=None, raise_on_fail=False)
        # The red run the stop is about: its full output (for the log) and its trimmed text (for the files).
        setattr(blocked, "check_output", run.output_path)
        setattr(blocked, "check_text", run.trimmed)
    return cast(CheckRun, run), blocked


def blocked_files(what: str, check_text: str, spec_files: Sequence[str], cfg_protected: Sequence[str]) -> List[str]:
    """
    The spec test files a blocked fixer is stuck on (D10): the entries of `spec_files`, in their order, that
    `what` or the red check text names, by full path or by basename when the basename is unique among
    `spec_files`. A file matching a flow.yaml protected pattern is never listed. Pure: no model, no git.
    """
    files = [str(f) for f in spec_files]
    text = "%s\n%s" % (what or "", check_text or "")
    out: List[str] = []
    for path in files:
        if path in out or gitops.match_protected(path, cfg_protected):
            continue
        base = PurePosixPath(path).name
        names = [path]
        if base and sum(1 for f in files if PurePosixPath(f).name == base) == 1:
            names.append(base)
        for name in names:
            if re.search(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", text):
                out.append(path)
                break
    return out


def names_other_paths(what: str, spec_files: Sequence[str]) -> bool:
    """True when `what` names a path-like token that is not one of `spec_files` (by full path or unique basename)."""
    files = [str(f) for f in spec_files]
    known = set(files) | {n for n in (PurePosixPath(f).name for f in files)
                          if sum(1 for f in files if PurePosixPath(f).name == n) == 1}
    for token in re.findall(r"[\w.\-]+(?:/[\w.\-]+)+|[\w\-]+\.[A-Za-z]{1,5}\b", what or ""):
        if token.startswith("./"):
            token = token[2:]
        if token.rstrip(".") not in known:
            return True
    return False


def blocked_record(ctx: Ctx, stop: Any) -> Dict[str, Any]:
    """
    The `blocked` block a stop records (D8, D10): `needs`, `what`, `said` and the derived `files`. When the
    red check that ended the fixing sits in the flow's `checks/` directory it is named by `log` (the
    basename, for the lazy log route); any other red output is kept as the last 4000 characters in
    `log_tail`. A worker-level block with no red check sets neither.
    """
    preset = getattr(stop, "preset_record", None)
    if isinstance(preset, dict):
        return dict(preset)  # a stop rebuilt from a card keeps the block it recorded
    check_output = str(getattr(stop, "check_output", "") or "")
    check_text = str(getattr(stop, "check_text", "") or "")
    what = str(getattr(stop, "what", "") or "")
    record: Dict[str, Any] = {
        "needs": str(getattr(stop, "needs", "") or "human"),
        "what": what,
        "said": str(getattr(stop, "worker_reason", "") or ""),
        "role": str(getattr(stop, "role", "") or ""),
        "files": blocked_files(what, check_text, [str(f) for f in ctx.flow.get("protected") or []],
                               ctx.cfg.protected_paths),
    }
    if check_output:
        if Path(check_output).parent == Path(ctx.flow.path) / "checks":
            record["log"] = Path(check_output).name
        elif check_text:
            record["log_tail"] = check_text[-4000:]
    return record


def release_refusal(ctx: Ctx, paths: Sequence[str], recorded: Sequence[str]) -> Optional[str]:
    """
    Why a `resume --release` request is refused, or None when every path may be released (D14). The paths
    are checked in order and the whole request is refused on the first failure: a relative path in the
    worktree, not protected by flow.yaml, one of the flow's spec test files, and one of the files the stop
    recorded as blocked.
    """
    spec = [str(f) for f in ctx.flow.get("protected") or []]
    for raw in paths:
        path = str(raw) if isinstance(raw, str) else ""
        if (not path or path.startswith("/") or PurePosixPath(path).is_absolute()
                or ".." in PurePosixPath(path).parts or "\0" in path or "\n" in path):
            return "resume refused: %s is not a relative path in the worktree" % raw
        if gitops.match_protected(path, ctx.cfg.protected_paths):
            return "resume refused: %s is protected by flow.yaml and is never released" % path
        if path not in spec:
            return "resume refused: %s is not one of this flow's spec test files" % path
        if path not in [str(f) for f in recorded]:
            return "resume refused: %s is not one of the files this stop is blocked on" % path
    return None


def tests_command_hint(files: Sequence[str], repo_root: Path) -> List[str]:
    """
    Hints to fix missing or wrong `check.tests` commands, one line per distinct kind.
    Each kind is `"*" + suffix` (the file extension) or the full path for files with no extension.
    """
    kinds = sorted({("*" + PurePosixPath(f).suffix if PurePosixPath(f).suffix else f) for f in files})
    out: List[str] = []
    for kind in kinds:
        out.append("%s tests-command %s '<command>' --repo-root %s"
                   % (repoconfig.DRIVER, shlex.quote(kind), shlex.quote(str(repo_root))))
    return out


def changed_since_base(ctx: Ctx) -> List[str]:
    """
    Every file the flow's commits added or modified since the base branch, repo-relative. Rename detection is
    off: with it on, a test file that was renamed and edited has status R and the filter would drop it.

    Raises:
        FlowStop: `environment`, when neither the merge-base nor the recorded base commit is known.
        gitops.GitError: when git cannot read the diff. Never read as "no files".
    """
    base = north_star.merge_base(ctx) or str(ctx.flow.data("worktree").get("base_sha") or "")
    if not base:
        raise FlowStop("environment", "the base commit of this flow cannot be read, so the driver cannot tell which "
                       "test files the ticket added or changed", tried=["git merge-base", "the recorded base commit"],
                       resumable=True)
    out = gitops.git(["diff", "--no-renames", "--diff-filter=AM", "--name-only", "-z", base, "HEAD"], ctx.worktree)
    return [f for f in out.split("\0") if f]


def _spec_files(ctx: Ctx) -> List[str]:
    """The spec test files the spec_tests stage recorded."""
    return [str(f) for f in ctx.flow.data("spec_tests").get("files") or []]


def ticket_test_files(ctx: Ctx) -> List[str]:
    """
    The ticket's own tests: the spec files (always) plus every test file the flow's commits added or modified
    (testpaths.is_test_case_path). Sorted, each once. Raises as `changed_since_base` does.
    """
    return sorted(set(_spec_files(ctx)) | {f for f in changed_since_base(ctx) if testpaths.is_test_case_path(f)})


def _holds_no_tests(ctx: Ctx, path: str) -> bool:
    """True only for a Python file that can be read and defines no test function or class."""
    if not path.endswith(".py"):
        return False
    try:
        return not testpaths.defines_tests((ctx.worktree / path).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return False


def _only_helpers_collected_nothing(ctx: Ctx, run: CheckRun, group: Sequence[str]) -> bool:
    """
    True when a red run says only that there was nothing to run: pytest's exit 5 ("no tests ran"), for a group
    of helper modules named like tests. A spec file is never excused, nor is a group with any file that defines
    a test. The run decides, not the file text alone: some repos' suites define no `test_` function at all.
    """
    if run.ok or run.timed_out or run.exit_code != 5:
        return False
    text = run.trimmed + "\n" + (read_text(run.output_path) if run.output_path else "")
    if "no tests ran" not in text and "collected 0 items" not in text:
        return False
    spec = set(_spec_files(ctx))
    return all(f not in spec and _holds_no_tests(ctx, f) for f in group)


def run_spec_tests_grouped(ctx: Ctx, files: Sequence[str]) -> Tuple[CheckRun, List[str]]:
    """
    Run `check.tests` on the given test files alone: the placeholders become the files, and the
    exit code is the answer. With a per-pattern `check.tests` the files are grouped by the command that
    runs them and each command runs once; the first red run is returned, else the last green one.
    A group of helper modules in which the runner found no tests is not a red
    (see `_only_helpers_collected_nothing`).

    Returns the CheckRun and the files of the group whose run is returned (the red group's files, else
    the last group's).

    Precondition: `check.tests` is set, and `files` is not empty. Either one missing is a caller bug,
    so this raises ValueError rather than running the whole suite or nothing. `run_ticket_tests` is the
    entry point for stages: it stops with `config` first and records the result.

    Raises:
        FlowStop: `config`, when a file has no command (see `uncovered_test_files`) or when
            repoconfig.fill_tests_command raises ConfigError.
    """
    if not repoconfig.has_tests(ctx.cfg):
        raise ValueError("run_spec_tests_grouped needs check.tests set in flow.yaml")
    if not files:
        raise ValueError("run_spec_tests_grouped needs at least one spec test file")
    require_ticket_test_commands(ctx, files)
    groups: Dict[str, List[str]] = {}
    for f in files:
        groups.setdefault(str(repoconfig.tests_command_for(ctx.cfg, str(f))), []).append(str(f))
    run: Optional[CheckRun] = None
    group_files: List[str] = []
    for template, group in groups.items():
        try:
            run = heal.run_once(ctx, "tests", repoconfig.fill_tests_command(template, ctx.worktree, group))
        except repoconfig.ConfigError as exc:
            raise FlowStop("config", str(exc), tried=["filled the tests command template"]) from exc
        group_files = list(group)
        if _only_helpers_collected_nothing(ctx, run, group):
            record.journal(ctx.flow, "The runner found no tests in %s: helper modules, so this is not a failure."
                           % ", ".join(group))
            run = dataclasses.replace(run, ok=True)
        if not run.ok:
            break
    if run is None:
        raise ValueError("run_spec_tests_grouped produced no run (no groups)")
    return run, group_files


def run_spec_tests(ctx: Ctx, files: Sequence[str]) -> CheckRun:
    """
    Run `check.tests` on the given test files alone. See run_spec_tests_grouped for details.
    Returns just the CheckRun; use run_spec_tests_grouped to also get the files that were tested.
    """
    return run_spec_tests_grouped(ctx, files)[0]


def uncovered_test_files(ctx: Ctx, files: Sequence[str]) -> List[str]:
    """
    The test files a per-pattern `check.tests` has no command for. Always empty when `check.tests` is one
    command (it is taken to run every file) or is not set (`require_tests_command` stops for that). No model
    call, no run.
    """
    if not ctx.cfg.check_tests_by_pattern:
        return []
    return [str(f) for f in files if repoconfig.tests_command_for(ctx.cfg, str(f)) is None]


def _command_lines(files: Sequence[str], repo_root: Path) -> str:
    """The tests-command line to run for each kind of file, one per line, and what its placeholders mean."""
    return ("%s\n\nIn the command, {files} becomes the test file paths and {names} their names without the extension "
            "(for a runner such as cargo that selects tests by name)."
            % "\n".join("`" + hint + "`" for hint in tests_command_hint(files, repo_root)))


def require_ticket_test_commands(ctx: Ctx, files: Sequence[str]) -> None:
    """Stop the flow, naming the fix, when one of the ticket's own tests has no `check.tests` command."""
    missing = uncovered_test_files(ctx, files)
    if not missing:
        return
    kinds = sorted({"*" + PurePosixPath(f).suffix if PurePosixPath(f).suffix else f for f in missing})
    raise FlowStop(
        "config",
        "check.tests in flow.yaml has no command for %s, so the driver cannot run the ticket's own tests on their "
        "own: %s. Save each command, then resume this flow (`%s resume %d`):\n\n%s"
        % (", ".join(kinds), ", ".join(missing), repoconfig.DRIVER, ctx.issue, _command_lines(missing, ctx.repo_root)),
        tried=["matched each of the ticket's test files against the patterns in check.tests"])


def require_tests_command(ctx: Ctx, files: Sequence[str]) -> None:
    """
    Stop with `config` unless `check.tests` can run every one of `files`. Quiet with no files. Nothing stands in
    for a missing command: a fast check may be only a lint, and a green from it says nothing about these tests.
    """
    if not files:
        return
    if not repoconfig.has_tests(ctx.cfg):
        raise FlowStop(
            "config",
            "the ticket's own tests cannot be run on their own because check.tests is not set in flow.yaml: %s. "
            "Save a command for each kind, then resume this flow (`%s resume %d`):\n\n%s"
            % (", ".join(str(f) for f in files), repoconfig.DRIVER, ctx.issue, _command_lines(files, ctx.repo_root)),
            tried=["looked for check.tests in flow.yaml"])
    require_ticket_test_commands(ctx, files)


def _clean_tree(ctx: Ctx) -> str:
    """HEAD's tree id when the worktree has no uncommitted change, else ""; "" too when git cannot say."""
    try:
        return "" if gitops.changed_files(ctx.worktree) else gitops.tree_id(ctx.worktree)
    except (gitops.GitError, OSError):
        return ""


def _recorded_trees(ctx: Ctx) -> Dict[str, Any]:
    trees = ctx.flow.data(TICKET_TESTS).get("trees")
    return dict(trees) if isinstance(trees, dict) else {}


def _save_ticket_tests(ctx: Ctx, key: str, value: Any) -> None:
    ctx.flow.set_data(TICKET_TESTS, {**ctx.flow.data(TICKET_TESTS), key: value})


def record_ticket_tests(ctx: Ctx, run: CheckRun, files: Sequence[str]) -> None:
    """
    Record the run under the git tree it ran on. The newest run wins: it replaces the tree's whole entry, so a
    green after a red on the same tree is green. Only a clean worktree is recorded, because checks.run reports
    HEAD's tree even when uncommitted edits were tested. This is never a fast or a full pass.
    """
    if not run.tree or run.tree != _clean_tree(ctx):
        _journal_not_recorded(ctx)
        return
    trees = _recorded_trees(ctx)
    trees[run.tree] = {"ok": bool(run.ok), "files": [str(f) for f in files], "command": run.command}
    _save_ticket_tests(ctx, "trees", trees)


def _journal_not_recorded(ctx: Ctx) -> None:
    record.journal(ctx.flow, "The result of the ticket's own tests was not recorded: the worktree had uncommitted "
                             "changes, or the run reported no tree of its own.")


def _candidates_and_unreadable(ctx: Ctx) -> Tuple[List[str], List[str]]:
    """
    The collection candidates (the ticket's test files, then the changed Python files under a test path that
    define tests under another name) and the changed files that could not be read.
    """
    candidates = set(_spec_files(ctx))
    unreadable: List[str] = []
    try:
        changed = changed_since_base(ctx)
    except (gitops.GitError, FlowStop):
        changed = []  # ticket_test_files raises for this; a report does not
    candidates |= {f for f in changed if testpaths.is_test_case_path(f)}
    for f in changed:
        if f in candidates or not f.endswith(".py") or not is_test_path(f) or testpaths.is_support_path(f):
            continue
        try:
            text = (ctx.worktree / f).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            unreadable.append(f)
            continue
        if testpaths.defines_tests(text):
            candidates.add(f)
    return sorted(candidates), unreadable


def collection_candidates(ctx: Ctx) -> List[str]:
    """
    The files collection is checked for: the ticket's test files plus the misnamed test files the changed
    files show. Repo-relative, sorted, no duplicates.
    """
    return _candidates_and_unreadable(ctx)[0]


def _record_collection(ctx: Ctx) -> None:
    """
    Record, once per tree, which test files pytest's discovery rules would never collect, among the
    collection candidates (see collection_candidates). Inform only: it never stops the flow.
    """
    try:
        tree = gitops.tree_id(ctx.worktree)
    except gitops.GitError:
        return
    earlier = ctx.flow.data(TICKET_TESTS).get("collection")
    if isinstance(earlier, dict) and earlier.get("tree") == tree:
        return
    candidates, unreadable = _candidates_and_unreadable(ctx)
    report = testpaths.collection_report(ctx.worktree, candidates)
    uncollected = [{"path": u.path, "reason": u.reason} for u in report.uncollected]
    _save_ticket_tests(ctx, "collection", {"tree": tree, "uncollected": uncollected,
                                           "unchecked": sorted(set(report.unchecked) | set(unreadable))})
    if uncollected:
        record.journal(ctx.flow, "Test files the runner would not collect by its own rules:\n"
                       + "\n".join("- %s: %s" % (u["path"], u["reason"]) for u in uncollected))
        ctx.flow.event("ticket_tests_uncollected", tree=tree, files=[u["path"] for u in uncollected])


def run_ticket_tests(ctx: Ctx, files: Sequence[str]) -> Tuple[CheckRun, List[str]]:
    """
    Run the ticket's own tests on their own and record the result for the current tree. Returns what
    run_spec_tests_grouped returns: the run, and the red group's files (the last group's when all are green).

    Raises:
        FlowStop: `config`, when check.tests cannot run every file.
    """
    require_tests_command(ctx, files)
    _record_collection(ctx)
    before = _clean_tree(ctx)
    run, group = run_spec_tests_grouped(ctx, files)
    if before and before == run.tree:
        record_ticket_tests(ctx, run, files)
    else:
        _journal_not_recorded(ctx)
    return run, group


def ticket_tests_state(ctx: Ctx, files: Optional[Sequence[str]] = None) -> str:
    """
    `no_files`, `not_run`, `red` or `green` for the ticket's own tests on the current tree. Uncommitted changes
    read as `not_run`, and so does a green that did not cover every file or a record that cannot be understood.
    """
    wanted = [str(f) for f in (ticket_test_files(ctx) if files is None else files)]
    if not wanted:
        return "no_files"
    tree = _clean_tree(ctx)
    entry = _recorded_trees(ctx).get(tree) if tree else None
    if not isinstance(entry, dict) or not isinstance(entry.get("ok"), bool):
        return "not_run"
    if not entry["ok"]:
        return "red"
    covered = entry.get("files")
    return "green" if isinstance(covered, list) and all(f in covered for f in wanted) else "not_run"


def never_passed(ctx: Ctx, files: Optional[Sequence[str]] = None) -> List[str]:
    """The ticket's test files with no recorded green on the current clean tree: all of them, or none."""
    wanted = [str(f) for f in (ticket_test_files(ctx) if files is None else files)]
    return [] if ticket_tests_state(ctx, wanted) in ("no_files", "green") else wanted


def require_ticket_tests_green(ctx: Ctx) -> None:
    """
    Stop unless the ticket's own tests passed on the current tree. Quiet when the ticket has no test files.

    Raises:
        FlowStop: `config`, when check.tests cannot run them; `check`, when they have no green for this tree.
    """
    files = ticket_test_files(ctx)
    require_tests_command(ctx, files)
    missing = never_passed(ctx, files)
    if not missing:
        return
    if not _clean_tree(ctx):
        why = "the worktree has uncommitted changes, so no result counts for it"
    elif ticket_tests_state(ctx, files) == "red":
        why = "their last run on this tree failed"
    else:
        why = "they have not run on this tree"
    raise FlowStop("check", "the ticket's own tests have no passing run on the current tree (%s): %s"
                   % (why, ", ".join(missing)), tried=["looked for a recorded pass on this tree"])


HUMAN_SOURCES = ("human", "epic", "reused")


def _answer_lines(ctx: Ctx) -> Tuple[List[str], List[str]]:
    """
    The recorded decisions as one line each, `- question: answer`, split into the human's answers (source human,
    epic or reused) and every other recorded decision. Reads the document record.write_decision stores:
    `card` holds the question, `answer` (a dict) the answer. Anything missing or of another type is tolerated.
    """
    human: List[str] = []
    other: List[str] = []
    for doc in record.read_decisions(ctx.flow):
        if not isinstance(doc, dict):
            continue
        raw_card = doc.get("card")
        raw_ans = doc.get("answer")
        card: Dict[str, Any] = raw_card if isinstance(raw_card, dict) else {}
        ans: Dict[str, Any] = raw_ans if isinstance(raw_ans, dict) else {}
        question = " ".join(str(card.get("decision") or card.get("question") or doc.get("question_id") or "").split())
        text = " ".join(str(ans.get("text") or "").split())
        chosen = str(ans.get("option_id") or "")
        if not text and chosen:
            for opt in card.get("options") or []:
                if isinstance(opt, dict) and str(opt.get("id") or "") == chosen:
                    text = " ".join(str(opt.get("label") or "").split())
                    break
        for key, label in (("words", "in their words"), ("plan_instead", "plan instead")):
            extra = " ".join(str(ans.get(key) or "").split())
            if extra:
                text = ("%s (%s: %s)" % (text, label, extra)) if text else "(%s: %s)" % (label, extra)
        if not text:
            continue
        line = "- %s: %s" % (question or str(doc.get("question_id") or ""), text)
        (human if str(ans.get("source") or "") in HUMAN_SOURCES else other).append(line)
    return human, other


def fixer_limits(ctx: Ctx) -> str:
    """
    The limits a fixer works under: the ticket's goal, acceptance criteria, non-goals, the settled decisions
    of the plan, and the human's answers. Parts with nothing in them are left out.
    """
    plan = ctx.flow.data("plan").get("plan") or {}
    parts: List[str] = []
    goal = " ".join(str(plan.get("goal") or "").split())
    if goal:
        parts.append("Goal of this change:\n%s" % goal)
    acceptance = ["- %s: %s" % (ac.get("id") or "", " ".join(str(ac.get("text") or "").split()))
                  for ac in plan.get("acceptance_criteria") or [] if isinstance(ac, dict) and ac.get("text")]
    if acceptance:
        parts.append("Acceptance criteria:\n" + "\n".join(acceptance))
    non_goals = [" ".join(str(g).split()) for g in plan.get("non_goals") or [] if str(g).strip()]
    if non_goals:
        parts.append("Non-goals:\n" + list_text(non_goals))
    settled = ["- %s: chose %s" % (" ".join(str(s.get("question") or "").split()),
                                   " ".join(str(s.get("chosen") or "").split()))
               for s in plan.get("settled") or [] if isinstance(s, dict) and s.get("chosen")]
    if settled:
        parts.append("Settled decisions:\n" + "\n".join(settled))
    human, other = _answer_lines(ctx)
    if human:
        parts.append("The human's answers:\n" + "\n".join(human))
    if other:
        parts.append("Other recorded decisions:\n" + "\n".join(other))
    parts.append("The fix must agree with the purpose of this change and with these decisions. Do not loosen a "
                 "test or drop behaviour to get a green. If the only fix would break one of them, change nothing "
                 "and return `blocked` with `needs` set to `human` and name the decision. Do not use "
                 "`needs_answers`.")
    return "\n\n".join(parts)


def _ticket_tests_red(ctx: Ctx, run: CheckRun, files: Sequence[str], tried: List[str], reason: str = "") -> FlowStop:
    """
    The stop for ticket tests that stay red, or that the fixer left unable to prove anything. `reason` is the whole
    lead sentence when a caller has one (a blocked fixer, a test the fixer removed); the default names the red files.
    """
    names = ", ".join(str(f) for f in files)
    lead = reason.rstrip(". ") if reason else "the ticket's own test files (%s) are red on this code" % names
    text = "%s, so nothing was merged" % lead
    return FlowStop("check", text, evidence=run.output_path or None, tried=tried,
                    failing_tests=heal.failing_tests(run), resumable=True)


def prove_ticket_tests(ctx: Ctx, fixer: Optional[Callable[[CheckRun, int], None]] = None) -> Optional[Dict[str, Any]]:
    """
    Prove the ticket's own tests are green on the current (clean, base-synced) tree. Returns None when the ticket
    has no test files. A green recorded for this tree is reused and not run again. On a red with a `fixer`, the
    fixer is called once, then the test files are read again and run once more. A blocked fixer or a second red
    stops the flow as `check`, resumable; nothing is merged.

    Raises:
        FlowStop: `config`, when check.tests cannot run them; `check`, when they stay red or the fixer is blocked;
            `protected`, when the test-edit judge stops a fixer edit.
    """
    _check_lost(ctx)  # before the early return: a deleted only test file leaves nothing to list
    files = ticket_test_files(ctx)
    if not files:
        return None
    require_tests_command(ctx, files)
    heal.require_clean(ctx.worktree)
    run: Optional[CheckRun] = None
    reused = ticket_tests_state(ctx, files) == "green"
    fixed = False
    if not reused:
        run, _ = run_ticket_tests(ctx, files)
        if run.ok and ticket_tests_state(ctx, files) != "green":
            run, _ = run_ticket_tests(ctx, files)  # green but not recorded for this tree: run it once more
        if not run.ok:
            tried = [check_attempts.ran_red(run.command)]
            if fixer is None:
                raise _ticket_tests_red(ctx, run, files, tried)
            # A red that is main's own failure is not this ticket's to fix: stop before the one fixer try (#1509).
            main_red.pause_if_affected(ctx, run, tried)
            fixed = True
            pre = gitops.head_sha(ctx.worktree)
            _, blocked = guard_blocked(fixer, run, 1)
            if blocked is not None:
                tried.append(check_attempts.ONE_FIXER_ROUND)
                why = str(getattr(blocked, "worker_reason", "") or getattr(blocked, "what", "") or blocked)
                raise _ticket_tests_red(ctx, run, files, tried,
                                        "the ticket's own test files (%s) are red on this code; the fixer was blocked: %s"
                                        % (", ".join(files), why))
            gone = _gutted(ctx, pre, files)
            if gone:
                # A test the fixer deleted, renamed or emptied proves nothing; keep it on record so a resume still
                # stops until it is back, and stop before any run can read it as green.
                _note_lost(ctx, pre, gone)
                tried.append(check_attempts.ONE_FIXER_ROUND)
                raise _ticket_tests_red(ctx, run, files, tried,
                                        "the fixer removed or emptied a ticket test, so it proves nothing: %s"
                                        % ", ".join("%s (%s)" % fw for fw in gone))
            # Read again (the fixer may have added a test file), and keep the files it was asked about.
            files = sorted(set(files) | set(ticket_test_files(ctx)))
            run, _ = run_ticket_tests(ctx, files)
            if not run.ok:
                tried += [check_attempts.ONE_FIXER_ROUND, check_attempts.SPEC_TESTS_AGAIN_RED]
                raise _ticket_tests_red(ctx, run, files, tried)
    require_ticket_tests_green(ctx)
    tree = _clean_tree(ctx)
    entry = _recorded_trees(ctx).get(tree) or {}
    command = str((run.command if run is not None else entry.get("command")) or "")
    return {"ok": True, "tree": tree, "reused": reused, "command": command, "files": list(files), "fixed": fixed}


def unit_files_touched(ctx: Ctx, files: Sequence[str], since: str) -> bool:
    """
    True only when `files` is a non-empty list of plain file paths, every one exists in HEAD, and every one
    was changed by the commits from `since` to HEAD. A directory or glob in the list makes it False, so a
    directory unit never takes the verify exit and always uses its continuations or escalation. Never raises:
    a git failure reads as not done.
    """
    if not files:
        return False
    try:
        _present, missing, concrete = heal.allowed_status(ctx.worktree, files, since)
        if not concrete or missing:
            return False
        changed = set(gitops.git(["diff", "--name-only", since, "HEAD"], ctx.worktree).splitlines())
    except gitops.GitError:
        return False
    return all(str(f) in changed for f in files)


def check_ticket_tests(ctx: Ctx, fixer_allowed: Sequence[str]) -> Optional[CheckRun]:
    """
    Run the ticket's own tests alone after a change made later than implement (the fix stage calls this after
    every attempt). This is what lets `check.fast` be a cheap lint and type check: the ticket's tests still run
    after every fix, and the whole suite runs once, at the merge gate.

    Returns None, and journals it, when the ticket has no test files. A red gets one fixer round (spec tests stay
    protected) and one more run. A fixer that reports it is blocked leaves the red run as the result and as the
    record, as the fast check does.

    Raises:
        FlowStop: `config`, when check.tests cannot run them; `check`, when they are still red after the
            fixer round.
    """
    files = ticket_test_files(ctx)
    if not files:
        _record_collection(ctx)  # a misnamed test file is still reported
        record.journal(ctx.flow, "Ticket tests: this ticket has no test files of its own.")
        return None
    run, _ = run_ticket_tests(ctx, files)
    if run.ok:
        return run
    _, blocked = guard_blocked(check_fixer(ctx, fixer_allowed), run, 1)
    if blocked is not None:
        return run
    again, _ = run_ticket_tests(ctx, ticket_test_files(ctx))  # read again: the fixer may have added a test file
    if not again.ok:
        raise FlowStop("check", "the ticket's own tests fail after the review fixes",
                       evidence=again.output_path or None,
                       tried=[check_attempts.ran_red(run.command), check_attempts.ONE_FIXER_ROUND,
                              check_attempts.SPEC_TESTS_AGAIN_RED],
                       failing_tests=heal.failing_tests(again))
    return again


def run_unit_checked(ctx: Ctx, unit: Dict[str, Any], role: str, prompt: str, message: str,
                     fixer_allowed: Optional[Sequence[str]] = None, raise_on_fail: bool = True,
                     use_fixer: bool = True, resume_session: Optional[str] = None,
                     check: bool = True) -> Tuple[CallResult, Optional[CheckRun]]:
    """
    One write call restricted to the unit's files, then the check. Returns the worker's result and the
    CheckRun. The CheckRun is None in two cases with different meanings:
    - Worker asked questions: no check is run until the stage has the answers (see module docstring).
    - check=False: the stage checks once after all units, not per unit.
    When a unit needs no check at all, use run_unit directly instead of this function.
    With raise_on_fail false a red check is returned, not raised.
    """
    files = [str(f) for f in unit["files"]]
    spec = worker_spec(ctx, role, prompt, "unit-%s" % unit.get("id"), resume_session=resume_session)
    unit_start = gitops.head_sha(ctx.worktree)
    result = heal.write_call(ctx, spec, allowed_with_released(ctx, files, role=role), protected_paths(ctx, role=role), message,
                             done_when=lambda: unit_files_touched(ctx, files, unit_start))
    if needs_answers(result) or not check:
        return result, None
    run = check_unit(ctx, fixer_allowed or files, raise_on_fail=raise_on_fail, use_fixer=use_fixer)
    return result, run


def run_unit(ctx: Ctx, unit: Dict[str, Any], role: str, prompt: str, message: str,
             fixer_allowed: Optional[Sequence[str]] = None, raise_on_fail: bool = True) -> CallResult:
    """
    One heal.write_call (allowed = the unit's files, protected = protected_paths), then the fast check
    healed by check_fixer. Returns the worker's CallResult. A `needs_answers` result is returned as it
    is, without a check, for the stage to handle. With raise_on_fail false, a red check does not stop;
    use run_unit_checked to get the red CheckRun.
    """
    return run_unit_checked(ctx, unit, role, prompt, message, fixer_allowed, raise_on_fail)[0]


def guard_blocked(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Tuple[Optional[Any], Optional["heal.Blocked"]]:
    """
    Call a function that may raise heal.Blocked and return either the result or the caught exception.

    The function's normal return value is returned as the first tuple element. If heal.Blocked is raised,
    None is returned as the first element, and the exception is returned as the second element. Otherwise,
    the second element is None.

    This centralizes Blocked handling in one place: workers and check fixers that raise Blocked are routed
    through a single handler instead of being caught in multiple places (answered-card resume, check fixer
    paths, etc.). Use it like:

        result, blocked = guard_blocked(work.resume_worker, ctx, ...)
        if blocked:
            return self._blocked(unit, blocked)  # or similar handler
    """
    try:
        return fn(*args, **kwargs), None
    except heal.Blocked as exc:
        return None, exc


def resume_worker(ctx: Ctx, role: str, session_id: Optional[str], original_prompt: str, answers_text: str,
                  allowed: Sequence[str], message: str, label: str,
                  done_when: Optional[Callable[[], bool]] = None) -> CallResult:
    """
    Continue a worker that asked questions, with the answers. Resumes its session when one was kept;
    otherwise restates the original prompt. Same bounds as the first call. No check is run here.
    `done_when` is passed to heal.write_call, so a turn cap after the work is finished returns for the
    stage to verify instead of continuing; pass the same test the first call of the unit uses.
    """
    body = prompts.render("work_answers", answers=answers_text, directions=voice.directions_text(ctx.flow))
    prompt = body if session_id else original_prompt + "\n\n" + body
    spec = worker_spec(ctx, role, prompt, label, resume_session=session_id)
    # N1: Pass role to allowed_with_released to restrict resume release to this role only
    return heal.write_call(ctx, spec, allowed_with_released(ctx, list(allowed), role=role), protected_paths(ctx, role=role), message,
                           done_when=done_when)


def read_text(path: str, fallback: str = "") -> str:
    """A file's text, or `fallback` when it cannot be read."""
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return fallback


def cap(text: str, limit: int = 30000) -> str:
    """Cut long text for a prompt, keeping the head and saying so."""
    if len(text) <= limit:
        return text
    return text[:limit] + "\n... (cut: %d more characters)" % (len(text) - limit)
