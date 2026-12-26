"""
Findings beyond the ticket in the plan stage (#1066).

The plan synthesis recommends one of fix here, file it or leave it for each finding wider than the ticket. Only a
finding recommended "fix here" becomes a card, because it widens the ticket's scope and that is the human's call.
A finding recommended "file it" (or with no recommendation the driver knows, which falls back to file it) is filed
without a card, and one recommended "leave it" is recorded as left. A same-bug sibling is fixed in the plan and
never reaches this module's decisions.

Before a filing, the finding is matched exactly (scripts/flow3/followup_match.py) against what this plan already
filed and the open follow-up issues; a match files nothing and records the issue that already tracks it. A filed
issue carries the follow-up marker, so the review step's auto-filing and later flows recognise it.

Every outcome goes into `d["beyond_out"]` and `d["filed"]`, the intent is saved before an issue is filed, and the
data is saved after each change, so a resume never files twice.
"""

from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

from scripts.flow3 import record
from scripts.flow3.context import Ctx
from scripts.flow3.followup_match import Candidate, Marker, exact_match, finding_key, render_marker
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


def _question(bid: str, b: Doc) -> Doc:
    """The card for one finding beyond the ticket. The options are the driver's; the words are the synthesis's."""
    rec = recommended_option(b)
    where = str(b.get("where") or "").strip()
    finding = str(b.get("finding") or "").strip()
    raised = _names(b.get("raised_by")) or "the panel"
    title = _title(b)
    risk = str(b.get("leave_risk") or "").strip()
    leave = risk or "The finding stays as it is."
    cost = str(b.get("fix_cost") or "").strip() or "This ticket grows to include the fix, and the change is larger to review."
    options = [
        {"id": common.FIX_OPTION, "label": "Fix it in this ticket", "consequence": cost},
        {"id": common.FILE_OPTION, "label": "File it as its own issue",
         "consequence": "This ticket stays as scoped. The driver will try to file a new issue titled \"%s\"; if "
                        "filing fails, the draft is kept and you can file it by hand." % title,
         **({"risk": "Until that issue is done: %s" % risk} if risk else {})},
        {"id": common.LEAVE_OPTION, "label": "Leave it",
         "consequence": "Nothing is changed and nothing is filed.%s" % ("" if risk else " " + leave),
         **({"risk": risk} if risk else {})},
    ]
    return common.decision_card(
        "beyond-%s" % bid,
        "Something was found%s that this ticket does not ask for. What should happen to it?" % (" in %s" % where if where else ""),
        "%s Raised by %s. The ticket does not ask for this, and the panel does not decide scope, so it comes to you." % (finding, raised),
        rec, options,
        {common.FIX_OPTION: "The finding is fixed in this change.",
         common.FILE_OPTION: "This ticket ships as scoped and a new issue tracks the finding.",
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


def pending(d: Doc) -> List[Doc]:
    """Cards for the fix-here findings not yet put to the human, up to MAX_CARDS over the whole plan, worst first.
    Findings over the cap are listed under "Worth a look"."""
    asked = list(d.get("beyond_asked") or [])
    out: List[Doc] = []
    for _, bid, b in _open(d):
        if decide(b) != "card":
            continue
        if len(asked) + len(out) >= MAX_CARDS:
            break
        out.append(_question(bid, b))
    return out


def file_followup(ctx: Ctx, d: Doc, bid: str, b: Doc, save: Save, why: str,
                  open_followups: Optional[List[Candidate]] = None) -> None:
    """File (or match) the follow-up issue for one finding. Records the intent before filing and saves after each
    change; a finding already in `d["filed"]` is never filed again. `open_followups` is read when None."""
    filed: Doc = d.setdefault("filed", {})
    if bid in filed:
        return
    where = str(b.get("where") or "").strip()
    title = _title(b)
    key = finding_key(where, title)
    if open_followups is None:
        open_followups = review_route.open_followups(ctx)
    match = exact_match(where, title, review_route.filed_candidates([], d) + list(open_followups))
    if match is not None:
        filed[bid] = {"issue": match, "title": title, "key": key, "matched": True}
        record.journal(ctx.flow, "Plan finding %s is already tracked as #%d; not filed again." % (bid, match))
        save(d)
        return
    filed[bid] = {"intent": "file", "title": title, "key": key}
    save(d)
    marker = render_marker(Marker(key=key, flow=ctx.flow.path.name, pr=None, severity=str(b.get("severity") or ""),
                                  files=(where,) if where else ()))
    body = "%s\n\nFound while planning #%s%s. Raised by %s. %s\n\n%s" % (
        common.sanitize_body(str(b.get("issue_body") or "").strip() or str(b.get("finding") or "").strip()),
        ctx.issue, " (%s)" % where if where else "", _names(b.get("raised_by")) or "the planning panel", why, marker)
    result = dict(common.file_issue(ctx, bid, title, body, "a finding beyond the ticket"))
    result["key"] = key
    filed[bid] = result
    save(d)


def auto_decide(ctx: Ctx, d: Doc, save: Save) -> None:
    """File or leave, without a card, every open finding not recommended "fix here". Safe to re-enter."""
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
            file_followup(ctx, d, bid, b, save, "Filed without asking: the plan recommended filing it%s."
                          % (" (%s)" % reason if reason else ""), found or [])
        outcomes[bid] = {"choice": recommended_option(b), "auto": True, "reason": reason}
        save(d)


def apply_answers(ctx: Ctx, d: Doc, answers: Dict[str, Answer], save: Save) -> None:
    """
    Record what the human chose for each carded finding, and file the issues they asked for. Only the file option
    files: the plan stage puts typed words back as a follow-up card first, and a plan agreed to there is recorded
    for the synthesis to carry out.
    """
    outcomes: Doc = d.setdefault("beyond_out", {})
    for bid, b in (d.get("beyond") or {}).items():
        a = answers.get("beyond-%s" % bid)
        if a is None or bid in outcomes:
            continue
        if a.option_id == common.FILE_OPTION:
            file_followup(ctx, d, bid, b, save, "Filed because the human chose to track it separately.")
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
    if filed.get("issue"):
        if filed.get("matched"):
            return "already tracked as #%s" % filed["issue"]
        return ("filed as #%s (recommended, not asked)" if auto else "you chose to file it: filed as #%s") % filed["issue"]
    who = "filing was recommended" if auto else "you chose to file it"
    if filed and "error" in filed:
        return "%s, but it could NOT be filed (%s); the draft is at %s" % (who, filed.get("error"), filed.get("draft"))
    if filed:
        return "%s, but filing stopped part way, so it may or may not be filed: check before filing it again" % who
    if out.get("plan_instead"):
        return 'you said: "%s", and agreed to: %s' % (out.get("text"), out["plan_instead"])
    return "you chose: %s" % (out.get("text") or out.get("choice"))
