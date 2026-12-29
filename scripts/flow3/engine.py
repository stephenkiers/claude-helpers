"""
The engine: feeds events to the pure driver, saves state, and performs the actions it returns.

It loops while the action is `run_stage`, turning each stage's outcome into the next event. Any
other action ends the loop and is returned to the caller.
"""

import contextlib
import dataclasses
import json
import os
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, NoReturn, Optional, Sequence, Tuple

from scripts.flow3 import (agents, checks, codepin, dead_driver, driver, gitops, heal, hold, human_steps, questions,
                           record, repair_record, shutdown, signoff, stop_card)
from scripts.flow3.gitops import GitError
from scripts.flow3.stages import StageFn
from scripts.flow3.state import FlowDir
from scripts.flow3.steps import work
from scripts.flow3.types import (COMMIT_FAILED_STAGE, REFUSED_STAGE, Action, Event, FlowStop, StageResult, StopInfo,
                                 not_driver_activity)
# Kept importable here: not_driver_activity builds on it, and ticket_metrics must share the same predicate.
from scripts.flow3.types import resume_bookkeeping  # noqa: F401
from scripts.workflow.fsutil import LockHeld, atomic_write_text, nonblocking_flock

__all__ = ["StageFn", "ResumeRefused", "resume_refusal", "run_flow", "resume_command", "protected_commit_refusal",
           "merge_command_refusal", "commit_precheck", "DEAD_DRIVER_MARKER"]

OTHER_FILE = "other_file"
IMPLEMENT = "implement"
RELEASE_ONLY_MSG = ("resume refused: --release applies only to a stop where the implement fixer is blocked "
                    "on another file")
NOTE_NO_WORKTREE_STATE = ("note: this stop has no recorded worktree state, so resume cannot tell whether "
                          "anything changed")
NOTE_RELEASED_NOTHING = ("note: --release released nothing: this stop names no files to release, so this runs "
                         "as a plain resume")
MERGE_STAGES = ("merge", "merge_gate")
# The agent roles of the merge-stage commands (mergegate passes these as the check mode). A dead driver's one may be
# merging the PR or running a post-merge script, so --commit refuses rather than kills it.
MERGE_COMMAND_ROLES = ("merge", "pre_merge", "post_merge")
# Set while a dead driver may have left edits no one has checked. Cleared once the tree is clean.
DEAD_DRIVER_MARKER = "dead_driver_edits"
TEXT_CAP = 300
# A run lock found held is tried again this many times, this far apart, before the flow is called busy.
LOCK_TRIES = 3
LOCK_RETRY_SECS = 0.5


def resume_command(flow: FlowDir) -> str:
    """The exact command that resumes this flow."""
    return f"python3 -m scripts.flow3 resume {flow.get('repo')} {flow.get('issue')}"


class ResumeRefused(Exception):
    """A resume that the flow's own stop record refuses. The stage did not run, nothing was cleared, and the stop
    is kept. A refusal is journaled, recorded as a `resume_refused` event, and added to the stop's `tried` list,
    where a newer refusal replaces the older one. Two exceptions to "nothing else in the flow changed": a
    `--commit` that failed (recorded as a `resume_commit` event), and a `--commit` that committed and then found
    files still dirty. That commit is already made, so the refusal names its sha, and it is journaled and
    recorded as an event at once. The next resume judges it through the merge gate, because HEAD differs from
    the head recorded for the merge stage or ship."""


def _blocked_files(blocked: Optional[Mapping[str, Any]]) -> List[str]:
    raw = (blocked or {}).get("files")
    return [str(x) for x in raw] if isinstance(raw, list) else []


def _worktree_state(flow: FlowDir) -> Tuple[str, str, str]:
    """(worktree, HEAD sha, fingerprint) now. Each part fails soft to an empty string."""
    worktree = str(flow.get("worktree") or "")
    if not worktree:
        return "", "", ""
    path = Path(worktree)
    try:
        head = gitops.head_sha(path)
    except (GitError, OSError):
        head = ""
    try:
        tree = gitops.worktree_fingerprint(path)
    except (GitError, OSError):
        tree = ""
    return worktree, head, tree


def _same_worktree(flow: FlowDir, stop: StopInfo) -> bool:
    """True when HEAD and the fingerprint are the ones recorded at the stop. An empty record is never the same."""
    if not stop.head or not stop.tree:
        return False
    _, head, tree = _worktree_state(flow)
    return head == stop.head and tree == stop.tree


def _no_state_notice(stop: StopInfo) -> Optional[str]:
    """The notice for a stop with no recorded worktree state, else None."""
    return NOTE_NO_WORKTREE_STATE if not stop.head or not stop.tree else None


def _join_notices(*notes: Optional[str]) -> Optional[str]:
    kept = [n for n in notes if n is not None]
    return "\n".join(kept) if kept else None


def _stop_with_state(flow: FlowDir, stop: StopInfo, released: Tuple[str, ...]) -> StopInfo:
    worktree, head, tree = _worktree_state(flow)
    card = flow.data("card_release")
    card_files = tuple(str(f) for f in (card.get("files") or [])) if isinstance(card, dict) else ()
    return dataclasses.replace(stop, worktree=worktree, head=head, tree=tree, released=tuple(dict.fromkeys([*map(str, released), *card_files])))


def _blocked_of(ctx: Any, stop: FlowStop) -> Optional[dict]:
    """The structured block for a worker-level stop (one with `needs`). A failure here never loses the stop."""
    if not hasattr(stop, "needs"):
        return None
    try:
        return work.blocked_record(ctx, stop)
    except Exception as exc:
        # D4: Log exception to distinguish "legacy stop" from "fingerprint failed"
        reason = "fingerprint failed" if "fingerprint" in str(exc).lower() else "blocked_record failed"
        try:
            ctx.flow.event("error", stage="blocked_record", reason=reason, error=str(exc))
        except (AttributeError, OSError, KeyError):
            pass  # ctx.flow may not exist or fail to write
        print(f"flow3: {reason} while extracting blocked record: {exc}", file=sys.stderr)
        # Keep the block's kind so the unchanged-tree refusal still applies; only the file list is lost.
        needs = getattr(stop, "needs", None)
        return {"needs": needs, "files": [], "what": str(getattr(stop, "what", "") or "")} if needs == OTHER_FILE else None


def _steps_names(steps: Sequence[Any]) -> str:
    """The open steps by id and text: never a result, which a step keeps only in the local flow data."""
    return _bounded("; ".join("%s (%s)" % (s.text, s.id) for s in steps))


_LAST_RUN = threading.local()  # whether this thread's current run_flow already resumed on its own steps-ready check


def _steps_ready(flow: FlowDir) -> bool:
    """True when a run may carry a flow parked on human steps on (human_steps.resumable) and no question waits."""
    if flow.flow_state().status != "waiting_human" or questions.open_batch(flow) is not None:
        return False
    try:
        return human_steps.resumable(flow)
    except human_steps.StepError:
        return False


def _steps_refusal(flow: FlowDir) -> Optional[str]:
    """The refusal for a resume of a flow parked on human steps that are not all done, or None. Read-only. A flow
    parked on a question (no steps gate) is not judged here."""
    if flow.flow_state().status != "waiting_human":
        return None
    try:
        book = human_steps.load(flow)
    except human_steps.StepError as exc:
        return "resume refused: the human steps record cannot be read (%s). Fix it, then resume." % _bounded(str(exc))
    if book.parked is None or human_steps.resumable(flow):
        return None
    step_list = "python3 -m scripts.flow3 step list %s --repo %s" % (flow.get("issue"), flow.get("repo"))
    if book.proposal is not None:
        return ("resume refused: the steps panel is waiting for your answer first (`%s`), then resume."
                % step_list)
    open_steps = human_steps.blocking(book.steps, book.parked, steps_only=book.steps_only)  # type: ignore[arg-type]
    return ("resume refused: %s is parked on human steps still open: %s. Finish them (`%s`), then resume."
            % (flow.name, _steps_names(open_steps), step_list))


def _merge_steps_refusal(flow: FlowDir) -> Optional[str]:
    """The refusal for a merge while a before-the-merge step is open, or its record is corrupt. None when merge may go on."""
    try:
        open_steps = human_steps.blocking(human_steps.load(flow).steps, "before_merge")
    except human_steps.StepError as exc:
        return "%s: the human steps record cannot be read (%s); fix it before merging" % (flow.name, _bounded(str(exc)))
    if not open_steps:
        return None
    step_list = "python3 -m scripts.flow3 step list %s --repo %s" % (flow.get("issue"), flow.get("repo"))
    return ("%s: merge is off: %d step(s) left for you: %s. Finish them (`%s`), then merge."
            % (flow.name, len(open_steps), _steps_names(open_steps), step_list))


def _unsigned_text(flow: FlowDir) -> str:
    """Why the merge must wait for the sign-off list, with the command that answers it; "" when nothing waits."""
    n = len(signoff.open_items(flow))
    issue = int(flow.get("issue") or 0)
    return ("%d issue(s) flow3 found still wait for your yes. See and answer them with "
            "`python3 -m scripts.flow3 signoff %d`." % (n, issue)) if n else ""


def resume_refusal(flow: FlowDir, event: Event, build_ctx: Callable[[FlowDir], Any]) -> Tuple[Optional[str], Optional[str]]:
    """
    Decide, read-only, whether a resume is refused and whether it carries a notice. Returns (refusal, notice).
    Takes no action. Only the caller acts on the answer: a refusal stops the resume before anything is cleared.
    """
    state = flow.flow_state()
    stopped = state.status == "stopped"
    if stopped and state.stage == "merge":  # resuming here would merge (#1290)
        unsigned = _unsigned_text(flow)
        if unsigned:
            return "resume refused: %s" % unsigned, None
    if event.commit and state.status in ("done", "waiting_human"):
        # done has nothing left to ship. A parked flow at any stage would commit and then only park again. Decided
        # before any git read, so a finished flow whose worktree was removed gets this message, not a git error.
        return _commit_refused_for_status(state.status, flow), None
    steps_refusal = _steps_refusal(flow)
    if steps_refusal is not None:
        # A flow parked on human steps that are not all done: the resume waits for the steps, and names them.
        return steps_refusal, None
    if stopped or state.stage in MERGE_STAGES or event.commit:
        # An unfinished git operation or a wrong branch refuses the resume whether or not files are dirty. A commit
        # reads git strictly, so a git failure refuses rather than committing blind.
        in_progress = _in_progress_refusal(flow, strict=bool(event.commit))
        if in_progress is not None:
            return in_progress, None
    if stopped or state.stage in MERGE_STAGES:
        merged_hand = _merged_hand_commit_refusal(flow, build_ctx)
        if merged_hand is not None:
            return merged_hand, None
    if event.commit:
        try:
            dirty_now = _dirty_files_strict(flow)
        except GitError as exc:
            return ("resume refused: git could not say what is uncommitted: %s" % _bounded(str(exc))), None
        if dirty_now:
            # At any stage: a commit of the dirty files of a flow whose PR is merged would never ship.
            merged_dirty = _merged_dirty_refusal(flow, build_ctx)
            if merged_dirty is not None:
                return merged_dirty, None
    if not event.commit and flow.data(DEAD_DRIVER_MARKER) and flow.get("worktree"):
        # A dead driver may have left protected edits that no one has checked. A plain resume reads the tree strictly
        # too, or the stage would run over them when git cannot say what is dirty (the step boundary reads non-strictly).
        try:
            _dirty_files_strict(flow)
        except GitError as exc:
            return ("resume refused: git could not say what is uncommitted: %s" % _bounded(str(exc))), None
    # Read once, and only for a stopped flow: the repair step commits these edits itself (see _repair_keeps_edits).
    keeps_edits = stopped and _repair_keeps_edits(flow, build_ctx)
    if stopped and not event.release and not event.commit and not keeps_edits:
        # Before the unchanged-tree refusal: a dirty stop's real question is whether to commit those files.
        refusal = _dirty_refusal(flow, event)
        if refusal is not None:
            return refusal, None
    not_fit = _not_fit_refusal(flow)
    if not_fit is not None:
        return not_fit, None
    refusal, notice = _stop_refusal(flow, event, build_ctx)
    if refusal is None and stopped and not keeps_edits:
        refusal = _dirty_refusal(flow, event)
    return refusal, notice


def _repair_keeps_edits(flow: FlowDir, build_ctx: Callable[[FlowDir], Any]) -> bool:
    """True when the flow is in the repair step, its PR is already merged and the worktree is dirty: the step then
    commits the edits itself and keeps the branch, so they are no reason to refuse or stop. Read-only. False, so the
    normal dirty rules apply, for anything unsafe or unknown: an unfinished git operation or a wrong branch, an agent
    still running, protected files a dead driver may have left, or a git or PR state that cannot be read."""
    if flow.flow_state().stage != "merge_repair" or not _dirty_files(flow):
        return False
    if _in_progress_refusal(flow, strict=True) is not None or agents.live(flow.path / "agents"):
        return False
    if protected_commit_refusal(flow, orphans=False) is not None:
        return False
    try:
        return _pr_merged(flow, build_ctx)
    except FlowStop:
        return False


def _not_fit_refusal(flow: FlowDir) -> Optional[str]:
    """A not_fit stop whose verdict was not overridden is refused on resume: only `run-anyway` or `remove` moves it on.
    Read-only. None when the stop is not a not_fit stop, or its record is not judged or declined."""
    from scripts.flow3 import suitability  # imported late: the check imports the model layer
    from scripts.flow3.inbox import DRIVER  # lazy: inbox imports this module
    state = flow.flow_state()
    if state.status != "stopped" or state.stop is None or state.stop.cls != "not_fit":
        return None
    record_now = suitability.read(flow)
    if record_now is None or record_now.get("state") not in ("judged", "declined"):
        return None
    number = flow.name.split("-", 1)[0]
    return ("#%s is not something to run in flow3: run `%s run-anyway %s` to build it anyway, or "
            "`%s remove %s` to take it off the queue." % (number, DRIVER, number, DRIVER, number))


def _dirty_files(flow: FlowDir) -> List[str]:
    return record.uncommitted(str(flow.get("worktree") or ""))


def _dirty_files_strict(flow: FlowDir) -> List[str]:
    """The dirty files for a commit decision. Raises GitError when git cannot say."""
    return record.uncommitted_strict(str(flow.get("worktree") or ""))


def held_release(flow: FlowDir) -> Tuple[str, ...]:
    """The files of a release that was granted but had not run when the flow's held stop was written; () when none."""
    stop = flow.flow_state().stop
    if stop is None or stop.cls != "held" or stop.stage != IMPLEMENT or not isinstance(stop.blocked, dict):
        return ()
    if stop.blocked.get("needs") != OTHER_FILE:
        return ()
    return tuple(str(p) for p in (flow.data("held_release") or {}).get("paths") or [])


def _release_command(flow: FlowDir, holds: List[hold.Hold]) -> str:
    """The command(s) that lift the holds covering a held flow."""
    repo = flow.path.parent.name
    parts = []
    for h in holds:
        if h.scope == hold.SHUTDOWN_SCOPE:
            parts.append("python3 -m scripts.flow3 shutdown --cancel")
            continue
        where = "--whole-repo" if h.scope == "repo" else (
            "--epic %s" % h.target if h.scope == "epic" else "%s" % h.target)
        parts.append("python3 -m scripts.flow3 release %s --repo %s" % (where, repo))
    return " && ".join(parts)


def _holds_now(flow: FlowDir) -> List[hold.Hold]:
    """The holds that cover this flow, read now. Fails closed: a check that cannot run is itself a hold."""
    try:
        return hold.holds_for(flow.path.parent.name, int(flow.get("issue") or 0))
    except Exception as exc:
        return [hold.Hold(id="", repo=flow.path.parent.name, scope="repo", target=None,
                          reason="hold check failed: %s" % exc, placed_at="", placed_by="unknown")]


def _merged_dirty_refusal(flow: FlowDir, build_ctx: Callable[[FlowDir], Any]) -> Optional[str]:
    """At any stage, a commit of dirty files is refused when the PR is merged (it would never ship), or when
    the PR state cannot be read."""
    wt = str(flow.get("worktree") or "")
    try:
        merged = _pr_merged(flow, build_ctx)
    except FlowStop as stop:
        return ("resume refused: %s. --commit needs the PR state; resume again once it can be read."
                % stop.reason)
    if not merged or flow.flow_state().stage == "merge_repair":
        # The repair step keeps the branch and worktree of a merged PR with new commits, so nothing is lost there.
        return None
    pr = flow.get("pr") or (flow.data("ship") or {}).get("pr") or "?"
    return ("resume refused: PR #%s is already merged, so a commit of the uncommitted changes in %s would never be "
            "shipped. Move them to a new branch, then resume without --commit." % (pr, wt))


def _in_progress_refusal(flow: FlowDir, strict: bool = False) -> Optional[str]:
    """Refuse while the worktree is mid-operation (merge, cherry-pick, revert, rebase, a conflict) or off the
    flow's branch: a commit there would record conflict markers or land on the wrong ref. With `strict`, a git
    failure to say so is also a refusal."""
    if strict and not flow.get("worktree"):
        return ("resume refused: no worktree is recorded for this flow, so there is nothing to commit. Resume "
                "without --commit.")
    what = record.git_in_progress_strict(flow) if strict else record.git_in_progress(flow)
    if not what:
        return None
    worktree = flow.get("worktree")
    if what.startswith("git could not say"):
        # No operation is known to be in progress here: git failed, so there is nothing to finish or abort.
        return "resume refused: %s. Check that git works in %s, then retry." % (what, worktree)
    return ("resume refused: the worktree %s: %s. Finish or abort it there, or check out the flow's branch, "
            "then resume." % (worktree, what))


def _commit_refused_for_status(status: str, flow: FlowDir) -> str:
    """The refusal for --commit on a done or parked (waiting_human) flow. Neither resumes with a commit, and the
    text names no resume that would fail."""
    if status == "done":
        return ("resume refused: --commit applies only to a stopped flow (or one at merge_gate or running); this flow "
                "is done and there is nothing to resume. Put any leftover changes on a new branch.")
    answer = "python3 -m scripts.flow3 answer %s --repo %s" % (flow.get("issue"), flow.get("repo"))
    return ("resume refused: answer the open question first (`%s`); if the flow later stops with uncommitted files, "
            "you will be asked about them. --commit applies only to a stopped flow (or one at merge_gate or running)."
            % answer)


def protected_commit_refusal(flow: FlowDir, orphans: bool) -> Optional[str]:
    """The refusal for a --commit that would commit protected files a dead driver's agent may have written, or None.
    It applies when a dead driver's agent was active (`orphans`: the flow was running, or an agent was stopped), or
    while the dead_driver_edits marker is set. The marker outlives a plain resume that has already moved the flow to
    stopped, so the check does not depend on the status alone. A git failure refuses (strict)."""
    if not (orphans or flow.data(DEAD_DRIVER_MARKER)):
        return None
    try:
        files = _dirty_files_strict(flow)
    except GitError as exc:
        return "resume refused: git could not say what is uncommitted: %s" % _bounded(str(exc))
    protected = record.protected_dirty(flow, files)
    if not protected:
        return None
    return ("resume refused: the uncommitted changes in %s include protected files that a dead driver's agent may "
            "have written: %s. To keep them, commit them by hand there; to discard them, revert them. Then resume "
            "without --commit." % (flow.get("worktree"), ", ".join(protected)))


def merge_command_refusal(flow: FlowDir) -> Optional[str]:
    """The refusal while a dead driver's merge-stage command is still running. --commit does not kill it: it may be
    merging the PR, or running a post-merge script in the main checkout. Returns None when none is running."""
    for rec in agents.live(flow.path / "agents"):
        if rec.role in MERGE_COMMAND_ROLES:
            # A record that cannot be verified (a reused group id, say) may not be this command at all: name the group
            # and the record, so the user can tell and delete it.
            record_path = flow.path / "agents" / ("%d.json" % rec.pid)
            return ("resume refused: could not stop an agent: the previous driver's %s command (pid %d, process group "
                    "%d) is still running and may be merging the PR. Let it finish or stop it by hand, check the PR, "
                    "then resume. If that process is not a flow3 merge command, delete its record %s and resume."
                    % (rec.role, rec.pid, rec.pgid, record_path))
    return None


def _dead_driver_possible(flow: FlowDir) -> bool:
    """True when the flow is `running` and an earlier driver really ran, so that `running` under the run lock means
    that driver died. A brand-new flow (`run --detach`) is created at the worktree stage with status `running` and
    no stage has started, so no driver has died and nothing is marked (r2-74)."""
    state = flow.flow_state()
    if state.status != "running":
        return False
    if state.stage != "worktree":
        return True
    try:
        events = flow.events()
    except ValueError:
        return True
    return any(e.get("kind") == "stage_start" for e in events)


def commit_precheck(flow: FlowDir, event: Event, build_ctx: Callable[[FlowDir], Any]) -> Optional[str]:
    """Everything a --commit resume checks and does before it commits. The caller MUST hold the run lock: then every
    live agent record belongs to a dead driver, so stopping it is safe. Order: refuse while a dead driver's merge-stage
    command runs (it is refused, never killed), then the PR-state refusals (read only once no such command is alive),
    then stop the other agents, persist that a dead driver existed (so a retry cannot forget it), and refuse protected
    files. Returns the notice from the resume refusals. Raises ResumeRefused (see _refuse) on any refusal."""
    merge_refusal = merge_command_refusal(flow)
    if merge_refusal is not None:
        _refuse(flow, merge_refusal)
    was_running = _dead_driver_possible(flow)
    refusal, notice = resume_refusal(flow, event, build_ctx)
    if refusal is not None:
        _refuse(flow, refusal)
    stopped_agents, failures = agents.stop_all(flow.path / "agents")
    for rec in stopped_agents:
        line = ("Stopped agent %s (pid %s) left running by the previous driver before committing."
                % (rec.role, rec.pid))
        record.journal(flow, line)
        print(line, file=sys.stderr)
    # Saved to the flow before any refusal below. The stopped agent's record is deleted, so this is the only evidence
    # left for the next --commit, which would otherwise see no agent, no marker and a non-running status (r2-30).
    if (was_running or stopped_agents or failures) and not flow.data(DEAD_DRIVER_MARKER):
        flow.set_data(DEAD_DRIVER_MARKER, {"since": datetime.now(timezone.utc).isoformat()})
    if failures:
        _refuse(flow, "resume refused: could not stop an agent still running from the previous driver: %s. "
                "Stop it by hand (or delete the record as above), then resume." % "; ".join(failures))
    protected_refusal = protected_commit_refusal(flow, orphans=was_running or bool(stopped_agents))
    if protected_refusal is not None:
        _refuse(flow, protected_refusal)
    if stopped_agents:
        # The stop took time: a merge may have landed meanwhile, so the refusal checks run again.
        late_refusal, _ = resume_refusal(flow, event, build_ctx)
        if late_refusal is not None:
            _refuse(flow, late_refusal)
    return notice


def _dirty_refusal(flow: FlowDir, event: Event) -> Optional[str]:
    files = _dirty_files(flow)
    if not files:
        return None
    wt = Path(str(flow.get("worktree")))
    in_progress = _in_progress_refusal(flow)
    if in_progress is not None:
        return in_progress
    if event.commit:
        return None
    flags = " --release" if event.release else ""
    flags += "".join(" --path=%s" % p for p in event.release_paths)
    protected = set(record.protected_dirty(flow, files))
    listing = "\n".join("  %s%s" % (f, " (protected)" if f in protected else "") for f in files)
    if protected and flow.data(DEAD_DRIVER_MARKER):
        # --commit is refused for these whatever the caller says (see protected_commit_refusal), so do not offer it.
        return ("resume refused: the worktree %s has uncommitted changes, including protected files that a dead "
                "driver's agent may have written.\n%s\nCommit or revert the protected files by hand in %s (a commit "
                "made by hand is not refused), then resume: %s%s"
                % (wt, listing, wt, resume_command(flow), flags))
    restore = record.install_leftovers_restore(flow, files)
    if restore:
        return ("resume refused: the worktree %s has uncommitted changes, all left by the failed install command, "
                "not by you.\n%s\nRestore them, then resume: %s && %s%s\nOr commit them and resume: %s%s --commit"
                % (wt, listing, restore, resume_command(flow), flags, resume_command(flow), flags))
    return ("resume refused: the worktree %s has uncommitted changes. Should they be committed?\n%s\n"
            "Commit them and resume: %s%s --commit"
            % (wt, listing, resume_command(flow), flags))


def _bounded(text: str) -> str:
    """The last TEXT_CAP characters of `text`, marked when cut. Hook output can be very large."""
    return text if len(text) <= TEXT_CAP else "..." + text[-TEXT_CAP:]


def _refuse(flow: FlowDir, message: str, stage: str = REFUSED_STAGE) -> NoReturn:
    """Refuse a resume. Journal the message, record it as an event with `stage` and on the stop's tried list
    (a newer refusal replaces the older one there), then raise. `stage` defaults to resume_refused; pass
    resume_commit only for a commit that failed."""
    record.journal(flow, message)
    flow.event("error", stage=stage, reason=message)
    record.note_stop_tried(flow, message)
    raise ResumeRefused(message)


def _commit_by_hand(flow: FlowDir, build_ctx: Callable[[FlowDir], Any]) -> bool:
    """Commit the uncommitted changes. True only when a commit was actually made. Refuses an unfinished
    operation before committing, and a commit that fails or leaves files dirty (see ResumeRefused)."""
    in_progress = _in_progress_refusal(flow, strict=True)
    if in_progress is not None:
        _refuse(flow, in_progress)
    try:
        files = _dirty_files_strict(flow)
    except GitError as exc:
        _refuse(flow, "resume refused: git could not say what is uncommitted: %s" % _bounded(str(exc)))
    if not files:
        return False
    try:
        sha = heal.commit(build_ctx(flow), "flow3 #%s: commit uncommitted changes (resume --commit)"
                          % flow.get("issue"))
    except (GitError, OSError) as exc:
        _refuse(flow, "resume refused: could not commit the uncommitted changes: %s" % _bounded(str(exc)),
                stage=COMMIT_FAILED_STAGE)
    if sha:
        # Recorded as soon as the commit exists, so a refusal below cannot leave an unrecorded commit.
        record.journal(flow, "Committed %s before resuming: %s." % (sha, heal.files_summary(files)))
        flow.event("resume_commit", sha=sha, files=list(files))
    try:
        remaining = _dirty_files_strict(flow)
    except GitError as exc:
        _refuse(flow, "resume refused: git could not say what is uncommitted after commit %s: %s"
                % (sha or "(no new commit)", _bounded(str(exc))), stage=COMMIT_FAILED_STAGE)
    if remaining:
        made = "a commit %s was made, but " % sha if sha else ""
        _refuse(flow, "resume refused: %suncommitted changes remain after the commit: %s"
                % (made, heal.files_summary(remaining)), stage=COMMIT_FAILED_STAGE)
    return bool(sha)


def _clear_dead_driver_marker(flow: FlowDir) -> None:
    """Clear the dead_driver_edits marker. Called only where the tree was just read as clean (strictly) by the caller."""
    if flow.data(DEAD_DRIVER_MARKER):
        flow.set_data(DEAD_DRIVER_MARKER, {})


def _clear_dead_driver_marker_if_settled(flow: FlowDir) -> None:
    """At a step boundary, clear the marker only when the tree is known clean and no agent can still write. The read
    is strict: a git failure (or a missing worktree) keeps the marker (r2-1, r2-16, r2-49, r2-68). A live agent
    record is kept too (r2-69): no agent of the current driver runs at a boundary, so any live record is an orphan
    that may still be writing, and a clean tree now proves nothing about later."""
    if not flow.data(DEAD_DRIVER_MARKER) or not flow.get("worktree"):
        return
    try:
        if _dirty_files_strict(flow):
            return
    except (GitError, OSError):
        return
    if agents.live(flow.path / "agents"):
        return
    flow.set_data(DEAD_DRIVER_MARKER, {})


def _released_files(fix_progress: Mapping[str, Any]) -> List[str]:
    """The files a continued release held: the resume-owned list, else the legacy `released` list of a
    `released_by: resume` record."""
    files = fix_progress.get("resume_released") or []
    if not files and fix_progress.get("released_by") == "resume":
        files = fix_progress.get("released") or []
    return [str(p) for p in files]


def _pr_merged(flow: FlowDir, build_ctx: Callable[[FlowDir], Any]) -> bool:
    """True only when the provider says the flow's PR is merged. Raises FlowStop when the state is unknown."""
    pr = int(flow.get("pr") or (flow.data("ship") or {}).get("pr") or 0)
    if not pr:
        return False
    try:
        state = build_ctx(flow).provider.pr_state(pr)
    except Exception as exc:
        record.journal(flow, f"Could not read PR #{pr} state: {exc}")
        raise FlowStop("merge", f"could not determine whether PR #{pr} is merged: {exc}",
                       tried=["tried to ask the provider for the PR state"])
    if state == "merged":
        return True
    if state == "open" or state == "closed":
        return False
    record.journal(flow, f"PR #{pr} has unknown state: {state}")
    raise FlowStop("merge", f"PR #{pr} has unknown state: {state}",
                   tried=["tried to ask the provider for the PR state"])


def _moved_since_ship(flow: FlowDir, build_ctx: Callable[[FlowDir], Any]) -> bool:
    """At the merge stages: True when HEAD is not the commit the flow last recorded for itself, so a commit
    was made by hand and the merge gate has not judged it. The merge stage's own commits (its base sync and
    any fix in the full check) are recorded as merge.head, so they do not count. A merged PR never reroutes
    here; a merged PR with a moved HEAD is refused instead (see _merged_hand_commit_refusal)."""
    if flow.flow_state().stage not in MERGE_STAGES:
        return False
    reference = record.merge_reference(flow)
    if not reference:
        return False
    try:
        head = gitops.head_sha(Path(str(flow.get("worktree"))))
    except (GitError, OSError):
        return False
    if not head or head == reference:
        return False
    try:
        return not _pr_merged(flow, build_ctx)
    except FlowStop as stop:
        # The state was readable when the refusal check ran and is not now.
        _refuse(flow, "resume refused: %s. Resume again once the PR state can be read." % stop.reason)


def _merged_hand_commit_refusal(flow: FlowDir, build_ctx: Callable[[FlowDir], Any]) -> Optional[str]:
    """A merged PR whose worktree has commits the merge gate never judged. The merge stage would force-remove the
    worktree and delete the branch, so those commits would be lost. Refuse, and name them."""
    if flow.flow_state().stage not in MERGE_STAGES:
        return None
    reference = record.merge_reference(flow)
    wt = str(flow.get("worktree") or "")
    if not reference or not wt:
        return None
    try:
        head = gitops.head_sha(Path(wt))
    except (GitError, OSError):
        return None
    if not head or head == reference:
        return None
    try:
        if not _pr_merged(flow, build_ctx):
            return None
    except FlowStop as stop:
        # Unknown state with commits the merge gate never judged: refuse rather than ship or discard them.
        return ("resume refused: %s. The worktree has commits made since ship; resume again once the PR state "
                "can be read." % stop.reason)
    try:
        log = gitops.git(["log", "--oneline", "%s..HEAD" % reference], Path(wt)).strip()
    except (GitError, OSError):
        log = "(could not list them)"
    # The remedy must clear the refusal (#915): copying the commits to a new branch alone leaves HEAD where it was,
    # so the flow's branch is also put back on the judged commit. Or the flow is closed with the worktree left as is.
    return ("resume refused: PR #%s is already merged, but the worktree %s has commits the merge gate never "
            "judged, and a resume would remove the worktree and delete its branch with them:\n%s\n"
            "To keep them and finish the flow, save them on a new branch, put the flow's branch back on the commit "
            "the merge gate judged, then resume:\n  git -C %s branch <new-branch> HEAD\n  git -C %s reset --hard %s\n"
            "Or close the flow and leave the worktree as it is: merged-elsewhere %s."
            % (flow.get("pr") or (flow.data("ship") or {}).get("pr") or "?", wt, log or "  (none listed)",
               wt, wt, reference, flow.get("issue")))


def _stop_refusal(flow: FlowDir, event: Event,
                  build_ctx: Callable[[FlowDir], Any]) -> Tuple[Optional[str], Optional[str]]:
    before = flow.flow_state()
    stop = before.stop
    if before.status != "stopped" or stop is None:
        return (RELEASE_ONLY_MSG, None) if event.release else (None, None)
    blocked = stop.blocked if isinstance(stop.blocked, dict) else None
    other_file = blocked is not None and blocked.get("needs") == OTHER_FILE
    # D4: a commit requested now that has uncommitted changes to commit counts as a change to the worktree.
    committing = bool(event.commit) and bool(_dirty_files(flow))
    if event.release:
        if not other_file or stop.stage != IMPLEMENT:
            return RELEASE_ONLY_MSG, None
        files = _blocked_files(blocked)
        requested = [str(p) for p in event.release_paths] or files
        if not requested:
            # Nothing to release: this is a plain resume, so the unchanged-tree refusal applies (#716 item 2).
            if not committing and _same_worktree(flow, stop):
                return _nothing_changed_refusal(flow, [], stop.stage), None
            return None, _join_notices(NOTE_RELEASED_NOTHING, _no_state_notice(stop))
        refusal = work.release_refusal(build_ctx(flow), requested, files)
        if refusal is not None:
            return refusal, None
        if files and set(files) <= set(stop.released) and not committing and _same_worktree(flow, stop):
            return ("resume refused: the release already applied to this stop's files and nothing changed in "
                    "the worktree since. Edit the blocked file(s) in %s, or resume without --release: %s"
                    % (flow.get("worktree"), ", ".join(files))), None
        return None, _no_state_notice(stop)
    # A held stop only carries the block along: the resume that reached the hold already passed this check.
    if not other_file or stop.cls == "held":
        return None, None
    files = _blocked_files(blocked)
    note = _no_state_notice(stop)
    if note is not None:
        return None, note
    # Whether or not a spec file is named: an unchanged tree would only reproduce the stop (#716 item 2).
    if not committing and _same_worktree(flow, stop):
        return _nothing_changed_refusal(flow, files, stop.stage), None
    return None, None


def _nothing_changed_refusal(flow: FlowDir, files: Sequence[str], stage: str) -> str:
    if files and stage == IMPLEMENT:
        return ("resume refused: nothing changed in the worktree since this stop (same HEAD and working tree). "
                "Edit the blocked file(s) in %s, or resume with --release to let the fixer edit: %s"
                % (flow.get("worktree"), ", ".join(files)))
    if files:
        return ("resume refused: nothing changed in the worktree since this stop (same HEAD and working tree). "
                "Edit the blocked file(s) in %s, then resume: %s" % (flow.get("worktree"), ", ".join(files)))
    return ("resume refused: nothing changed in the worktree since this stop (same HEAD and working tree). "
            "Make the change the fixer asked for in %s, then resume." % flow.get("worktree"))


def _end_release(flow: FlowDir) -> None:
    """End the one-attempt release. Never raises: this runs in a `finally`, and an I/O error here must not
    replace the stage's outcome or the exception already in flight. A release that could not be ended is
    swept by the next run (`_sweep_leftover_release`)."""
    try:
        work.set_released(flow, [], owner="resume")
        flow.event("release", paths=[], ended=True)
        record.journal(flow, "The one-attempt release ended with that stage attempt.")
    except Exception as exc:
        print("flow3: could not end the one-attempt release (it is swept on the next run): %s" % exc,
              file=sys.stderr)


def _sweep_leftover_release(flow: FlowDir) -> None:
    """A release a killed process left behind. Only a resume-owned release is swept; a fix-owned one is not."""
    if work.resume_release_active(flow):
        work.set_released(flow, [], owner="resume")
        flow.event("release", paths=[], swept=True)
        record.journal(flow, "Cleared a release left by an attempt that did not finish.")


def _head_or_empty(flow: FlowDir) -> str:
    try:
        return gitops.head_sha(Path(str(flow.get("worktree"))))
    except (GitError, OSError):
        return ""


def _merge_run_start(flow: FlowDir) -> Tuple[str, str]:
    """(HEAD now, the reference the merge gate judged) at the start of a merge-stage run. This catches a commit made
    before the run began. It does not catch one made during the run, before the merge stage sets `judged`: the merge
    stage does not compare HEAD with the reference. Never raises: an empty pair records nothing at the end of the
    run."""
    try:
        _settle_killed_merge_run(flow)
        reference = record.merge_reference(flow)
        start = _head_or_empty(flow)
        # Kept until the run's end, so a run killed before then can still be settled (see _settle_killed_merge_run).
        flow.set_data("merge_run", {"start": start, "reference": reference})
        return start, reference
    except Exception as exc:
        print("flow3: could not note the merge start (the merge head will not be recorded): %s" % exc,
              file=sys.stderr)
        return "", ""


def _settle_killed_merge_run(flow: FlowDir) -> None:
    """A merge-stage run killed before its end (laptop sleep, a closed terminal) never reached _note_merge_head, so
    the commit it judged and pushed was not recorded, and its own base sync would look like a hand commit (#915).
    Its saved start, reference and `judged` are settled now, by the same rule as at a run's end, before a resume
    compares HEAD with the merge reference. The reference must still be the current one: a later ship supersedes
    it. Never raises."""
    try:
        left = flow.data("merge_run") or {}
        if not left.get("judged"):
            return
        reference = str(left.get("reference") or "")
        if reference and reference == record.merge_reference(flow):
            _note_merge_head(flow, str(left.get("start") or ""), reference)
        else:
            flow.set_data("merge_run", {})
    except Exception as exc:
        print("flow3: could not settle an interrupted merge run: %s" % exc, file=sys.stderr)


def _note_merge_head(flow: FlowDir, start: str, reference: str) -> None:
    """Record the head a merge-stage run leaves the branch at, but only when the run began on the commit the merge
    gate judged (`reference`) and the branch still sits on the commit the merge gate pushed (`judged`, set by
    mergegate just before the push). A commit made by hand after that push is not the merge stage's and is not
    recorded, so on resume HEAD differs from the record and the flow goes back through ship. Any other run records
    nothing, for the same reason. Stored with the ship head it was made after, so a later ship supersedes it.
    Never raises: this runs in a `finally`, and an I/O error here must not replace the stage's returned event."""
    try:
        judged = str((flow.data("merge_run") or {}).get("judged") or "")
        if reference and start == reference and judged:
            head = _head_or_empty(flow)
            if head and head == judged:
                shipped = str((flow.data("ship") or {}).get("head") or "")
                flow.set_data("merge", {**flow.data("merge"), "head": head, "ship_head": shipped})
        flow.set_data("merge_run", {})
    except Exception as exc:
        print("flow3: could not record the merge head (the next resume may ship again): %s" % exc,
              file=sys.stderr)


def _run_one(flow: FlowDir, stage: str, stages: Mapping[str, StageFn],
             build_ctx: Callable[[FlowDir], Any], code_head: str = "") -> Event:
    """Run one stage function and convert its outcome to the next event. At the merge stages the head is recorded
    at the end of the run, however it ends, but only when the run began on the reference (see _note_merge_head)."""
    if stage not in MERGE_STAGES:
        return _run_stage(flow, stage, stages, build_ctx, code_head)
    start, reference = _merge_run_start(flow)
    try:
        return _run_stage(flow, stage, stages, build_ctx, code_head)
    finally:
        _note_merge_head(flow, start, reference)


def _run_stage(flow: FlowDir, stage: str, stages: Mapping[str, StageFn],
               build_ctx: Callable[[FlowDir], Any], code_head: str = "") -> Event:
    """Run one stage function and convert its outcome to the next event. `code_head` is the driver's code commit
    at start ("" when not pinned): an unexpected error after the checkout moved says so in the stop's reason."""
    fn = stages.get(stage)
    if fn is None:
        return Event("stage_failed", stage=stage, stop_cls="runner",
                     reason=f"no function is registered for stage {stage!r}")
    ctx: Any = None
    try:
        ctx = build_ctx(flow)
        hard_usd = getattr(getattr(ctx, "cfg", None), "hard_usd", None)
        if hard_usd is not None:
            heal.admit_stage(flow, stage, hard_usd, heal.budget_source(ctx.cfg))
        result = fn(ctx)
        if not isinstance(result, StageResult):
            raise TypeError(f"stage {stage!r} returned {type(result).__name__}, not StageResult")
    except FlowStop as stop:
        return Event("stage_failed", stage=stage, stop_cls=stop.cls, reason=stop.reason,
                     evidence=stop.evidence, tried=tuple(stop.tried), blocked=_blocked_of(ctx, stop),
                     resets_at=getattr(stop, "resets_at", None),
                     failing_tests=tuple(getattr(stop, "failing_tests", None) or ()))
    except Exception as exc:  # a stage bug must become a recorded stop, never a lost traceback
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        errors = flow.path / "errors"
        errors.mkdir(exist_ok=True)
        path = errors / f"{stage}-{stamp}.txt"
        path.write_text(traceback.format_exc(), encoding="utf-8")
        note = codepin.stop_note(code_head, codepin.checkout_head()) if code_head else ""
        return Event("stage_failed", stage=stage, stop_cls="runner",
                     reason=f"{type(exc).__name__}: {exc}{note}", evidence=str(path))
    if result.kind == "needs_human":
        return Event("stage_needs_human", stage=stage)
    return Event("stage_done", stage=stage, info=dict(result.info))


def run_flow(flow: FlowDir, event: Event, stages: Mapping[str, StageFn],
             build_ctx: Callable[[FlowDir], Any], pin: bool = False) -> Action:
    """Apply `event`, then run stages until an action that needs the process to exit. Returns it.

    One process drives a flow at a time: a second caller gets `FlowBusy`. With `pin` (a driving process), the
    driver's code is loaded and its commit recorded under the lock before anything else (see _pin_driver).

    A flow that ended parked on human steps is looked at once more after the run lock is let go: a step finished
    after the park-time check but before the lock was released found the flow busy, and nothing else would wake it.
    """
    _LAST_RUN.resumed = False
    action = _run_flow_locked(flow, event, stages, build_ctx, pin)
    # Not when the run already resumed on its own check: a flow that stays ready (a stage that parks again) is not looped.
    if action.kind == "park" and not getattr(_LAST_RUN, "resumed", False) and _steps_ready(flow):
        flow.event("human_steps_resumed", stage=flow.flow_state().stage, late=True)
        try:
            return _run_flow_locked(flow, Event("answered"), stages, build_ctx, pin)
        except FlowBusy:
            return action  # another process took the flow, and it is the one that carries on
    return action


def _run_flow_locked(flow: FlowDir, event: Event, stages: Mapping[str, StageFn],
                     build_ctx: Callable[[FlowDir], Any], pin: bool) -> Action:
    """run_flow's one run, under the run lock."""
    try:
        with contextlib.ExitStack() as locks:
            # A status viewer or a shutdown's liveness probe holds the lock for a moment: try again before refusing.
            for attempt in range(1, LOCK_TRIES + 1):
                try:
                    locks.enter_context(nonblocking_flock(flow.path / ".run.lock"))
                    break
                except LockHeld:
                    if attempt == LOCK_TRIES:
                        raise
                    time.sleep(LOCK_RETRY_SECS)
            try:
                _write_driver_file(flow)
                code_head = _pin_driver(flow) if pin else ""
                return _run_flow(flow, event, stages, build_ctx, code_head)
            finally:
                with contextlib.suppress(OSError):
                    (flow.path / ".driver.json").unlink()
    except LockHeld:
        raise FlowBusy("another process is already running %s" % flow.name) from None
    except FileNotFoundError:
        # The flow directory was moved away (abandon) after this process looked it up. Not a crash.
        if flow.path.exists():
            raise
        raise FlowGone("no flow for issue %s" % _issue_label(flow)) from None


def _issue_label(flow: FlowDir) -> str:
    # The directory is gone, so its state.json cannot be read: fall back to the directory name.
    try:
        return str(flow.get("issue"))
    except OSError:
        return flow.name


class FlowGone(LookupError):
    """The flow's directory is no longer where it was: it was abandoned or moved after this process found it."""


class FlowBusy(Exception):
    """The flow is being driven by another live process."""


def _write_driver_file(flow: FlowDir) -> None:
    """Leave this process's pid in <flow>/.driver.json, so a shutdown can list it. Written and removed under the run
    lock; a killed driver leaves it behind, so it means nothing unless the lock is held."""
    atomic_write_text(flow.path / ".driver.json", json.dumps({"pid": os.getpid(), "ts": time.time()}) + "\n")


def _record_shutdown_park(flow: FlowDir) -> None:
    """Record a flow just parked at a stage boundary in the shutdown record, which ignores it unless draining.
    A failure is reported and never loses the stop."""
    try:
        shutdown.add_pending(flow.path.parent.name, int(flow.get("issue") or 0), flow.name)
    except Exception as exc:
        message = "Could not record this flow as parked for the shutdown, so it will not be resumed by itself: %s" % exc
        print("flow3: %s" % message, file=sys.stderr)
        record.journal(flow, message)


def _record_shutdown_resumed(flow: FlowDir) -> None:
    """While a shutdown's restart is under way, record that this flow is running a stage again, however it was
    started. A flow with no entry is left alone. A failure is reported and never stops the stage."""
    try:
        rec = shutdown.load()
        if rec is not None and rec.phase == "starting":
            shutdown.mark(flow.path.parent.name, int(flow.get("issue") or 0), "resumed")
    except Exception as exc:
        message = "Could not record this flow as resumed after the shutdown: %s" % exc
        print("flow3: %s" % message, file=sys.stderr)
        record.journal(flow, message)


def _pin_driver(flow: FlowDir) -> str:
    """Load all of the driver's code and pinned files now, so an update of the checkout during the run cannot change
    this process, and record the commit it started on as one `driver_start` event. Returns that commit."""
    failed = codepin.preload()
    head = codepin.checkout_head()
    flow.event("driver_start", code_head=head, failed_imports=failed)
    return head


def _record_dead_driver(flow: FlowDir) -> None:
    """On a resume of a flow whose state is still `running` and whose earlier driver really ran, record that the
    earlier driver exited without a stop. A brand-new flow from `run --detach` is not one (see _dead_driver_possible).

    Called under the run lock, so the driver that wrote `running` is gone. Writes one `driver_died` event (its
    last event and the tail of driver.log) and a journal line; the stage is then re-run as before.
    """
    if not _dead_driver_possible(flow):
        return
    st = flow.flow_state()
    try:
        events = flow.events()
    except ValueError:  # a killed driver can leave a torn last line; the death is still recorded
        events = []
    rows = list(events)
    # Every trailing resume bookkeeping row (driver_start pins, refusals, failed commits) is skipped, from this resume
    # and from any earlier refused or crashed resume, so `last` is the dead driver's last real event.
    while rows and not_driver_activity(rows[-1]):
        rows.pop()
    # A dead driver that wrote only its own driver_start leaves nothing after the skip; its last event is that pin.
    pins = [e for e in events if e.get("kind") == "driver_start"]
    last = rows[-1] if rows else (pins[0] if pins else {})
    if last.get("kind") == "driver_died":
        # An earlier resume wrote driver_died, and its commit then failed. That row names the dead driver's last event,
        # so carry it forward rather than naming driver_died.
        carried_kind, carried_ts = last.get("last_event"), last.get("last_ts")
        # The original row (newest first) keeps its stage for the reason line; the driver_died row's own stage is the
        # flow state's stage, so it is not used. Fall back to the two keys when no row matches.
        original = next((e for e in reversed(events)
                         if carried_kind and e.get("kind") == carried_kind and e.get("ts") == carried_ts), None)
        last = original if original is not None else {"kind": carried_kind, "ts": carried_ts}
    tail = dead_driver.log_tail(flow.path)
    reason = dead_driver.describe(last, tail)
    flow.event("driver_died", stage=st.stage, last_event=str(last.get("kind") or ""),
               last_ts=str(last.get("ts") or ""), log_tail=tail)
    record.journal(flow, "Resumed at %s after a dead driver: %s." % (st.stage, reason))


def _merge_override(flow: FlowDir, event: Event, build_ctx: Callable[[FlowDir], Any]) -> Dict[str, Any]:
    """What `--while-red` covers for this decision: the red main has now, and no later one. Empty without it."""
    if not event.while_red:
        return {}
    from scripts.flow3 import mainsweep  # local: mainsweep imports the flow modules

    ctx = build_ctx(flow)
    red = mainsweep.current_red(Path(ctx.repo_root), int(ctx.cfg.check_sweep_every))
    return {"while_red": True, "tip": red.get("tip") if red else ""}


def _run_flow(flow: FlowDir, event: Event, stages: Mapping[str, StageFn],
              build_ctx: Callable[[FlowDir], Any], code_head: str = "") -> Action:
    pending_release: Optional[Tuple[str, ...]] = None
    if event.kind == "merge_decision" and event.decision == "merge":
        # Written under the run lock, so only the driver that will merge sets the approved head: a second
        # decision is refused as busy before it gets here. The status is read again under the lock, and checked
        # here because driver.step accepts any event on a done flow.
        status = flow.flow_state().status
        if status != "merge_gate":
            raise ValueError("%s is %s, not at the merge gate" % (flow.name, status))
        merge_refusal = _merge_steps_refusal(flow)
        if merge_refusal is not None:
            raise ValueError(merge_refusal)
        # `flow3 merge` settles the sign-off list first; this covers any other way to a merge decision (#1290).
        unsigned = _unsigned_text(flow)
        if unsigned:
            raise ValueError("not merged: %s" % unsigned)
        # With no head from the caller, the approved head is the one the gate showed (#915): a hand commit made at the
        # gate, or while the merge stage runs, is then shipped again and asked about instead of merged unseen.
        # After a repair the gate showed the repaired head, so that is what this decision approves (#1509).
        expect = event.expect_head or repair_record.repaired_head(flow) or record.merge_reference(flow)
        flow.set_data("merge_expect", {"head": expect} if expect else {})
    if event.kind == "merge_decision" and flow.flow_state().status == "merge_gate":
        if event.decision != "stop":
            # An approval covers only the head it names, and a repair is shown only until the next decision.
            flow.set_data(repair_record.KEY, {})
        flow.set_data("merge_override", _merge_override(flow, event, build_ctx))
    if event.kind == "resume" and not event.commit and not event.release and _steps_ready(flow):
        # A flow parked on human steps whose blocking steps are all done: a plain resume acts as the answer. A resume
        # that asks for --commit or --release is not plain: it keeps its flags and goes through the resume refusals,
        # so what it asked for is refused out loud and never dropped.
        event = Event("answered")
    if event.kind == "resume":
        if _dead_driver_possible(flow):
            # The run lock is held, so the driver that was running is dead, and its agent may have left edits no one
            # has checked against the protected paths. The marker keeps that true for every later --commit, even after
            # a plain resume has moved the flow to stopped (a plain resume stops no agents).
            flow.set_data(DEAD_DRIVER_MARKER, {"since": datetime.now(timezone.utc).isoformat()})
        # Decided under the run lock and before anything is cleared. A refusal records its message on the stop
        # (see _refuse) and nothing else: no stage runs and no release or stop state is cleared.
        _settle_killed_merge_run(flow)  # before HEAD is compared with the merge reference (#915)
        if event.commit:
            # The merge-command check, the refusals, the stop of the dead driver's agents and the protected-file check,
            # in that order, all under this run lock (see commit_precheck).
            notice = commit_precheck(flow, event, build_ctx)
        else:
            refusal, notice = resume_refusal(flow, event, build_ctx)
            if refusal is not None:
                _refuse(flow, refusal)
        _record_dead_driver(flow)
        if notice is not None:
            record.journal(flow, notice)
            print(notice, file=sys.stderr)
        if event.commit:
            committed = _commit_by_hand(flow, build_ctx)
            # _commit_by_hand returns only with a clean tree (it refuses otherwise), so the marker can go.
            _clear_dead_driver_marker(flow)
            if not committed:
                # Nothing was committed, so the resume goes on as a plain one.
                event = dataclasses.replace(event, commit=False)
        if not event.commit and _moved_since_ship(flow, build_ctx):
            # A commit made by hand at the merge stages (or one left by a refused --commit) was never judged by the
            # merge gate: go back through ship, which pushes it and asks again. Commits the merge stage made itself
            # are not hand commits (see _moved_since_ship).
            event = dataclasses.replace(event, commit=True)
        if event.release:
            stop_now = flow.flow_state().stop
            pending_release = tuple(str(p) for p in event.release_paths) or (
                tuple(_blocked_files(stop_now.blocked)) if stop_now is not None else ())
    continuing = event.kind == "answered" and work.resume_release_active(flow)
    if continuing:
        # The human answered a parked, released attempt: the same attempt continues with its release (N2), and
        # the continued stage ends it. A sweep here would take it away from the worker the answer is for.
        continued_release = tuple(str(x) for x in flow.data("fix_progress").get("resume_released") or [])
    else:
        continued_release = ()
        # A parked flow keeps its release for the answer; a plain resume on it must not sweep it (N2).
        if flow.flow_state().status != "waiting_human":
            _sweep_leftover_release(flow)
    attempt_released: Tuple[str, ...] = ()
    parked_by_hold = False  # the stop about to be written comes from the hold check below, not from a stage
    steps_resumed = False  # set when a park found its human steps all done; once per run, so it can't loop
    while True:
        before = flow.flow_state()
        command = resume_command(flow)
        if event.kind == "stage_failed" and event.stop_cls == "held":
            # A held stop is cleared by releasing, not by resuming.
            command = _release_command(flow, _holds_now(flow)) or command
        state, action = driver.step(before, event, command)
        if action.kind == "stop" and action.stop is not None:
            stop = _stop_with_state(flow, action.stop, attempt_released)
            action = dataclasses.replace(action, stop=stop)
            state = dataclasses.replace(state, stop=stop)
        if event.kind == "resume" and before.status == "stopped":
            record.clear_stop(flow)
            # The human may have changed the machine while the flow was stopped: measure reds again.
            checks.clear_reds(flow.path)
        flow.set_flow_state(state)
        flow.event("transition", event=event.kind, stage=event.stage, to_stage=state.stage,
                   status=state.status)
        # A release lasts for the one stage attempt it was requested for, and only if a stage runs.
        this_release = pending_release or continued_release
        this_continuing = continuing
        already_set = not pending_release and this_continuing
        pending_release = None
        continued_release = ()
        continuing = False

        if action.kind == "run_stage":
            # The step boundary: uncommitted changes are never run over. This check passes when git cannot
            # say what is dirty (_dirty_files gives []); that is intentional, because heal.require_clean still
            # raises before any revert or reset.
            dirty = _dirty_files(flow)
            if dirty and not (action.stage == "merge_repair" and _repair_keeps_edits(flow, build_ctx)):
                # The stop ends a release: the attempt that held it does not run, and nothing it granted carries
                # into this stop. card_release is cleared here too, or _stop_with_state would record it as released.
                blocked_here: Optional[Mapping[str, Any]] = None
                if this_release or this_continuing:
                    fix_progress = flow.data("fix_progress") or {}
                    # Read the role before the release ends. An answered park has no earlier stop to copy it from.
                    role_here = fix_progress.get("resume_released_role") or (
                        (before.stop.blocked or {}).get("role") if before.stop is not None else None)
                    released_now = [str(p) for p in this_release] or _released_files(fix_progress)
                    _end_release(flow)
                    blocked_here = {"needs": OTHER_FILE, "files": released_now, "what": ""}
                    # Keep the original stop's role, so a re-released stop still limits who may edit the files.
                    if role_here:
                        blocked_here["role"] = role_here
                elif before.stop is not None and before.stop.blocked:
                    blocked_here = before.stop.blocked
                flow.set_data("card_release", {})
                attempt_released = ()
                asked = heal.dirty_stop(dirty)
                event = Event("stage_failed", stage=action.stage, stop_cls=asked.cls, reason=asked.reason,
                              tried=tuple(asked.tried),
                              blocked=dict(blocked_here) if blocked_here is not None else None)
                continue
            holds = _holds_now(flow)
            if holds:
                # Parked before the stage starts: the stage function is never called. A release ends here too, as it
                # does for a dirty stop, but it is recorded so `flow3 release` can grant it again when it resumes.
                blocked_held: Optional[Mapping[str, Any]] = None
                if this_release or this_continuing:
                    fix_progress = flow.data("fix_progress") or {}
                    role_here = fix_progress.get("resume_released_role") or (
                        (before.stop.blocked or {}).get("role") if before.stop is not None else None)
                    released_now = [str(p) for p in this_release] or _released_files(fix_progress)
                    _end_release(flow)
                    blocked_held = {"needs": OTHER_FILE, "files": released_now, "what": ""}
                    if role_here:
                        blocked_held["role"] = role_here
                    flow.set_data("held_release", {"paths": released_now})
                else:
                    if before.stop is not None and before.stop.blocked:
                        blocked_held = before.stop.blocked
                    if before.stop is None or before.stop.cls != "held":
                        flow.set_data("held_release", {})
                flow.set_data("card_release", {})
                attempt_released = ()
                flow.event("held", stage=action.stage, holds=[h.to_dict() for h in holds])
                record.journal(flow, "Held before %s: %s" % (action.stage, hold.reason_text(holds)))
                event = Event("stage_failed", stage=action.stage, stop_cls="held", reason=hold.reason_text(holds),
                              blocked=dict(blocked_held) if blocked_held is not None else None)
                parked_by_hold = True
                continue
            # Clears the marker only when git strictly says the tree is clean and no agent record is live (see the helper).
            _clear_dead_driver_marker_if_settled(flow)
            _record_shutdown_resumed(flow)
            flow.event("stage_start", stage=action.stage)
            flow.set_data("card_release", {})
            attempt_released = this_release
            try:
                if this_release and not already_set:
                    # N1: Extract the blocked role from the stop record for least privilege
                    blocked_role: Optional[str] = None
                    if event.kind == "resume" and before.stop and before.stop.blocked:
                        # Read the real role from the stop record
                        blocked_role = before.stop.blocked.get("role") or None
                    work.set_released(flow, list(this_release), owner="resume", role=blocked_role)
                    flow.event("release", paths=list(this_release), stage=action.stage)
                    record.journal(flow, "Released for one attempt: %s." % ", ".join(this_release))
                event = _run_one(flow, action.stage, stages, build_ctx, code_head)
            finally:
                # N2: End the release only on done/error, not on park (stage_needs_human).
                # A park leaves it in place so the worker can resume with the file still released.
                if (this_release or this_continuing) and event.kind != "stage_needs_human":
                    _end_release(flow)
            outcome = {"stage_done": "done", "stage_needs_human": "needs_human",
                       "stage_failed": "failed"}[event.kind]
            if event.kind == "stage_done":
                heal.end_stage(flow)
            flow.event("stage_end", stage=action.stage, outcome=outcome)
            continue

        if action.kind == "stop" and action.stop is not None:
            record.write_stop(flow, action.stop)
            record.journal(flow, f"Stopped ({action.stop.cls}) at {action.stop.stage}: {action.stop.reason}")
            flow.event("stop", cls=action.stop.cls, reason=action.stop.reason, stage=action.stop.stage,
                       evidence=action.stop.evidence)
            if action.stop.cls != "held":
                stop_card.write(flow, action.stop, build_ctx)  # never raises; the stop above is already complete
            if parked_by_hold and action.stop.cls == "held":
                # Also when a human hold covers the flow too: the shutdown still has to know it parked here.
                _record_shutdown_park(flow)
            if parked_by_hold and action.stop.cls == "held" and not _holds_now(flow):
                # The hold was lifted while this stop was being written, and the release saw a flow still running:
                # carry on here, or nothing would resume it.
                parked_by_hold = False
                granted = held_release(flow)
                pending_release = granted or None
                event = Event("resume", release=bool(granted), release_paths=granted)
                continue
        else:
            if action.kind == "park" and not steps_resumed and _steps_ready(flow):
                # Parked, but the last blocking human step was done while this park was being written: resume now,
                # or nothing would. Journaled without any step text or result.
                steps_resumed = True
                _LAST_RUN.resumed = True
                record.journal(flow, "Human steps all done: resuming.")
                flow.event("human_steps_resumed", stage=state.stage)
                event = Event("answered")
                continue
            record.journal(flow, {
                "park": f"Parked at {state.stage}: waiting for the human's answers.",
                "merge_gate": "At the merge gate: waiting for the human's decision.",
                "finish": "Flow finished.",
            }.get(action.kind, action.kind))
            flow.event(action.kind, stage=state.stage)
        return action
