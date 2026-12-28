"""
Route review findings to fix-in-PR or file, and file the follow-ups without a card (#981).

The Triage Chief marks each item with `scope` (own_change, required, beyond) and `widens`. From those, the
finding's severity and the files this PR changes, `finding_route.route` decides fix versus file:

- a `doing_it` item routed to file moves to `deferred` (unless it is low: a low stays where the triage put it);
- a `deferred` item routed to fix moves to `doing_it`;
- a deferred item routed to file that is major (high or critical severity, an unknown severity, or
  security-flagged) and not a plan non-goal is filed as a follow-up issue at once, with a follow-up marker, and is
  never put to the human as a card. Before filing, it is matched exactly against what this flow already filed (any
  round) and the open issues that carry a marker, then by the same title among every open issue, then, for titles
  that are only close (#1117), by one haiku call (`dup_judge`, #1210, #1290: doubt means not the same); a match files nothing new, but raises the matched issue's recurrence counter (recurrence.py, #1210) unless this flow
  filed it. A high or
  critical one raises a `followup_alert` event shown at the top of the inbox and the merge gate. A security finding
  is filed only when the repository is private; otherwise it is held for a card (`private_security`), since an issue
  would publish an unfixed vulnerability;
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
import dataclasses
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from scripts.flow3 import (entries, finding_route, gitops, low_tracker, low_tracker_issue, north_star, profile, prompts,
                           human_steps, questions, record, recurrence, schemas, signoff, stakes)
from scripts.flow3.context import Ctx
from scripts.flow3.followup_match import (BORDERLINE_LIMIT, Candidate, Marker, borderline, exact_match, finding_key,
                                          likely_match, likely_score, normal_title, render_marker)
from scripts.flow3.provider import OpenItem, ProviderError
from scripts.flow3.steps import common
from scripts.flow3.types import CallSpec, FlowStop

if TYPE_CHECKING:
    from scripts.flow3 import followups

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


def _raw_entries(item: Doc, f: Doc) -> List[str]:
    """The triage item's file entries as written (stripped, non-empty), else the finding's own file (stripped)."""
    raws = [str(x).strip() for x in item.get("files") or [] if str(x).strip()]
    return raws or [str(f.get("file") or "").strip()]


def raw_files(item: Doc, f: Doc) -> List[str]:
    """The files stored for the fixer (triage doing_it[].files): the entries exactly as written, never split, so
    fix.scan resolves each one literal-first (entries.resolve_all) and reports what does not resolve. Falls back to
    the finding's own file."""
    return [r for r in _raw_entries(item, f) if r]


def named_files(item: Doc, f: Doc, changed_files: Iterable[str] = ()) -> List[str]:
    """The files the triage item names, else the finding's own file, for routing only (never stored as the fixer's
    list: see raw_files). An entry is kept whole only when it is one of `changed_files`, since a tracked name may
    contain ' (' or a comma; every other entry, including the finding's own file used as the fallback, is split
    (split_entry) so a combined or annotated entry routes by its paths, and an entry that splits to nothing is kept as
    written. The pieces keep their order and duplicates are dropped."""
    whole = {str(c).strip() for c in changed_files}
    out: List[str] = []
    for raw in _raw_entries(item, f):
        pieces = [raw] if raw in whole else (entries.split_entry(raw) or [raw])
        for piece in pieces:
            if piece and piece not in out:
                out.append(piece)
    return out


def signals(item: Doc, finding: Doc, changed_files: Iterable[str]) -> Optional[finding_route.Signals]:
    """The routing signals for one triage item, or None when the item carries no usable `scope`."""
    scope = item.get("scope")
    if scope not in _SCOPES:
        return None
    changed = list(changed_files)
    return finding_route.Signals(
        severity=str(finding.get("severity") or "") or None,
        own_change=scope == "own_change",
        required=scope == "required",
        outside_files=finding_route.outside_files(named_files(item, finding, changed), changed),
        widens=item.get("widens") is True,
        beyond=scope == "beyond",
    )


def major(f: Doc) -> bool:
    """A finding that gets its own follow-up issue when filed: high or critical severity, an unknown severity, or
    security-flagged. Anything else filed goes on the low-severity tracker (#1118)."""
    sev = str(f.get("severity") or "").strip().lower()
    known = finding_route.is_low(sev) or sev == "medium"
    return finding_route.is_high(sev) or not known or stakes.is_security(f)


def infer_scopes(triage: Doc, by_id: Dict[str, Doc], changed_files: Iterable[str], base_known: bool = True) -> None:
    """Give each deferred item without a usable `scope` one (#1118): `beyond` when every file it names is outside
    `changed_files`, else `own_change`; marked `scope_inferred`. With no merge base (`base_known` False) the PR's
    files are not known, so inference fails closed: every such item is `own_change` (fixed here), never `beyond`
    (#1117, F8). Plan non-goals and items that name no file are left alone, and so is doing_it: a scope-less fix the
    Triage Chief chose is still just fixed."""
    changed = {finding_route.norm_path(c) for c in changed_files if c and c.strip()}
    for item in triage["deferred"]:
        f = by_id.get(str(item.get("finding_id")))
        if f is None or item.get("scope") in _SCOPES or item.get("kind") == "non_goal":
            continue
        files = [finding_route.norm_path(x) for x in named_files(item, f, changed) if x.strip()]
        if not files:
            continue
        item["scope"] = "own_change" if not base_known or any(x in changed for x in files) else "beyond"
        item["scope_inferred"] = True


def _route_record(item: Doc, finding: Doc, changed_files: Iterable[str]) -> Optional[Doc]:
    s = signals(item, finding, changed_files)
    if s is None:
        return None
    r = finding_route.route(s)
    return {"action": r.action, "reason": finding_route.reason_line(r)}


def _carry(item: Doc) -> Doc:
    return {k: item[k] for k in ("scope", "scope_inferred", "widens", "files", "issue_title", "issue_body") if k in item}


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
            triage["doing_it"].append({"finding_id": str(f["id"]), "fix": fix_text(f), "files": raw_files(item, f),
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


def _filed_records(rounds: Iterable[Doc], cur: Doc) -> List[Doc]:
    """Every filed record that holds an issue number, in round order (finished rounds, then this one)."""
    out: List[Doc] = []
    for rnd in list(rounds) + [cur]:
        for rec in (rnd.get("filed") or {}).values():
            if isinstance(rec, dict) and type(rec.get("issue")) is int:
                out.append(rec)
    return out


def _is_guessed(rec: Doc) -> bool:
    """A record matched by title (`likely`) or one that says it duplicates another finding."""
    return rec.get("matched") == "likely" or bool(rec.get("duplicates"))


def _record_of(fid: str, rounds: Iterable[Doc], cur: Doc) -> Optional[Doc]:
    """The filed record of finding `fid` that holds an issue, the last one in round order (as filed_numbers)."""
    out: Optional[Doc] = None
    for rnd in list(rounds) + [cur]:
        rec = (rnd.get("filed") or {}).get(fid)
        if isinstance(rec, dict) and type(rec.get("issue")) is int:
            out = rec
    return out


def _candidate(rec: Doc) -> Candidate:
    """One filed record as a candidate: matched by its stored key when it has one, else by its title."""
    key = str(rec.get("key") or "")
    return Candidate(number=rec["issue"], title=str(rec.get("title") or ""), body=_marker_body(key) if key else "")


def filed_candidates(rounds: Iterable[Doc], cur: Doc, guessed: Optional[bool] = None) -> List[Candidate]:
    """Every issue this flow filed or matched in a finished round or this one. A record that stored its finding key
    is matched by key; one without (a deferral the human chose to file) by its title. A record is guessed when it was
    matched by title (`likely`) or says it duplicates another finding. `guessed` None keeps every record, False
    leaves the guessed ones out, True keeps only them. A match made by title or through a duplicate keeps that kind
    when it is found again."""
    return [_candidate(rec) for rec in _filed_records(rounds, cur) if guessed is None or _is_guessed(rec) == guessed]


def _guessed_record(file: str, title: str, guess: int, rounds: Iterable[Doc], cur: Doc) -> Doc:
    """The guessed record that matched this finding and points at issue `guess`: one whose own candidate matches the
    finding (not another finding that shares the issue), a keyed record before a keyless title match, the last."""
    mine = [r for r in _filed_records(rounds, cur)
            if _is_guessed(r) and r["issue"] == guess and exact_match(file, title, [_candidate(r)]) == guess]
    keyed = [r for r in mine if r.get("key")]
    return (keyed or mine)[-1]


def existing_match(finding: Doc, item: Doc, filed_this_flow: Iterable[Candidate],
                   open_followups: Iterable[Candidate]) -> Optional[int]:
    """The issue that already tracks this finding, by exact match only (followup_match.exact_match), or None."""
    del item  # the exact match reads only the finding's file and title
    return exact_match(str(finding.get("file") or ""), str(finding.get("title") or ""),
                       list(filed_this_flow) + list(open_followups))


def own_filings(rounds: Iterable[Doc], cur: Doc) -> Set[int]:
    """The issue numbers this flow filed itself (not matched) in any round: a likely match never points at them,
    since the exact match against this flow's own filings already ran."""
    out: Set[int] = set()
    for rnd in list(rounds) + [cur]:
        for rec in (rnd.get("filed") or {}).values():
            if isinstance(rec, dict) and type(rec.get("issue")) is int and not rec.get("matched"):
                out.add(rec["issue"])
    return out


def likely_existing(finding: Doc, issues: Iterable[OpenItem], exclude: Iterable[int]) -> Optional[Tuple[int, float]]:
    """(number, score) of the open issue whose title likely names this finding (followup_match.likely_match), leaving
    out `exclude`; None when no title scores high enough. Read-only: nothing is written to the matched issue."""
    skip = set(exclude)
    pool = [i for i in issues if i.number not in skip]
    file, title = str(finding.get("file") or ""), str(finding.get("title") or "")
    number = likely_match(file, title, pool)
    if number is None:
        return None
    return number, likely_score(file, title, next(i for i in pool if i.number == number))


def near_titles(finding: Doc, issues: Iterable[OpenItem], exclude: Iterable[int]) -> List[Tuple[int, float]]:
    """(number, score) of the open issues whose title is close to the finding's, best first, at most BORDERLINE_LIMIT.
    A close title is only a reason to ask the judge, however high it scores (#1290)."""
    issues, skip = list(issues), set(exclude)
    out: List[Tuple[int, float]] = []
    hit = likely_existing(finding, issues, skip)
    while hit is not None and len(out) < BORDERLINE_LIMIT:
        out.append(hit)
        skip.add(hit[0])
        hit = likely_existing(finding, issues, skip)
    rest = borderline(str(finding.get("file") or ""), str(finding.get("title") or ""),
                      [i for i in issues if i.number not in skip])
    return (out + rest)[:BORDERLINE_LIMIT]


def judge_borderline(ctx: Ctx, finding: Doc, issues: Iterable[OpenItem], exclude: Iterable[int]) -> Optional[Tuple[int, float]]:
    """
    (number, score) when a haiku call says one of the open issues with a close title (near_titles) is the same
    problem as the finding, else None (#1210). No call when no title is close. Only a
    number that was offered counts; a failed call is journalled and means no match, never a stopped flow.
    """
    skip = set(exclude)
    pool = [i for i in issues if i.number not in skip]
    file, title = str(finding.get("file") or ""), str(finding.get("title") or "")
    near = near_titles(finding, pool, ())
    if not near:
        return None
    names = {i.number: i.title for i in pool}
    view = {"title": title, "file": file, "detail": str(finding.get("detail") or "")[:1500]}
    prompt = prompts.render("dup_judge", finding=json.dumps(view, indent=2, sort_keys=True),
                            issues=json.dumps([{"number": n, "title": names[n]} for n, _ in near], indent=2))
    spec = CallSpec(role="dup_judge", prompt=prompt, schema=schemas.DUP_JUDGE, cwd=ctx.worktree, tools=(),
                    label="dup-%s" % finding.get("id"))
    try:
        out = questions.model_call(ctx, spec).output or {}
    except Exception as exc:  # noqa: BLE001 - any failure means no match, never a stopped flow
        why = exc.reason if isinstance(exc, FlowStop) else "%s: %s" % (type(exc).__name__, exc)
        record.journal(ctx.flow, "Could not check review finding %s against close issue titles (%s); filed as new."
                       % (finding.get("id"), why))
        return None
    picked = out.get("issue")
    scores = dict(near)
    return (picked, scores[picked]) if type(picked) is int and picked in scores else None


def likely_or_judged(ctx: Ctx, finding: Doc, issues: Iterable[OpenItem],
                     exclude: Iterable[int]) -> Optional[Tuple[int, float]]:
    """The open issue with exactly the finding's title, else the one the judge calls the same problem."""
    skip = set(exclude)
    pool = [i for i in issues if i.number not in skip]
    want = normal_title(str(finding.get("title") or ""))
    same = [i.number for i in pool if want and normal_title(i.title) == want]
    return (min(same), 1.0) if same else judge_borderline(ctx, finding, pool, ())


def search(ctx: Ctx, finding: Doc, rounds: Iterable[Doc], cur: Doc, found: Optional[Iterable[Candidate]] = None,
           issues: Optional[Iterable[OpenItem]] = None, fid: str = "", refs: Iterable[str] = ()) -> "followups.Match":
    """
    The issue that already tracks a finding (#1290), in this order: exactly, among this flow's filings that were not
    matched by title or through a duplicate, then exactly among the open follow-ups (`found`, read when None); both
    keep an exact match ahead of everything else. Then exactly among the guessed filings (matched by title or
    through a duplicate): a `likely` record gives a title match with its score, any other gives a duplicate. Then the
    card it says it duplicates (`refs`, through dup_match): a `likely` record gives a title match, else a duplicate.
    Last, an open issue with the same title or one the judge calls the same problem (`issues` read when None). An
    open follow-up whose marker names another finding is never matched on its title alone. A match made by title or
    through a duplicate keeps that kind when it is found again.
    """
    from scripts.flow3 import followups  # lazy: followups counts a recurrence through this module
    rounds = list(rounds)
    file, title = str(finding.get("file") or ""), str(finding.get("title") or "")
    number = exact_match(file, title, filed_candidates(rounds, cur, guessed=False))
    if number is not None:
        return followups.Match(number, "exact")
    found = open_followups(ctx) if found is None else list(found)
    number = exact_match(file, title, found)
    if number is not None:
        return followups.Match(number, "exact")
    guess = exact_match(file, title, filed_candidates(rounds, cur, guessed=True))
    if guess is not None:
        rec = _guessed_record(file, title, guess, rounds, cur)
        if rec.get("matched") == "likely":
            return followups.Match(guess, "likely", float(rec.get("score") or 0.0),
                                   duplicates=str(rec.get("duplicates") or ""))
        return followups.Match(guess, "dup", duplicates=str(rec.get("duplicates") or ""))
    dup = dup_match(fid, refs, rounds, cur) if fid else None
    if dup is not None:
        named = _record_of(str(dup["card"]), rounds, cur) or {}
        if named.get("matched") == "likely":
            return followups.Match(int(dup["issue"]), "likely", float(named.get("score") or 0.0),
                                   duplicates=str(dup["card"]))
        return followups.Match(int(dup["issue"]), "dup", duplicates=str(dup["card"]))
    own = own_filings(rounds, cur)
    pool = [i for i in (open_issues(ctx) if issues is None else issues) if i.number not in own]
    hit = likely_or_judged(ctx, finding, pool, {c.number for c in found
                                                if normal_title(c.title) == normal_title(title)})
    near = near_titles(finding, pool, {hit[0]} if hit else ())
    names = {i.number: i.title for i in pool}
    alikes = tuple((n, names[n]) for n, _ in near)
    return followups.Match(hit[0], "likely", hit[1], look_alikes=alikes) if hit else followups.Match(look_alikes=alikes)


def _tracked_as(got: Doc) -> str:
    if got.get("matched") == "likely":
        return "likely already tracked as #%s (title match), not filed" % got["issue"]
    return "%s #%s" % ("already tracked as" if got.get("matched") else "filed as", got["issue"])


def _alert(ctx: Ctx, got: Doc, fid: str, f: Doc, save: Save) -> None:
    """One `followup_alert` event and an ALERT journal line for a high or critical finding that was filed, matched or
    could not be filed; once per finding (`alerted`), so a resume never repeats it."""
    sev = str(f.get("severity") or "").strip().lower()
    if not finding_route.is_high(sev) or got.get("alerted") or not (
            got.get("issue") or "error" in got or got.get("pending")):
        return
    waiting = bool(got.get("pending")) and not got.get("issue")
    how = "pending" if waiting else "failed" if not got.get("issue") else {True: "matched", "likely": "likely"}.get(got.get("matched"), "filed")
    issue = got.get("issue") if got.get("issue") else None
    title = str(got.get("title") or f.get("title") or "")
    ctx.flow.event("followup_alert", finding=fid, issue=issue, severity=sev, title=title, how=how)
    record.journal(ctx.flow, "ALERT: %s review finding %s (%s) %s." % (
        sev, fid, title, "is " + signoff.PENDING_TEXT if waiting else "could NOT be filed" if issue is None else _tracked_as(got)))
    got["alerted"] = True
    save("filing")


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


def _issue_body(ctx: Ctx, item: Doc, f: Doc, why: str, numbers: Optional[Dict[str, int]] = None) -> str:
    raw = str(item.get("issue_body") or "").strip() or "%s\n\n%s" % (f.get("detail"), fix_text(f))
    if numbers is not None:
        raw = replace_refs(raw, numbers)
    where = "%s%s" % (f.get("file") or "", (":%s" % f["line"]) if f.get("line") else "")
    return "%s\n\nFound by %s while reviewing the change for #%s%s. %s" % (
        common.sanitize_body(raw), f.get("lens"), ctx.issue, " (%s)" % where if where else "", why)


def make_finding(ctx: Ctx, cur: Doc, item: Doc, f: Doc, why: str, found: Optional[Iterable[Candidate]] = None,
                 issues: Optional[Iterable[OpenItem]] = None, refs: Iterable[str] = (),
                 numbers: Optional[Dict[str, int]] = None) -> "followups.Finding":
    """A review finding ready for followups.file_and_queue. `item` holds its issue title and body, `why` says who
    decided to file it."""
    from scripts.flow3 import followups  # lazy: followups counts a recurrence through this module
    fid = str(f["id"])
    title = str(item.get("issue_title") or "").strip() or str(f.get("title") or "")[:80]
    key = finding_key(str(f.get("file") or ""), str(f.get("title") or "")) or finding_key(str(f.get("file") or ""), fid)
    rounds = ctx.flow.data(STAGE).get("rounds") or []
    refs = list(refs)
    marker = render_marker(Marker(key=key, flow=ctx.flow.path.name, pr=_pr_number(ctx),
                                  severity=str(f.get("severity") or ""), files=tuple(named_files(item, f))))
    return followups.Finding(
        fid=fid, key=key, title=title, body=_issue_body(ctx, item, f, why, numbers), marker=marker,
        what="review finding %s" % fid, own=frozenset(own_filings(rounds, cur)),
        find=lambda: search(ctx, f, rounds, cur, found, issues, fid, refs))


def note_recurrence(ctx: Ctx, rec: Doc, own: Set[int], fid: str, save: Optional[Save] = None) -> None:
    """
    Raise the recurrence counter (scripts/flow3/recurrence.py) of the open issue a finding matched, once per record
    (`rec["seen"]`), unless this flow filed that issue itself. Reaching RECURRENCE_ALERT raises one
    `recurrence_alert` event and an ALERT journal line. A failure is journalled and never stops the flow.
    """
    number = rec.get("issue")
    if type(number) is not int or not rec.get("matched") or number in own or "seen" in rec:
        return
    try:
        got = recurrence.bump(ctx.provider, ctx.repo_root, number, ctx.flow.path.name, _pr_number(ctx))
    except (ProviderError, NotImplementedError, recurrence.RecurrenceError, OSError) as exc:
        record.journal(ctx.flow, "Could not count review finding %s on #%d (%s)." % (fid, number, exc or type(exc).__name__))
        return
    rec["seen"] = got.count
    if got.changed:
        record.journal(ctx.flow, "Review finding %s is raised again: #%d now says it came up %d times."
                       % (fid, number, got.count))
    if got.count >= recurrence.RECURRENCE_ALERT and got.changed:
        ctx.flow.event("recurrence_alert", finding=fid, issue=number, count=got.count)
        record.journal(ctx.flow, "ALERT: #%d has now come up %d times; it needs a look." % (number, got.count))
    if save is not None:
        save("recurrence")


def file_followup(ctx: Ctx, cur: Doc, item: Doc, f: Doc, open_followups: List[Candidate], save: Save,
                  issues: Iterable[OpenItem] = ()) -> str:
    """
    File (or match) the follow-up issue for one auto-filed finding and return its reason line. The exact match runs
    first, then a likely title match against every open issue in `issues` (#1117); either files nothing. Records
    intent before filing and saves after each change, and re-checks `cur["filed"]` first, so a resume never files
    twice. A high or critical finding raises one `followup_alert` (_alert). While `questions.file_signoff` is on
    nothing is filed here: the finding goes on the sign-off list (#1290).
    """
    from scripts.flow3 import followups
    filed: Doc = cur.setdefault("filed", {})
    fid = str(f["id"])
    why = str((item.get("route") or {}).get("reason") or "filed as a follow-up")
    got = filed.setdefault(fid, {})
    waits = ""
    if got.get("pending") or (signoff.enabled(ctx.cfg) and not got.get("issue") and "error" not in got):
        finding = make_finding(ctx, cur, item, f, "Filed with the human's yes: %s." % why, open_followups, issues)
        waits = signoff.add(ctx, got, finding, lambda: save("filing"), source="review",
                            own_change=not outside_ticket(item), severity=str(f.get("severity") or ""),
                            files=named_files(item, f), why=why)
    elif not got.get("issue") and "error" not in got:
        finding = make_finding(ctx, cur, item, f, "Filed without asking: %s." % why, open_followups, issues)
        followups.file_and_queue(ctx, got, finding, "later", lambda: save("filing"))
    note_recurrence(ctx, got, own_filings(ctx.flow.data(STAGE).get("rounds") or [], cur), fid, save)
    _alert(ctx, got, fid, f, save)
    if got.get("issue"):
        near = followups.look_alike_words(got.get("look_alikes"))
        return "%s; %s%s" % (why, _tracked_as(got), "; close titles, not the same problem: %s" % near if near else "")
    if waits:
        return "%s; %s" % (why, waits)
    return "%s; it could NOT be filed (%s); the draft is at %s" % (why, got.get("error"), got.get("draft"))


def file_deferral(ctx: Ctx, cur: Doc, item: Doc, f: Doc, save: Save,
                  timing: common.Timing = "later", human: bool = True) -> "followups.Outcome":
    """
    File (or match) the issue for a deferral the human chose to track (#780) and queue it by `timing` (#1290), through
    followups.file_and_queue: a resume finishes what is left and files nothing twice. Each finding id in the body is
    replaced by its issue number. An answer that is not the human's own (`human` off) files nothing while
    `questions.file_signoff` is on: it goes on the sign-off list with its timing as the recommendation.
    """
    from scripts.flow3 import followups
    filed: Doc = cur.setdefault("filed", {})
    fid = str(f["id"])
    d = item.get("deferral") or {}
    refs = [r for r in dup_refs("\n".join(str(d.get(k) or "") for k in ("reason", "issue_title", "issue_body")))
            if r != fid]
    rounds = ctx.flow.data(STAGE).get("rounds") or []
    got = filed.setdefault(fid, {})
    got["dup_of"] = refs
    finding = make_finding(ctx, cur, d, f, "Filed because the human chose to track it separately.", refs=refs,
                           numbers=filed_numbers(rounds, cur))
    if not human and signoff.enabled(ctx.cfg) and not got.get("issue"):
        words = signoff.add(ctx, got, finding, lambda: save("filing"), source="settled", recommended=timing,
                            own_change=not outside_ticket(d), severity=str(f.get("severity") or ""),
                            files=named_files(d, f), why=str(d.get("reason") or ""), refs=refs)
        return followups.Outcome(True, got.get("issue"), "settled without asking you: %s" % words)
    out = followups.file_and_queue(ctx, got, finding, timing, lambda: save("filing"))
    if not human:
        return dataclasses.replace(out, line="settled without asking you: %s" % out.line)
    signoff.close_as(ctx.flow, finding.key, out.issue, cur, got)
    return dataclasses.replace(out, line="you chose to file it: %s" % out.line)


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


def merge_base_known(ctx: Ctx) -> bool:
    """Whether the merge base with the default branch can be read, so pr_files covers the whole PR."""
    try:
        return bool(north_star.merge_base(ctx))
    except (gitops.GitError, OSError):
        return False


def open_followups(ctx: Ctx) -> List[Candidate]:
    """Open follow-up issues to match against; none when the provider cannot list them (journalled, never fatal)."""
    try:
        return list(ctx.provider.list_followups(FOLLOWUP_LIMIT))
    except (ProviderError, NotImplementedError) as exc:
        record.journal(ctx.flow, "Could not list open follow-up issues (%s); only this flow's own filings are "
                                 "checked for duplicates." % (exc or type(exc).__name__))
        return []


def open_issues(ctx: Ctx) -> List[OpenItem]:
    """Every open issue (titles only) for the likely-duplicate search; none when the provider cannot list them
    (journalled, never fatal)."""
    try:
        return [i for i in ctx.provider.list_open(FOLLOWUP_LIMIT) if i.kind == "issue"]
    except (ProviderError, NotImplementedError) as exc:
        record.journal(ctx.flow, "Could not list open issues (%s); only exact follow-up matches are checked."
                       % (exc or type(exc).__name__))
        return []


def repo_visibility(ctx: Ctx) -> str:
    """The repository's visibility state from profile.remote_visibility: private, public, unknown or none; unknown
    when it cannot be read."""
    try:
        return profile.remote_visibility(Path(ctx.repo_root))[0]
    except Exception:  # noqa: BLE001 - any failure fails closed: the finding is not published
        return "unknown"


def hold_private_security(ctx: Ctx, cur: Doc, items: List[Doc], by_id: Dict[str, Doc], save: Save) -> List[Doc]:
    """
    The auto-file items that may be filed. A security finding (stakes.is_security) is filed only when the repository
    is private: on a public, unknown or remote-less repository an issue would publish an unfixed vulnerability, so
    the item is marked `private_security` (with its `visibility`), journalled, and left in `deferred` for a card.
    The visibility is read once per round and kept in `cur["visibility"]`.
    """
    out = []
    for item in items:
        fid = str(item["finding_id"])
        if not stakes.is_security(by_id[fid]) or fid in (cur.get("filed") or {}):
            out.append(item)
            continue
        if "visibility" not in cur:
            cur["visibility"] = repo_visibility(ctx)
            save("visibility")
        state = str(cur["visibility"])
        if state == "private":
            out.append(item)
            continue
        item["private_security"] = True
        item["visibility"] = state
        record.journal(ctx.flow, "Review finding %s is a security finding and the repository is %s; it is not filed "
                                 "as an issue but asked as a card." % (fid, state))
    return out


def _low_seen(ctx: Ctx, item: Doc, number: int, own: Set[int], fid: str) -> None:
    """Count a low finding on the open issue it matched (note_recurrence); the count rides on the item."""
    rec: Doc = {"issue": number, "matched": True, **({"seen": item["seen"]} if "seen" in item else {})}
    note_recurrence(ctx, rec, own, fid)
    if "seen" in rec:
        item["seen"] = rec["seen"]


def track_lows(ctx: Ctx, cur: Doc, items: List[Doc], by_id: Dict[str, Doc], found: List[Candidate],
               save: Save, issues: Iterable[OpenItem] = ()) -> Set[str]:
    """
    Put the unrelated lows on the repo's low tracker in one edit, rewriting each one's reason, and return their ids.
    One already tracked exactly as an open follow-up issue, or likely tracked by an open issue's title (`issues`,
    #1117), is not added; its reason names that issue. Intent is
    recorded in `cur["low_tracker"]` before the edit and the result after it, so a resume reuses the result; the key
    check on the tracker keeps a repeated edit from adding a line twice. When the tracker cannot be updated the
    failure is journalled and the remaining items are left exactly as they were (they become cards).
    """
    done: Set[str] = set()
    lines: Dict[str, str] = {}
    rounds = ctx.flow.data(STAGE).get("rounds") or []
    own = own_filings(rounds, cur)
    issues = list(issues)
    for item in items:
        f = by_id[str(item["finding_id"])]
        why = str((item.get("route") or {}).get("reason") or "an unrelated low-severity finding")
        match = existing_match(f, item, filed_candidates(rounds, cur), found)
        hit = likely_or_judged(ctx, f, issues, own_filings(rounds, cur)) if match is None else None
        key = finding_key(str(f.get("file") or ""), str(f.get("title") or ""))
        if match is not None:
            item["reason"] = "%s; already tracked as #%d" % (why, match)
            _low_seen(ctx, item, match, own, str(f["id"]))
            item["auto_filed"] = True
            done.add(str(f["id"]))
        elif hit is not None:
            item["reason"] = "%s; likely already tracked as #%d (title match), not added" % (why, hit[0])
            item["likely_issue"] = {"issue": hit[0], "score": hit[1]}
            _low_seen(ctx, item, hit[0], own, str(f["id"]))
            item["auto_filed"] = True
            done.add(str(f["id"]))
        elif key:
            title = str(item.get("issue_title") or "").strip() or str(f.get("title") or "")
            lines[str(f["id"])] = low_tracker.entry_line(key, title, str(f.get("file") or ""), f.get("line"),
                                                         ctx.flow.path.name, _pr_number(ctx))
    # A pasted human-step result never goes into an issue: such a line is left out and asked as a card instead.
    held: List[str] = []
    for fid, line in lines.items():
        try:
            if human_steps.private_hits(ctx.flow, line):
                held.append(fid)
        except human_steps.StepError:
            held.append(fid)  # the results cannot be read, so the line cannot be checked
    if held:
        for fid in held:
            del lines[fid]
        for item in items:
            if str(item["finding_id"]) in held:
                item["no_low_stakes"] = True
        record.journal(ctx.flow, "Could not add %d finding(s) to the low-severity tracker: the line may hold a pasted "
                                 "human-step result. Asked as cards instead." % len(held))
    if not lines:
        return done
    keys = sorted({k for ln in lines.values() for k in low_tracker.keys_in(ln)})
    rec = cur.get("low_tracker") or {}
    waiting = rec.get("intent") == keys and bool(rec.get("pending"))
    if not waiting and not (rec.get("intent") == keys and type(rec.get("number")) is int):
        cur["low_tracker"] = {"intent": keys}
        save("low-tracker")
        try:
            got = low_tracker_issue.add(ctx.provider, ctx.repo_root, list(lines.values()),
                                        create=not signoff.enabled(ctx.cfg))
        except low_tracker_issue.TrackerMissing:
            waiting = True  # creating it needs a yes (#1290)
        except (ProviderError, NotImplementedError, low_tracker_issue.TrackerError, OSError) as exc:
            record.journal(ctx.flow, "Could not update the low-severity tracker (%s); its %d finding(s) are asked "
                                     "as cards instead." % (exc or type(exc).__name__, len(lines)))
            for item in items:  # #1118 F16: a card built because the tracker failed is never settled on stakes
                if str(item["finding_id"]) in lines:
                    item["no_low_stakes"] = True
            return done
        if waiting:
            rec = {"intent": keys, "pending": signoff.add_lows(ctx, lines)}
            cur["low_tracker"] = rec
            save("low-tracker")
        else:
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
        if waiting:
            item["reason"] = "%s; %s (%s)" % (why, signoff.PENDING_TEXT, rec["pending"])
            item["auto_filed"] = True
            item.setdefault("kind", "beyond_ticket")
            done.add(fid)
            continue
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
    known = merge_base_known(ctx)
    if not known and any(i.get("scope") not in _SCOPES and i.get("kind") != "non_goal" for i in triage["deferred"]):
        record.journal(ctx.flow, "The merge base is missing, so the files this PR changes are not known; every "
                                 "deferred finding without a scope is fixed in this PR, none filed as beyond it.")
    infer_scopes(triage, by_id, changed, known)
    if not any(i.get("scope") in _SCOPES for b in ("doing_it", "deferred") for i in triage[b]):
        return set()
    route_triage(triage, by_id, changed)
    items = hold_private_security(ctx, cur, auto_file_items(triage, by_id), by_id, save)
    lows = unrelated_low_items(triage, by_id)
    if not items and not lows:
        return set()
    found = open_followups(ctx)
    issues = open_issues(ctx)
    for item in items:
        f = by_id[str(item["finding_id"])]
        item["reason"] = file_followup(ctx, cur, item, f, found, save, issues)
        item["auto_filed"] = True
        item.setdefault("kind", "beyond_ticket")
    return {str(i["finding_id"]) for i in items} | (
        track_lows(ctx, cur, lows, by_id, found, save, issues) if lows else set())
