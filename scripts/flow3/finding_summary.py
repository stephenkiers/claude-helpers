"""
The review findings a ticket leaves unfixed, and a plain-words grouping of them for the human.

The list is built from the records. The grouping is one model call that only sorts that list into problems and
words them: it is kept only when every finding id appears exactly once, so it can never drop a finding, and it
is used only while the open set is the one it was made from. Every reader falls back to the plain list.
"""

import hashlib
import json
from typing import Any, Dict, List, Optional

from scripts.flow3 import heal, prompts, record, schemas
from scripts.flow3.context import Ctx
from scripts.flow3.types import CallSpec

Doc = Dict[str, Any]

KEY = "finding_summary"
GENERIC_REASON = "the last fix round was given it and left it open (the fix step record says why)"
_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
_MAX_TITLE = 200
_MAX_DETAIL = 600
_MAX_TEXT = 300


def _d(value: Any) -> Doc:
    return value if isinstance(value, dict) else {}


def open_reason(fid: str, fix_round: Doc) -> str:
    """
    Why a finding is still open, from what the latest fix round recorded (data.fix.rounds[-1]): the round
    lists every finding it was given and did not fix (a fixer declined or was blocked, the fix verify did
    not call it addressed, or its files are protected) under `open`, and the fix step record gives each
    one's cause. A reason the round recorded for the finding (`reasons`, e.g. a reverted spec test edit) comes
    first. "" when the round does not name it.
    """
    if _d(_d(fix_round).get("reasons")).get(fid):
        return str(_d(_d(fix_round).get("reasons"))[fid])
    if fid in {str(i) for i in _d(fix_round).get("open") or []}:
        return GENERIC_REASON
    return ""


def still_open(flow: Any) -> List[Doc]:
    """
    Every *doing it* finding no fix round fixed, from every review round, plus what the latest fix round left
    open. Each is {id, title, detail, file, severity, why, asked, copies}: `asked` means the human answered
    `fix`, `copies` are the duplicate ids a review round merged into it.
    """
    rounds = [r for r in flow.data("fix").get("rounds") or [] if isinstance(r, dict)]
    review = [r for r in flow.data("review").get("rounds") or [] if isinstance(r, dict)]
    findings = {str(f.get("id")): f for r in review for f in r.get("findings") or [] if isinstance(f, dict)}
    gone = {str(i) for f in findings.values() for i in f.get("merged") or []}
    done = {str(i) for r in rounds for i in r.get("fixed") or [] if str(i) not in gone}
    asked = {str(k) for r in review for k, a in _d(r.get("answers")).items()
             if _d(a).get("source") == "human" and _d(a).get("option_id") == "fix"}
    # A fix that did not land is raised again in the next review round (#1117); only that finding is listed.
    carried = {str(f.get("repeat_of")) for r in review for f in r.get("findings") or []
               if isinstance(f, dict) and f.get("source") == "not_landed" and f.get("repeat_of")}
    ids = [fid for fid, f in findings.items() if f.get("bucket") == "doing_it" and fid not in done and fid not in carried]
    for i in (rounds[-1].get("open") or []) if rounds else []:
        if str(i) not in ids and str(i) not in done and str(i) not in gone:
            ids.append(str(i))
    last = rounds[-1] if rounds else {}
    # Regressions the last fix check found in the fix: no review round read that fix, so they are open.
    regressed: Dict[str, Doc] = {}
    for g in last.get("regressions") or []:
        gid = str(_d(g).get("id") or "")
        if gid and gid not in ids:
            ids.append(gid)
            regressed[gid] = _d(g)
    out: List[Doc] = []
    for fid in ids:
        f = findings.get(fid) or regressed.get(fid, {})
        out.append({"id": fid, "title": str(f.get("title") or ""), "detail": str(f.get("detail") or ""),
                    "file": str(f.get("file") or ""), "severity": str(f.get("severity") or ""),
                    "why": ("the last fix check found the fix introduced this (%s, %s)" % (f.get("severity") or "?", f.get("file") or "no file")
                        if fid in regressed else open_reason(fid, last)), "asked": fid in asked,
                    "copies": [str(i) for i in f.get("merged") or []]})
    return out


def _key(items: List[Doc]) -> str:
    basis = sorted((i["id"], i["title"]) for i in items)
    return hashlib.sha256(json.dumps(basis).encode("utf-8")).hexdigest()


def _line(value: Any) -> str:
    """One line of model text: it must not be able to forge a line on the gate screen or in the PR body."""
    text = " ".join(str(value or "").split())
    return text if len(text) <= _MAX_TEXT else text[:_MAX_TEXT - 1].rstrip() + "…"


def _checked(problems: Any, ids: List[str]) -> List[Doc]:
    """The model's problems, cleaned. ValueError unless they cover every id exactly once and nothing else."""
    out: List[Doc] = []
    seen: List[str] = []
    for p in problems or []:
        headline = _line(_d(p).get("headline"))
        points = [t for t in (_line(x) for x in _d(p).get("points") or []) if t]
        members = [str(i) for i in _d(p).get("finding_ids") or []]
        if not headline or not members:
            raise ValueError("a problem has no headline or no findings")
        seen += members
        out.append({"headline": headline, "points": points, "finding_ids": members})
    if sorted(seen) != sorted(ids):
        raise ValueError("the problems do not list every finding exactly once")
    return out


def ensure(ctx: Ctx) -> None:
    """
    Make sure the current open set has its grouping: one call when two or more findings are open, none when the
    saved grouping already matches. A failure is recorded and never raises: the readers show the plain list.
    """
    try:
        items = still_open(ctx.flow)
        if len(items) < 2 or ctx.flow.data(KEY).get("key") == _key(items):
            return
        payload = [{"id": i["id"], "severity": i["severity"], "file": i["file"], "title": i["title"][:_MAX_TITLE],
                    "detail": i["detail"][:_MAX_DETAIL]} for i in items]
        prompt = prompts.render(KEY, findings=json.dumps(payload, indent=1))
        spec = CallSpec(role=KEY, prompt=prompt, schema=schemas.FINDING_SUMMARY, cwd=ctx.worktree,
                        label="finding-summary")
        out = heal.call(ctx, spec).output or {}
        problems = _checked(out.get("problems"), [i["id"] for i in items])
        ctx.flow.set_data(KEY, {"key": _key(items), "problems": problems})
    except Exception as exc:  # noqa: BLE001 - shipping must not fail for want of a summary
        ctx.flow.event("finding_summary_fallback", reason=str(exc)[:300])
        record.journal(ctx.flow, "The unfixed findings were not grouped (%s); they are listed one by one." % exc)


def problems(flow: Any, items: Optional[List[Doc]] = None) -> List[Doc]:
    """
    The saved grouping for the current open set, worst severity first, or [] when there is none for it. Each is
    {headline, points, finding_ids, severity, count, tried, asked}; all but the first three come from records.
    """
    items = still_open(flow) if items is None else items
    saved = flow.data(KEY)
    if not items or saved.get("key") != _key(items):
        return []
    by_id = {i["id"]: i for i in items}
    out: List[Doc] = []
    for p in saved.get("problems") or []:
        members = [by_id[i] for i in p["finding_ids"]]
        worst = min((m["severity"] for m in members), key=lambda s: _SEVERITY_RANK.get(s, 4))
        out.append(dict(p, severity=worst, count=sum(1 + len(m["copies"]) for m in members),
                        tried=any(m["why"] for m in members), asked=any(m["asked"] for m in members)))
    return sorted(out, key=lambda p: (not p["asked"], _SEVERITY_RANK.get(p["severity"], 4), -p["count"]))
