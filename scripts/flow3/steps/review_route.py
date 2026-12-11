"""
Route review findings to fix-in-PR or file, and file the follow-ups without a card (#981).

The Triage Chief marks each item with `scope` (own_change, required, beyond) and `widens`. From those, the
finding's severity and the files this PR changes, `finding_route.route` decides fix versus file:

- a `doing_it` item routed to file moves to `deferred` (unless it is low: a low stays where the triage put it);
- a `deferred` item routed to fix moves to `doing_it`;
- a deferred item routed to file that is not low and not a plan non-goal is filed as a follow-up issue at once,
  with a follow-up marker, and is never put to the human as a card. Before filing, it is matched exactly against
  what this flow already filed (any round) and the open issues that carry a marker; a match files nothing new.

An item without `scope` (an old record, or one the model left it off) is left exactly as before. `needs_you` items
are questions the triage could not rule on and are never moved. Filing never stops the flow.
"""
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

from scripts.flow3 import finding_route, gitops, north_star, record
from scripts.flow3.context import Ctx
from scripts.flow3.followup_match import Candidate, Marker, exact_match, finding_key, render_marker
from scripts.flow3.provider import ProviderError
from scripts.flow3.steps import common

Doc = Dict[str, Any]
Save = Callable[[str], None]

STAGE = "review"
# The most open follow-up issues read once per round to match against.
FOLLOWUP_LIMIT = 200
_SCOPES = {"own_change", "required", "beyond"}


def fix_text(f: Doc) -> str:
    """What a fixer should do for a finding: its suggestion, else its title and detail."""
    return str(f.get("suggestion") or "").strip() or "%s: %s" % (f.get("title"), f.get("detail"))


def named_files(item: Doc, f: Doc) -> List[str]:
    """The files the triage item names, else the finding's own file."""
    out = [str(x).strip() for x in item.get("files") or [] if str(x).strip()]
    return out or [x for x in [str(f.get("file") or "").strip()] if x]


def signals(item: Doc, finding: Doc, changed_files: Iterable[str]) -> Optional[finding_route.Signals]:
    """The routing signals for one triage item, or None when the item carries no usable `scope`."""
    scope = item.get("scope")
    if scope not in _SCOPES:
        return None
    return finding_route.Signals(
        severity=str(finding.get("severity") or "") or None,
        own_change=scope == "own_change",
        required=scope == "required",
        outside_files=finding_route.outside_files(named_files(item, finding), changed_files),
        widens=item.get("widens") is True,
    )


def _route_record(item: Doc, finding: Doc, changed_files: Iterable[str]) -> Optional[Doc]:
    s = signals(item, finding, changed_files)
    if s is None:
        return None
    r = finding_route.route(s)
    return {"action": r.action, "reason": finding_route.reason_line(r)}


def _carry(item: Doc) -> Doc:
    return {k: item[k] for k in ("scope", "widens", "files", "issue_title", "issue_body") if k in item}


def route_triage(triage: Doc, by_id: Dict[str, Doc], changed_files: List[str]) -> None:
    """Route every `doing_it` and `deferred` item that has signals, moving it between the two as described above.
    Records `item["route"] = {"action", "reason"}`. Plan non-goal deferrals and `needs_you` are left alone."""
    for item in list(triage["doing_it"]):
        f = by_id.get(str(item.get("finding_id")))
        rec = _route_record(item, f, changed_files) if f is not None else None
        if f is None or rec is None:
            continue
        item["route"] = rec
        if rec["action"] == finding_route.FILE and not finding_route.is_low(f.get("severity")):
            triage["doing_it"].remove(item)
            triage["deferred"].append({"finding_id": str(f["id"]), "reason": rec["reason"], "kind": "beyond_ticket",
                                       "route": rec, **_carry(item)})
    for item in list(triage["deferred"]):
        f = by_id.get(str(item.get("finding_id")))
        if f is None or item.get("kind") == "non_goal":
            continue
        rec = _route_record(item, f, changed_files)
        if rec is None:
            continue
        item["route"] = rec
        if rec["action"] == finding_route.FIX:
            triage["deferred"].remove(item)
            triage["doing_it"].append({"finding_id": str(f["id"]), "fix": fix_text(f), "files": named_files(item, f),
                                       "route": rec, **{k: v for k, v in _carry(item).items() if k != "files"}})


def auto_file_items(triage: Doc, by_id: Dict[str, Doc]) -> List[Doc]:
    """The deferred items routed to file that are not low severity and not a plan non-goal: filed with no card."""
    out = []
    for item in triage["deferred"]:
        f = by_id.get(str(item.get("finding_id")))
        if f is None or item.get("kind") == "non_goal":
            continue
        if (item.get("route") or {}).get("action") == finding_route.FILE and not finding_route.is_low(f.get("severity")):
            out.append(item)
    return out


def _marker_body(key: str) -> str:
    return render_marker(Marker(key=key, flow="", pr=None, severity="", files=()))


def filed_candidates(rounds: Iterable[Doc], cur: Doc) -> List[Candidate]:
    """Every issue this flow filed or matched in a finished round or this one. A record that stored its finding key
    is matched by key; one without (a deferral the human chose to file) by its title."""
    out: List[Candidate] = []
    for rnd in list(rounds) + [cur]:
        for rec in (rnd.get("filed") or {}).values():
            number = rec.get("issue") if isinstance(rec, dict) else None
            if type(number) is not int:
                continue
            key = str(rec.get("key") or "")
            out.append(Candidate(number=number, title=str(rec.get("title") or ""),
                                 body=_marker_body(key) if key else ""))
    return out


def existing_match(finding: Doc, item: Doc, filed_this_flow: Iterable[Candidate],
                   open_followups: Iterable[Candidate]) -> Optional[int]:
    """The issue that already tracks this finding, by exact match only (followup_match.exact_match), or None."""
    del item  # the exact match reads only the finding's file and title
    return exact_match(str(finding.get("file") or ""), str(finding.get("title") or ""),
                       list(filed_this_flow) + list(open_followups))


def _pr_number(ctx: Ctx) -> Optional[int]:
    raw = ctx.flow.get("pr") or (ctx.flow.data("ship") or {}).get("pr")
    try:
        return int(raw) if raw else None
    except (TypeError, ValueError):
        return None


def _issue_body(ctx: Ctx, item: Doc, f: Doc, key: str, why: str) -> str:
    raw = str(item.get("issue_body") or "").strip() or "%s\n\n%s" % (f.get("detail"), fix_text(f))
    where = "%s%s" % (f.get("file") or "", (":%s" % f["line"]) if f.get("line") else "")
    marker = render_marker(Marker(key=key, flow=ctx.flow.path.name, pr=_pr_number(ctx),
                                  severity=str(f.get("severity") or ""), files=tuple(named_files(item, f))))
    return "%s\n\nFound by %s while reviewing the change for #%s%s. Filed without asking: %s.\n\n%s" % (
        common.sanitize_body(raw), f.get("lens"), ctx.issue, " (%s)" % where if where else "", why, marker)


def file_followup(ctx: Ctx, cur: Doc, item: Doc, f: Doc, open_followups: List[Candidate], save: Save) -> str:
    """
    File (or match) the follow-up issue for one auto-filed finding and return its reason line. Records intent before
    filing and saves after each change, and re-checks `cur["filed"]` first, so a resume never files twice.
    """
    filed: Doc = cur.setdefault("filed", {})
    fid = str(f["id"])
    why = str((item.get("route") or {}).get("reason") or "filed as a follow-up")
    if fid not in filed:
        key = finding_key(str(f.get("file") or ""), str(f.get("title") or ""))
        title = str(item.get("issue_title") or "").strip() or str(f.get("title") or "")[:80]
        rounds = ctx.flow.data(STAGE).get("rounds") or []
        match = existing_match(f, item, filed_candidates(rounds, cur), open_followups)
        if match is not None:
            filed[fid] = {"issue": match, "title": title, "key": key, "matched": True}
            record.journal(ctx.flow, "Review finding %s is already tracked as #%d; not filed again." % (fid, match))
            save("filing")
        else:
            filed[fid] = {"intent": "file", "title": title, "key": key}
            save("filing")
            result = dict(common.file_issue(ctx, fid, title, _issue_body(ctx, item, f, key, why),
                                            "review finding %s" % fid))
            result["key"] = key
            filed[fid] = result
            save("filing")
    got = filed[fid]
    if got.get("issue"):
        return "%s; %s #%s" % (why, "already tracked as" if got.get("matched") else "filed as", got["issue"])
    if "error" not in got:
        return "%s; filing stopped part way, so it may or may not be filed: check before filing it again" % why
    return "%s; it could NOT be filed (%s); the draft is at %s" % (why, got.get("error"), got.get("draft"))


def pr_files(ctx: Ctx, round_files: Iterable[str]) -> List[str]:
    """The files this PR changes: the round's own files plus everything changed since the merge-base."""
    out = set(round_files)
    try:
        mb = north_star.merge_base(ctx)
        if mb:
            out.update(gitops.diff_names(ctx.worktree, mb))
    except (gitops.GitError, OSError) as exc:
        record.journal(ctx.flow, "Could not list the files this PR changes (%s); using this round's files." % exc)
    return sorted(out)


def open_followups(ctx: Ctx) -> List[Candidate]:
    """Open follow-up issues to match against; none when the provider cannot list them (journalled, never fatal)."""
    try:
        return list(ctx.provider.list_followups(FOLLOWUP_LIMIT))
    except (ProviderError, NotImplementedError) as exc:
        record.journal(ctx.flow, "Could not list open follow-up issues (%s); only this flow's own filings are "
                                 "checked for duplicates." % (exc or type(exc).__name__))
        return []


def settle(ctx: Ctx, cur: Doc, triage: Doc, by_id: Dict[str, Doc], round_files: Iterable[str], save: Save) -> Set[str]:
    """Route the triage, then file every auto-file item, rewriting its reason. Returns the ids filed (or matched,
    or attempted), which must not be put to the human as cards."""
    if not any(i.get("scope") in _SCOPES for b in ("doing_it", "deferred") for i in triage[b]):
        return set()
    route_triage(triage, by_id, pr_files(ctx, round_files))
    items = auto_file_items(triage, by_id)
    if not items:
        return set()
    found = open_followups(ctx)
    for item in items:
        f = by_id[str(item["finding_id"])]
        item["reason"] = file_followup(ctx, cur, item, f, found, save)
        item["auto_filed"] = True
        item.setdefault("kind", "beyond_ticket")
    return {str(i["finding_id"]) for i in items}
