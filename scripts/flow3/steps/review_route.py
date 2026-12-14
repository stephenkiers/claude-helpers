"""
Route review findings to fix-in-PR or file, and file the follow-ups without a card (#981).

The Triage Chief marks each item with `scope` (own_change, required, beyond) and `widens`. From those, the
finding's severity and the files this PR changes, `finding_route.route` decides fix versus file:

- a `doing_it` item routed to file moves to `deferred` (unless it is low: a low stays where the triage put it);
- a `deferred` item routed to fix moves to `doing_it`;
- a deferred item routed to file that is major (high or critical severity, an unknown severity, or
  security-flagged) and not a plan non-goal is filed as a follow-up issue at once, with a follow-up marker, and is
  never put to the human as a card. Before filing, it is matched exactly against what this flow already filed (any
  round) and the open issues that carry a marker; a match files nothing new;
- a deferred item routed to file that is not major (medium or low) and not a plan non-goal becomes one line on the
  repo's low-severity tracker issue (scripts/flow3/low_tracker.py), with no card, unless it already matches an open
  follow-up issue exactly (#1118: medium beyond-ticket findings joined the lows there). When the tracker cannot be
  updated, those items stay cards as before.

A finding beyond the ticket is never fixed for its severity alone (finding_route), so a high one is filed too.

A deferral the human chose to file ("file it" on a card, #780) goes through the same exact match, then is
matched to a card it says it duplicates ("Duplicate of r0-1", "File it together with r0-5") when that card is
filed; only then is a new issue filed, with each `r<round>-<n>` id in its body replaced by the real issue number.

A deferred item without `scope` (an old record, or one the model left it off) gets one in `settle` (#1118): `beyond` when
every file it names is outside the files this PR changes, `own_change` otherwise, marked `scope_inferred`. An item
that names no file is left exactly as before. `route_triage` itself never infers a scope. `needs_you` items
are questions the triage could not rule on and are never moved. Filing never stops the flow.
"""
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

from scripts.flow3 import finding_route, gitops, low_tracker, low_tracker_issue, north_star, record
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
# A finding id the review gives its findings: round, then position.
_REF_RE = re.compile(r"\br\d+-\d+\b")
# Words that make an id named in the same sentence a duplicate reference, lower case.
DUP_PHRASES = ("duplicate", "same as", "together with", "same issue as", "covered by")
_SENTENCE_RE = re.compile(r"[.;!?\n]+(?:\s|$)")
_NOT_FILED = " (not filed)"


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
        beyond=scope == "beyond",
    )


def major(f: Doc) -> bool:
    """A finding that gets its own follow-up issue when filed: high or critical severity, an unknown severity, or
    security-flagged. Anything else filed goes on the low-severity tracker (#1118)."""
    sev = str(f.get("severity") or "").strip().lower()
    known = finding_route.is_low(sev) or sev == "medium"
    return (finding_route.is_high(sev) or not known or "security" in str(f.get("lens") or "").lower()
            or bool(f.get("security")) or str(f.get("category") or "").strip().lower() == "security")


def infer_scopes(triage: Doc, by_id: Dict[str, Doc], changed_files: Iterable[str]) -> None:
    """Give each deferred item without a usable `scope` one (#1118): `beyond` when every file it names is outside
    `changed_files`, else `own_change`; marked `scope_inferred`. Plan non-goals and items that name no file are left
    alone, and so is doing_it: a scope-less fix the Triage Chief chose is still just fixed."""
    changed = {finding_route._norm_path(c) for c in changed_files if c and c.strip()}
    for item in triage["deferred"]:
        f = by_id.get(str(item.get("finding_id")))
        if f is None or item.get("scope") in _SCOPES or item.get("kind") == "non_goal":
            continue
        files = [finding_route._norm_path(x) for x in named_files(item, f) if x.strip()]
        if not files:
            continue
        item["scope"] = "own_change" if any(x in changed for x in files) else "beyond"
        item["scope_inferred"] = True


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
    """The deferred items routed to file that are major (`major`) and not a plan non-goal: filed with no card."""
    out = []
    for item in triage["deferred"]:
        f = by_id.get(str(item.get("finding_id")))
        if f is None or item.get("kind") == "non_goal":
            continue
        if (item.get("route") or {}).get("action") == finding_route.FILE and major(f):
            out.append(item)
    return out


def unrelated_low_items(triage: Doc, by_id: Dict[str, Doc]) -> List[Doc]:
    """The deferred items routed to file that are not major (medium or low) and not a plan non-goal: these go on the
    low tracker (#1118)."""
    out = []
    for item in triage["deferred"]:
        f = by_id.get(str(item.get("finding_id")))
        if f is None or item.get("kind") == "non_goal":
            continue
        if (item.get("route") or {}).get("action") == finding_route.FILE and not major(f):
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


def dup_refs(text: str) -> List[str]:
    """The finding ids (`r<round>-<n>`) named in a sentence of `text` that also holds a duplicate phrase
    (DUP_PHRASES), in order, each once. An id in a sentence with no such phrase is not a duplicate reference."""
    out: List[str] = []
    for sentence in _SENTENCE_RE.split(str(text or "")):
        if any(p in sentence.lower() for p in DUP_PHRASES):
            out.extend(r for r in _REF_RE.findall(sentence) if r not in out)
    return out


def replace_refs(text: str, numbers: Dict[str, int]) -> str:
    """Each `r<round>-<n>` id in `text` becomes `#N` when `numbers` has it; any other id is kept and followed by
    " (not filed)" once. Then "the #N issue" becomes "#N"."""
    def one(m: "re.Match[str]") -> str:
        ref = m.group(0)
        if ref in numbers:
            return "#%d" % numbers[ref]
        return ref if m.string.startswith(_NOT_FILED, m.end()) else ref + _NOT_FILED
    out = _REF_RE.sub(one, str(text or ""))
    return re.sub(r"\b[Tt]he (#\d+) issue\b", r"\1", out)


def filed_numbers(rounds: Iterable[Doc], cur: Doc) -> Dict[str, int]:
    """Finding id -> the issue that tracks it, for every finding this flow filed or matched (any round)."""
    out: Dict[str, int] = {}
    for rnd in list(rounds) + [cur]:
        for fid, rec in (rnd.get("filed") or {}).items():
            number = rec.get("issue") if isinstance(rec, dict) else None
            if type(number) is int:
                out[str(fid)] = number
    return out


def dup_match(fid: str, refs: Iterable[str], rounds: Iterable[Doc], cur: Doc) -> Optional[Doc]:
    """The filed card this one duplicates, as {"issue", "card"}: the first of `refs` that is filed, else a filed card
    whose own record says it duplicates `fid`; None when neither is filed."""
    rounds = list(rounds)
    numbers = filed_numbers(rounds, cur)
    for ref in refs:
        if ref != fid and ref in numbers:
            return {"issue": numbers[ref], "card": ref}
    for rnd in rounds + [cur]:
        for other, rec in sorted((rnd.get("filed") or {}).items()):
            if isinstance(rec, dict) and fid in (rec.get("dup_of") or []) and str(other) in numbers:
                return {"issue": numbers[str(other)], "card": str(other)}
    return None


def outside_ticket(item: Doc) -> bool:
    """Whether a deferred item is about something this ticket did not set out to change."""
    scope = item.get("scope")
    return scope == "beyond" or (not scope and item.get("kind") == "beyond_ticket")


def _issue_body(ctx: Ctx, item: Doc, f: Doc, key: str, why: str, numbers: Optional[Dict[str, int]] = None) -> str:
    raw = str(item.get("issue_body") or "").strip() or "%s\n\n%s" % (f.get("detail"), fix_text(f))
    if numbers is not None:
        raw = replace_refs(raw, numbers)
    where = "%s%s" % (f.get("file") or "", (":%s" % f["line"]) if f.get("line") else "")
    marker = render_marker(Marker(key=key, flow=ctx.flow.path.name, pr=_pr_number(ctx),
                                  severity=str(f.get("severity") or ""), files=tuple(named_files(item, f))))
    return "%s\n\nFound by %s while reviewing the change for #%s%s. %s\n\n%s" % (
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
            result = dict(common.file_issue(ctx, fid, title, _issue_body(ctx, item, f, key, "Filed without asking: %s." % why),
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


def file_deferral(ctx: Ctx, cur: Doc, item: Doc, f: Doc, save: Save) -> str:
    """
    File the issue for a deferral the human chose to track (#780) and return its reason line. Files nothing when an
    issue already tracks the finding (the exact match of file_followup, this flow first, then the open follow-ups) or
    when the card says it duplicates a card that is filed. Otherwise files with each finding id in the body replaced
    by its issue number and the follow-up marker appended. Records intent first and saves after each change, and
    re-checks `cur["filed"]` first, so a resume never files twice.
    """
    filed: Doc = cur.setdefault("filed", {})
    fid = str(f["id"])
    if fid not in filed:
        d = item.get("deferral") or {}
        key = finding_key(str(f.get("file") or ""), str(f.get("title") or ""))
        title = str(d.get("issue_title") or "").strip() or str(f.get("title") or "")[:80]
        refs = [r for r in dup_refs("\n".join(str(d.get(k) or "") for k in ("reason", "issue_title", "issue_body")))
                if r != fid]
        rounds = ctx.flow.data(STAGE).get("rounds") or []
        match = existing_match(f, d, filed_candidates(rounds, cur), [])
        dup = dup_match(fid, refs, rounds, cur) if match is None else None
        if match is None and dup is None:
            match = existing_match(f, d, [], open_followups(ctx))
        if match is not None or dup is not None:
            number = match if match is not None else int((dup or {})["issue"])
            filed[fid] = {"issue": number, "title": title, "key": key, "matched": True}
            if dup is not None:
                filed[fid]["duplicates"] = dup["card"]
            record.journal(ctx.flow, "Review finding %s is already tracked as #%d; not filed again." % (fid, number))
            save("filing")
        else:
            filed[fid] = {"intent": "file", "title": title, "key": key, "dup_of": refs}
            save("filing")
            body = _issue_body(ctx, d, f, key, "Filed because the human chose to track it separately.",
                               filed_numbers(rounds, cur))
            if not outside_ticket(d):
                body += "\n\nBlocked by #%s" % ctx.issue
            result = dict(common.file_issue(ctx, fid, title, body, "review finding %s" % fid))
            result.update(key=key, dup_of=refs)
            filed[fid] = result
            save("filing")
    got = filed[fid]
    if got.get("issue"):
        if not got.get("matched"):
            return "you chose to file it: filed as #%s" % got["issue"]
        same = " (it duplicates %s)" % got["duplicates"] if got.get("duplicates") else ""
        return "you chose to file it: already tracked as #%s%s" % (got["issue"], same)
    if "error" not in got:
        return "you chose to file it, but filing stopped part way, so it may or may not be filed: check before " \
               "filing it again"
    return "you chose to file it, but it could NOT be filed (%s); the draft is at %s" % (got.get("error"), got.get("draft"))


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


def track_lows(ctx: Ctx, cur: Doc, items: List[Doc], by_id: Dict[str, Doc], found: List[Candidate],
               save: Save) -> Set[str]:
    """
    Put the unrelated lows on the repo's low tracker in one edit, rewriting each one's reason, and return their ids.
    One already tracked exactly as an open follow-up issue is not added; its reason names that issue. Intent is
    recorded in `cur["low_tracker"]` before the edit and the result after it, so a resume reuses the result; the key
    check on the tracker keeps a repeated edit from adding a line twice. When the tracker cannot be updated the
    failure is journalled and the remaining items are left exactly as they were (they become cards).
    """
    done: Set[str] = set()
    lines: Dict[str, str] = {}
    rounds = ctx.flow.data(STAGE).get("rounds") or []
    for item in items:
        f = by_id[str(item["finding_id"])]
        why = str((item.get("route") or {}).get("reason") or "an unrelated low-severity finding")
        match = existing_match(f, item, filed_candidates(rounds, cur), found)
        key = finding_key(str(f.get("file") or ""), str(f.get("title") or ""))
        if match is not None:
            item["reason"] = "%s; already tracked as #%d" % (why, match)
            item["auto_filed"] = True
            done.add(str(f["id"]))
        elif key:
            title = str(item.get("issue_title") or "").strip() or str(f.get("title") or "")
            lines[str(f["id"])] = low_tracker.entry_line(key, title, str(f.get("file") or ""), f.get("line"),
                                                         ctx.flow.path.name, _pr_number(ctx))
    if not lines:
        return done
    keys = sorted({k for ln in lines.values() for k in low_tracker.keys_in(ln)})
    rec = cur.get("low_tracker") or {}
    if not (rec.get("intent") == keys and type(rec.get("number")) is int):
        cur["low_tracker"] = {"intent": keys}
        save("low-tracker")
        try:
            got = low_tracker_issue.add(ctx.provider, ctx.repo_root, list(lines.values()))
        except (ProviderError, NotImplementedError, low_tracker_issue.TrackerError, OSError) as exc:
            record.journal(ctx.flow, "Could not update the low-severity tracker (%s); its %d finding(s) are asked "
                                     "as cards instead." % (exc or type(exc).__name__, len(lines)))
            return done
        rec = {"intent": keys, "number": got.number, "present": sorted(got.present)}
        cur["low_tracker"] = rec
        save("low-tracker")
        record.journal(ctx.flow, "Added %d line(s) to the low-severity tracker #%d." % (len(got.added), got.number))
    present = set(rec.get("present") or [])
    for item in items:
        fid = str(item["finding_id"])
        if fid not in lines:
            continue
        why = str((item.get("route") or {}).get("reason") or "an unrelated low-severity finding")
        on = "already on" if low_tracker.keys_in(lines[fid]) & present else "added to"
        item["reason"] = "%s; %s the low-severity tracker #%d" % (why, on, rec["number"])
        item["on_tracker"] = True
        item.setdefault("kind", "beyond_ticket")
        done.add(fid)
    return done


def settle(ctx: Ctx, cur: Doc, triage: Doc, by_id: Dict[str, Doc], round_files: Iterable[str], save: Save) -> Set[str]:
    """Route the triage, file every auto-file item and put every unrelated low on the low tracker, rewriting each
    one's reason. Returns the ids filed, tracked (or matched, or attempted), which must not be put to the human as
    cards. Items without a scope get one first (infer_scopes)."""
    changed = pr_files(ctx, round_files)
    infer_scopes(triage, by_id, changed)
    if not any(i.get("scope") in _SCOPES for b in ("doing_it", "deferred") for i in triage[b]):
        return set()
    route_triage(triage, by_id, changed)
    items = auto_file_items(triage, by_id)
    lows = unrelated_low_items(triage, by_id)
    if not items and not lows:
        return set()
    found = open_followups(ctx)
    for item in items:
        f = by_id[str(item["finding_id"])]
        item["reason"] = file_followup(ctx, cur, item, f, found, save)
        item["auto_filed"] = True
        item.setdefault("kind", "beyond_ticket")
    return {str(i["finding_id"]) for i in items} | (track_lows(ctx, cur, lows, by_id, found, save) if lows else set())
