"""
The epic matcher and sweep (docs/v3/EPIC.md): one model call that says whether a ruling already decides
a new question (`judge`, `consult`), and the sweep that re-checks a fleet's parked cards after a new
ruling. The ledger it reads lives in epic_rulings.
"""

import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, cast

from scripts.flow3 import inbox, prompts, questions, record, schemas
from scripts.flow3.context import Ctx
from scripts.flow3.epic_rulings import EpicNote, Ruling, active_rulings, fleet_of, read_rulings
from scripts.flow3.state import FlowDir
from scripts.flow3.types import Answer, CallSpec, FlowStop

# Kinds an earlier answer never settles: the human sees the card, with the earlier answer beside it.
NEVER_REUSED = ("risk", "purpose")
MODES = ("apply", "suggest", "off")

BuildCtx = Callable[[FlowDir], Ctx]
Launch = Callable[[List[str], Path], int]
# What the matcher concluded for one question: an answer to apply, or a note for the card, or neither.
Verdict = Tuple[Optional[Answer], Optional[EpicNote]]


def _mode(ctx: Ctx) -> str:
    mode = str(getattr(ctx.cfg, "questions_epic_answers", "apply") or "apply")
    return mode if mode in MODES else "apply"


def _ruling_view(row: Ruling) -> Dict[str, Any]:
    if row.get("source") == "stated":
        return {"id": row.get("id"), "stated_rule": row.get("answer_text")}
    return {"id": row.get("id"), "ticket": "#%s" % row.get("issue"), "kind": row.get("kind"),
            "question": row.get("question"), "options": row.get("options"),
            "chosen_option": row.get("answer"), "answer": row.get("answer_text"),
            "their_words": row.get("reason")}


def _options_view(raw: Any) -> List[Dict[str, str]]:
    """Options as the matcher reads them: string id, label and consequence; anything not a dict is dropped."""
    return [{"id": str(o.get("id") or ""), "label": str(o.get("label") or ""),
             "consequence": str(o.get("consequence") or "")}
            for o in raw or [] if isinstance(o, dict)]


def _view_of_question(q: Dict[str, Any]) -> Dict[str, Any]:
    """A question as a step returned it, in the shape the matcher reads."""
    return {"id": str(q.get("id") or ""), "kind": str(q.get("kind") or ""),
            "question": str(q.get("question") or ""), "context": str(q.get("context") or ""),
            "options": _options_view(q.get("options"))}


def _view_of_card(card: Dict[str, Any]) -> Dict[str, Any]:
    return {"id": str(card.get("id") or ""), "kind": str(card.get("kind") or ""),
            "question": str(card.get("decision") or ""), "context": str(card.get("why") or ""),
            "options": _options_view(card.get("options"))}


def _said(row: Ruling) -> str:
    """One ruling in a sentence a person can check."""
    if row.get("source") == "stated":
        return 'your rule %s: "%s"' % (row.get("id"), row.get("answer_text"))
    return 'your answer %s on #%s to "%s": "%s"' % (row.get("id"), row.get("issue"), row.get("question"),
                                                    row.get("answer_text"))


def judge(ctx: Ctx, rulings: List[Ruling], view: Dict[str, Any], mode: str) -> Verdict:
    """
    Ask the matcher whether a ruling decides this question. Returns an answer to apply (high confidence,
    mode `apply`, a kind that may be reused), or a note for the card, or neither. A failed call is
    neither: the question simply goes to the human.
    """
    if mode == "off" or not rulings:
        return None, None
    qid = str(view.get("id") or "")
    prompt = prompts.render("epic_matcher",
                            rulings=json.dumps([_ruling_view(r) for r in rulings], indent=2, sort_keys=True),
                            question=json.dumps(view, indent=2, sort_keys=True))
    spec = CallSpec(role="epic_matcher", prompt=prompt, schema=schemas.EPIC_MATCHER, cwd=ctx.repo_root,
                    tools=(), label=qid)
    try:
        out = questions.model_call(ctx, spec).output or {}
    except FlowStop as stop:
        record.journal(ctx.flow, "Could not check question %s against the fleet's earlier answers (%s); "
                                 "it is left for you." % (qid, stop.reason))
        return None, None
    confidence = str(out.get("confidence") or "none")
    ruling = next((r for r in rulings if str(r.get("id")) == str(out.get("ruling_id") or "")), None)
    if ruling is None or confidence not in ("high", "low"):
        return None, None
    option = next((o for o in view.get("options") or [] if o.get("id") == str(out.get("option_id") or "")), None)
    why = str(out.get("reason") or "").strip()
    kind = str(view.get("kind") or "")
    reusable = kind not in NEVER_REUSED and str(ruling.get("kind") or "") not in NEVER_REUSED
    if mode == "apply" and confidence == "high" and option is not None and reusable:
        reason = "Taken from %s. %s" % (_said(ruling), why)
        return Answer(qid, str(option["id"]), str(option.get("label") or ""), "epic",
                      reason=reason.strip(), ruling_id=str(ruling.get("id"))), None
    return None, cast(EpicNote, {
        "ruling_id": str(ruling.get("id")), "issue": ruling.get("issue") or 0,
        "source": str(ruling.get("source") or ""), "question": str(ruling.get("question") or ""),
        "answer_text": str(ruling.get("answer_text") or ""),
        "option_id": str(option["id"]) if option is not None else "", "confidence": confidence, "reason": why,
    })


def consult(ctx: Ctx, q: Dict[str, Any]) -> Tuple[Optional[Answer], Optional[EpicNote], int]:
    """
    For the resolver, before a question becomes a card: the verdict, and the ledger version it was
    checked against (0 when the ticket is in no fleet or reuse is off).
    """
    mode = _mode(ctx)
    if mode == "off":
        return None, None, 0
    doc = fleet_of(ctx.repo, ctx.issue)
    if doc is None:
        return None, None, 0
    rows = read_rulings(str(doc["repo"]), str(doc["id"]))
    if not rows:
        return None, None, 0
    answer, note = judge(ctx, active_rulings(rows), _view_of_question(q), mode)
    return answer, note, len(rows)


# -- the sweep -------------------------------------------------------------------------------

def _open_cards(flow: FlowDir) -> List[Dict[str, Any]]:
    batch = questions.open_batch(flow)
    return [c for c in (batch or {}).get("cards") or [] if isinstance(c, dict) and c.get("status") == "open"]


def _parked_on_questions(flow: Optional[FlowDir]) -> bool:
    return flow is not None and flow.flow_state().status == "waiting_human" and not inbox.is_running(flow)


def unchecked(doc: Dict[str, Any]) -> List[int]:
    """Issues whose open cards have not been checked against the newest ruling."""
    repo = str(doc["repo"])
    version = len(read_rulings(repo, str(doc["id"])))
    out: List[int] = []
    if not version:
        return out
    for t in doc.get("tickets") or []:
        issue = int(t["issue"])
        flow = FlowDir.find(repo, issue)
        if flow is not None and _parked_on_questions(flow) and any(
                int(c.get("epic_checked") or 0) < version for c in _open_cards(flow)):
            out.append(issue)
    return out


def sweep(doc: Dict[str, Any], build_ctx: BuildCtx, launch: Launch) -> List[str]:
    """
    Re-check every parked ticket's open cards against the rulings they have not seen. A card that a
    ruling decides is answered; a ticket whose last card was answered this way is sent on. Returns
    one line per thing done, for the fleet log. One ticket's failure never stops the others.
    """
    repo, fid = str(doc["repo"]), str(doc["id"])
    rows = read_rulings(repo, fid)
    version = len(rows)
    lines: List[str] = []
    if not version:
        return lines
    active = active_rulings(rows)
    for issue in unchecked(doc):
        flow = FlowDir.find(repo, issue)
        if flow is None:
            continue
        try:
            ctx = build_ctx(flow)
            mode = _mode(ctx)
            results: Dict[str, Verdict] = {}
            for card in _open_cards(flow):
                if int(card.get("epic_checked") or 0) >= version:
                    continue
                cid = str(card.get("id") or "")
                others = [r for r in active if not (r.get("flow") == flow.name and r.get("question_id") == cid)]
                results[cid] = judge(ctx, others, _view_of_card(card), mode)
            done = questions.apply_epic(ctx, results, version)
            for cid in done["answered"]:
                lines.append("#%d %s answered from an earlier answer" % (issue, cid))
            if done["complete"] and done["answered"] and _parked_on_questions(flow):
                launch(["drive", repo, str(issue), "answered"], flow.path / "driver.log")
                lines.append("#%d every question is answered; sent on" % issue)
        except Exception as exc:  # one ticket's trouble is logged and the rest are still swept
            lines.append("#%d sweep failed: %s: %s" % (issue, type(exc).__name__, exc))
            try:
                questions.mark_epic_checked(flow, version)  # checked once per ledger version, pass or fail
            except OSError:
                pass
    return lines


def stalled_answered(doc: Dict[str, Any], grace_secs: float, now: Optional[float] = None) -> List[FlowDir]:
    """Parked tickets whose batch is fully answered but that no driver has picked up for `grace_secs`."""
    moment = time.time() if now is None else now
    out: List[FlowDir] = []
    for t in doc.get("tickets") or []:
        flow = FlowDir.find(str(doc["repo"]), int(t["issue"]))
        if flow is None or not _parked_on_questions(flow):
            continue
        batch = questions.open_batch(flow)
        if batch is None or not batch.get("cards") or _open_cards(flow):
            continue
        try:
            age = moment - (flow.path / "questions.json").stat().st_mtime
        except OSError:
            continue
        if age >= grace_secs:
            out.append(flow)
    return out
