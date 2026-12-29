"""
File a finding as an issue, then start or queue it, once (#1290).

`file_and_queue` is the one path every card and the sign-off list use. It saves what it is about to do on the
caller's record before doing it and the result right after, so a resume carries on where it stopped: an issue already
created is found again by the marker key in its body, and an issue already filed is only queued. It never starts a
flow itself; "now" and "blocked" put the issue in Tower's queue (`tickets.queue_followup`).

Provider and registry errors never escape: they come back as an outcome that says what did not happen.
"""
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Tuple

from scripts.flow3 import record as flow_record
from scripts.flow3 import tickets
from scripts.flow3.context import Ctx
from scripts.flow3.followup_match import parse_marker
from scripts.flow3.provider import ProviderError
from scripts.flow3.steps import common
from scripts.flow3.steps.common import Timing
from scripts.flow3.tower_live import tower_live

__all__ = ["Finding", "Match", "NO_MATCH", "Outcome", "RECENT_LIMIT", "file_and_queue", "look_alike_words", "queue_text"]

Doc = Dict[str, Any]
# The newest issues read, open and closed, to find one an interrupted run already created.
RECENT_LIMIT = 200


@dataclass(frozen=True)
class Match:
    """What the search for an existing issue found. `how` is exact, likely (matched by title only, the duplicate judge
    said so) or dup (the card itself names the one it duplicates, `duplicates`); `look_alikes` are close titles that
    are not the same. A likely or duplicate match is queued only when the caller's record has `shown`, which only the
    sign-off list sets."""
    issue: Optional[int] = None
    how: str = ""
    score: float = 0.0
    duplicates: str = ""
    look_alikes: Tuple[Tuple[int, str], ...] = ()
    # a sign-off item whose shown match has closed, so a different issue was found: used so nothing is filed twice,
    # never queued
    unseen: bool = False


NOT_QUEUED = ("cannot_block", "epic", "done", "unseen")  # queue states where the choice was not carried out


NO_MATCH = Match()


@dataclass(frozen=True)
class Finding:
    """One finding ready to file. `find` searches for an issue that already tracks it and runs at most once per
    filing; `own` holds the issues this flow filed itself, which are never counted as a recurrence."""
    fid: str
    key: str
    title: str
    body: str
    marker: str
    what: str
    find: Callable[[], Match]
    own: FrozenSet[int] = field(default_factory=frozenset)


@dataclass(frozen=True)
class Outcome:
    """`ok` is False when filing failed or the queueing could not be written. A queueing Tower refused (NOT_QUEUED) is
    still ok, so it does not hold a merge; `line` says it was not queued and why."""
    ok: bool
    issue: Optional[int]
    line: str
    error: Optional[str] = None
    draft: Optional[str] = None


def look_alike_words(look_alikes: Any) -> str:
    """"#4 (title), #9 (title)" for a list of (number, title) pairs or {"issue", "title"} records."""
    pairs = [(a.get("issue"), a.get("title")) if isinstance(a, dict) else (a[0], a[1]) for a in look_alikes or []]
    return ", ".join("#%s (%s)" % (n, common.sanitize_body(" ".join(str(t).split()))) for n, t in pairs)


def _failed(rec: Doc, title: str, error: str, save: Callable[[], None]) -> Outcome:
    rec.update(issue=None, title=title, error=error, draft=None)
    save()
    return Outcome(False, None, error, error)


def _find_created(ctx: Ctx, key: str) -> Optional[int]:
    """The issue an interrupted run of this flow already created for this key: the lowest number whose marker carries
    both. Only the RECENT_LIMIT newest issues are read, so one older than that is not found and would be filed again."""
    hits = []
    for c in ctx.provider.list_recent_issues(RECENT_LIMIT):
        marker = parse_marker(c.body)
        if marker is not None and marker.key == key and marker.flow == ctx.flow.path.name:
            hits.append(c.number)
    return min(hits) if hits else None


def _create(ctx: Ctx, rec: Doc, finding: Finding, timing: Timing, save: Callable[[], None]) -> Optional[Outcome]:
    """Create the issue and save its number; the failed outcome when it could not be filed, else None."""
    body = finding.body
    near = look_alike_words(rec.get("look_alikes"))
    if near:
        body += "\n\nClose titles, not judged the same problem: %s." % near
    body += "\n\n" + finding.marker
    if timing == "blocked":
        body += "\n\nBlocked by #%s" % ctx.issue
    got = common.file_issue(ctx, finding.fid, finding.title, body, finding.what)
    rec.update(got)
    if got.get("issue"):
        for stale in ("intent", "error", "draft", "draft_error"):
            rec.pop(stale, None)
        save()
        return None
    save()
    where = "the draft is at %s" % got["draft"] if got.get("draft") else "the draft could not be kept"
    return Outcome(False, None, "it could NOT be filed (%s); %s" % (got.get("error"), where), str(got.get("error")),
                   got.get("draft"))


def queue_text(rec: Doc) -> str:
    """The sentence about the queue: the error when it could not be written, else the saved message (prefixed
    "not queued: " when Tower refused it), else nothing."""
    if rec.get("queue_error"):
        return "but not queued: %s" % rec["queue_error"]
    done = rec.get("queue") or {}
    text = str(done.get("message") or "")
    if done.get("state") in NOT_QUEUED:
        text = "not queued: " + text
    return text


def _unshown(rec: Doc, issue: int, this: int, timing: Timing) -> str:
    """Why a guessed match the card did not show is not queued."""
    if issue == this:
        return "#%d is this ticket, so there is nothing to queue" % issue
    if rec.get("matched") == "likely":
        words = ("#%d was matched by its title only and you had not seen it; check that it is the same problem, then "
                 "queue it in Tower yourself" % issue)
    else:
        words = ("#%d was not shown on the card, which only says it duplicates %s; check that it is the same problem, "
                 "then queue it in Tower yourself" % (issue, rec.get("duplicates")))
    return words + (", after #%d" % this if timing == "blocked" else "")


def _queue(ctx: Ctx, rec: Doc, title: str, timing: Timing, save: Callable[[], None]) -> Tuple[bool, str]:
    """(False only when the queue could not be written, the sentence about it), run once per timing. A refusal
    (NOT_QUEUED) is saved and returns True: it would repeat on a retry. A likely or duplicate match is queued only when
    the caller's record has `shown`, which only the sign-off list sets; `unseen` is a sign-off item whose shown match
    has closed."""
    issue = int(rec["issue"])
    done = rec.get("queue") or {}
    if done.get("timing") != timing:
        state: str
        requires: Tuple[int, ...]
        if rec.get("unseen"):
            state, requires, message = "unseen", (), \
                "#%d is not the issue you were shown, so queue it yourself if you want it run" % issue
        elif (rec.get("matched") == "likely" or rec.get("duplicates")) and not rec.get("shown"):
            state, requires, message = "unseen", (), _unshown(rec, issue, ctx.issue, timing)
        elif issue == ctx.issue:
            words = "it cannot be blocked by itself" if timing == "blocked" else "it is already running"
            state, requires, message = "cannot_block" if timing == "blocked" else "already_running", (), \
                "#%d is this ticket, so %s" % (issue, words)
        else:
            try:
                got = tickets.queue_followup(ctx.repo, issue, title, ctx.issue if timing == "blocked" else None)
            except (tickets.RegistryBusy, tickets.RegistryCorrupt, OSError) as exc:
                rec["queue_error"] = str(exc)
                save()
                flow_record.journal(ctx.flow, "Issue #%d is not queued: %s" % (issue, exc))
                return False, "but not queued: %s" % exc
            state, requires, message = got.state, got.requires, got.message
        rec.pop("queue_error", None)
        done = {"timing": timing, "state": state, "requires": list(requires), "message": message}
        rec["queue"] = done
        save()
        flow_record.journal(ctx.flow, "Issue #%d: %s." % (issue, message))
    elif rec.get("queue_error"):  # queued for this timing already: a leftover error is no longer true
        rec.pop("queue_error")
        save()
    text = queue_text(rec)
    if done.get("state") in ("queued", "blocked", "already_queued") and not tower_live(ctx.repo):
        text += ". " + common.TOWER_OFF_NOTE
    return True, text


def _head(rec: Doc) -> str:
    if not rec.get("matched"):
        return "filed as #%s" % rec["issue"]
    same = " (it duplicates %s)" % rec["duplicates"] if rec.get("duplicates") else ""
    if rec["matched"] == "likely":
        return "likely already tracked as #%s (title match), not filed%s" % (rec["issue"], same)
    return "already tracked as #%s%s" % (rec["issue"], same)


def file_and_queue(ctx: Ctx, rec: Doc, finding: Finding, timing: Timing, save: Callable[[], None]) -> Outcome:
    """
    File `finding` (or match it to an existing issue) and queue it by `timing`; see the module text.

    `rec` is the caller's saved dict for this finding and `save` persists it. Calling again with the same record
    finishes what is left and repeats nothing: a filed issue is never filed again, a queued one never queued again.
    """
    from scripts.flow3.steps import review_route  # lazy: review_route files through this module
    interrupted = not rec.get("issue") and ("intent" in rec or "error" in rec)
    rec["timing"] = timing
    if not rec.get("issue"):
        rec.update(intent="file", title=finding.title, key=finding.key)
        save()
        if interrupted:
            try:
                created = _find_created(ctx, finding.key)
            except (ProviderError, NotImplementedError, OSError) as exc:
                return _failed(rec, finding.title, "could not check whether it was already filed (%s), so nothing was "
                               "filed; try again" % (exc or type(exc).__name__), save)
            if created is not None:
                for stale in ("intent", "error", "draft", "draft_error"):
                    rec.pop(stale, None)
                rec["issue"] = created
                flow_record.journal(ctx.flow, "Follow-up #%d for %s was already filed by an earlier run; it is used."
                                    % (created, finding.what))
                save()
    if not rec.get("issue"):
        match = finding.find()
        rec["look_alikes"] = [{"issue": n, "title": t} for n, t in match.look_alikes]
        if match.issue is not None:
            for stale in ("intent", "error", "draft", "draft_error"):
                rec.pop(stale, None)
            rec.update(issue=match.issue, matched="likely" if match.how == "likely" else True)
            if match.how == "likely":
                rec["score"] = match.score
            if match.unseen:
                rec["unseen"] = True
            if match.duplicates:
                rec["duplicates"] = match.duplicates
            flow_record.journal(ctx.flow, "%s %s already tracked as #%d; not filed again."
                                % (finding.what[:1].upper() + finding.what[1:],
                                   "looks" if match.how == "likely" else "is", match.issue))
            save()
        else:
            failed = _create(ctx, rec, finding, timing, save)
            if failed is not None:
                return failed
    review_route.note_recurrence(ctx, rec, set(finding.own), finding.fid, lambda _phase: save())
    parts: List[str] = [_head(rec)]
    ok = True
    if timing != "later":
        ok, words = _queue(ctx, rec, finding.title, timing, save)
        parts.append(words)
    line = (" " if not ok else "; ").join(parts)
    near = look_alike_words(rec.get("look_alikes"))
    if near:
        line += "; close titles, not the same problem: %s" % near
    return Outcome(ok, int(rec["issue"]), line, None if ok else str(rec.get("queue_error")))
