"""
Findings beyond the ticket in the plan stage (#1066).

The plan synthesis recommends one of fix here, file it or leave it for each finding wider than the ticket. Only a
finding recommended "fix here" becomes a card, because it widens the ticket's scope and that is the human's call.
A finding recommended "file it" (or with no recommendation the driver knows, which falls back to file it) is filed
without a card, and one recommended "leave it" is recorded as left. A same-bug sibling is fixed in the plan and
never reaches this module's decisions.

A card offers fix here, file it and start it now, file it blocked by this ticket, file it for later, and leave it
(#1290). Every filing goes through scripts/flow3/followups.py, which looks for an issue that already tracks the
finding first and never files twice.

Every outcome goes into `d["beyond_out"]` and `d["filed"]`, and the data is saved after each change.
"""

import posixpath
import re
from typing import Any, Callable, Dict, Iterable, List, Literal, Optional, Tuple

from scripts.flow3 import followups, signoff
from scripts.flow3.context import Ctx
from scripts.flow3.followup_match import Candidate, Marker, finding_key, render_marker
from scripts.flow3.steps import common, review_route
from scripts.flow3.types import Answer

__all__ = ["MAX_CARDS", "auto_decide", "apply_answers", "decide", "file_followup", "outcome_text", "pending",
           "recommended_option"]

# Cards for findings beyond the ticket, per plan. Only findings recommended "fix here" count.
MAX_CARDS = 8
_PRIORITY = {"critical": 0, "high": 1, "medium": 2, "low": 3}
# The synthesis's schema values (schemas.BEYOND_OPTIONS) and the card's option ids both name an option.
_OPTIONS = {"fix_here": common.FIX_OPTION, common.FIX_OPTION: common.FIX_OPTION,
            common.FILE_OPTION: common.FILE_OPTION,
            common.FILE_START_OPTION: common.FILE_START_OPTION,
            common.FILE_BLOCKED_OPTION: common.FILE_BLOCKED_OPTION,
            "leave_it": common.LEAVE_OPTION, common.LEAVE_OPTION: common.LEAVE_OPTION}

Doc = Dict[str, Any]
Save = Callable[[Doc], None]
Decision = Literal["card", "file", "leave"]


def recommended_option(b: Doc) -> str:
    """The card option id the synthesis recommended; file it when the recommendation is missing or unknown."""
    return _OPTIONS.get(str(b.get("recommended") or "").strip(), common.FILE_OPTION)


def decide(b: Doc) -> Decision:
    """What happens to a finding beyond the ticket: a card for fix here, else filed or left without asking."""
    rec = recommended_option(b)
    if rec == common.FIX_OPTION:
        return "card"
    return "leave" if rec == common.LEAVE_OPTION else "file"


def _names(value: Any) -> str:
    return ", ".join(str(n) for n in value or [] if str(n).strip())


def _title(b: Doc) -> str:
    return str(b.get("issue_title") or "").strip() or str(b.get("finding") or "").strip()[:80]


def _path(text: str) -> str:
    """The repository path in `text`, without a line number, or "" when it is not one word inside the repository."""
    words = text.strip().strip("`").split()
    if len(words) != 1:
        return ""
    path = posixpath.normpath(re.sub(r":\d+(-\d+)?$", "", words[0].replace("\\", "/")))
    return path if path != "." and not path.startswith(("/", "../")) else ""


def plan_files(d: Doc) -> List[str]:
    """Every file the plan's units say they change."""
    plan = (d.get("syn") or {}).get("plan") or {}
    return [str(f) for u in plan.get("units") or [] if isinstance(u, dict) for f in u.get("files") or []]


_LEAD = "`'\"([{<"
_TRAIL = "`'\")]}>.,:;!?"
_SUFFIX = re.compile(r"(:\d+(-\d+)?|(::?[A-Za-z_][\w.]*)+)$")


def _clean(text: str) -> str:
    """A path-like piece with its wrapping characters, trailing punctuation and line or function suffix removed. A
    leading dot is kept, so '.github/x.yml' survives."""
    piece = text.strip().lstrip(_LEAD).rstrip(_TRAIL)
    return _SUFFIX.sub("", piece).rstrip(_TRAIL)


def _by_path(mine: str, theirs: str) -> bool:
    """The same file, or one path is a directory holding the other."""
    return theirs == mine or mine.startswith(theirs + "/") or theirs.startswith(mine + "/")


def _by_name(mine: str, theirs: str) -> bool:
    """The finding is a bare file name (a dot, no "/") equal to the planned file's last part."""
    return "/" not in mine and "." in mine and posixpath.basename(theirs) == mine


def _hits(mine: str, planned: List[str]) -> Tuple[List[str], bool]:
    """The planned files `mine` overlaps: those matching by path when there are any (True), else those matching by
    bare file name only (False)."""
    by_path = [t for t in planned if _by_path(mine, t)]
    if by_path:
        return by_path, True
    return [t for t in planned if _by_name(mine, t)], False


def _pieces(where: str) -> List[str]:
    """The path-like pieces of a location text of several words: split on whitespace, commas, semicolons and round
    brackets, each cleaned by _clean. Only pieces with a "/" or a dot are kept."""
    out: List[str] = []
    for raw in re.split(r"[\s,;()]+", where):
        piece = _clean(raw)
        if "/" in piece or "." in piece:
            out.append(piece)
    return out


def _overlap(where: str, files: Iterable[str]) -> Tuple[Optional[List[str]], bool]:
    """overlapping, and whether every overlap found is by path (False when a file name alone matched, or none did)."""
    planned: List[str] = []
    for f in files:
        p = _path(f)
        if p and p not in planned:
            planned.append(p)
    if not planned:
        return None, False
    if len(where.split()) <= 1:
        # Brackets can be part of a path, such as `app/[id]` or `app/(auth)`, so the path as written is tried first.
        raw = _path(where)
        if raw:
            out, exact = _hits(raw, planned)
            if out:
                return out, exact
        mine = _path(_clean(where))
        if not mine:
            return None, False
        out, exact = _hits(mine, planned)
        # One bare word that matches nothing planned may be a name and not a path.
        return (out if out or "/" in mine or "." in mine else None), exact
    found: List[str] = []
    exact = False
    for piece in _pieces(where):
        mine = _path(piece)
        if not mine:
            continue
        hits, by_path = _hits(mine, planned)
        exact = exact or by_path
        for theirs in hits:
            if theirs not in found:
                found.append(theirs)
    return (found or None), exact


def overlapping(where: str, files: Iterable[str]) -> Optional[List[str]]:
    """The planned files that overlap the finding's location `where`. The planned files are the usable paths in
    `files` (see _path); None when there are none, or when `where` names no usable file, so the overlap cannot be
    checked.

    A location of one word is one path: a planned file that is that path, sits in that directory, or holds it. A bare
    file name (a dot and no "/") matches a planned file whose last part equals it only when no planned file matches by
    path. The result is [] when the path overlaps none. A location of several words is split (whitespace, commas,
    semicolons, round brackets), and each piece with a "/" or a dot is compared the same way. The result is the planned
    files that matched, each once, or None when none matched: the text may name a file the split did not recognise, so
    an empty list is never returned for several words."""
    return _overlap(where, files)[0]


def _question(bid: str, b: Doc) -> Doc:
    """The card for one finding beyond the ticket. The options are the driver's; the words are the synthesis's.
    `b["shown"]` (pending) holds what the card depends on besides the finding, so it can be built again as shown."""
    shown = b.get("shown") or {}
    where = str(b.get("where") or "").strip()
    finding = str(b.get("finding") or "").strip()
    raised = _names(b.get("raised_by")) or "the panel"
    title = _title(b)
    risk = str(b.get("leave_risk") or "").strip()
    both, exact = _overlap(where, shown.get("files") or [])
    overlap = "Could not check for file overlap." if both is None else (
        "Warning: this plan also changes %s, so the two may conflict." % ", ".join(both) if both else "")
    rec = recommended_option(b)
    if both and exact and rec == common.FILE_START_OPTION:
        rec = common.FILE_BLOCKED_OPTION
    options: List[Doc] = [dict(o) for o in common.filing_options(
        int(shown.get("issue") or 0), tower_live=bool(shown.get("live", True)), overlap=overlap)]
    for o in options:
        if o["id"] == common.FIX_OPTION:
            o["consequence"] = str(b.get("fix_cost") or "").strip() or (
                "This ticket grows to include the fix, and the change is larger to review.")
        elif o["id"] == common.LEAVE_OPTION:
            if risk:
                o["risk"] = risk
            else:
                o["consequence"] += " The finding stays as it is."
        else:
            o["consequence"] += (" The issue is titled \"%s\"; if filing fails, the draft is kept and you can file it "
                                 "by hand." % title)
            if risk:
                o["risk"] = "Until that issue is done: %s" % risk
    tracked = "This ticket ships as scoped and a new issue tracks the finding"
    return common.decision_card(
        "beyond-%s" % bid,
        "Something was found%s that this ticket does not ask for. What should happen to it?" % (" in %s" % where if where else ""),
        "%s Raised by %s. The ticket does not ask for this, and the panel does not decide scope, so it comes to you." % (finding, raised),
        rec, options,
        {common.FIX_OPTION: "The finding is fixed in this change.",
         common.FILE_START_OPTION: tracked + ", started beside this ticket.",
         common.FILE_BLOCKED_OPTION: tracked + ", which starts after this ticket.",
         common.FILE_OPTION: tracked + ".",
         common.LEAVE_OPTION: "This ticket ships as scoped and the finding is left alone."},
        [{"expert": "Plan synthesis", "favours": rec,
          "why": str(b.get("reason") or "").strip() or "Recommended without a stated reason."}],
        ["scope", "beyond-ticket"])


def _open(d: Doc) -> List[Tuple[int, str, Doc]]:
    """(priority, id, finding) for each finding not yet asked or decided and not a sibling, worst first."""
    asked = set(d.get("beyond_asked") or [])
    done = d.get("beyond_out") or {}
    rows = [(_PRIORITY.get(str(b.get("severity") or "").lower(), 999), bid, b)
            for bid, b in (d.get("beyond") or {}).items()
            if bid not in asked and bid not in done and not b.get("same_bug_sibling")]
    return sorted(rows, key=lambda r: (r[0], r[1]))


def pending(d: Doc, issue: int = 0, live: bool = True) -> List[Doc]:
    """Cards for the fix-here findings not yet put to the human, up to MAX_CARDS over the whole plan, worst first.
    Findings over the cap are listed under "Worth a look". `issue` is this ticket and `live` whether Tower runs."""
    asked = list(d.get("beyond_asked") or [])
    out: List[Doc] = []
    for _, bid, b in _open(d):
        if decide(b) != "card":
            continue
        if len(asked) + len(out) >= MAX_CARDS:
            break
        b["shown"] = {"issue": issue, "live": live, "files": plan_files(d)}
        out.append(_question(bid, b))
    return out


def make_finding(ctx: Ctx, d: Doc, bid: str, b: Doc, why: str,
                 open_followups: Optional[List[Candidate]] = None) -> followups.Finding:
    """A finding beyond the ticket, ready for followups.file_and_queue. `open_followups` is read when None."""
    where = str(b.get("where") or "").strip()
    title = _title(b)
    key = finding_key(where, title)
    marker = render_marker(Marker(key=key, flow=ctx.flow.path.name, pr=None, severity=str(b.get("severity") or ""),
                                  files=(where,) if where else ()))
    body = "%s\n\nFound while planning #%s%s. Raised by %s. %s" % (
        common.sanitize_body(str(b.get("issue_body") or "").strip() or str(b.get("finding") or "").strip()),
        ctx.issue, " (%s)" % where if where else "", _names(b.get("raised_by")) or "the planning panel", why)
    seen = {"id": bid, "file": where, "title": title, "detail": str(b.get("finding") or "")}
    return followups.Finding(
        fid=bid, key=key, title=title, body=body, marker=marker, what="plan finding %s" % bid,
        own=frozenset(review_route.own_filings([], d)),
        find=lambda: review_route.search(ctx, seen, [], d, open_followups))


def file_followup(ctx: Ctx, d: Doc, bid: str, b: Doc, save: Save, why: str,
                  open_followups: Optional[List[Candidate]] = None, timing: common.Timing = "later") -> None:
    """File (or match) the issue for one finding and queue it by `timing`; the record is `d["filed"][bid]`. An issue
    already filed is never filed again."""
    rec: Doc = d.setdefault("filed", {}).setdefault(bid, {})
    finding = make_finding(ctx, d, bid, b, why, open_followups)
    out = followups.file_and_queue(ctx, rec, finding, timing, lambda: save(d))
    signoff.close_as(ctx.flow, finding.key, out.issue, d, rec)


def list_followup(ctx: Ctx, d: Doc, bid: str, b: Doc, save: Save, source: str, why: str,
                  open_followups: Optional[List[Candidate]] = None, timing: Optional[common.Timing] = None) -> None:
    """Put one finding on the sign-off list instead of filing it (#1290); its record keeps the item's id."""
    rec: Doc = d.setdefault("filed", {}).setdefault(bid, {})
    if rec.get("issue") or "error" in rec:
        return
    finding = make_finding(ctx, d, bid, b, "Filed with the human's yes.", open_followups)
    where = str(b.get("where") or "").strip()
    signoff.add(ctx, rec, finding, lambda: save(d), source=source, recommended=timing,
                severity=str(b.get("severity") or ""), files=[where] if where else [], why=why)


def auto_decide(ctx: Ctx, d: Doc, save: Save) -> None:
    """File or leave, without a card, every open finding not recommended "fix here". Safe to re-enter. While
    `questions.file_signoff` is on, one to file goes on the sign-off list instead (#1290)."""
    outcomes: Doc = d.setdefault("beyond_out", {})
    found: Optional[List[Candidate]] = None
    for _, bid, b in _open(d):
        choice = decide(b)
        if choice == "card":
            continue
        reason = str(b.get("reason") or "").strip()
        if choice == "file":
            if found is None and bid not in (d.get("filed") or {}):
                found = review_route.open_followups(ctx)
            if signoff.enabled(ctx.cfg):
                list_followup(ctx, d, bid, b, save, "plan", reason or "the plan recommended filing it", found or [])
            else:
                file_followup(ctx, d, bid, b, save, "Filed without asking: the plan recommended filing it%s."
                              % (" (%s)" % reason if reason else ""), found or [])
        outcomes[bid] = {"choice": recommended_option(b), "auto": True, "reason": reason}
        save(d)


def apply_answers(ctx: Ctx, d: Doc, answers: Dict[str, Answer], save: Save) -> None:
    """
    Record what the human chose for each carded finding, and file the issues they asked for. Only a filing option
    files: the plan stage puts typed words back as a follow-up card first, and a plan agreed to there is recorded
    for the synthesis to carry out.
    """
    outcomes: Doc = d.setdefault("beyond_out", {})
    for bid, b in (d.get("beyond") or {}).items():
        a = answers.get("beyond-%s" % bid)
        if a is None or bid in outcomes:
            continue
        timing = common.timing_of(a.option_id)
        if timing is not None and a.source != "human" and signoff.enabled(ctx.cfg):
            list_followup(ctx, d, bid, b, save, "settled", str(b.get("reason") or "").strip(), timing=timing)
        elif timing is not None:
            file_followup(ctx, d, bid, b, save, "Filed because the human chose to track it separately.",
                          timing=timing)
        outcomes[bid] = {"choice": a.option_id, "text": a.text, "reason": a.reason}
        if a.plan_instead:
            outcomes[bid]["plan_instead"] = a.plan_instead
        save(d)


def chosen_consequence(d: Doc, qid: str, option_id: str, label: str = "") -> str:
    """
    What the chosen option of a beyond-the-ticket card said it would do (its `consequence`), or "" when `qid` is
    not such a card or the option cannot be found. The label alone ("Fix it in this ticket") does not say what the
    fix is; the consequence does (for example "One sentence in the docs; no code"), so the auditor is shown it.
    The option is matched by id, or by label when the answer recorded no option id.
    """
    if not qid.startswith("beyond-"):
        return ""
    bid = qid[len("beyond-"):]
    b = (d.get("beyond") or {}).get(bid)
    if not isinstance(b, dict):
        return ""
    for o in _question(bid, b).get("options") or []:
        if (option_id and str(o.get("id")) == option_id) or (not option_id and label and o.get("label") == label):
            return str(o.get("consequence") or "").strip()
    return ""


def outcome_text(d: Doc, bid: str) -> str:
    """What happened to one finding, for the plan record's "Found beyond the ticket" section."""
    out = (d.get("beyond_out") or {}).get(bid)
    filed = (d.get("filed") or {}).get(bid) or {}
    if out is None:
        return "not put to you (see Worth a look)"
    auto = bool(out.get("auto"))
    if out.get("choice") == common.LEAVE_OPTION and auto:
        return "left (recommended, not asked)"
    if filed.get("pending") and not filed.get("issue"):
        who = "filing was recommended" if auto else "settled without asking you"
        return "%s; %s" % (who, {"declined": "you chose to leave it", "dropped": "fixed here, so not filed"}.get(
            str(filed.get("signoff")), "%s (%s)" % (signoff.PENDING_TEXT, filed["pending"])))
    if filed.get("issue"):
        queue = followups.queue_text(filed)
        tail = "; %s" % queue if queue else ""
        if filed.get("matched") == "likely":
            return "likely already tracked as #%s (title match), not filed%s" % (filed["issue"], tail)
        if filed.get("matched"):
            return "already tracked as #%s%s" % (filed["issue"], tail)
        return ("filed as #%s with your yes" if filed.get("pending") else "filed as #%s (recommended, not asked)" if auto
                else "you chose to file it: filed as #%s") % filed["issue"] + tail
    who = "filing was recommended" if auto else "you chose to file it"
    if filed and "error" in filed:
        return "%s, but it could NOT be filed (%s); the draft is at %s" % (who, filed.get("error"), filed.get("draft"))
    if filed:
        return "%s, but filing stopped part way, so it may or may not be filed: check before filing it again" % who
    if out.get("plan_instead"):
        return 'you said: "%s", and agreed to: %s' % (out.get("text"), out["plan_instead"])
    return "you chose: %s" % (out.get("text") or out.get("choice"))
