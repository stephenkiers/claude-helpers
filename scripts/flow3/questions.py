"""
The question resolver (PLAN.md section 6).

Steps do not ask the human. They return questions, and `resolve` decides who answers each one:

1. a fact is checked in the repo, and for writing steps also in the ticket, its trusted comments and
   the plan. Something defined nowhere is a design decision: it goes to the human as a proposal card
   (a concrete draft the human accepts, changes or revisits), never as a bare request to provide it;
2. a risk or purpose question always goes to the human, and no principle may answer it;
3. otherwise one resolver call asks whether a principle decides it directly, and whether it is the
   driver's own bookkeeping (which unit owns a file, what runs first, a tool a worker lacks): those
   are settled by the driver's rules and never shown;
4. a detail with no deciding principle takes the step's recommendation, recorded as assumed;
5. everything else goes to the human on a self-contained card, and only if every option on it is
   one the driver can carry out.

At `questions.trust: low` (the default) steps 3 and 4 never answer a judgment question: a principle
that decides it, and a detail's recommendation, are shown on the card instead, and the human
approves or overrules. Facts, the driver's own bookkeeping, risk and purpose are unchanged.

Every outcome is recorded: a decision file, a row in the repo's decision log, and a journal line.
"""

import dataclasses
import hashlib
import importlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, TypedDict, cast

from scripts.flow3 import gitops, plan_interfaces, principles, prompts, record, runner, schemas, voice
from scripts.flow3.context import Ctx
from scripts.flow3.principles import Principle
from scripts.flow3.state import FlowDir
from scripts.flow3.types import SETTLED_FROM, Answer, CallResult, CallSpec, FlowStop, SettledFrom
from scripts.workflow.fsutil import atomic_write_text, read_json_object

MAX_PARALLEL = 4
# A principle may never answer these (PLAN.md section 6).
NEVER_BY_PRINCIPLE = ("risk", "purpose")
FACT_TOOLS = ("Read", "Grep", "Glob")

Repair = Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]]

# Who asked: {"unit", "files", "other_files", "unit_ids"} for a question from a worker on one unit.
Owner = Dict[str, Any]

# What the driver does for each kind of bookkeeping question. The text is what the worker is told.
DRIVER_RULES: Dict[str, str] = {
    "ownership": ("Keep to the files you were given. Describe any change needed in another file under "
                  "`elsewhere`; the part of the plan that owns that file makes it."),
    "ordering": ("The order of the work is fixed by the plan. Finish your own part now and describe "
                 "anything a later part must do under `elsewhere`."),
    "tooling": ("You cannot run commands and nobody will run one for you mid-task. Finish what you can "
                "with the tools you have; the driver runs the checks itself afterwards. If the work "
                "cannot be done without it, return `blocked` and say what is needed."),
}

# An option that asks the driver to change how the work is organised. It has no way to do that
# mid-flow: a unit's file list and the order of units are fixed when the plan is accepted.
_UNIT_WORD = r"(?:units?|file lists?|allowed files|ownership|scope of (?:this|the) unit)"
# Any character that does not end a sentence. A dot inside a file name (src/a.py) does not end one.
_IN = r"(?:[^.;]|\.(?=\S))"
_REORGANISE = re.compile(
    r"\b(?:widen|expand|extend|enlarge|broaden|reassign|re-assign|transfer|re-?order|swap)\b{IN}{{0,80}}\b{U}\b"
    r"|\b(?:add|move|give|hand)\b{IN}{{0,80}}\b(?:to|into)\b{IN}{{0,30}}\b{U}\b"
    r"|\b(?:let|allow)\b{IN}{{0,40}}\b(?:this|the) unit\b{IN}{{0,40}}\b(?:edit|change|touch|modify|own)\b"
    r"|\brun\b{IN}{{0,60}}\b(?:by hand|manually|for (?:me|the worker|this unit))\b"
    .format(IN=_IN, U=_UNIT_WORD), re.IGNORECASE)
_UNIT_REF = re.compile(r"\bunits?\s+[A-Za-z]{0,3}-?\d+[a-z]?\b|\b(?:this|another|a later|an earlier|the next) unit\b",
                       re.IGNORECASE)
# The option every proposal or degraded fact card offers besides its own, by stage. It says what the
# flow does if the human does not want the proposal: leave the behaviour untested, or stop and revisit.
THIRD_OPTION: Dict[str, Dict[str, str]] = {
    "spec_tests": {"id": "leave_untested", "label": "Leave this behaviour untested",
                   "consequence": ("No spec test is written for it; nothing proves the shape is honoured. "
                                   "Can be revisited by a later ticket.")},
    "implement": {"id": "revisit_plan", "label": "Stop and revisit the plan",
                  "consequence": ("The flow stops here. The reason is recorded in the journal, and the flow "
                                  "stays stopped until the plan is revised.")},
    "fix": {"id": "revisit_plan", "label": "Stop and revisit the plan",
            "consequence": ("The flow stops here. The reason is recorded in the journal, and the flow "
                            "stays stopped until the plan is revised.")},
}
GLOSSARY = ("A \"unit\" is one slice of this ticket's plan. Each unit has a fixed list of files and "
            "the units run one after another.")


# -- model calls -----------------------------------------------------------------------------

def _call(ctx: Ctx, spec: CallSpec) -> CallResult:
    """Run one model call through the healing wrapper when it exists. A failed call is a stop."""
    try:
        heal = importlib.import_module("scripts.flow3.heal")
    except ModuleNotFoundError as exc:
        if exc.name != "scripts.flow3.heal":
            raise
        result = runner.run(spec, ctx.flow, ctx.cfg.models)
    else:
        result = cast(CallResult, heal.call(ctx, spec))
    if not result.ok:
        raise FlowStop("runner", "the %s call failed (%s)" % (spec.role, result.subtype or "no output"),
                       evidence=(result.result_text or result.stderr or "")[:500] or None)
    return result


# -- small helpers ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _options(q: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [o for o in q.get("options") or [] if isinstance(o, dict)]


def _option(q: Dict[str, Any], option_id: str) -> Optional[Dict[str, Any]]:
    for opt in _options(q):
        if opt.get("id") == option_id and option_id:
            return opt
    return None


def _purpose(ctx: Ctx) -> str:
    """The first non-empty line of the issue body, else the title."""
    title = str(ctx.flow.get("title") or "")
    try:
        body = ctx.provider.get_issue(ctx.issue).body
    except Exception:  # a provider outage must not stop a question from being asked
        body = ""
    for line in (body or "").splitlines():
        if line.strip():
            return line.strip()
    return title


def _principle_view(p: Principle) -> Dict[str, str]:
    return {"id": p.id, "title": p.title, "statement": p.statement}


# -- cards -----------------------------------------------------------------------------------

def build_card(ctx: Ctx, stage: str, question: Dict[str, Any],
               bearing: Optional[List[Dict[str, str]]] = None,
               revisit: Optional[Dict[str, str]] = None,
               purpose: Optional[str] = None,
               principle_pick: Optional["PrinciplePick"] = None, from_fact: bool = False,
               proposal: Optional[Dict[str, Any]] = None, no_proposal: str = "") -> Dict[str, Any]:
    """A question card that stands on its own for someone who has forgotten the ticket."""
    recommended = str(question.get("recommended") or "")
    context = str(question.get("context") or "")
    themes = [str(t) for t in question.get("themes") or []]
    experts: List[Dict[str, str]] = []
    for view in question.get("expert_views") or []:
        if isinstance(view, dict):
            experts.append({"who": str(view.get("expert") or ""), "favours": str(view.get("favours") or ""),
                            "why": str(view.get("why") or "")})
    if not experts:
        experts = [{"who": "%s step" % stage, "favours": recommended, "why": context}]
    prior = [
        {"date": str(row.get("ts") or "")[:10], "issue": row.get("issue"),
         "answer_text": str(row.get("answer_text") or ""), "reason": str(row.get("reason") or ""),
         "source": str(row.get("source") or "")}
        for row in principles.prior_decisions(ctx.repo, themes, 5)
    ]
    return {
        "id": str(question.get("id") or ""),
        "stage": stage,
        "kind": str(question.get("kind") or ""),
        "reversible": bool(question.get("reversible", True)),
        "ticket": {"issue": ctx.issue, "title": str(ctx.flow.get("title") or ""),
                   "purpose": purpose if purpose is not None else _purpose(ctx), "stage": stage},
        "decision": str(question.get("question") or ""),
        "why": context,
        "options": [_card_option(o) for o in _options(question)],
        "experts": experts,
        "before": {"principles": list(bearing or []), "decisions": prior},
        "recommended": recommended,
        "while_waiting": "This ticket is parked at %s; other tickets continue." % stage,
        "risk": str(question.get("risk") or ""),
        "revisit": dict(revisit) if revisit else None,
        "principle_pick": dict(principle_pick) if principle_pick else None,
        "themes": themes,
        "from_fact": bool(from_fact),
        "proposal": dict(proposal) if proposal else None,
        "no_proposal": str(no_proposal or ""),
        "status": "open",
        "answer": None,
    }


def _card_option(o: Dict[str, Any]) -> Dict[str, Any]:
    opt: Dict[str, Any] = {"id": str(o.get("id") or ""), "label": str(o.get("label") or ""),
                           "consequence": str(o.get("consequence") or "")}
    if o.get("needs_text"):
        opt["needs_text"] = True
    return opt


def unhonourable(card: Dict[str, Any], owner: Optional[Owner] = None) -> List[str]:
    """Ids of the options that ask for something the driver cannot carry out. Only checked for worker questions (owner is not None)."""
    if owner is None:
        return []
    out: List[str] = []
    for opt in card.get("options") or []:
        if isinstance(opt, dict) and _REORGANISE.search("%s. %s" % (opt.get("label") or "", opt.get("consequence") or "")):
            out.append(str(opt.get("id") or ""))
    return out


def _glossary(card: Dict[str, Any], owner: Optional[Owner]) -> str:
    """Plain words for any driver vocabulary the card uses, or "" when it uses none."""
    parts = [str(card.get("decision") or ""), str(card.get("why") or ""), str(card.get("risk") or "")]
    for opt in card.get("options") or []:
        if isinstance(opt, dict):
            parts += [str(opt.get("label") or ""), str(opt.get("consequence") or "")]
    text = " ".join(parts)
    ids = [str(i) for i in (owner or {}).get("unit_ids") or []]
    named = [i for i in ids if re.search(r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % re.escape(i), text)]
    if not named and not _UNIT_REF.search(text):
        return ""
    out = GLOSSARY
    if owner and owner.get("unit"):
        out += " This question came from unit %s, which may edit: %s." % (
            owner["unit"], ", ".join(str(f) for f in owner.get("files") or []) or "(no files listed)")
    return out


def _filled(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


_SOURCES_OF_PART = ("ticket", "plan", "repo_convention", "invented")


def _valid_proposal(proposal: Any, option_ids: List[str]) -> bool:
    """A proposal with at least one part, every part named, valued and sourced, and an `accept` option."""
    if not isinstance(proposal, dict) or "accept" not in option_ids:
        return False
    parts = proposal.get("parts")
    if not (isinstance(parts, list) and parts):
        return False
    return all(isinstance(p, dict) and _filled(p.get("name")) and _filled(p.get("value"))
               and p.get("source") in _SOURCES_OF_PART for p in parts)


def card_missing(card: Dict[str, Any], owner: Optional[Owner] = None) -> List[str]:
    """Names of the parts a card lacks. An empty list means it may be shown. `owner` is set for a worker's question."""
    missing: List[str] = []
    ticket = card.get("ticket")
    if not (isinstance(ticket, dict) and _filled(ticket.get("title")) and _filled(ticket.get("purpose"))
            and _filled(ticket.get("stage"))):
        missing.append("ticket")
    if not _filled(card.get("decision")):
        missing.append("decision")
    if not _filled(card.get("why")):
        missing.append("why")
    options = card.get("options")
    ids: List[str] = []
    ok_options = isinstance(options, list) and len(options) >= 2
    if isinstance(options, list):
        for opt in options:
            if not (isinstance(opt, dict) and _filled(opt.get("id")) and _filled(opt.get("label"))
                    and _filled(opt.get("consequence"))):
                ok_options = False
            elif isinstance(opt, dict):
                ids.append(str(opt["id"]))
    if not ok_options:
        missing.append("options")
    experts = card.get("experts")
    if not (isinstance(experts, list) and experts
            and all(isinstance(e, dict) and _filled(e.get("who")) and _filled(e.get("why")) for e in experts)):
        missing.append("experts")
    if card.get("recommended") not in ids:
        missing.append("recommended")
    if not _filled(card.get("while_waiting")):
        missing.append("while_waiting")
    if card.get("kind") == "risk" and not _filled(card.get("risk")):
        missing.append("risk")
    if card.get("from_fact") and not _filled(card.get("no_proposal")):
        if not _valid_proposal(card.get("proposal"), ids):
            missing.append("proposal")
    bad = unhonourable(card, owner)
    if bad:
        missing.append("an option the driver cannot carry out (%s)" % ", ".join(bad))
    return missing


# -- deciding who answers --------------------------------------------------------------------

class PrinciplePick(TypedDict):
    """The option a deciding principle points to, shown on a low-trust card and never applied."""
    principle_id: str
    option_id: str
    reason: str


@dataclasses.dataclass
class _Outcome:
    question: Dict[str, Any]
    answer: Optional[Answer] = None
    bearing: List[Dict[str, str]] = dataclasses.field(default_factory=list)
    revisit: Optional[Dict[str, str]] = None
    # At low trust: the option a deciding principle points to, shown on the card and never applied.
    principle_pick: Optional[PrinciplePick] = None
    # A fact nobody could find: a proposal card (from_fact) or a degraded card with no_proposal.
    from_fact: bool = False
    proposal: Optional[Dict[str, Any]] = None
    no_proposal: str = ""
    # A draft made in this call: (cache key, {"proposal", "reason"}), stored once the pool finishes.
    new_proposal: Optional[Tuple[str, Dict[str, Any]]] = None


def _assume(q: Dict[str, Any], reason: str) -> Optional[Answer]:
    rec = _option(q, str(q.get("recommended") or ""))
    if rec is None:
        return None
    return Answer(str(q["id"]), str(rec["id"]), str(rec.get("label") or ""), "assumed", reason=reason)


class Sources(TypedDict):
    """The text a fact scout may read outside the repository, each part capped at SOURCES_CAP."""
    body: str
    comments: str
    plan: str
    # The plan as the proposal cache digests it: no interface addenda (see _digest_plan_text).
    digest_plan: str
    readable: bool
    truncated: bool


SOURCES_CAP = 12000
TRUNCATED_MARK = "\n[... truncated by the driver]"
# Every source a fact scout may name, from SETTLED_FROM. "repo" needs a quote or evidence that
# _repo_quote_found finds in the worktree. The others are outside sources, which need a quote that
# verify_quote finds in the real text. Anything else, or no source, is unverified, so the fact is not settled.
_REPO_SEARCH_MAX_FILES = 5000
_REPO_SEARCH_MAX_BYTES = 1_000_000
_REPO_SKIP_DIRS = (".git", "node_modules")
_SCOUT_SOURCES = tuple(s for s in SETTLED_FROM if s)
_OUTSIDE = tuple(s for s in SETTLED_FROM if s not in ("", "repo"))
_COMMENT_HEAD = "### Comment"
_NOT_MEMBER = "not a project member"
_REASON_LABEL = {"ticket_body": "ticket body", "comment": "comment", "plan": "plan"}


def _cap(text: str) -> Tuple[str, bool]:
    if len(text) <= SOURCES_CAP:
        return text, False
    return text[:SOURCES_CAP] + TRUNCATED_MARK, True


def _plan_text(ctx: Ctx) -> str:
    plan = ctx.flow.data("plan").get("plan") or {}
    lines = ["Interfaces:", plan_interfaces.interfaces_text(plan)]
    rows = [d for d in record.read_decisions(ctx.flow) if d.get("stage") == "plan"]
    if rows:
        lines.append("Decisions made at plan:")
        for row in rows:
            lines.append("- %s -> %s" % (str(row.get("question") or ""), str(row.get("answer_text") or "")))
    return "\n".join(lines)


def _digest_plan_text(ctx: Ctx) -> str:
    """
    The plan as the proposal cache digests it: the units, the plan-stage decisions and the interfaces
    without the addenda this module writes. Settling a fact must not change the key of other drafts.
    """
    plan = ctx.flow.data("plan").get("plan") or {}
    items = [i for i in plan.get("interfaces") or []
             if not (isinstance(i, dict) and isinstance(i.get("addendum"), dict))]
    lines = ["Units:", json.dumps(plan.get("units"), sort_keys=True, default=str),
             "Interfaces:", plan_interfaces.interfaces_text({**plan, "interfaces": items})]
    rows = [d for d in record.read_decisions(ctx.flow) if d.get("stage") == "plan"]
    for row in rows:
        lines.append("- %s -> %s" % (str(row.get("question") or ""), str(row.get("answer_text") or "")))
    return "\n".join(lines)


def ticket_sources(ctx: Ctx) -> Sources:
    """The ticket body, the trusted comments and the plan, for a fact scout to check a fact against."""
    data = ctx.flow.data("plan")
    readable = True
    body: Optional[str] = (data.get("ticket_body") or {}).get("text")
    if body is None:
        try:
            body = str(ctx.provider.get_issue(ctx.issue).body or "")
        except Exception:  # an unreadable ticket is reported to the scout, not treated as "not found"
            readable = False
            body = ""
    comments = str((data.get("comments_block") or {}).get("text", "") or "")
    plan = _plan_text(ctx)
    digest_plan = _digest_plan_text(ctx)
    body, t1 = _cap(str(body))
    comments, t2 = _cap(comments)
    plan, t3 = _cap(plan)
    return Sources(body=body, comments=comments, plan=plan, digest_plan=digest_plan, readable=readable,
                   truncated=t1 or t2 or t3)


def _squash(text: str) -> str:
    return " ".join(text.split())


def verify_quote(sources: Sources, source: str, quote: str) -> bool:
    """True when `quote` really is in the named source. A repo or unnamed source is not checked here."""
    if source in ("repo", ""):
        return True
    needle = _squash(quote or "")
    if len("".join(needle.split())) < 3:
        return False
    if source == "ticket_body":
        return needle in _squash(sources["body"])
    if source == "plan":
        return needle in _squash(sources["plan"])
    if source == "comment":
        for chunk in re.split(r"(?m)^(?=### Comment)", sources["comments"]):
            if not chunk.startswith(_COMMENT_HEAD):
                continue
            header = chunk.splitlines()[0]
            if _NOT_MEMBER in header.lower():
                continue  # a comment from someone who is not a project member never settles a fact
            if needle in _squash(chunk):
                return True
        return False
    return False


def _repo_quote_found(root: Path, quote: str) -> bool:
    """
    True when `quote` (whitespace-squashed) appears in a text file under `root`. The search is bounded by
    file count and file size, skips .git and node_modules, and does not follow symlinks.
    """
    needle = _squash(quote or "")
    if len("".join(needle.split())) < 3:
        return False
    checked = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _REPO_SKIP_DIRS]
        for name in filenames:
            checked += 1
            if checked > _REPO_SEARCH_MAX_FILES:
                return False
            path = Path(dirpath) / name
            try:
                if path.is_symlink() or path.stat().st_size > _REPO_SEARCH_MAX_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if needle in _squash(text):
                return True
    return False


def _fact(ctx: Ctx, q: Dict[str, Any], sources: Optional[Sources] = None, stage: str = "") -> Optional[Answer]:
    """
    One scout call. Answers when the fact is checked in the repo (and, for writing steps, in the ticket,
    its trusted comments or the plan); otherwise None, so the question goes on to a proposal card.

    The contract: a found answer needs a source in _SCOUT_SOURCES. An answer with no source or an unknown
    one is treated as not found, so the question falls through to a card or a proposal. A repo-sourced
    answer must carry a quote or evidence that really appears in the worktree; a ticket, comment or plan
    answer must quote a real passage. The scout's word alone never settles a fact.
    """
    qid = str(q["id"])
    raw = str(ctx.flow.get("worktree") or "")
    cwd = ctx.repo_root
    if raw:
        if Path(raw).is_dir():
            cwd = Path(raw)
    if sources is None:
        ticket_text = comments_text = plan_text = "(not provided for this question)"
        checked = Sources(body="", comments="", plan="", digest_plan="", readable=False, truncated=False)
    else:
        checked = sources
        ticket_text = "The ticket could not be read." if not sources["readable"] else (sources["body"] or "(empty)")
        comments_text = sources["comments"] or "(none)"
        plan_text = sources["plan"] or "(none)"
    prompt = prompts.render("fact_scout", question=json.dumps(_prompt_question(q), indent=2, sort_keys=True),
                            ticket=ticket_text, comments=comments_text, plan=plan_text)
    spec = CallSpec(role="fact_scout", prompt=prompt, schema=schemas.FACT_SCOUT, cwd=cwd, tools=FACT_TOOLS,
                    allowed_tools=FACT_TOOLS, label=qid)
    out = _call(ctx, spec).output or {}
    entries = [e for e in out.get("answers") or [] if isinstance(e, dict)]
    found = next((e for e in entries if e.get("question_id") == qid), entries[0] if len(entries) == 1 else None)
    if found and found.get("found"):
        src = str(found.get("source") or "")
        if src not in _SCOUT_SOURCES:
            return None  # no source, or an unknown one: the answer is unverified, so it is not settled
        quote = str(found.get("quote") or "").strip()
        evidence = str(found.get("evidence") or "").strip()
        if src in _OUTSIDE and not verify_quote(checked, src, quote):
            return None  # the quote is not in the real text: the fact is not settled
        if src == "repo" and not _repo_quote_found(cwd, quote or evidence):
            return None  # no repo evidence that the worktree really contains: the fact is not settled
        opt = _option(q, str(found.get("option_id") or ""))
        shape = str(found.get("answer") or "").strip()
        text = str(opt.get("label") or "") or shape or str(opt.get("id") or "") if opt else shape
        if opt or text:
            label = _REASON_LABEL.get(src, "repository")
            shown = quote or evidence or text or "checked in the repository"
            return Answer(qid, str(opt["id"]) if opt else "", text, "fact",
                          reason='Found in the %s: "%s"' % (label, shown),
                          settled_from=cast(SettledFrom, src), shape=shape)
    return None


def _prompt_question(q: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": q.get("id"), "question": q.get("question"), "context": q.get("context"),
            "kind": q.get("kind"),
            "options": [{"id": o.get("id"), "label": o.get("label"), "consequence": o.get("consequence")}
                        for o in _options(q)],
            "recommended": q.get("recommended")}


def _sources_digest(sources: Optional[Sources]) -> str:
    """A short digest of the ticket body, comments and plan, so a draft is re-made when its sources change."""
    if sources is None:
        return ""
    text = "\n".join([sources["body"], sources["comments"], sources["digest_plan"]])
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def _proposal_key(stage: str, q: Dict[str, Any], sources: Optional[Sources] = None) -> str:
    digest = hashlib.sha1((str(q.get("question") or "") + str(q.get("context") or "")).encode("utf-8")).hexdigest()
    return "%s:%s:%s:%s" % (stage, str(q.get("id") or ""), digest[:10], _sources_digest(sources))


def _propose_parts(qid: str, out: Dict[str, Any], checked: Sources) -> Optional[Dict[str, Any]]:
    """
    The proposer's output as a proposal, or None when it has no parts. A part tagged `ticket` or `plan`
    must carry a quote that really is in that source; otherwise it is downgraded to an invented guess.
    """
    parts: List[Dict[str, Any]] = []
    for p in out.get("parts") or []:
        if not isinstance(p, dict):
            continue
        source = str(p.get("source") or "")
        source = source if source in _SOURCES_OF_PART else "invented"
        is_guess = bool(p.get("is_guess"))
        quote = str(p.get("quote") or "").strip()
        if source == "ticket" and not (verify_quote(checked, "ticket_body", quote)
                                       or verify_quote(checked, "comment", quote)):
            source, is_guess = "invented", True
        elif source == "plan" and not verify_quote(checked, "plan", quote):
            source, is_guess = "invented", True
        is_guess = is_guess or source == "invented"  # one rule: an invented part is always a guess
        parts.append({"name": str(p.get("name") or "").strip(), "value": str(p.get("value") or "").strip(),
                      "source": source, "where": str(p.get("where") or ""), "is_guess": is_guess})
    parts = [p for p in parts if p["name"] and p["value"]]
    if not parts:
        return None
    guesses = [str(g) for g in out.get("guesses") or [] if str(g).strip()]
    return {"question_id": qid, "parts": parts, "guesses": guesses}


def _propose(ctx: Ctx, stage: str, q: Dict[str, Any], sources: Optional[Sources]) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    One proposer call. Returns (proposal, "") or (None, why no proposal could be drafted). Only a proposer
    failure (a runner stop) becomes "no proposal"; a budget, limit, permission or kill stop still stops the flow.
    """
    qid = str(q["id"])
    raw = str(ctx.flow.get("worktree") or "")
    cwd = ctx.repo_root
    if raw and Path(raw).is_dir():
        cwd = Path(raw)
    checked = sources or Sources(body="", comments="", plan="", digest_plan="", readable=False, truncated=False)
    ticket_text = "The ticket could not be read." if not checked["readable"] else (checked["body"] or "(empty)")
    prompt = prompts.render("proposer", question=json.dumps(_prompt_question(q), indent=2, sort_keys=True),
                            ticket=ticket_text, comments=checked["comments"] or "(none)",
                            plan=checked["plan"] or "(none)")
    spec = CallSpec(role="proposer", prompt=prompt, schema=schemas.PROPOSER, cwd=cwd, tools=FACT_TOOLS,
                    allowed_tools=FACT_TOOLS, label=qid)
    try:
        out = _call(ctx, spec).output or {}
    except FlowStop as exc:
        if exc.cls != "runner":
            raise
        return None, exc.reason
    proposal = _propose_parts(qid, out, checked)
    if proposal is None:
        return None, "the proposer returned no parts for it"
    return proposal, ""


def _fact_card_question(stage: str, q: Dict[str, Any], sources: Optional[Sources], proposed: bool) -> Dict[str, Any]:
    """The question as it goes on a proposal card (proposed) or a degraded card (no proposal)."""
    decision = str(q.get("question") or "")
    context = str(q.get("context") or "")
    if sources is not None and not sources["readable"]:
        context = (context + " " if context else "") + "The ticket could not be read; the proposal did not see it."
    third = THIRD_OPTION.get(stage) or THIRD_OPTION["implement"]
    if proposed:
        options = [{"id": "accept", "label": "Accept the proposal",
                    "consequence": "The parts below are used as written and recorded as the answer."},
                   {"id": "accept_changes", "label": "Accept with changes", "needs_text": True,
                    "consequence": "You say what to change; the proposal is used with your changes."},
                   dict(third)]
        recommended = "accept"
        decision = "Proposed answer for: %s" % decision
    else:
        options = [{"id": "provide", "label": "Give the value", "needs_text": True,
                    "consequence": ("You give the exact names, types or wording to use, and that is used "
                                    "as the answer.")},
                   dict(third)]
        recommended = "provide"
    card_q = dict(q)
    card_q.update({"question": decision, "context": context, "options": options, "recommended": recommended,
                   "kind": "risk" if stage == "spec_tests" else "architecture"})
    if stage == "spec_tests":
        card_q["risk"] = "If you leave it untested, nothing proves %s once the code exists." % (
            str(q.get("question") or "").strip().rstrip("?.") or "this")
    return card_q


def _fact_or_propose(ctx: Ctx, stage: str, q: Dict[str, Any], sources: Optional[Sources],
                     cache: Dict[str, Any], propose: bool) -> _Outcome:
    """A fact the scout settles is an answer. Otherwise, when proposing, a proposal card or a degraded card."""
    answer = _fact(ctx, q, sources, stage)
    if answer is not None or not propose:
        return _Outcome(question=q, answer=answer)
    key = _proposal_key(stage, q, sources)
    entry = cache.get(key)
    new: Optional[Tuple[str, Dict[str, Any]]] = None
    # Only a good draft is cached. A cached failure (proposal None) is a miss, so it is retried.
    if not (isinstance(entry, dict) and isinstance(entry.get("proposal"), dict)):
        proposal, reason = _propose(ctx, stage, q, sources)
        if proposal is None:
            reason = reason or "the proposer gave no answer"
            ctx.flow.event("proposal_failed", stage=stage, question=str(q["id"]), reason=reason)
        else:
            new = (key, {"proposal": proposal, "reason": ""})
        entry = {"proposal": proposal, "reason": reason}
    proposal = entry.get("proposal") if isinstance(entry.get("proposal"), dict) else None
    out = _Outcome(question=_fact_card_question(stage, q, sources, proposal is not None),
                   from_fact=True, proposal=proposal, new_proposal=new)
    if proposal is None:
        out.no_proposal = ("I could not draft a suggestion, so please give the value yourself (the exact "
                           "names, types or wording to use).")
    return out


def proposal_text(proposal: Dict[str, Any]) -> str:
    """The proposal's part names and values, one per line, and what is still a guess."""
    lines = ["%s: %s" % (str(p.get("name") or ""), str(p.get("value") or "")) for p in proposal.get("parts") or []
             if isinstance(p, dict)]
    guesses = [str(g) for g in proposal.get("guesses") or [] if str(g).strip()]
    lines.append("Still a guess: %s" % ("; ".join(guesses) if guesses else "nothing"))
    return "\n".join(lines)


def shape_text(proposal: Dict[str, Any], change: str = "") -> str:
    """
    An accepted proposal as shape only: one `name: value` line per part, and a `Changes from you` line
    when the human changed it. No guess wording: the human's acceptance makes the shape a decided contract.
    """
    lines = ["%s: %s" % (str(p.get("name") or ""), str(p.get("value") or "")) for p in proposal.get("parts") or []
             if isinstance(p, dict)]
    if change:
        lines.append("Changes from you: " + change)
    return "\n".join(lines)


def _question_digest(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def _addendum_key(stage: str, card: Dict[str, Any]) -> str:
    """
    The only place an addendum key is built: stage, question id, a digest of the question text and the
    owning unit, all read from the card. Two units that both ask 'q1' keep both addenda.
    """
    qid = str(card.get("id") or "")
    return "%s:%s:%s:%s" % (stage, qid, _question_digest(str(card.get("decision") or "")),
                            str(card.get("unit") or ""))


def amend_plan_interfaces(ctx: Ctx, stage: str, card: Dict[str, Any], answer: Answer) -> None:
    """
    Record an accepted fact or proposal as an addendum to the plan's interfaces, keyed by _addendum_key.
    Re-answering the same card replaces its own addendum, so a repeat call is safe.
    """
    d = ctx.flow.data("plan")
    plan = d.get("plan")
    if not isinstance(plan, dict):
        return
    qid = str(card.get("id") or "")
    key = _addendum_key(stage, card)
    entry = {"name": str(card.get("decision") or "")[:80], "signature": answer.shape or answer.text, "file": "",
             "addendum": {"stage": stage, "question_id": qid, "key": key}}
    items = plan.get("interfaces")
    if not isinstance(items, list):
        items = []
    for i, item in enumerate(items):
        if isinstance(item, dict) and isinstance(item.get("addendum"), dict) and item["addendum"].get("key") == key:
            items[i] = entry
            break
    else:
        items.append(entry)
    plan["interfaces"] = items
    ctx.flow.set_data("plan", d)


_AMEND_OPTIONS = ("accept", "accept_changes", "provide")
_FIXED_TEXT = {
    "leave_untested": "Do not write a test for this; leave it out of the spec tests.",
    "revisit_plan": "Stop: the human asked to revisit the plan.",
}
def _settle_fact_choices(cards: Dict[str, Dict[str, Any]], placed: Dict[str, Dict[str, str]],
                         unplaced: List[str]) -> None:
    """
    Turn the human's choice on each proposal card into the text the asking step will receive (`text`,
    with the guess line) and the shape the plan's interfaces record (`shape`, shape only).
    """
    for cid in list(placed):
        card = cards[cid]
        if not card.get("from_fact"):
            continue
        oid = placed[cid]["option_id"]
        proposal = card.get("proposal") if isinstance(card.get("proposal"), dict) else None
        if oid == "accept":
            if proposal is not None:
                placed[cid]["text"] = proposal_text(proposal)
                placed[cid]["shape"] = shape_text(proposal)
        elif oid in ("accept_changes", "provide"):
            label = next((str(o.get("label") or "") for o in card.get("options") or [] if o.get("id") == oid), "")
            change = placed[cid]["text"].strip()
            if not change or change == label:
                del placed[cid]
                unplaced.append("%s: %s needs your changes in words" % (cid, label))
                continue
            if proposal is not None:
                placed[cid]["text"] = proposal_text(proposal) + "\nChanges from you: " + change
                placed[cid]["shape"] = shape_text(proposal, change)
            else:
                placed[cid]["text"] = change
                placed[cid]["shape"] = change
        elif oid in _FIXED_TEXT:
            placed[cid]["text"] = _FIXED_TEXT[oid]


def revisit_requested(answers: Dict[str, Answer]) -> Optional[Answer]:
    """The first answer that asks to stop and revisit the plan, or None."""
    for answer in answers.values():
        if answer.option_id == "revisit_plan":
            return answer
    return None


def left_untested(answers: Dict[str, Answer]) -> List[Answer]:
    """The answers that leave a behaviour out of the spec tests."""
    return [a for a in answers.values() if a.option_id == "leave_untested"]


def _verdict(ctx: Ctx, q: Dict[str, Any], text: str) -> Dict[str, Any]:
    qid = str(q["id"])
    prompt = prompts.render("principle_resolver", principles=text,
                            question=json.dumps(_prompt_question(q), indent=2, sort_keys=True))
    spec = CallSpec(role="resolver", prompt=prompt, schema=schemas.PRINCIPLE_RESOLVER, cwd=ctx.repo_root,
                    tools=(), label=qid)
    out = _call(ctx, spec).output or {}
    entries = [e for e in out.get("results") or [] if isinstance(e, dict)]
    for entry in entries:
        if entry.get("question_id") == qid:
            return entry
    return entries[0] if len(entries) == 1 else {"outcome": "none"}


_PATH_TOKEN = re.compile(r"[A-Za-z0-9_.*/-]+")


def _protected_named(ctx: Ctx, q: Dict[str, Any]) -> List[str]:
    """Protected paths named by the question or its options (the context is not read: it often cites a spec test)."""
    protected = [str(p) for p in list(ctx.cfg.protected_paths) + list(ctx.flow.get("protected") or [])]
    if not protected:
        return []
    parts = [str(q.get("question") or "")]
    for opt in q.get("options") or []:
        if isinstance(opt, dict):
            parts += [str(opt.get("label") or ""), str(opt.get("consequence") or "")]
    named: List[str] = []
    for token in _PATH_TOKEN.findall(" ".join(parts)):
        token = token.strip(".,;:")
        if ("/" in token or "." in token) and token not in named and gitops.match_any(token, protected):
            named.append(token)
    return named


def _settle(ctx: Ctx, q: Dict[str, Any], driver_kind: str, why: str) -> Optional[Answer]:
    """
    The driver's own answer to a bookkeeping question. A fact goes to the scout. Anything else gets
    the driver's standing rule; no option is picked, because the options were written by a worker
    that did not know the rule.
    """
    if driver_kind == "fact":
        return _fact(ctx, q)
    rule = DRIVER_RULES.get(driver_kind) or DRIVER_RULES["ownership"]
    return Answer(str(q["id"]), "", rule, "driver",
                  reason="%s question, settled by the driver's rule without a card. %s" % (driver_kind or "ownership", why))


def _decide(ctx: Ctx, q: Dict[str, Any], text: str, by_id: Dict[str, Principle],
            owner: Optional[Owner] = None, stage: str = "", sources: Optional[Sources] = None,
            cache: Optional[Dict[str, Any]] = None, propose: bool = False) -> _Outcome:
    out = _Outcome(question=q)
    cache = cache if cache is not None else {}
    kind = str(q.get("kind") or "")
    named = [] if kind in NEVER_BY_PRINCIPLE else _protected_named(ctx, q)
    if named:
        # Whether a protected file may change is never a detail: it goes to the human as a risk.
        kind = "risk"
        q["kind"] = kind
        if not str(q.get("risk") or "").strip():
            q["risk"] = "This question is about a protected path (%s); only you can allow a change there." % ", ".join(named)
    if kind == "fact":
        # Never a principle's or _assume's: a fact the scout cannot find is a proposal card at every trust level.
        return _fact_or_propose(ctx, stage, q, sources, cache, propose)
    if kind not in NEVER_BY_PRINCIPLE and owner is not None:
        bad = unhonourable({"options": _options(q)}, owner)
        if bad:
            # A person cannot be asked to pick something the driver cannot do. An option like this
            # is the mark of a bookkeeping question, so it is settled, not shown.
            out.answer = _settle(ctx, q, "ownership", "Option %s asks to change how the work is split, "
                                 "which cannot be done mid-flow." % ", ".join(bad))
            return out
    # The resolver is asked when a principle might decide it, or when a worker on a unit asked
    # something that would otherwise become a card (its question may be bookkeeping).
    if kind not in NEVER_BY_PRINCIPLE and (by_id or (owner is not None and kind != "detail")):
        verdict = _verdict(ctx, q, text or "(this project has no written principles)")
        if verdict.get("who") == "driver":
            driver_kind = str(verdict.get("driver_kind") or "")
            if driver_kind == "fact":
                return _fact_or_propose(ctx, stage, q, sources, cache, propose)
            if driver_kind in schemas.DRIVER_KINDS:
                out.answer = _settle(ctx, q, driver_kind, str(verdict.get("reason") or ""))
                if out.answer is not None:
                    return out
        pid = str(verdict.get("principle_id") or "")
        principle = by_id.get(pid)
        outcome = verdict.get("outcome")
        if principle is not None and outcome == "revisit":
            out.bearing = [_principle_view(principle)]
            out.revisit = {"principle_id": pid, "why": str(verdict.get("reason") or "")}
            return out
        opt = _option(q, str(verdict.get("option_id") or ""))
        if principle is not None and outcome == "decides" and opt is not None:
            out.bearing = [_principle_view(principle)]
            if ctx.cfg.questions_trust != "normal":
                # Trust has not been earned yet: the principle is advice on the card, not an answer.
                out.principle_pick = {"principle_id": pid, "option_id": str(opt["id"]),
                                      "reason": str(verdict.get("reason") or principle.statement)}
                return out
            out.answer = Answer(str(q["id"]), str(opt["id"]), str(opt.get("label") or ""), "principle",
                                principle_id=pid,
                                reason="; ".join(p for p in (principle.statement, str(verdict.get("reason") or "")) if p))
            assert kind not in NEVER_BY_PRINCIPLE, "a principle answered a %s question" % kind
            return out
    if kind == "detail" and ctx.cfg.questions_trust == "normal":
        out.answer = _assume(q, "a detail no principle decides; the step's recommended option was taken")
    return out


# -- recording -------------------------------------------------------------------------------

def _decision_row(ctx: Ctx, stage: str, card: Dict[str, Any], answer: Answer) -> Dict[str, Any]:
    source = "principle:%s" % answer.principle_id if answer.source == "principle" else answer.source
    return {
        "ts": _now(), "flow": ctx.flow.name, "issue": ctx.issue, "stage": stage, "id": answer.question_id,
        "question": card.get("decision", ""), "kind": card.get("kind", ""), "themes": card.get("themes", []),
        "options": card.get("options", []), "answer": answer.option_id, "answer_text": answer.text,
        "source": source, "reason": answer.reason, "verbatim": answer.verbatim_path, "overruled": False,
    }


def _record(ctx: Ctx, stage: str, card: Dict[str, Any], answer: Answer) -> None:
    record.write_decision(ctx.flow, card, answer, stage)
    principles.append_decision(ctx.repo, _decision_row(ctx, stage, card, answer))


def _by_who(answer: Answer) -> str:
    if answer.source == "principle":
        return "principle %s" % answer.principle_id
    if answer.source == "driver":
        return "the driver (not a question for a person)"
    return answer.source


def _journal_auto(ctx: Ctx, card: Dict[str, Any], answer: Answer) -> None:
    record.journal(ctx.flow, "Question %s (%s) answered by %s: %s. %s"
                   % (answer.question_id, card.get("kind", ""), _by_who(answer), answer.text, answer.reason))


# -- the batch -------------------------------------------------------------------------------

def _batch_path(flow: FlowDir) -> Path:
    return flow.path / "questions.json"


def _save_batch(flow: FlowDir, batch: Dict[str, Any]) -> None:
    atomic_write_text(_batch_path(flow), json.dumps(batch, indent=2, sort_keys=True) + "\n")
    atomic_write_text(flow.path / "questions.md", render_md(batch))


def _load_batch(flow: FlowDir) -> Optional[Dict[str, Any]]:
    return read_json_object(_batch_path(flow))


def open_batch(flow: FlowDir) -> Optional[Dict[str, Any]]:
    """The batch waiting for the human, or None."""
    batch = _load_batch(flow)
    if batch is not None and batch.get("status") == "open":
        return batch
    return None


def resolve(ctx: Ctx, stage: str, questions: List[Dict[str, Any]], repair: Optional[Repair] = None,
            owner: Optional[Owner] = None, propose: bool = False) -> Tuple[Dict[str, Answer], List[Dict[str, Any]]]:
    """
    Resolve a step's questions. Returns the answers reached without the human and the cards that need
    the human; when there are cards, questions.json and questions.md are already written. `owner`
    says which unit's worker asked, so bookkeeping questions can be told from real ones. `propose`
    turns a fact nobody can find into a proposal card (a writing step), drafted at most once.
    """
    if not questions:
        return {}, []
    goal, plist = principles.load_for(ctx)
    text = principles.as_text(goal, plist)
    by_id = {p.id: p for p in plist}
    sources = ticket_sources(ctx) if propose or any(q.get("kind") == "fact" for q in questions) else None
    cache: Dict[str, Any] = ctx.flow.data("proposals") if propose else {}
    with ThreadPoolExecutor(max_workers=max(1, min(MAX_PARALLEL, len(questions)))) as pool:
        outcomes = list(pool.map(
            lambda q: _decide(ctx, q, text, by_id, owner, stage, sources, cache, propose), questions))
    new_drafts = {o.new_proposal[0]: o.new_proposal[1] for o in outcomes if o.new_proposal is not None}
    if new_drafts:
        ctx.flow.set_data("proposals", {**cache, **new_drafts})
    purpose = _purpose(ctx)

    def card_of(o: _Outcome) -> Dict[str, Any]:
        card = build_card(ctx, stage, o.question, o.bearing, o.revisit, purpose, o.principle_pick,
                          from_fact=o.from_fact, proposal=o.proposal, no_proposal=o.no_proposal)
        card["glossary"] = _glossary(card, owner)
        card["unit"] = str((owner or {}).get("unit") or "")
        return card

    waiting = [o for o in outcomes if o.answer is None]
    cards = {str(o.question["id"]): card_of(o) for o in waiting}
    incomplete = [{"id": cid, "missing": card_missing(c, owner)} for cid, c in cards.items() if card_missing(c, owner)]
    if incomplete and repair is not None:
        replacements = {str(r.get("id")): r for r in repair(incomplete) if isinstance(r, dict)}
        for o in waiting:
            cid = str(o.question["id"])
            if cid in replacements and card_missing(cards[cid], owner):
                o.question = replacements[cid]
                cards[cid] = card_of(o)
        incomplete = [{"id": cid, "missing": card_missing(c, owner)} for cid, c in cards.items() if card_missing(c, owner)]
    if incomplete:
        # A risk question whose author left out the risk text is still shown: the human can judge it
        # from the decision and the reason, and a stop here would cost more than the gap.
        for o in waiting:
            cid = str(o.question["id"])
            if card_missing(cards[cid], owner) == ["risk"]:
                o.question = dict(o.question)
                o.question["risk"] = ("The step that asked did not say what would no longer be protected. "
                                      "Its reason: %s" % str(o.question.get("context") or "(none given)"))
                cards[cid] = card_of(o)
        incomplete = [{"id": cid, "missing": card_missing(c, owner)} for cid, c in cards.items() if card_missing(c, owner)]
    if incomplete:
        first = incomplete[0]
        raise FlowStop("runner", "question card %s is missing: %s" % (first["id"], ", ".join(first["missing"])),
                       evidence="; ".join("%s: %s" % (i["id"], ", ".join(i["missing"])) for i in incomplete))

    auto: Dict[str, Answer] = {}
    settled_outside: List[Tuple[Answer, str]] = []
    amendments: List[Tuple[Dict[str, Any], Answer]] = []
    for o in outcomes:
        if o.answer is None:
            continue
        card = card_of(o)
        _record(ctx, stage, card, o.answer)
        _journal_auto(ctx, card, o.answer)
        auto[o.answer.question_id] = o.answer
        src = o.answer.settled_from if propose and o.answer.source == "fact" else ""
        if src in _OUTSIDE:
            amendments.append((card, o.answer))
            settled_outside.append((o.answer, src))
    human_cards = list(cards.values())
    for o in waiting:
        if o.proposal is not None:
            ctx.flow.event("proposal_shown", stage=stage, question=str(o.question["id"]))
    # The plan's addenda come before the batch is saved. The plan may then get ahead of the batch if the
    # process dies before the save; that is safe, because the cards stay open and a re-run re-scouts and
    # re-applies the same keyed addendum.
    for card, answer in amendments:
        amend_plan_interfaces(ctx, stage, card, answer)
    if human_cards:
        batch = {"stage": stage, "created": _now(), "status": "open", "cards": human_cards,
                 "auto": {qid: dataclasses.asdict(a) for qid, a in auto.items()}}
        _save_batch(ctx.flow, batch)
        record.journal(ctx.flow, "Waiting for you at %s: %s." % (
            stage, ", ".join("%s (%s)" % (c["id"], c["kind"]) for c in human_cards)))
    for answer, where in settled_outside:
        record.journal(ctx.flow, "Settled without you: %s (%s): %s" % (answer.question_id, where, answer.text))
    # The events come after the save, so they never report an answer the batch does not hold.
    for answer in auto.values():
        if answer.source == "fact":
            ctx.flow.event("fact_settled", stage=stage, question=answer.question_id,
                           source=answer.settled_from or "repo")
    return auto, human_cards


# -- markdown --------------------------------------------------------------------------------

def _render_card(card: Dict[str, Any]) -> List[str]:
    lines: List[str] = []
    ticket = card.get("ticket") or {}
    kind = str(card.get("kind") or "")
    if kind == "risk":
        lines += ["## [%s] RISK" % card["id"], "", "**Risk:** %s" % card.get("risk", ""), ""]
    else:
        lines += ["## [%s] %s" % (card["id"], kind), ""]
    lines += ["**Ticket:** #%s %s. %s (stage: %s)" % (ticket.get("issue"), ticket.get("title", ""),
                                                     ticket.get("purpose", ""), ticket.get("stage", "")), ""]
    lines += ["**Decision:** %s" % card.get("decision", ""), ""]
    lines += ["**Why it has come up:** %s" % card.get("why", ""), ""]
    if card.get("glossary"):
        lines += ["**Terms:** %s" % card["glossary"], ""]
    proposal = card.get("proposal")
    if isinstance(proposal, dict) and proposal.get("parts"):
        lines += ["**Proposal:**"]
        for p in proposal.get("parts") or []:
            if not isinstance(p, dict):
                continue
            where = str(p.get("where") or "")
            tag = "from %s%s" % (p.get("source"), ", %s" % where if where else "")
            guess = " (guess)" if p.get("source") == "invented" or p.get("is_guess") else ""
            lines.append("- %s: %s%s (%s)" % (p.get("name"), p.get("value"), guess, tag))
        guesses = [str(g) for g in proposal.get("guesses") or [] if str(g).strip()]
        if guesses:
            lines += ["", "**Still a guess:** %s" % "; ".join(guesses)]
        lines.append("")
    if card.get("no_proposal"):
        lines += ["**No proposal:** %s" % card["no_proposal"], ""]
    lines += ["**What changes under each option:**"]
    for opt in card.get("options") or []:
        lines.append("- `%s` %s: %s" % (opt.get("id"), opt.get("label"), opt.get("consequence")))
    lines.append("- Reversible later: %s" % ("yes" if card.get("reversible") else "no"))
    lines += ["", "**What the experts think:**"]
    for e in card.get("experts") or []:
        lines.append("- %s favours `%s`: %s" % (e.get("who"), e.get("favours"), e.get("why")))
    before = card.get("before") or {}
    lines += ["", "**What we decided before** (context only, nothing is pre-selected):"]
    items = before.get("principles") or []
    prior = before.get("decisions") or []
    for p in items:
        lines.append("- Principle %s (%s): %s" % (p.get("id"), p.get("title"), p.get("statement")))
    for d in prior:
        lines.append("- %s, #%s: \"%s\" (%s). %s" % (d.get("date"), d.get("issue"), d.get("answer_text"),
                                                    d.get("source"), d.get("reason")))
    if not items and not prior:
        lines.append("- Nothing relevant on record.")
    revisit = card.get("revisit")
    if revisit:
        lines += ["", "**A principle applies but this may be the exception:** %s. %s"
                  % (revisit.get("principle_id"), revisit.get("why"))]
    lines += ["", "**Recommendation:** `%s`. %s" % (card.get("recommended"), card.get("while_waiting", ""))]
    pick = card.get("principle_pick")
    if pick:
        lines.append("Principle %s points to option `%s`: %s. Nothing is applied until you answer."
                     % (pick.get("principle_id"), pick.get("option_id"),
                        str(pick.get("reason") or "").strip().rstrip(".")))
    lines.append("")
    return lines


def render_md(batch: Dict[str, Any]) -> str:
    """The batch as one readable document, one section per card."""
    cards = [c for c in batch.get("cards") or [] if isinstance(c, dict)]
    lines = ["# Questions waiting for you at %s" % batch.get("stage", ""), "",
             "Reply in your own words, or one line per card as `<card id>: <option id>`.", ""]
    for card in cards:
        if card.get("status") == "answered":
            ans = card.get("answer") or {}
            lines += ["## [%s] answered" % card["id"], "", "%s: %s" % (card.get("decision", ""), ans.get("text", "")), ""]
        else:
            lines += _render_card(card)
    auto = batch.get("auto") or {}
    if auto:
        lines += ["## Settled without you", ""]
        for qid, a in auto.items():
            who = a.get("source", "")
            if who == "principle":
                who = "principle %s" % a.get("principle_id", "")
            lines.append("- %s: %s (%s). %s" % (qid, a.get("text", ""), who, a.get("reason", "")))
        lines.append("")
    return "\n".join(lines)


# -- replies ---------------------------------------------------------------------------------

_FAST_LINE = re.compile(r"^\s*([^\s:=]+)\s*[:=]\s*(\S+)\s*$")


def _fast_path(text: str, cards: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, str]]:
    picked: Dict[str, str] = {}
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None
    for line in lines:
        m = _FAST_LINE.match(line)
        if not m or m.group(1) not in cards:
            return None
        cid, oid = m.group(1), m.group(2)
        if oid not in [o["id"] for o in cards[cid]["options"]]:
            return None
        if picked.get(cid, oid) != oid:
            return None
        picked[cid] = oid
    return picked


def _interpret_items(out: Dict[str, Any], cards: Dict[str, Dict[str, Any]]) -> Tuple[Dict[str, Dict[str, str]], List[str]]:
    """Confident, unambiguous placements from a voice result, and what was left unplaced."""
    unplaced = [str(u) for u in out.get("unplaced") or []]
    seen: Dict[str, List[Dict[str, Any]]] = {}
    for item in out.get("answers") or []:
        seen.setdefault(str(item.get("question_id")), []).append(item)
    placed: Dict[str, Dict[str, str]] = {}
    for cid, items in seen.items():
        card = cards.get(cid)
        if card is None:
            unplaced.append("an answer for an unknown question %s" % cid)
            continue
        keys = {(str(i.get("option_id") or ""), str(i.get("answer") or "")) for i in items}
        if len(keys) > 1:
            unplaced.append("%s: the reply gives conflicting answers" % cid)
            continue
        item = items[0]
        if item.get("confidence") != "high":
            unplaced.append("%s: not sure which answer was meant" % cid)
            continue
        oid = str(item.get("option_id") or "")
        if oid and oid not in [o["id"] for o in card["options"]]:
            unplaced.append("%s: option %s does not exist" % (cid, oid))
            continue
        placed[cid] = {"option_id": oid, "text": str(item.get("answer") or ""),
                       "reason": str(item.get("reason_quote") or "")}
    return placed, unplaced


def apply_reply(ctx: Ctx, text: str) -> Dict[str, Any]:
    """
    Take the human's reply. It is saved verbatim first. Confident answers close their cards;
    anything unplaced or contradictory leaves its card open; directions bind every later step.
    """
    flow = ctx.flow
    rel = record.save_human(flow, text)
    batch = open_batch(flow)
    if batch is None:
        raise RuntimeError("there is no open question batch to answer")
    cards = {str(c["id"]): c for c in batch["cards"] if c.get("status") == "open"}
    if not cards:
        voice.say(flow, text, source="reply")
        return {"answered": [], "still_open": [], "directions": [text],
                "summary": "No questions were open; your words were kept as a direction.", "complete": True}

    directions: List[str] = []
    unplaced: List[str] = []
    fast = _fast_path(text, cards)
    if fast is not None:
        placed = {cid: {"option_id": oid, "text": next(o["label"] for o in cards[cid]["options"] if o["id"] == oid),
                        "reason": ""} for cid, oid in fast.items()}
        record.save_interpretation(flow, rel, {
            "fast_path": True, "directions": [], "unplaced": [],
            "answers": [{"question_id": cid, "option_id": p["option_id"], "answer": p["text"],
                         "reason_quote": "", "confidence": "high"} for cid, p in placed.items()]})
    else:
        out = voice.interpret(ctx, text, list(cards.values()))
        record.save_interpretation(flow, rel, out)
        placed, unplaced = _interpret_items(out, cards)
        directions = [str(d.get("text")) for d in out.get("directions") or [] if isinstance(d, dict) and d.get("text")]

    _settle_fact_choices(cards, placed, unplaced)
    answered: List[str] = []
    stage = str(batch.get("stage") or "")
    amend: List[Tuple[Dict[str, Any], Answer]] = []
    for cid, p in placed.items():
        card = cards[cid]
        answer = Answer(cid, p["option_id"], p["text"], "human", reason=p["reason"], verbatim_path=rel,
                        shape=p.get("shape", ""))
        card["status"] = "answered"
        card["answer"] = dataclasses.asdict(answer)
        _record(ctx, stage, card, answer)
        record.journal(flow, "Question %s answered by you: %s. %s" % (cid, answer.text, answer.reason))
        if card.get("from_fact") and answer.option_id in _AMEND_OPTIONS:
            amend.append((card, answer))
        answered.append(cid)
    for d in directions:
        voice.say(flow, d, source="reply")
        record.journal(flow, "Direction from you: %s" % d)
    # The plan's addenda come before the batch is saved. The plan may get ahead of the batch if the
    # process dies before the save; that is safe, because the cards stay open and a re-run re-applies the
    # same keyed addendum (amends are idempotent).
    for card, answer in amend:
        amend_plan_interfaces(ctx, stage, card, answer)
    _save_batch(flow, batch)
    for card, answer in amend:
        ctx.flow.event("proposal_answered", stage=stage, question=answer.question_id, option=answer.option_id)

    still_open = [cid for cid, c in cards.items() if c.get("status") == "open"]
    lines: List[str] = []
    for cid in answered:
        ans = cards[cid]["answer"]
        quote = ' (you said: "%s")' % ans["reason"] if ans.get("reason") else ""
        lines.append("Recorded %s: %s%s" % (cid, ans["text"], quote))
    for d in directions:
        lines.append("Direction noted, binding on later steps: %s" % d)
    for u in unplaced:
        lines.append("Could not place: %s" % u)
    for cid in still_open:
        lines.append("Still open: %s" % cid)
    if not lines:
        lines.append("Nothing in the reply could be placed.")
    return {"answered": answered, "still_open": still_open, "directions": directions,
            "summary": "\n".join(lines), "complete": not still_open}


# -- consuming -------------------------------------------------------------------------------

def _answers_of(batch: Dict[str, Any]) -> Dict[str, Answer]:
    known = {f.name for f in dataclasses.fields(Answer)}

    def make(raw: Dict[str, Any]) -> Answer:
        return Answer(**{k: v for k, v in raw.items() if k in known})

    answers: Dict[str, Answer] = {}
    for qid, raw in (batch.get("auto") or {}).items():
        answers[str(qid)] = make(raw)
    for card in batch["cards"]:
        answers[str(card["id"])] = make(card["answer"])
    return answers


def peek_answers(ctx: Ctx, stage: str) -> Dict[str, Answer]:
    """
    The answers of a stage's batch if every card is answered, without consuming it. {} otherwise.
    Lets a stage check for a revisit stop before take_answers marks the batch consumed.
    """
    batch = open_batch(ctx.flow)
    if batch is None or batch.get("stage") != stage:
        return {}
    if any(c.get("status") == "open" for c in batch["cards"]):
        return {}
    return _answers_of(batch)


def take_answers(ctx: Ctx, stage: str) -> Dict[str, Answer]:
    """Every answer for a stage's batch, auto and human. Marks the batch consumed."""
    batch = open_batch(ctx.flow)
    if batch is None or batch.get("stage") != stage:
        return {}
    waiting = [str(c["id"]) for c in batch["cards"] if c.get("status") == "open"]
    if waiting:
        raise RuntimeError("questions still open at %s: %s" % (stage, ", ".join(waiting)))
    answers = _answers_of(batch)
    batch["status"] = "consumed"
    _save_batch(ctx.flow, batch)
    return answers


def answers_for_prompt(answers: Dict[str, Answer]) -> str:
    """Plain text for resuming a step: one block per question."""
    blocks: List[str] = []
    for qid, a in answers.items():
        blocks.append("\n".join([
            "Question %s" % qid,
            "  Chosen option: %s" % (a.option_id or "(none; free-text answer)"),
            "  Answer: %s" % a.text,
            "  Decided by: %s" % _by_who(a),
            "  Reason: %s" % (a.reason or "(none given)"),
        ]))
    return "\n\n".join(blocks)
