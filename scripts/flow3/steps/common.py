"""Small read-only helpers shared by the stages."""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml  # type: ignore[import-untyped]

from scripts.flow3 import codepin, gitops, human_steps, record
from scripts.flow3.context import Ctx
from scripts.flow3.provider import ProviderError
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
LEAVE_OPTION = "leave"


def is_final_failure(reason: str) -> bool:
    """True when a failure reason names a final failure (an API rejection or running out of turns)."""
    return any(marker in reason for marker in FINAL_FAILURE_MARKERS)


def sanitize_body(text: str) -> str:
    """
    Sanitize text by removing @mentions and closing keywords so they won't be evaluated by the provider.
    This prevents inadvertent issue closing or mentions when the body is shared in an issue.

    - Neutralizes @mentions by replacing @ with [at]
    - Removes closing keywords (fixes, closes, resolves, etc.) followed by issue number (#digit)
    """
    if not text:
        return text
    # Neutralize @mentions by replacing @ with [at]
    text = re.sub(r"@(\w+)", r"[at]\1", text)
    # Remove closing keywords: fixes, closes, resolves followed by #number
    text = re.sub(r"(?i)\b(?:fix|fixes|fixed|close|closes|closed|resolve|resolves|resolved)\s+#\d+", "", text)
    return text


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


