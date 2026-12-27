"""
The epic matcher and sweep (docs/tower/USING.md "Epic groups"): one model call that says whether a ruling already decides
a new question (`judge`, `consult`), and the sweep that re-checks an epic group's parked cards after a new
ruling. Cards are re-checked only against rulings they have not seen. The ledger it reads lives in epic_rulings.
"""

import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, cast

from scripts.flow3 import inbox, prompts, questions, record, schemas
from scripts.flow3.context import Ctx
from scripts.flow3.epic_rulings import (RULING_ID, EpicNote, Ruling, active_rulings, group_of, is_free_text,
                                        ledger_version, read_rulings)
from scripts.flow3.repoconfig import EpicAnswers
from scripts.flow3.state import FlowDir
from scripts.flow3.types import Answer, CallSpec, FlowStop

# Kinds an earlier answer never settles: the human sees the card, with the earlier answer beside it.
NEVER_REUSED = ("risk", "purpose")
# Kinds an earlier answer may settle (the allowlist: every question kind in schemas.py except NEVER_REUSED).
REUSABLE_KINDS = ("architecture", "behaviour", "detail", "fact")
# The matcher prompt gets every stated rule plus at most 20 answered rulings a call, oldest first. What
# does not fit is checked on a later pass: a card is marked checked only up to the last ruling it was shown.
MAX_PROMPT_RULINGS = 20
# A card whose matcher call failed is tried again after this long, at most this many times for one ledger
# version. After that it is left for the human until a new ruling arrives.
MATCHER_RETRY_SECS = 60.0
MATCHER_MAX_TRIES = 5
# The most matcher calls one `epic sweep` pass makes.
SWEEP_CALLS_PER_PASS = 8

BuildCtx = Callable[[FlowDir], Ctx]
Launch = Callable[[List[str], Path], int]
# What the matcher concluded for one question: an answer to apply, or a note for the card, or neither.
Verdict = Tuple[Optional[Answer], Optional[EpicNote]]


def _mode(ctx: Ctx) -> EpicAnswers:
    return ctx.cfg.questions_epic_answers


def _ruling_view(row: Ruling) -> Dict[str, Any]:
    if row.get("source") == "stated":
        return {"id": row.get("id"), "stated_rule": row.get("answer_text")}
    if is_free_text(row):
        return {"id": row.get("id"), "ticket": "#%s" % row.get("issue"), "kind": row.get("kind"),
                "question": row.get("question"), "free_text": True, "their_words": row.get("answer_text"),
                "note": "no option was chosen; context only, never an answer"}
    return {"id": row.get("id"), "ticket": "#%s" % row.get("issue"), "kind": row.get("kind"),
            "question": row.get("question"), "options": row.get("options"),
            "chosen_option": row.get("answer"), "answer": row.get("answer_text"),
            "their_words": row.get("reason")}


def _options_view(raw: Any) -> List[Dict[str, str]]:
    """Options as the matcher reads them: string id, label and consequence; anything not a dict is dropped."""
    return [{"id": str(o.get("id") or ""), "label": str(o.get("label") or ""),
             "consequence": str(o.get("consequence") or ""),
             **({"risk": str(o["risk"])} if o.get("risk") else {})}
            for o in raw or [] if isinstance(o, dict)]


def _human_only(item: Dict[str, Any]) -> Dict[str, Any]:
    """The `must_ask` mark of a card the driver built for the human alone: it gets a note, never an answer."""
    return {"must_ask": True} if item.get("must_ask") is True else {}


def view_of_question(q: Dict[str, Any]) -> Dict[str, Any]:
    """A question as a step returned it, in the shape the matcher reads."""
    return {**_human_only(q), "id": str(q.get("id") or ""), "kind": str(q.get("kind") or ""),
            "question": str(q.get("question") or ""), "context": str(q.get("context") or ""),
            "options": _options_view(q.get("options"))}


def _view_of_card(card: Dict[str, Any]) -> Dict[str, Any]:
    return {**_human_only(card), "id": str(card.get("id") or ""), "kind": str(card.get("kind") or ""),
            "question": str(card.get("decision") or ""), "context": str(card.get("why") or ""),
            "options": _options_view(card.get("options"))}


def _said(row: Ruling) -> str:
    """One ruling in a sentence a person can check."""
    if row.get("source") == "stated":
        return 'your rule %s: "%s"' % (row.get("id"), row.get("answer_text"))
    return 'your answer %s on #%s to "%s": "%s"' % (row.get("id"), row.get("issue"), row.get("question"),
                                                    row.get("answer_text"))


def _fenced(text: str) -> str:
    """Inserted text with any literal closing tag of the prompt's data blocks made harmless."""
    return text.replace("</rulings>", "<rulings>").replace("</question>", "<question>")


def _suffix(row: Ruling) -> Optional[int]:
    """The numeric part of an epic ruling id (R7 is 7), or None when the id is not one (a flow ruling's plain
    question id such as `r1-3`, #1117 F27)."""
    match = RULING_ID.match(str(row.get("id") or ""))
    return int(match.group(1)) if match else None


def _window(rulings: List[Ruling]) -> Tuple[List[Ruling], int]:
    """
    What one matcher call is shown: every stated rule and the oldest MAX_PROMPT_RULINGS answered rulings,
    order kept. Also returns the version this covers in full when some answered rulings were left out, or 0 when
    nothing was left out. For epic rulings the version is the ledger's (every ruling up to it was shown). For a
    flow's own rulings (ids with no ruling number, given oldest first; flow_rulings.rulings_of) the order is their
    position and the version is the number of answers shown, so a new answer always makes a new version.
    """
    answered = [r for r in rulings if r.get("source") != "stated"]
    numbered = all(_suffix(r) is not None for r in answered)
    if numbered:
        answered.sort(key=lambda r: _suffix(r) or 0)
    if len(answered) <= MAX_PROMPT_RULINGS:
        return rulings, 0
    oldest = set(str(r.get("id")) for r in answered[:MAX_PROMPT_RULINGS])
    shown = [r for r in rulings if r.get("source") == "stated" or str(r.get("id")) in oldest]
    nxt = _suffix(answered[MAX_PROMPT_RULINGS])
    return shown, (nxt - 1) if numbered and nxt is not None else MAX_PROMPT_RULINGS


def _tries(card: Dict[str, Any], version: int) -> Tuple[int, float]:
    """Failed matcher tries for this card at this ledger version, and when the last one was (epoch seconds)."""
    raw = card.get("epic_tries")
    if not isinstance(raw, dict):
        return 0, 0.0
    try:
        if int(raw.get("version") or 0) != version:
            return 0, 0.0  # a new ruling arrived since: the count starts again
        return int(raw.get("count") or 0), float(raw.get("last") or 0.0)
    except (TypeError, ValueError):
        return 0, 0.0


def _given_up(card: Dict[str, Any], version: int) -> bool:
    return _tries(card, version)[0] >= MATCHER_MAX_TRIES


def _kept_note(card: Dict[str, Any], active_ids: List[str]) -> Optional[EpicNote]:
    """The card's existing note, when the ruling it points to is still in force; otherwise None."""
    note = card.get("earlier")
    if isinstance(note, dict) and str(note.get("ruling_id") or "") in active_ids:
        return cast(EpicNote, dict(note))
    return None


def _agrees(ruling: Ruling, option: Dict[str, str]) -> bool:
    """
    The option the human chose in an answered ruling and the option being applied name the same choice:
    by id, or by label (case-insensitive, stripped) when the ids differ. Nothing to compare is no agreement.
    """
    if is_free_text(ruling):
        return False
    chosen_id = str(ruling.get("answer") or "")
    chosen = next((o for o in _options_view(ruling.get("options")) if chosen_id and o["id"] == chosen_id), None)
    if chosen is None:
        return False
    if chosen["id"] == option["id"]:
        return True
    if chosen["label"].strip() and option["label"].strip():
        return chosen["label"].strip().lower() == option["label"].strip().lower()
    return False


def _may_apply(kind: str, ruling: Ruling, option: Dict[str, str]) -> bool:
    """Whether a ruling may answer a question outright. Anything not clearly allowed is a note instead."""
    if kind not in REUSABLE_KINDS:
        return False
    if ruling.get("source") == "stated":
        return True
    ruling_kind = str(ruling.get("kind") or "")
    if ruling_kind not in REUSABLE_KINDS or ruling_kind != kind:
        return False
    # An answer in the human's own words, with no option chosen, names no choice to carry over: it is
    # shown beside the question as a note and never applied (_agrees is False with nothing to compare).
    return _agrees(ruling, option)


def judge_checked(ctx: Ctx, rulings: List[Ruling], view: Dict[str, Any], mode: EpicAnswers,
                  journal: bool = True) -> Tuple[Optional[Answer], Optional[EpicNote], bool]:
    """
    Ask the matcher whether a ruling decides this question. Returns an answer to apply (high confidence,
    mode `apply`, a kind that may be reused), or a note for the card, or neither, and whether the check
    ran: False only when the matcher call itself failed (a stop, or an OSError or ValueError from it). A
    failed call is neither answer nor note: the question simply goes to the human, and the check is
    retried on a later pass. Only the rulings in `_window(rulings)` are shown; the caller marks the
    question checked no further than that. With `journal` False the failure is not journaled (the sweep
    journals its own, once).
    """
    if mode == "off" or not rulings:
        return None, None, True
    rulings = _window(rulings)[0]
    qid = str(view.get("id") or "")
    prompt = prompts.render("epic_matcher",
                            rulings=_fenced(json.dumps([_ruling_view(r) for r in rulings], indent=2, sort_keys=True)),
                            question=_fenced(json.dumps(view, indent=2, sort_keys=True)))
    spec = CallSpec(role="epic_matcher", prompt=prompt, schema=schemas.EPIC_MATCHER, cwd=ctx.repo_root,
                    tools=(), label=qid)
    try:
        out = questions.model_call(ctx, spec).output or {}
    except (FlowStop, OSError, ValueError) as exc:
        if journal:
            why_not = exc.reason if isinstance(exc, FlowStop) else "%s: %s" % (type(exc).__name__, exc)
            record.journal(ctx.flow, "Could not check question %s against the epic's earlier answers (%s); "
                                     "it is left for you and will be checked again." % (qid, why_not))
        return None, None, False
    confidence = str(out.get("confidence") or "none")
    ruling = next((r for r in rulings if str(r.get("id")) == str(out.get("ruling_id") or "")), None)
    if ruling is None or confidence not in ("high", "low"):
        return None, None, True
    option = next((o for o in view.get("options") or [] if o.get("id") == str(out.get("option_id") or "")), None)
    free_text = is_free_text(ruling)
    if free_text:
        option = None  # the person named no option, so the note names none either
    why = str(out.get("reason") or "").strip()
    kind = str(view.get("kind") or "")
    if (mode == "apply" and confidence == "high" and option is not None and not view.get("must_ask")
            and view.get("human_only") is not True and _may_apply(kind, ruling, option)):
        reason = "Taken from %s. %s" % (_said(ruling), why)
        return Answer(qid, str(option["id"]), str(option.get("label") or ""), "epic",
                      reason=reason.strip(), ruling_id=str(ruling.get("id"))), None, True
    return None, cast(EpicNote, {
        "ruling_id": str(ruling.get("id")), "issue": ruling.get("issue") or 0,
        "source": str(ruling.get("source") or ""), "question": str(ruling.get("question") or ""),
        "answer_text": str(ruling.get("answer_text") or ""),
        "option_id": str(option["id"]) if option is not None else "", "confidence": confidence, "reason": why,
        **({"free_text": True} if free_text else {}),
    }), True


def judge(ctx: Ctx, rulings: List[Ruling], view: Dict[str, Any], mode: EpicAnswers) -> Verdict:
    """
    Ask the matcher whether a ruling decides this question: an answer to apply, or a note for the card,
    or neither. A failed call is neither (see judge_checked, which also says whether the check ran).
    """
    answer, note, _ = judge_checked(ctx, rulings, view, mode)
    return answer, note


def consult(ctx: Ctx, q: Dict[str, Any]) -> Tuple[Optional[Answer], Optional[EpicNote], int]:
    """
    For the resolver, before a question becomes a card: the verdict, and the ledger version it was
    checked against (0 when the ticket is in no epic group, reuse is off, or the check could not run; a failed
    check is retried on a later pass). Never raises for ledger or registry read trouble: that is journaled
    and the question goes to the human.
    """
    qid = str(q.get("id") or "")
    try:
        mode = _mode(ctx)
        if mode == "off":
            return None, None, 0
        doc = group_of(ctx.repo, ctx.issue)
        if doc is None:
            return None, None, 0
        rows = read_rulings(str(doc["repo"]), str(doc["id"]))
        if not rows:
            return None, None, 0
        active = active_rulings(rows)
        answer, note, checked = judge_checked(ctx, active, view_of_question(q), mode)
        # When the prompt could not hold every ruling, the question is checked only up to the last one
        # shown; the sweep checks the card against the rest.
        return answer, note, (_window(active)[1] or ledger_version(rows)) if checked else 0
    except (OSError, ValueError) as exc:
        try:
            record.journal(ctx.flow, "epic_consult_failed: could not check question %s against the epic's "
                                     "earlier answers (%s); it is left for you." % (qid, exc))
        except OSError:
            pass  # the journal itself is unwritable; the question still goes to the human
        return None, None, 0


# -- the sweep -------------------------------------------------------------------------------

def _open_cards(flow: FlowDir) -> List[Dict[str, Any]]:
    batch = questions.open_batch(flow)
    return [c for c in (batch or {}).get("cards") or [] if isinstance(c, dict) and c.get("status") == "open"]


def _parked_on_questions(flow: Optional[FlowDir]) -> bool:
    return flow is not None and flow.flow_state().status == "waiting_human" and not inbox.is_running(flow)


def unchecked(doc: Dict[str, Any]) -> List[int]:
    """
    Issues whose open cards have not been checked against the newest ruling. A card the matcher has
    failed on MATCHER_MAX_TRIES times at this ledger version does not count: it is left for the human.
    """
    repo = str(doc["repo"])
    version = ledger_version(read_rulings(repo, str(doc["id"])))
    out: List[int] = []
    if not version:
        return out
    for t in doc.get("tickets") or []:
        issue = int(t["issue"])
        try:
            flow = FlowDir.find(repo, issue)
            if flow is not None and _parked_on_questions(flow) and any(
                    int(c.get("epic_checked") or 0) < version and not _given_up(c, version)
                    for c in _open_cards(flow)):
                out.append(issue)
        except Exception:  # an unreadable flow (any shape) is shown as unreadable on the board; the others still settle (D29)
            continue
    return out


def _member(repo: str, gid: str, issue: int) -> bool:
    """An epic group's ticket is swept only while it is still in that group: a ticket moved to another epic,
    or whose epic closed, while a sweep ran must never take this group's rulings."""
    return (group_of(repo, issue) or {}).get("id") == gid


def sweep(doc: Dict[str, Any], build_ctx: BuildCtx, launch: Launch,
          max_calls: Optional[int] = None, now: Optional[float] = None,
          answer_only: bool = False) -> List[str]:
    """
    Re-check every parked ticket's open cards against the rulings they have not seen. A card that a
    ruling decides is answered; a ticket whose last card was answered this way is sent on, unless
    `answer_only` (Tower's sweep, which leaves resuming to its answered heal). A card whose
    matcher call failed is left unchecked and tried again after MATCHER_RETRY_SECS, at most
    MATCHER_MAX_TRIES times; then it is left for the human until a new ruling arrives. The first failure
    and the last are journaled and logged, the ones between are not. A card with more unseen rulings than
    one prompt holds is marked checked only up to the last ruling shown, and the next pass shows it the
    rest. When `max_calls` is given, at most that many matcher calls are made; the cards beyond stay
    unchecked for the next pass. Returns one line per thing done, for the sweep log. One ticket's failure
    never stops the others. `now` is the current time in epoch seconds (a test seam).
    """
    moment = time.time() if now is None else now
    repo, gid = str(doc["repo"]), str(doc["id"])
    rows = read_rulings(repo, gid)
    version = ledger_version(rows)
    lines: List[str] = []
    if not version:
        return lines
    active = active_rulings(rows)
    active_ids = [str(r.get("id")) for r in active]
    calls = 0
    for issue in unchecked(doc):
        if max_calls is not None and calls >= max_calls:
            break
        flow = FlowDir.find(repo, issue)
        if flow is None or not _member(repo, gid, issue):
            continue
        try:
            ctx = build_ctx(flow)
            mode = _mode(ctx)
            # The batch as read now: apply_epic refuses it if the batch or a card's text has changed since.
            batch = questions.open_batch(flow) or {}
            created = str(batch.get("created") or "")
            # A human-only card (a suitability check card) is never ruled on: only the human answers it.
            open_cards = [c for c in batch.get("cards") or [] if isinstance(c, dict) and c.get("status") == "open"
                          and c.get("human_only") is not True]
            texts = {str(c.get("id") or ""): str(c.get("decision") or "") for c in open_cards}
            results: Dict[str, Verdict] = {}
            versions: Dict[str, int] = {}
            tries: Dict[str, Dict[str, object]] = {}
            for card in open_cards:
                checked_at = int(card.get("epic_checked") or 0)
                if checked_at >= version:
                    continue
                cid = str(card.get("id") or "")
                others = [r for r in active if not (r.get("flow") == flow.name and r.get("question_id") == cid)
                          and (_suffix(r) or 0) > checked_at]
                kept = _kept_note(card, active_ids)
                if not others:
                    # Nothing new to check against: the card is checked at this version, and its note stays.
                    results[cid] = (None, kept)
                    continue
                failures, last = _tries(card, version)
                if failures >= MATCHER_MAX_TRIES or (failures and moment - last < MATCHER_RETRY_SECS):
                    continue  # given up at this version, or too soon to try again (not in results)
                if max_calls is not None and calls >= max_calls:
                    break  # left unchecked (not in results): the next pass checks it
                calls += 1
                shown, covered = _window(others)
                answer, note, checked = judge_checked(ctx, shown, _view_of_card(card), mode, journal=False)
                if checked:
                    results[cid] = (answer, kept if answer is None and note is None else note)
                    if covered:
                        versions[cid] = covered  # more rulings than one prompt holds: the rest next pass
                else:
                    # Left out of results: its epic_checked stays, so it is retried.
                    tries[cid] = {"version": version, "count": failures + 1, "last": moment}
            if not _member(repo, gid, issue):  # left the group while the matcher ran
                continue
            done = questions.apply_epic(ctx, results, version, created, texts, active_ids, versions, tries)
            for cid in done["answered"]:
                lines.append("#%d %s answered from an earlier answer" % (issue, cid))
            for cid, tried in tries.items():
                said = ""
                if tried["count"] == 1:
                    said = "could not be checked against the epic's earlier answers; will retry"
                if tried["count"] == MATCHER_MAX_TRIES:
                    said = ("could not be checked against the epic's earlier answers after %d tries; it is "
                            "left for you until a new ruling arrives" % MATCHER_MAX_TRIES)
                if said:
                    lines.append("#%d %s %s" % (issue, cid, said))
                    record.journal(flow, "Question %s %s." % (cid, said))
            if done["complete"] and done["answered"] and _parked_on_questions(flow):
                if answer_only:  # Tower's answered heal resumes it, within max_running
                    lines.append("#%d every question is answered" % issue)
                else:
                    launch(["drive", repo, str(issue), "answered"], flow.path / "driver.log")
                    lines.append("#%d every question is answered; sent on" % issue)
        except Exception as exc:  # one ticket's trouble is logged and the rest are still swept
            lines.append("#%d sweep failed: %s: %s" % (issue, type(exc).__name__, exc))
            try:
                questions.mark_epic_checked(flow, version)  # checked once per ledger version, pass or fail
            except OSError:
                pass
    return lines
