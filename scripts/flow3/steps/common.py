"""Small read-only helpers shared by the stages."""

from pathlib import Path
from typing import Any, Dict, List

import yaml  # type: ignore[import-untyped]

from scripts.flow3 import gitops, record
from scripts.flow3.context import Ctx
from scripts.flow3.provider import ProviderError

REVIEWERS_DIR = Path(__file__).resolve().parents[3] / "reviewers"


def file_map(root: Path, limit: int = 400) -> str:
    """Tracked files under `root`, one per line, cut at `limit` with a note."""
    files = [f for f in gitops.git(["ls-files"], root).splitlines() if f]
    more = len(files) - limit
    return "\n".join(files[:limit] + (["(and %d more files)" % more] if more > 0 else []))


def reviewers(context: str) -> List[Dict[str, Any]]:
    """Entries of reviewers/index.yaml that take part in `context` ("plan" or "review")."""
    data = yaml.safe_load((REVIEWERS_DIR / "index.yaml").read_text(encoding="utf-8")) or {}
    return [r for r in data.get("reviewers", [])
            if isinstance(r, dict) and context in (r.get("contexts") or {})]


def persona_text(entry: Dict[str, Any]) -> str:
    """The reviewer's persona file, as text."""
    return (REVIEWERS_DIR / str(entry.get("file"))).read_text(encoding="utf-8")


def file_issue(ctx: Ctx, key: str, title: str, body: str, what: str) -> Dict[str, Any]:
    """
    File a follow-up issue the human chose to track separately. Returns {"issue": number, "title"} or, when
    it cannot be filed, {"issue": None, "title", "draft": path of the kept draft, "error"}. Both outcomes
    are written to the journal; a failure never stops the flow, and the record says the issue is not filed.
    """
    try:
        number = ctx.provider.create_issue(title, body)
        record.journal(ctx.flow, "Filed follow-up #%s for %s: %s" % (number, what, title))
        return {"issue": number, "title": title}
    except (ProviderError, NotImplementedError) as exc:
        draft = ctx.flow.path / "followups" / ("%s.md" % "".join(c if c.isalnum() or c in "-_" else "-" for c in key))
        draft.parent.mkdir(parents=True, exist_ok=True)
        draft.write_text("# %s\n\n%s\n" % (title, body), encoding="utf-8")
        record.journal(ctx.flow, "Could NOT file the follow-up \"%s\" (%s). The draft is at %s; it is not filed "
                                 "until someone files it." % (title, exc, draft))
        return {"issue": None, "title": title, "draft": str(draft), "error": str(exc)}
