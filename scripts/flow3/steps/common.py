"""Small read-only helpers shared by the stages."""

from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional

import yaml  # type: ignore[import-untyped]

from scripts.flow3 import codepin, gitops, human_steps, record
from scripts.flow3.context import Ctx
from scripts.flow3.provider import ProviderError
from scripts.flow3.sanitize import sanitize_body  # noqa: F401  (re-exported: the steps call common.sanitize_body)
from scripts.flow3.types import FlowStop

REVIEWERS_DIR = Path(__file__).resolve().parents[3] / "reviewers"

# Failure markers shared by the call classifier (heal.py) and the rebuttal round (plan.py). A reason that carries
# one of these is final: a resume would repeat the same call and fail the same way.
API_ERROR_MARKER = "reported an API error"
OUT_OF_TURNS_MARKER = "ran out of turns"
FINAL_FAILURE_MARKERS = (API_ERROR_MARKER, OUT_OF_TURNS_MARKER)

# The option ids every decision card uses for a finding that is not fixed by default (a deferral, or a finding
# beyond the ticket). One id per meaning, for every card builder.
FIX_OPTION = "fix"
FILE_OPTION = "file_it"
FILE_START_OPTION = "file_start"
FILE_BLOCKED_OPTION = "file_blocked"
LEAVE_OPTION = "leave"
# The review deferral card's own id for leaving a finding (its triage value is LEAVE_OPTION).
LEAVE_IT_OPTION = "leave_it"
# The must-do gate only: the items land in their own pull request first, and this ticket waits for it. Not a filing
# option: it files the work this ticket waits on, not work left for later.
DO_FIRST_OPTION = "do_first"
# Every option id that files an issue (#1290).
FILING_OPTIONS = (FILE_START_OPTION, FILE_BLOCKED_OPTION, FILE_OPTION)

# When a filed issue runs: started now (queued in Tower), queued behind this ticket, or only filed.
Timing = Literal["now", "blocked", "later"]
_TIMINGS: Dict[str, Timing] = {FILE_START_OPTION: "now", FILE_BLOCKED_OPTION: "blocked", FILE_OPTION: "later"}
_OPTION_FOR: Dict[str, str] = {timing: option for option, timing in _TIMINGS.items()}
TOWER_OFF_NOTE = "Tower is not running, so it waits in the queue until Tower runs"


def timing_of(option_id: str) -> Optional[Timing]:
    """When the issue filed by this option runs; None for an option that files nothing."""
    return _TIMINGS.get(option_id)


def option_for(timing: str) -> str:
    """The card option id that files with `timing`."""
    return _OPTION_FOR[timing]


def safe_timing(option_id: str, own_change: bool) -> str:
    """`option_id`, with start now turned into blocked for a finding in this ticket's own change: that code is not
    on the default branch yet, so its follow-up cannot start (saved older cards and model recommendations)."""
    return FILE_BLOCKED_OPTION if own_change and option_id == FILE_START_OPTION else option_id


def filing_options(issue: int, own_change: bool = False, count: int = 1, allow_now: bool = True,
                   allow_fix: bool = True, allow_leave: bool = True, tower_live: bool = True,
                   overlap: str = "", leave_id: str = LEAVE_OPTION) -> List[Dict[str, str]]:
    """
    The choices every card that can file an issue offers, in one order: fix, start now, blocked, later, leave.

    Each is {"id", "label", "consequence"}. `count` is how many issues the filing options file. `overlap` is a
    sentence about files this ticket also changes, shown on start now. Start now is left out for `own_change`.
    """
    many = " (%d issues)" % count if count > 1 else ""
    them, it, runs = ("issues", "they", "wait") if count > 1 else ("an issue", "it", "waits")
    note = "" if tower_live else " %s." % (TOWER_OFF_NOTE if count == 1 else TOWER_OFF_NOTE.replace(
        "it waits", "they wait"))
    out: List[Dict[str, str]] = []
    if allow_fix:
        out.append({"id": FIX_OPTION, "label": "Fix it in this ticket",
                    "consequence": "The fix is made here, and this ticket's change grows by it."})
    if allow_now and not own_change:
        out.append({"id": FILE_START_OPTION, "label": "File it and start it now" + many,
                    "consequence": "Files %s and puts %s in Tower's queue to run beside this ticket.%s%s" % (
                        them, "them" if count > 1 else "it", note, " " + overlap if overlap else "")})
    out.append({"id": FILE_BLOCKED_OPTION, "label": "File it, blocked by this ticket" + many,
                "consequence": "Files %s and queues %s behind this ticket: %s %s once #%d is done or its issue is "
                               "closed, even if unmerged.%s" % (
                                   them, "them" if count > 1 else "it", it, "start" if count > 1 else "starts",
                                   issue, note)})
    out.append({"id": FILE_OPTION, "label": "File it for later" + many,
                "consequence": "Files %s and queues nothing: %s %s until someone starts %s." % (
                    them, it, runs, "them" if count > 1 else "it")})
    if allow_leave:
        out.append({"id": leave_id, "label": "Leave it", "consequence": "Nothing is changed and nothing is filed."})
    return out


def allowed_recommendation(option_id: str, options: List[Dict[str, Any]], own_change: bool = False) -> str:
    """`option_id` after safe_timing when it is one of `options`, else ""."""
    wanted = safe_timing(option_id, own_change)
    return wanted if any(o.get("id") == wanted for o in options) else ""


def is_final_failure(reason: str) -> bool:
    """True when a failure reason names a final failure (an API rejection or running out of turns)."""
    return any(marker in reason for marker in FINAL_FAILURE_MARKERS)


def file_map(root: Path, limit: int = 400) -> str:
    """Tracked files under `root`, one per line, cut at `limit` with a note."""
    files = [f for f in gitops.git(["ls-files"], root).splitlines() if f]
    more = len(files) - limit
    return "\n".join(files[:limit] + (["(and %d more files)" % more] if more > 0 else []))


def reviewers(context: str) -> List[Dict[str, Any]]:
    """Entries of reviewers/index.yaml that take part in `context` ("plan" or "review")."""
    data = yaml.safe_load(codepin.read_text(REVIEWERS_DIR / "index.yaml")) or {}
    return [r for r in data.get("reviewers", [])
            if isinstance(r, dict) and context in (r.get("contexts") or {})]


def persona_text(entry: Dict[str, Any]) -> str:
    """The reviewer's persona file, as text."""
    return codepin.read_text(REVIEWERS_DIR / str(entry.get("file")))


def corrupt(exc: Exception) -> FlowStop:
    """A corrupt human-steps record never passes a gate: the stop names the record and waits for a person."""
    return FlowStop("environment", "the human steps record for this ticket is corrupt, so no gate can pass: %s"
                    % exc, tried=["read the human steps record"])


def guard(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Call a human_steps function; a corrupt record becomes an environment stop, never a silent pass."""
    try:
        return fn(*args, **kwargs)
    except human_steps.StepError as exc:
        raise corrupt(exc)


def guard_issue_text(ctx: Ctx, title: str, body: str) -> None:
    """
    Stop before an issue is created or its text edited when the title or body carries a stored human-step result.
    The stop names the step ids, never the value, and is resumable once the text is changed.
    """
    hits = human_steps.private_hits(ctx.flow, "%s\n%s" % (title, body))
    if hits:
        ctx.flow.event("private_hit", where="issue", steps=list(hits))
        raise FlowStop("environment", "the issue text carries a stored result for human step %s; nothing was "
                       "written to the issue" % ", ".join(hits), tried=["checked the title and body"],
                       resumable=True)


def file_issue(ctx: Ctx, key: str, title: str, body: str, what: str) -> Dict[str, Any]:
    """
    File a follow-up issue the human chose to track separately.

    Returns {"issue": number, "title"} when filed. When it cannot be filed, returns {"issue": None, "title",
    "draft", "error"}: "draft" is the path of the kept draft, or None when the draft itself could not be written
    (then "draft_error" says why). Every outcome is written to the journal.

    Provider failures (ProviderError, or a provider without issue creation) and OSError from the draft write are caught here, so
    they never stop the flow. Any other exception from the provider propagates.
    """
    guard_issue_text(ctx, title, body)
    try:
        number = ctx.provider.create_issue(title, body)
        record.journal(ctx.flow, "Filed follow-up #%s for %s: %s" % (number, what, title))
        return {"issue": number, "title": title}
    except (ProviderError, NotImplementedError) as exc:
        error = str(exc)
    draft: Optional[Path] = None
    draft_error: Optional[str] = None
    try:
        draft = ctx.flow.path / "followups" / ("%s.md" % "".join(c if c.isalnum() or c in "-_" else "-" for c in key))
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_text("# %s\n\n%s\n" % (title, body), encoding="utf-8")
    except OSError as exc:
        draft, draft_error = None, str(exc)
    where = "The draft is at %s" % draft if draft else "The draft could not be kept (%s)" % draft_error
    record.journal(ctx.flow, "Could NOT file the follow-up \"%s\" (%s). %s; it is not filed until someone files it."
                   % (title, error, where))
    out: Dict[str, Any] = {"issue": None, "title": title, "draft": str(draft) if draft else None, "error": error}
    if draft_error is not None:
        out["draft_error"] = draft_error
    return out


def decision_card(card_id: str, question: str, context: str, recommended: str, options: List[Dict[str, str]],
                  outcome: Dict[str, str], expert_views: List[Dict[str, str]], themes: List[str],
                  risk: Optional[str] = None) -> Dict[str, Any]:
    """
    A card for one finding that is not fixed by default. `options` is a list of {"id", "label", "consequence"}
    using the unified ids FIX_OPTION, FILE_OPTION and LEAVE_OPTION; `outcome` maps each of those ids to what
    happens. `recommended` must be one of those ids. Every card built here is must_ask and reversible.
    """
    card: Dict[str, Any] = {
        "id": card_id, "question": question, "context": context, "options": options,
        "recommended": recommended, "kind": "behaviour", "reversible": True, "must_ask": True,
        "outcome": outcome.get(recommended, ""), "expert_views": expert_views, "themes": themes,
    }
    if risk is not None:
        card["risk"] = risk
    return card


