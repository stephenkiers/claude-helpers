"""
The sign-off list (#1290): the issues flow3 would like to file but nobody has said yes to yet.

With `questions.file_signoff` on (the default) flow3 files, starts and queues nothing without a yes. Whatever it used
to file by itself (a recommendation nobody was asked about, or an answer a person did not give) goes on this list
instead, in the flow's state under the data key `signoff`. The person answers the whole list once: at the merge
decision (`flow3 merge --merge --followup f1=later ...`), or, for a flow that ends early, with `flow3 signoff`.

This module is the only writer of the list. Each item goes pending -> filing -> done, or to declined, failed (counts
as unanswered; it can be tried again or left) or dropped (its finding was fixed after all). A choice is saved before
anything is filed, so a stop part way is finished on the next run without filing twice. That holds while the issue
already created is among the newest followups.RECENT_LIMIT (200) issues, which is as far back as it is looked for.

The reading half imports nothing heavy, so the inbox and Tower can use it; the filing half imports lazily.
"""
from dataclasses import dataclass
from typing import (Any, Callable, Dict, FrozenSet, Iterable, List, Literal, Mapping, Optional, Sequence, Set, Tuple,
                    get_args)

from scripts.flow3 import finding_route, record
from scripts.flow3.types import FlowStop

__all__ = ["CHOICES", "KEY", "PENDING_TEXT", "Applied", "add", "add_lows", "apply", "choices_for", "close_as",
           "command_hint", "drop_fixed",
           "enabled", "items", "open_in", "open_items", "parse_choices", "public_rows", "refresh", "save_choices", "status_text",
           "summary_lines", "unanswered"]

Doc = Dict[str, Any]
KEY = "signoff"
Choice = Literal["now", "blocked", "later", "leave"]
Status = Literal["pending", "filing", "done", "declined", "failed", "dropped"]
CHOICES: Tuple[Choice, ...] = get_args(Choice)
PENDING_TEXT = "waiting for your yes, not filed yet"
LOW_TRACKER = "low_tracker"
# Statuses that still need something: an answer (pending, failed) or the rest of a filing that was cut short.
_OPEN: Tuple[Status, ...] = ("pending", "failed", "filing")


# -- reading ----------------------------------------------------------------------------------

def enabled(cfg: Any) -> bool:
    """Whether flow3 must have a yes before it files anything by itself (`questions.file_signoff`)."""
    return bool(getattr(cfg, "questions_file_signoff", True))


def items(flow: Any) -> List[Doc]:
    """Every item ever listed for this flow, in order."""
    return _rows(flow.data(KEY))


def _rows(data: Any) -> List[Doc]:
    raw = data.get("items") if isinstance(data, dict) else None
    return [dict(i) for i in raw if isinstance(i, dict) and i.get("id")] if isinstance(raw, list) else []


def open_items(flow: Any) -> List[Doc]:
    """The items a merge has to wait for: unanswered ones, and ones whose filing was cut short."""
    return [i for i in items(flow) if i.get("status") in _OPEN]


def open_in(doc: Mapping[str, Any]) -> List[Doc]:
    """open_items of a flow's state.json already read as `doc`."""
    data = doc.get("data")
    return [i for i in _rows(data.get(KEY) if isinstance(data, dict) else None) if i.get("status") in _OPEN]


def unanswered(flow: Any) -> List[Doc]:
    """The items that need a choice."""
    return [i for i in items(flow) if i.get("status") in ("pending", "failed")]


def _split_stop(flow: Any) -> bool:
    stop = getattr(flow.flow_state(), "stop", None)
    return getattr(stop, "cls", None) == "split"


def choices_for(item: Mapping[str, Any], issue: int = 0, split: bool = False) -> List[Tuple[Choice, str]]:
    """The choices an item allows, as (id, what it does). A finding in this ticket's own change cannot start now: that
    code is not on the default branch yet. Low-severity lines are kept in one tracker issue or left."""
    if item.get("source") == LOW_TRACKER:
        return [("later", "create the low-severity tracker issue with these lines"), ("leave", "do not file it")]
    from scripts.flow3 import deps  # lazy: deps is only needed for the wording
    if split:
        me = "#%d" % issue if issue else "this ticket"
        waits = ("until %s is closed with a merged PR linked (closing it without one is not enough unless "
                 "`deps.strict_closed: false`)" % me)
    elif issue:
        waits = deps.release_phrase(issue)
    else:
        waits = ("until this ticket's work is merged (closing it unmerged is not enough unless "
                 "`deps.strict_closed: false`)")
    out: List[Tuple[Choice, str]] = [("now", "file it and queue it to start now"),
           ("blocked", "file it; it waits %s" % waits),
           ("later", "file it and start nothing"),
           ("leave", "do not file it")]
    return out[1:] if item.get("own_change") else out


def _allowed(item: Mapping[str, Any]) -> List[str]:
    return [c for c, _ in choices_for(item)]


def _how(matched: Any) -> str:
    """How a settled item is alerted: a title match is "likely", an exact match "matched", anything else "filed"."""
    return "likely" if matched == "likely" else "matched" if matched else "filed"


def _tracked_text(issue: Any, matched: Any, duplicates: Any) -> str:
    """What a listed item's match says. An exact match is "already tracked as #N"; a title match or a duplicate is
    named as such, and the person is asked to check it first."""
    if matched != "likely" and not duplicates:
        return "already tracked as #%s" % issue
    words = ("likely already tracked as #%s (title match)" if matched == "likely"
             else "already tracked as #%s") % issue
    if duplicates:
        words += " (it duplicates %s)" % duplicates
    return words + "; check that it is the same problem before choosing now or blocked"


def status_text(item: Mapping[str, Any]) -> str:
    """What has happened to an item, in a few words."""
    status = item.get("status")
    if status == "done":
        from scripts.flow3.followups import NOT_QUEUED  # lazy: followups imports this module
        if item.get("matched") == "likely":
            words = "likely already tracked as #%s (title match)" % item.get("issue")
        else:
            words = ("already tracked as #%s" if item.get("matched") else "filed as #%s") % item.get("issue")
        queued = item.get("queue") or {}
        if item.get("queue_error"):
            words += "; but not queued: %s" % item["queue_error"]
        elif queued.get("state") in NOT_QUEUED:
            words += "; not queued: %s" % queued.get("message")
        return words
    if status == "declined":
        return "you chose to leave it" + (" (it was filed as #%s)" % item["issue"] if item.get("issue") else "")
    if status == "dropped":
        return "fixed here, so not filed"
    return PENDING_TEXT


def public_rows(flow: Any) -> List[Doc]:
    """The open items as plain data for a screen: what each is, why, what is recommended and what may be chosen."""
    issue, split = int(flow.get("issue") or 0), _split_stop(flow)
    rows = []
    for i in open_items(flow):
        match = i.get("match") or {}
        kind = match.get("matched") or i.get("matched")
        dups = match.get("duplicates") or i.get("duplicates")
        rows.append({
            "id": i["id"], "title": str(i.get("title") or ""), "why": str(i.get("why") or ""),
            "severity": str(i.get("severity") or ""), "status": i["status"], "recommended": i.get("recommended"),
            "choices": [{"id": c, "text": t} for c, t in choices_for(i, issue, split)],
            "choice": i.get("choice"), "issue": i.get("issue") or match.get("issue"),
            "matched": ("likely" if kind == "likely" else True) if kind else None,
            "duplicates": str(dups) if dups else None,
            "look_alikes": [dict(a) for a in i.get("look_alikes") or []],
            "lines": len(i.get("tracker_lines") or []), "error": i.get("error"), "draft": i.get("draft")})
    return rows


def refresh(flow: Any, text: str) -> str:
    """`text` with each "waiting for your yes, not filed yet (f1)" brought up to date, for a screen that shows words
    saved earlier."""
    for i in items(flow):
        text = text.replace("%s (%s)" % (PENDING_TEXT, i["id"]), _words(i))
    return text


def close_as(flow: Any, key: str, issue: Optional[int], records: Optional[Doc] = None,
             filed: Optional[Doc] = None) -> None:
    """The person had the same problem filed on a card, so an item waiting for that yes is settled as that issue.
    `records` is the caller's unsaved copy of its stage data: it gets the outcome too, so saving it later keeps it.
    `filed` is the card's own filed record: its match kind (a title match stays "likely"), duplicates and queue carry
    over, so a queueing Tower refused still says so."""
    if issue is None:
        return
    for item in unanswered(flow):
        if item.get("key") == key and item.get("source") != LOW_TRACKER:
            kind: Any = "likely" if filed and filed.get("matched") == "likely" else True
            item.update(status="done", issue=issue, matched=kind)
            if filed:
                for k in ("duplicates", "queue", "queue_error"):  # an error from an earlier failed try is not this one's
                    item.pop(k, None)
                item.update({k: filed[k] for k in ("duplicates", "queue", "queue_error") if filed.get(k) is not None})
            _write_back(flow, item, records)
            _alert(flow, item, _how(kind))
            _put(flow, item)  # last: until it is saved the item is still unanswered, so a stop here is redone


def summary_lines(flow: Any) -> List[str]:
    """The open items for a terminal: a heading line per item, then its details."""
    out: List[str] = []
    for r in public_rows(flow):
        sev = " [%s]" % r["severity"] if r["severity"] else ""
        out.append("%s%s %s" % (r["id"], sev, r["title"]))
        if r["why"]:
            out.append("    why: %s" % r["why"])
        if r["issue"]:
            out.append("    " + _tracked_text(r["issue"], r["matched"], r["duplicates"]))
        if r["look_alikes"]:
            out.append("    looks similar, not judged the same: %s" % ", ".join(
                "#%s (%s)" % (a.get("issue"), a.get("title")) for a in r["look_alikes"]))
        if r["status"] == "filing":
            out.append("    you chose %s; the filing was cut short and is finished on the next run" % r["choice"])
            continue
        if r["error"]:
            out.append("    the last try failed: %s%s" % (r["error"], "; the draft is at %s" % r["draft"]
                                                         if r["draft"] else ""))
        for c in r["choices"]:
            out.append("    %s: %s%s" % (c["id"], c["text"], " (recommended)" if c["id"] == r["recommended"] else ""))
    return out


def command_hint(flow: Any, command: str) -> str:
    """`command` with one --followup flag per unanswered item, filled in with the recommendation."""
    return "%s %s" % (command, " ".join("--followup %s=%s" % (i["id"], i.get("recommended")) for i in unanswered(flow)))


def parse_choices(flow: Any, named: Sequence[str], rest: Optional[str] = None) -> Dict[str, str]:
    """
    The choices a person typed: `named` are "f1=later" strings, `rest` ("recommended" or "leave") answers every
    unanswered item not named. An item already settled is passed over, so the same command can be run again. ValueError,
    before anything happens, for an unknown id, a choice the item does not allow, or two choices for one item.
    """
    known = {str(i["id"]): i for i in items(flow)}
    seen: Dict[str, str] = {}
    out: Dict[str, str] = {}
    for raw in named:
        fid, eq, choice = str(raw).partition("=")
        fid, choice = fid.strip(), choice.strip()
        if not eq or not fid or not choice:
            raise ValueError("%r is not a follow-up choice; write it as f1=later" % raw)
        item = known.get(fid)
        if item is None:
            raise ValueError("there is no follow-up %s on this ticket's list (it has: %s)"
                             % (fid, ", ".join(known) or "nothing"))
        if choice not in _allowed(item):
            own = " (it is in this ticket's own change, which has not landed)" \
                if choice == "now" and item.get("own_change") else ""
            raise ValueError("%s cannot be %r%s; choose one of: %s" % (fid, choice, own, ", ".join(_allowed(item))))
        if seen.setdefault(fid, choice) != choice:
            raise ValueError("%s is given two choices: %s and %s" % (fid, seen[fid], choice))
        if item.get("status") == "filing" and item.get("choice") != choice:
            raise ValueError("%s is already being filed as %r; run the command without it to finish that"
                             % (fid, item.get("choice")))
        if item.get("status") in ("pending", "failed"):
            out[fid] = choice
    if rest is not None:
        if rest not in ("recommended", "leave"):
            raise ValueError("--followups takes recommended or leave, not %r" % rest)
        for item in unanswered(flow):
            out.setdefault(str(item["id"]), "leave" if rest == "leave" else str(item.get("recommended")))
    return out


# -- listing ----------------------------------------------------------------------------------

def _next_id(rows: Sequence[Mapping[str, Any]]) -> str:
    return "f%d" % (max([int(str(r["id"])[1:]) for r in rows if str(r.get("id") or "")[1:].isdigit()] or [0]) + 1)


def _edit(flow: Any, fn: Callable[[List[Doc]], None]) -> None:
    """Change the list in one atomic write."""
    def change(doc: Doc) -> None:
        fn(doc.setdefault("data", {}).setdefault(KEY, {}).setdefault("items", []))
    flow.update(change)


def _put(flow: Any, item: Doc) -> None:
    """Save one item over the stored one with its id, or add it."""
    def change(rows: List[Doc]) -> None:
        for n, row in enumerate(rows):
            if row.get("id") == item["id"]:
                rows[n] = item
                return
        rows.append(item)
    _edit(flow, change)


def _worse(a: str, b: str) -> str:
    order = ("critical", "high", "medium", "low")
    ranked = [s for s in order if s in (a.lower(), b.lower())]
    return ranked[0] if ranked else a or b


def _merge(item: Doc, finding_ids: Iterable[str], files: Iterable[str], own_change: bool, severity: str) -> None:
    """Add another finding to a listed item: one filing covers them all."""
    for name, more in (("finding_ids", finding_ids), ("files", files)):
        item[name] = list(item.get(name) or []) + [x for x in more if x not in (item.get(name) or [])]
    item["severity"] = _worse(str(item.get("severity") or ""), severity)
    if own_change and not item.get("own_change"):
        item["own_change"] = True
        if item.get("recommended") not in _allowed(item):
            item["recommended"] = "blocked"


def add(ctx: Any, rec: Doc, finding: Any, save: Callable[[], None], *, source: str, recommended: Optional[str] = None,
        own_change: bool = False, severity: str = "", files: Sequence[str] = (), why: str = "",
        finding_ids: Sequence[str] = (), refs: Iterable[str] = (), gate: bool = False) -> str:
    """
    Put `finding` (followups.Finding) on the list instead of filing it, and return the words that say so.

    `rec` is the caller's saved record for the finding (its `filed` entry) and `save` persists it: it gets `pending`,
    the item's id. Idempotent by the finding's key: the same problem again adds its finding ids to the item already
    there, and one the person declined stays declined. `refs` are finding ids the card says it duplicates.

    The search for an existing issue runs once, here. The same problem already tracked is noted on that issue without
    asking, and is listed only when starting or queueing it is proposed.
    """
    from scripts.flow3.steps import review_route  # lazy: see the module text
    ids = [str(i) for i in finding_ids] or [finding.fid]
    rows = items(ctx.flow)
    if rec.get("pending"):
        item = next((i for i in rows if i["id"] == rec["pending"]), None)
        if item is not None:
            return _words(item)
    wanted = {str(r) for r in refs}
    item = next((i for i in rows if i.get("key") == finding.key), None) or next(
        (i for i in rows if i.get("source") != LOW_TRACKER and wanted & set(i.get("finding_ids") or [])), None)
    if item is None:
        match = finding.find()
        timing = recommended or ("blocked" if own_change else "later")
        item = {"id": _next_id(rows), "key": finding.key, "source": source, "finding_ids": ids,
                "title": finding.title, "body": finding.body, "severity": severity.strip().lower(),
                "files": [str(f) for f in files], "own_change": own_change, "why": why, "recommended": timing,
                "look_alikes": [{"issue": n, "title": t} for n, t in match.look_alikes], "status": "pending"}
        if timing not in _allowed(item):
            item["recommended"] = timing = "blocked"
        if gate:
            item["gate"] = True
        if "intent" in rec or "error" in rec:
            item["intent"] = "file"  # an earlier run may have filed it: the filing looks for its marker first
        if match.issue is not None:
            found: Doc = {"issue": match.issue, "matched": "likely" if match.how == "likely" else True}
            if match.duplicates:
                found["duplicates"] = match.duplicates
            if match.how == "likely":
                found["score"] = match.score
            review_route.note_recurrence(ctx, found, set(finding.own), finding.fid)
            if timing == "later":
                for stale in ("intent", "error", "draft", "draft_error"):
                    rec.pop(stale, None)
                rec.update(found, title=finding.title, key=finding.key, look_alikes=item["look_alikes"])
                save()
                record.journal(ctx.flow, "%s is already tracked as #%d; nothing is filed." % (finding.what, match.issue))
                return "%s #%d%s" % ("likely already tracked as" if match.how == "likely" else "already tracked as",
                                     match.issue, " (title match), not filed" if match.how == "likely" else "")
            item["match"] = found
        _put(ctx.flow, item)
        record.journal(ctx.flow, "%s is on the sign-off list as %s: %s." % (finding.what, item["id"], PENDING_TEXT))
    else:
        _merge(item, ids, [str(f) for f in files], own_change, severity.strip().lower())
        if item.get("status") == "dropped":
            item["status"] = "pending"  # its earlier finding was fixed, but the problem is back
        _put(ctx.flow, item)
    rec["pending"] = item["id"]
    rec["key"] = finding.key  # the finding's own key, even when it joined another item: a later search matches it by key
    rec.setdefault("title", finding.title)
    rec.pop("intent", None)
    if item.get("status") == "done":
        rec.update(issue=item.get("issue"), matched="likely" if item.get("matched") == "likely" else True)
        if item.get("duplicates"):
            rec["duplicates"] = item["duplicates"]
    save()
    return _words(item)


def _words(item: Mapping[str, Any]) -> str:
    text = status_text(item)
    return "%s (%s)" % (text, item["id"]) if text == PENDING_TEXT else text


def add_lows(ctx: Any, lines: Mapping[str, str]) -> str:
    """Hold low-severity tracker lines (finding id -> line) because the repo has no tracker issue yet and creating one
    needs a yes. One open item holds them all. A line the person already chose to leave, or one being filed now, is not
    listed again. Returns the open item's id, or the id of the item holding the lines when none is new."""
    from scripts.flow3 import low_tracker
    rows = items(ctx.flow)
    lows = [i for i in rows if i.get("source") == LOW_TRACKER]
    held = {k: str(i["id"]) for i in lows if i.get("status") in ("declined", "filing")
            for ln in i.get("tracker_lines") or [] for k in low_tracker.keys_in(ln)}
    fresh = {f: ln for f, ln in lines.items() if not low_tracker.keys_in(ln) & held.keys()}
    if lines and not fresh:
        return next(held[k] for ln in lines.values() for k in sorted(low_tracker.keys_in(ln)) if k in held)
    item = next((i for i in lows if i.get("status") in ("pending", "failed", "dropped")), None)
    if item is None:
        item = {"id": _next_id(rows), "key": "low-tracker", "source": LOW_TRACKER, "finding_ids": [], "body": "",
                "severity": "low", "files": [], "own_change": False, "recommended": "later", "look_alikes": [],
                "tracker_lines": [], "status": "pending"}
        record.journal(ctx.flow, "The low-severity tracker does not exist yet; creating it is on the sign-off list "
                                 "as %s." % item["id"])
    if item["status"] == "dropped":  # its lines were all fixed; only the new ones count
        item.update(status="pending", tracker_lines=[], finding_ids=[])
    have = {k for ln in item["tracker_lines"] for k in low_tracker.keys_in(ln)}
    for ln in fresh.values():
        if not low_tracker.keys_in(ln) & have:
            item["tracker_lines"].append(ln)
            have |= low_tracker.keys_in(ln)
    item["finding_ids"] += [str(f) for f in fresh if str(f) not in item["finding_ids"]]
    n = len(item["tracker_lines"])
    item["title"] = "Low-severity tracker: %d small finding%s" % (n, "" if n == 1 else "s")
    item["why"] = "unrelated to this ticket and too small for issues of their own; the repo has no tracker issue yet"
    _put(ctx.flow, item)
    return str(item["id"])


def drop_fixed(flow: Any, fixed: Iterable[str]) -> List[str]:
    """Take off the list every unanswered item whose findings are all fixed; the ids dropped."""
    done = {str(f) for f in fixed}
    gone = [i for i in unanswered(flow) if i.get("finding_ids") and set(i["finding_ids"]) <= done
            and not i.get("issue")]
    for item in gone:
        item["status"] = "dropped"
        _put(flow, item)
        _write_back(flow, item)
        _alert(flow, item, "dropped")
        record.journal(flow, "Sign-off item %s (%s) is dropped: %s fixed here." % (
            item["id"], item.get("title"), ", ".join(item["finding_ids"])))
    return [str(i["id"]) for i in gone]


# -- answering --------------------------------------------------------------------------------

@dataclass(frozen=True)
class Applied:
    """What became of one item; `ok` is False when it is still unanswered because the filing failed."""
    id: str
    ok: bool
    line: str


def save_choices(flow: Any, choices: Mapping[str, str]) -> None:
    """Save every choice in one write, before anything is filed. A stop from here on is finished by the next apply."""
    def change(rows: List[Doc]) -> None:
        for row in rows:
            choice = choices.get(str(row.get("id")))
            if choice is not None and row.get("status") in ("pending", "failed"):
                row.update(choice=choice, status="filing")
    if choices:
        _edit(flow, change)


def _alert(flow: Any, item: Mapping[str, Any], how: str) -> None:
    """Replace the "waiting for your yes" alert of a high or critical finding with what became of it."""
    if item.get("source") != "review" or not finding_route.is_high(str(item.get("severity") or "")):
        return
    for fid in item.get("finding_ids") or []:
        flow.event(record.FOLLOWUP_ALERT, finding=fid, issue=item.get("issue"), severity=item.get("severity"),
                   title=item.get("title"), how=how)


def _write_back(flow: Any, item: Mapping[str, Any], records: Optional[Doc] = None) -> None:
    """Give the finding records that point at this item its outcome and issue, so later stages find them there."""
    fields: Doc = {"signoff": item.get("status")}
    if item.get("status") == "done":
        fields.update({k: item[k] for k in ("issue", "matched", "duplicates", "queue", "queue_error")
                       if item.get(k) is not None})

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("pending") == item["id"]:
                node.update(fields)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    def change(doc: Doc) -> None:
        for stage, data in (doc.get("data") or {}).items():
            if stage != KEY:
                walk(data)
    walk(records)
    flow.update(change)


def _own(ctx: Any) -> FrozenSet[int]:
    """The issues this flow filed itself."""
    from scripts.flow3.steps import review_route
    review = ctx.flow.data("review") or {}
    own: Set[int] = set(review_route.own_filings(review.get("rounds") or [], review.get("current") or {}))
    own |= review_route.own_filings([], ctx.flow.data("plan") or {})
    return frozenset(own | {int(i["issue"]) for i in items(ctx.flow) if i.get("issue") and not i.get("matched")})


def _file(ctx: Any, item: Doc) -> Applied:
    """File, match or queue one item by its saved choice."""
    from scripts.flow3 import followups
    from scripts.flow3.followup_match import Marker, normal_title, parse_marker, render_marker
    from scripts.flow3.provider import ProviderError
    from scripts.flow3.steps import review_route
    pr = review_route._pr_number(ctx)
    marker = render_marker(Marker(key=str(item["key"]), flow=ctx.flow.path.name, pr=pr,
                                  severity=str(item.get("severity") or ""), files=tuple(item.get("files") or [])))
    alikes = tuple((int(a["issue"]), str(a.get("title") or "")) for a in item.get("look_alikes") or [])
    stale = False  # the issue matched when the item was listed has been closed since
    if not item.get("issue") and item.get("match"):
        try:
            stale = ctx.provider.get_issue(int(item["match"]["issue"])).state != "open"
        except (ProviderError, NotImplementedError):
            pass  # cannot tell: keep the match
        if stale:
            item.pop("match")
    if item.get("match"):
        item["shown"] = True  # the person was shown this match, so a title-only or duplicate match may be queued
    else:
        item.pop("shown", None)

    def find() -> "followups.Match":
        """The match judged when the item was listed, else an open follow-up with this finding's marker, else (when that
        match has closed) an open issue with exactly this title. No model."""
        m = item.get("match")
        if m:
            return followups.Match(int(m["issue"]), "likely" if m.get("matched") == "likely" else "exact",
                                   float(m.get("score") or 0.0), str(m.get("duplicates") or ""), alikes)
        hits, others = [], set()
        for c in review_route.open_followups(ctx):
            parsed = parse_marker(c.body)
            if parsed is not None and parsed.key == item["key"]:
                hits.append(c.number)
            elif parsed is not None:
                others.add(c.number)  # tracks another finding, whatever its title says
        how = "exact"
        if not hits and stale:
            title = normal_title(str(item["title"]))
            hits = [i.number for i in review_route.open_issues(ctx)
                    if normal_title(i.title) == title and i.number not in others]
            how = "likely"  # matched by title only
        return followups.Match(min(hits) if hits else None, how if hits else "", look_alikes=alikes,
                               unseen=stale and bool(hits))

    if (item.get("match") or {}).get("seen") is not None:
        item["seen"] = item["match"]["seen"]  # already counted when it was listed
    out = followups.file_and_queue(
        ctx, item, followups.Finding(fid=str(item["id"]), key=str(item["key"]), title=str(item["title"]),
                                     body=str(item.get("body") or ""), marker=marker,
                                     what="follow-up %s" % item["id"], find=find, own=_own(ctx)),
        item["choice"], lambda: _put(ctx.flow, item))
    if not out.ok:
        item["error"] = str(out.error or out.line)
    return Applied(str(item["id"]), out.ok, out.line)


def _file_lows(ctx: Any, item: Doc) -> Applied:
    """Create the low-severity tracker with the held lines, or add them to one that has appeared since."""
    from scripts.flow3 import low_tracker_issue
    from scripts.flow3.provider import ProviderError
    try:
        got = low_tracker_issue.add(ctx.provider, ctx.repo_root, list(item.get("tracker_lines") or []))
    except (ProviderError, NotImplementedError, low_tracker_issue.TrackerError, OSError) as exc:
        item["error"] = str(exc) or type(exc).__name__
        return Applied(str(item["id"]), False, "the low-severity tracker could not be updated (%s)" % item["error"])
    item["issue"] = got.number
    return Applied(str(item["id"]), True, "on the low-severity tracker #%d" % got.number)


def _gate_disposition(ctx: Any, item: Mapping[str, Any], line: str) -> None:
    """Must-do items listed from the pre-ship gate follow what was decided about them here."""
    from scripts.flow3 import mustdo
    if item.get("gate"):
        left = item.get("status") == "declined"
        mustdo.redispose(ctx.flow, item.get("finding_ids") or [], "left" if left else "followup", line,
                         item.get("issue"))


def apply(ctx: Any, choices: Mapping[str, str]) -> List[Applied]:
    """
    Carry out the choices, one item at a time, and finish any filing an earlier run left part way. Everything is saved
    first, settled items are passed over, and no model is called. A failed item goes back to needing an answer.
    """
    save_choices(ctx.flow, choices)
    out: List[Applied] = []
    for item in items(ctx.flow):
        if item.get("status") != "filing":
            continue
        if item.get("choice") == "leave":
            item["status"] = "declined"
            item.pop("error", None)
            got = Applied(str(item["id"]), True, status_text(item))
            how = "declined"
        else:
            try:
                got = _file_lows(ctx, item) if item.get("source") == LOW_TRACKER else _file(ctx, item)
            except FlowStop as exc:  # e.g. its text carries a stored human-step result
                item["error"] = exc.reason
                got = Applied(str(item["id"]), False, "it was not filed: %s" % exc.reason)
            item["status"] = "done" if got.ok else "failed"
            how = _how(item.get("matched"))
            if got.ok:
                item.pop("error", None)
        if got.ok:  # before the item is saved as settled: a stop here leaves it "filing", and these are redone
            _write_back(ctx.flow, item)
            _alert(ctx.flow, item, how)
            _gate_disposition(ctx, item, got.line)
        _put(ctx.flow, item)
        record.journal(ctx.flow, "Sign-off %s (%s): %s." % (item["id"], item.get("title"), got.line))
        out.append(got)
    return out
