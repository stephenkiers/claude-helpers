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
import fcntl
import hashlib
import importlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AbstractSet, Any, Callable, Dict, Final, FrozenSet, Iterable, Iterator, List, Literal, Mapping, Optional, Sequence, Set, Tuple, TypedDict, cast

from scripts.flow3 import (consensus, finding_route, flow_rulings, gitops, panel_decided, plan_interfaces, principles,
                           prompts, record, repoconfig, runner, schemas, stakes, voice)
from scripts.flow3.context import Ctx
from scripts.flow3.epic_rulings import Ruling
from scripts.flow3.principles import Principle
from scripts.flow3.state import FlowDir
from scripts.flow3.types import (ABSENT_CALL, ABSENT_NO_POSITIONS, ABSENT_WITHDRAWN, SETTLED_FROM, AbsentCode, Answer,
                                 CallResult, CallSpec, FlowStop, SettledFrom, absent_code, absent_text)
from scripts.workflow.fsutil import LockHeld, atomic_write_text, nonblocking_flock, read_json_object

MAX_PARALLEL = 4
# A principle may never answer these (PLAN.md section 6).
NEVER_BY_PRINCIPLE = stakes.NEVER_LOW  # one list (#1117 F29): never settled by a principle or on stakes
# Keys only the driver sets on a question (never taken from model output); see strip_driver_fields.
DRIVER_OWNED_FIELDS = ("must_ask", "human_only", "panel", "low_stakes", "basis_verified", "no_low_stakes", "no_merge",
                       "private_security", "open_reason", "followup_of", "refused_options")
# The review step adds this option to a merged card (one covering several findings). Choosing it re-asks the
# covered findings one by one; it is not a decision and is never written to the principles ledger.
SPLIT_OPTION = "split"
# "What we decided before": fetch this many rows, collapse identical ones with a count, then show this many.
PRIOR_SHOWN = 5
PRIOR_FETCH = 50
FACT_TOOLS = ("Read", "Grep", "Glob")

Repair = Callable[[List[Dict[str, Any]]], List[Dict[str, Any]]]

# Who asked: {"unit", "files", "other_files", "unit_ids"} for a question from a worker on one unit. A step that
# can add a file to that unit's list also sets "cannot_add": a function from a path to why it cannot be added, or "",
# and may set "releasable": a function that is true for a protected spec test the human (alone) may release.
# It may also set "about": a function from a question to {"findings", "files"}, what the question concerns, which is
# stored on its card (flow_rulings.relevant reads it). And "asked_again": by question id, the human's earlier answer the
# worker was reminded of and asked again anyway, as {"id", "question", "answer", "reason"}.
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
_UNIT_WORD = r"(?:units?|file lists?|allowed (?:files|list)|allow-?list|ownership|scope of (?:this|the) unit)"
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


model_call = _call  # for the epic layer, which makes its one call the same way


def _epic() -> Any:
    """The epic layer, imported late: it imports this module."""
    return importlib.import_module("scripts.flow3.epic")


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


def option_id_named(q: Dict[str, Any], text: str) -> Optional[str]:
    """
    The option id that a model-written value names: an exact id, then an id ignoring case and spaces, then an
    option label ignoring case. None when nothing matches. Public so a step can normalise `favours` and
    criticism `option` values the same way.
    """
    want = str(text or "").strip()
    if not want:
        return None
    options = _options(q)
    ids = [str(o.get("id") or "") for o in options]
    if want in ids:
        return want
    low = want.lower()
    for oid in ids:
        if oid and oid.strip().lower() == low:
            return oid
    for o in options:
        if str(o.get("label") or "").strip().lower() == low:
            return str(o.get("id") or "") or None
    return None


def normalise_criticisms(q: Dict[str, Any], criticisms: Any) -> List[Dict[str, str]]:
    """
    Criticisms of rejected options with each `option` mapped to its option id (labels -> ids, as `favours` is).
    A value that names no option is kept as written. Entries with neither an option nor a problem are dropped.
    A caller finds the list empty when nothing usable is left, and then downgrades or re-asks.
    """
    out: List[Dict[str, str]] = []
    for c in criticisms or []:
        if not isinstance(c, dict):
            continue
        raw = str(c.get("option") or "").strip()
        problem = str(c.get("problem") or "").strip()
        option = option_id_named(q, raw) or raw
        if option or problem:
            out.append({"option": option, "problem": problem})
    return out


def strip_driver_fields(question: Dict[str, Any]) -> Dict[str, Any]:
    """
    A copy of a model-written question with the driver-owned keys (DRIVER_OWNED_FIELDS) removed. Every path
    that takes a question from model output calls this, so a model cannot set a key only the driver sets.
    """
    return {k: v for k, v in question.items() if k not in DRIVER_OWNED_FIELDS}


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


def normalise_name(name: str) -> str:
    """A name in lower case with only letters and digits, so 'Dr. Ada' and 'dr ada' match."""
    return "".join(ch for ch in str(name or "").lower() if ch.isalnum())


CARL_KEY = normalise_name("Contrarian Carl")


def consensus_seats(q: Dict[str, Any]) -> List[consensus.Seat]:
    """One Seat per dict in q.get("expert_views"): converted for panel consensus evaluation."""
    seats: List[consensus.Seat] = []
    for v in q.get("expert_views") or []:
        if not isinstance(v, dict):
            continue
        name = str(v.get("expert") or "")
        key = normalise_name(name)
        origin = str(v.get("origin") or "")
        live = not gave_no_stance(v)
        favours = str(v.get("favours") or "")
        criticised = tuple(c["option"] for c in normalise_criticisms(q, v.get("criticisms")))
        needs_human = bool(str(v.get("needs_human") or "").strip())
        is_carl = key == CARL_KEY
        seats.append(consensus.Seat(name=name, key=key, origin=origin, live=live, favours=favours,
                                    criticised=criticised, needs_human=needs_human, is_carl=is_carl))
    return seats


# -- stance views ----------------------------------------------------------------------------

# What an expert view's `stance` says. "" is a first-synthesis or stance-pass view; "hold" and "moved" are rebuttal
# answers; "absent" is an expert who missed the rebuttal round, so its earlier view (and `favours`) stands;
# "no_stance" is an expert who gave no usable stance in the stance pass, so it favours nothing.
ViewStance = Literal["", "hold", "moved", "absent", "no_stance"]
REBUTTAL_STANCES = ("hold", "moved", "absent")


class ExpertView(TypedDict, total=False):
    """One expert's view on one question. Views with `origin` "stance" are the driver's: a transform never keeps a
    model's copy of one (see reattach_stance_views)."""
    expert: str
    favours: str
    why: str
    criticisms: List[Dict[str, str]]
    stance: ViewStance
    was: str
    reply: str
    absent_reason: AbsentCode
    origin: Literal["stance"]
    needs_human: str


def _absent_stance_view(expert: str, code: AbsentCode) -> ExpertView:
    """An expert who gave no usable stance. `why` is the driver's own words, never empty, so the card passes
    card_missing and a paid repair never replaces the stance views."""
    words = _absent_plain(code)
    return {"expert": expert, "favours": "", "why": words[:1].upper() + words[1:], "stance": "no_stance",
            "absent_reason": code, "origin": "stance"}


def _stance_code(value: object) -> AbsentCode:
    """A stored absence code as it is; anything that is not a code reads as a failed call (ABSENT_CALL)."""
    return absent_code(value) or ABSENT_CALL


def stance_views(q: Dict[str, Any], answers: Mapping[str, Any], failed: Mapping[str, AbsentCode],
                 seats: List[str], dropped: Optional[List[str]] = None) -> List[ExpertView]:
    """
    One view per name in `seats`, in seat order, from the stance pass. `answers` maps an expert name to its saved
    stance output ({"stances": [...]}); `failed` maps a name to an absence code. Names match through
    normalise_name. A stance for `q` whose `favours` names an option becomes a live view; an expert that failed,
    or answered without naming an option of `q` with a non-blank `why`, becomes a `no_stance` view. A criticism is
    kept only when it names an option of `q` other than the favoured one. A `favours` is never filled in, and a
    model-supplied `stance` or `panel` is never copied. What is dropped is described in `dropped` (when given).
    """
    qid = str(q.get("id") or "")
    saved = {normalise_name(n): v for n, v in answers.items()}
    lost = {normalise_name(n): _stance_code(c) for n, c in failed.items()}
    out: List[ExpertView] = []
    for name in seats:
        key = normalise_name(name)
        if key in lost and key not in saved:
            out.append(_absent_stance_view(name, lost[key]))
            continue
        view: Optional[ExpertView] = None
        reply = saved.get(key)
        stances = reply.get("stances") if isinstance(reply, dict) else None
        for s in stances if isinstance(stances, list) else []:
            if not isinstance(s, dict) or str(s.get("question_id") or "") != qid:
                continue
            option = option_id_named(q, str(s.get("favours") or ""))
            why = s.get("why")
            if not option or not (isinstance(why, str) and why.strip()):
                if dropped is not None:
                    dropped.append("%s's stance on `%s` (no usable favour or reason)" % (name, qid.replace("`", "'")))
                continue
            view = {"expert": name, "favours": option, "why": why,
                    "criticisms": _kept_criticisms(q, name, option, s.get("criticisms"), dropped), "origin": "stance"}
            human = s.get("needs_human")
            reason = str(human.get("reason") or "").strip() if isinstance(human, dict) else ""
            if reason:
                view["needs_human"] = reason
            break
        out.append(view if view is not None else _absent_stance_view(name, ABSENT_NO_POSITIONS))
    return out


def _kept_criticisms(q: Dict[str, Any], name: str, favoured: str, raw: Any,
                     dropped: Optional[List[str]]) -> List[Dict[str, str]]:
    """The criticisms of `raw` that name an option of `q` other than `favoured`; each one dropped is described."""
    qid = str(q.get("id") or "")
    ids = {str(o.get("id") or "") for o in q.get("options") or [] if isinstance(o, dict)}
    crits: List[Dict[str, str]] = []
    for c in normalise_criticisms(q, raw):
        if c["option"] in ids and c["option"] != favoured:
            crits.append(c)
        elif dropped is not None:
            dropped.append("%s's criticism of `%s` on `%s` (%s)" % (
                name, c["option"].replace("`", "'"), qid.replace("`", "'"),
                "the favoured option" if c["option"] == favoured else "not an option of the question"))
    return crits


def gave_no_stance(v: Mapping[str, Any]) -> bool:
    """True for a view that favours nothing: a `no_stance` view, or an absent view with no earlier `favours`."""
    stance = v.get("stance")
    return stance == "no_stance" or (stance == "absent" and not str(v.get("favours") or "").strip())


def live_views(q: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The question's expert views that favour an option: a `no_stance` view, or an absent one with no earlier
    `favours`, is not live. An expert who missed the rebuttal round but whose earlier view stands is live."""
    return [v for v in q.get("expert_views") or [] if isinstance(v, dict) and not gave_no_stance(v)]


def has_stance_views(q: Dict[str, Any]) -> bool:
    """True when the question carries views the stance pass made (`origin` "stance")."""
    return any(isinstance(v, dict) and v.get("origin") == "stance" for v in q.get("expert_views") or [])


def _kept_on_panel(v: Mapping[str, Any]) -> bool:
    """True for a rebuttal view a panel card keeps: hold, moved or absent, or a withdrawn `no_stance` view."""
    if v.get("stance") in REBUTTAL_STANCES:
        return True
    return v.get("stance") == "no_stance" and v.get("absent_reason") == ABSENT_WITHDRAWN


def reattach_stance_views(card: Dict[str, Any], stance: List[Dict[str, Any]],
                          dropped: Optional[List[str]] = None) -> Dict[str, Any]:
    """
    The card with driver-owned views: one per expert in `stance` (the stance-pass views), in that order. A model's
    copy of a view is never kept. On a card with `panel` set by the driver, the rebuttal round's view for an expert
    is kept when `_kept_on_panel` holds it (stance hold, moved or absent, or a withdrawn `no_stance` view), with the
    stance view's `origin` and `needs_human` carried onto it. Every other expert, including a plain `no_stance`
    view, gets its stance view. Each stance view is checked against the card's own options: a `favours` that
    is not one of them makes the view a `no_stance` view (no-positions), and a criticism of the favoured option or of
    an option the card lacks is dropped. What is dropped is described in `dropped` (when given).
    """
    qid = str(card.get("id") or "")
    ids = {str(o.get("id") or "") for o in card.get("options") or [] if isinstance(o, dict)}
    rebutted: Dict[str, Dict[str, Any]] = {}
    if card.get("panel"):
        for v in card.get("expert_views") or []:
            if isinstance(v, dict) and _kept_on_panel(v):
                rebutted.setdefault(normalise_name(str(v.get("expert") or "")), v)
    out: List[Dict[str, Any]] = []
    for sv in stance:
        if not isinstance(sv, dict):
            continue
        name = str(sv.get("expert") or "")
        got = rebutted.get(normalise_name(name))
        if got is not None:
            kept = dict(got, origin="stance")
            if sv.get("needs_human") and not got.get("needs_human"):
                kept["needs_human"] = sv["needs_human"]
            favours = str(got.get("favours") or "")
            if favours:  # a withdrawal (empty favours) passes through unchanged
                if favours not in ids:
                    # The rebuilt card lacks the option: the expert's view on it is not shown, and that is journaled.
                    if dropped is not None:
                        dropped.append("%s's position on `%s` (favours `%s`, no longer an option of the card)"
                                       % (name, qid.replace("`", "'"), favours.replace("`", "'")))
                    out.append(dict(sv, stance="absent", absent_reason=ABSENT_NO_POSITIONS, origin="stance"))
                    continue
                # The criticisms of a kept rebuttal view are filtered quietly: only a lost position is journaled here.
                kept["criticisms"] = _kept_criticisms(card, name, favours, got.get("criticisms"), None)
                if not kept["criticisms"] and got.get("stance") in ("hold", "moved"):
                    # No criticism is left on the card's options: a hold or moved view needs one, so the expert's
                    # position is shown as absent (its favours and why kept), and that is journaled.
                    if dropped is not None:
                        dropped.append("%s's criticisms on `%s` (none left on the card's options)"
                                       % (name, qid.replace("`", "'")))
                    absent = {"expert": name, "favours": favours, "why": kept.get("why", ""), "stance": "absent",
                              "absent_reason": ABSENT_NO_POSITIONS, "criticisms": [], "origin": "stance"}
                    if kept.get("needs_human"):
                        absent["needs_human"] = kept["needs_human"]
                    out.append(absent)
                    continue
            out.append(kept)
            continue
        if gave_no_stance(sv):
            out.append(dict(sv))
            continue
        favours = str(sv.get("favours") or "")
        if favours not in ids:
            if dropped is not None:
                dropped.append("%s's stance on `%s` (favours `%s`, no longer an option)"
                               % (name, qid.replace("`", "'"), favours.replace("`", "'")))
            out.append(dict(_absent_stance_view(name, ABSENT_NO_POSITIONS)))
            continue
        out.append(dict(sv, criticisms=_kept_criticisms(card, name, favours, sv.get("criticisms"), dropped)))
    return dict(card, expert_views=out)


def stance_split(q: Dict[str, Any]) -> bool:
    """
    True when the live views on `q` favour two or more distinct options, or a live view favours something that is
    not an option. The recommendation is not a party: only the experts' views count.
    """
    live = live_views(q)
    if not live:
        return False
    ids = {str(o.get("id") or "") for o in _options(q)}
    favoured = [str(v.get("favours") or "") for v in live]
    if any(f not in ids for f in favoured):
        return True
    return len(live) >= 2 and len(set(favoured)) >= 2


def panel_views(q: Dict[str, Any], positions: Dict[str, Dict[str, Any]],
                failed: Optional[Mapping[str, AbsentCode]] = None) -> List[Dict[str, Any]]:
    """
    The question's views after the rebuttal round. `positions` and `failed` are keyed by
    normalise_name(expert). A view with no position is kept, marked 'absent', with the reason it
    did not answer when `failed` gives one. A view's `origin` and `needs_human` (a stance-pass view's) are carried
    onto the rebuilt view of an expert who answered.
    """
    out: List[Dict[str, Any]] = []
    reasons = failed or {}
    for v in q.get("expert_views") or []:
        if not isinstance(v, dict):
            continue
        original = str(v.get("favours") or "")
        key = normalise_name(str(v.get("expert") or ""))
        pos = positions.get(key)
        reason = str(reasons.get(key) or "")
        if not pos:
            out.append(dict(v, stance="absent", was=original, absent_reason=reason))
            continue
        # The driver derives hold/moved from the favoured option. The model's own `stance` word is advisory:
        # where it disagrees with the derived value, the derived one wins (decision 61).
        now = option_id_named(q, str(pos.get("favours") or ""))
        if now is None:  # a favours value that names no option is not a position on this question
            out.append(dict(v, stance="absent", was=original, absent_reason=reason))
            continue
        before = option_id_named(q, original) or original
        rebuilt: Dict[str, Any] = {
            "expert": str(v.get("expert") or ""),
            "favours": now,
            "why": str(pos.get("argument") or ""),
            "criticisms": [c for c in pos.get("criticisms") or [] if isinstance(c, dict)],
            "reply": str(pos.get("reply_to_strongest") or ""),
            "stance": "moved" if now != before else "hold",
            "was": original,
        }
        for key in ("origin", "needs_human"):  # absent from a first-synthesis view, so the default path is unchanged
            if v.get(key):
                rebuilt[key] = v[key]
        out.append(rebuilt)
    return out


def stance_fingerprint(q: Dict[str, Any]) -> str:
    """Stances are given on an option's consequence, so a changed consequence makes a saved stance stale (decision 63).
    The fingerprint includes question text, option id/label, and option consequence. The consequence is compared with
    its whitespace collapsed and its case folded, so a re-wording that only reflows or re-cases it keeps the stances."""
    # The risk counts as part of the consequence. Without one the fingerprint is the same as before it existed.
    options = sorted([str(o.get("id") or ""), str(o.get("label") or ""),
                      " ".join(("%s %s" % (o.get("consequence") or "", o.get("risk") or "")).split()).lower()]
                     for o in q.get("options") or [] if isinstance(o, dict))
    return hashlib.sha1(json.dumps([str(q.get("question") or ""), options]).encode("utf-8")).hexdigest()


def rebuttal_views(q: Dict[str, Any], positions: Dict[str, Dict[str, Any]], failed: Mapping[str, AbsentCode],
                   dropped: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """
    The question's views after a rebuttal round, one per view in `q["expert_views"]` (the stance-pass views), in order.
    `positions` and `failed` are keyed by normalise_name(expert). Shared rules:
    a view that gave no stance is copied unchanged (the seat was never asked); a seat that failed, or has no position,
    or whose position is unusable, stays live as `absent` with its earlier favours and why, and a typed absent_reason;
    a position with an empty `favours` and a reason is a withdrawal (`no_stance`, absent_reason withdrawn, `was` the
    earlier favours, `why` the reason); any other answer is `hold` or `moved` with its criticisms kept. What is
    dropped is described in `dropped` (when given).
    """
    qid = str(q.get("id") or "")
    failed_by = {normalise_name(n): _stance_code(c) for n, c in failed.items()}
    positions_by = {normalise_name(n): p for n, p in positions.items()}
    out: List[Dict[str, Any]] = []
    for v in q.get("expert_views") or []:
        if not isinstance(v, dict):
            continue
        name = str(v.get("expert") or "")
        key = normalise_name(name)
        earlier = str(v.get("favours") or "")
        if gave_no_stance(v):  # (a) never asked
            out.append(dict(v))
            continue
        if key in failed_by:  # (b) asked, and no answer came back
            out.append(dict(v, stance="absent", absent_reason=failed_by[key]))
            continue
        pos = positions_by.get(key)
        if not pos:  # (c)
            out.append(dict(v, stance="absent", absent_reason=ABSENT_NO_POSITIONS))
            continue
        raw = str(pos.get("favours") or "").strip()
        why = str(pos.get("why") or "").strip()
        if not raw:  # (d) a withdrawal, if it gives a reason
            if not why:
                out.append(dict(v, stance="absent", absent_reason=ABSENT_NO_POSITIONS))
                continue
            withdrawal: Dict[str, Any] = {"expert": name, "favours": "", "why": why, "stance": "no_stance",
                                          "was": earlier, "absent_reason": ABSENT_WITHDRAWN, "origin": "stance"}
            if v.get("needs_human"):
                withdrawal["needs_human"] = v["needs_human"]
            out.append(withdrawal)
            continue
        now = option_id_named(q, raw)
        if now is None:  # (e) favours names no option of the question
            if dropped is not None:
                dropped.append("%s's position on `%s` (favours `%s`, not an option of the question)"
                               % (name, qid.replace("`", "'"), raw.replace("`", "'")))
            out.append(dict(v, stance="absent", absent_reason=ABSENT_NO_POSITIONS))
            continue
        crits = _kept_criticisms(q, name, now, pos.get("criticisms"), dropped)
        if not crits:  # (f) no criticism is left to stand behind the answer
            if dropped is not None:
                dropped.append("%s's position on `%s` (favours `%s`), discarded: no usable criticism of a rejected option"
                               % (name, qid.replace("`", "'"), now.replace("`", "'")))
            out.append(dict(v, stance="absent", absent_reason=ABSENT_NO_POSITIONS))
            continue
        before = option_id_named(q, earlier) or earlier
        answered: Dict[str, Any] = {"expert": name, "favours": now, "why": str(pos.get("why") or ""),
                                    "criticisms": crits, "reply": str(pos.get("reply") or ""),
                                    "stance": "hold" if now == before else "moved", "origin": "stance"}
        if now != before:
            answered["was"] = earlier
        if v.get("needs_human"):
            answered["needs_human"] = v["needs_human"]
        out.append(answered)
    return out


def panel_mismatch(q: Dict[str, Any]) -> Optional[str]:
    """Words for a panel whose live views none favour the recommendation, or None."""
    live = live_views(q)
    if not live:
        return None
    favoured: List[str] = []
    for v in live:
        f = str(v.get("favours") or "")
        if f and f not in favoured:
            favoured.append(f)
    if str(q.get("recommended") or "") in favoured:
        return None
    return "The panel favours %s; the recommendation is `%s`." % (
        ", ".join("`%s`" % f for f in favoured), q.get("recommended"))


# -- cards -----------------------------------------------------------------------------------

def _view_extras(view: Dict[str, Any], question: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """The optional panel keys of one expert view, copied only when the view supplies them."""
    out: Dict[str, Any] = {}
    crits = normalise_criticisms(question or {}, view.get("criticisms"))
    if crits:
        out["criticisms"] = crits
    for key in ("reply", "stance", "was", "absent_reason", "origin", "needs_human"):
        value = str(view.get(key) or "").strip()
        if value:
            out[key] = value
    return out


def _reasoning(question: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The recommendation's reasoning as the card shows it, or None when the question has none."""
    rr = question.get("recommendation_reason")
    if not isinstance(rr, dict):
        return None
    relied: List[Dict[str, str]] = []
    for r in rr.get("relied_on") or []:
        if isinstance(r, dict):
            relied.append({"expert": str(r.get("expert") or ""), "part": str(r.get("part") or ""),
                           "option": str(r.get("option") or "")})
    return {"why_this": str(rr.get("why_this") or ""), "relied_on": relied,
            "accepted_costs": [str(c) for c in rr.get("accepted_costs") or []],
            "dissent": str(rr.get("dissent") or ""), "would_change_if": str(rr.get("would_change_if") or "")}

def is_merged(card: Mapping[str, Any]) -> bool:
    """True for a question or card that covers more than one finding (set by the review step)."""
    covers = card.get("covers")
    return isinstance(covers, list) and sum(1 for c in covers if isinstance(c, dict)) > 1


def _collapse_prior(rows: List[Dict[str, Any]], limit: int) -> List[Dict[str, Any]]:
    """Rows (newest first) with the same issue, answer, reason and source become one row with a `count` and the
    oldest date as `first_date`. The result keeps first-seen order and is cut to `limit` after collapsing."""
    out: List[Dict[str, Any]] = []
    index: Dict[Tuple[Any, str, str, str], int] = {}
    for row in rows:
        key = (row.get("issue"), " ".join(str(row.get("answer_text") or "").split()).lower(),
               " ".join(str(row.get("reason") or "").split()).lower(), str(row.get("source") or ""))
        at = index.get(key)
        if at is None:
            index[key] = len(out)
            out.append(dict(row))
        else:
            # A row seen once keeps today's shape; `count` and `first_date` appear only on a collapsed row.
            out[at]["count"] = int(out[at].get("count") or 1) + 1
            out[at]["first_date"] = row.get("date")
    return out[:limit]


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
            entry: Dict[str, Any] = {"who": str(view.get("expert") or ""), "favours": str(view.get("favours") or ""),
                                     "why": str(view.get("why") or "")}
            entry.update(_view_extras(view, question))
            experts.append(entry)
    if not experts:
        experts = [{"who": "%s step" % stage, "favours": recommended, "why": context}]
    prior = _collapse_prior([
        {"date": str(row.get("ts") or "")[:10], "issue": row.get("issue"),
         "answer_text": str(row.get("answer_text") or ""), "reason": str(row.get("reason") or ""),
         "source": str(row.get("source") or "")}
        for row in principles.prior_decisions(ctx.repo, themes, PRIOR_FETCH)
    ], PRIOR_SHOWN)
    allowed = allowed_issues(ctx.flow)
    return {
        "id": str(question.get("id") or ""),
        "stage": stage,
        "kind": str(question.get("kind") or ""),
        "reversible": bool(question.get("reversible", True)),
        "ticket": {"issue": ctx.issue, "title": str(ctx.flow.get("title") or ""),
                   "purpose": purpose if purpose is not None else _purpose(ctx), "stage": stage},
        "decision": str(question.get("question") or ""),
        "why": context,
        "options": [_card_option(o, allowed, ctx.issue) for o in _options(question)],
        "experts": experts,
        "before": {"principles": list(bearing or []), "decisions": prior},
        "recommended": recommended,
        "while_waiting": "This ticket is parked at %s; other tickets continue." % stage,
        "risk": str(question.get("risk") or ""),
        "outcome": str(question.get("outcome") or ""),
        "impact": str(question.get("impact") or ""),
        "covers": [{"finding_id": str(c.get("finding_id") or ""), "title": str(c.get("title") or ""),
                    "lens": str(c.get("lens") or "")} for c in _dicts(question.get("covers"))],
        "open_point": str(question.get("open_point") or ""),
        "panel": bool(question.get("panel")),
        "reasoning": _reasoning(question),
        "revisit": dict(revisit) if revisit else None,
        "principle_pick": dict(principle_pick) if principle_pick else None,
        "themes": themes,
        "from_fact": bool(from_fact),
        "proposal": dict(proposal) if proposal else None,
        "no_proposal": str(no_proposal or ""),
        **({"must_ask": True} if question.get("must_ask") is True else {}),
        **({"refused_options": _dicts(question["refused_options"])} if question.get("refused_options") else {}),
        "status": "open",
        "answer": None,
    }


# Where card_impact found the text, in fallback order, and the label a reader shows beside it.
ImpactSource = Literal["impact", "risk", "outcome"]
IMPACT_SOURCES: Final[Dict[ImpactSource, str]] = {
    "impact": "", "risk": "from the risk", "outcome": "from what you get under the recommendation"}


class CardImpact(TypedDict):
    text: str
    source: str  # an ImpactSource, or "" when the card has none
    label: str


def card_impact(card: Mapping[str, Any]) -> CardImpact:
    """
    Why the card matters, for a reader: {"text", "source", "label"}. `impact` when the card has one; a card written
    before the field existed falls back to its `risk`, then its `outcome`, and `label` names that source so the
    reader can tell the fallback from a real impact line. All three are "" when the card has none of them.
    The markdown card (`_render_card`) shows only a real `impact`, on purpose: it already renders `risk` and
    `outcome` in their own sections, so the fallback is for readers that show a single impact line (Tower).
    """
    for source, label in IMPACT_SOURCES.items():
        text = card.get(source)
        if _filled(text):
            return {"text": str(text).strip(), "source": source, "label": label}
    return {"text": "", "source": "", "label": ""}


AFFECTS_MAX: Final = 5
# The longest `how` line a card keeps, and the most drop reasons one journal line lists.
AFFECTS_HOW_MAX: Final = 200
AFFECTS_JOURNAL_MAX: Final = 10
SIBLINGS_KEY: Final = "siblings"  # the flow-data key for the sibling set; siblings.py imports it from here


class Affect(TypedDict):
    issue: int
    how: str


def allowed_issues(flow: FlowDir) -> FrozenSet[int]:
    """The issue numbers an option may name in `affects`: the keys of the saved sibling set, or none."""
    issues = flow.data(SIBLINGS_KEY).get("issues")
    if not isinstance(issues, dict):
        return frozenset()
    out: Set[int] = set()
    for k in issues:
        if isinstance(k, bool):
            continue
        try:
            out.add(int(str(k)))
        except ValueError:
            continue
    return frozenset(out)


def filter_affects(raw: object, allowed: AbstractSet[int], self_issue: int) -> Tuple[List[Affect], List[str]]:
    """Keep the `affects` entries that name a ticket in `allowed` (never this ticket, no repeats, at most
    AFFECTS_MAX). Returns (kept, reasons for each drop). Pure: no I/O."""
    if raw is None:
        return [], []
    if not isinstance(raw, list):
        return [], ["affects is not a list"]
    kept: List[Affect] = []
    reasons: List[str] = []
    seen: Set[int] = set()
    for i, e in enumerate(raw, 1):
        if not isinstance(e, dict):
            reasons.append("entry %d: not an object" % i)
            continue
        issue = e.get("issue")
        if isinstance(issue, bool) or not isinstance(issue, int):
            reasons.append("entry %d: issue is not a whole number" % i)
            continue
        raw_how = e.get("how")
        # One line, bounded: a `how` is model text and must not add lines to the human's card.
        how = " ".join(raw_how.split())[:AFFECTS_HOW_MAX] if isinstance(raw_how, str) else ""
        if not how:
            reasons.append("#%d: no how line" % issue)
        elif issue == self_issue:
            reasons.append("#%d: this ticket" % issue)
        elif issue not in allowed:
            reasons.append("#%d: not in the sibling set" % issue)
        elif issue in seen:
            reasons.append("#%d: named twice" % issue)
        elif len(kept) >= AFFECTS_MAX:
            reasons.append("#%d: over the limit of %d" % (issue, AFFECTS_MAX))
        else:
            seen.add(issue)
            kept.append({"issue": issue, "how": how})
    return kept, reasons


def _journal_affects(ctx: Ctx, stage: str, question: Dict[str, Any]) -> None:
    allowed = allowed_issues(ctx.flow)
    reasons: List[str] = []
    for o in _options(question):
        _, dropped = filter_affects(o.get("affects"), allowed, ctx.issue)
        reasons += ["option %s: %s" % (o.get("id"), r) for r in dropped]
    if reasons:
        shown = "; ".join(reasons[:AFFECTS_JOURNAL_MAX])
        if len(reasons) > AFFECTS_JOURNAL_MAX:
            shown += " (and %d more)" % (len(reasons) - AFFECTS_JOURNAL_MAX)
        record.journal(ctx.flow, "Question %s at %s: dropped affected tickets: %s." % (question.get("id"), stage, shown))


def _card_option(o: Dict[str, Any], allowed: AbstractSet[int], self_issue: int) -> Dict[str, Any]:
    opt: Dict[str, Any] = {"id": str(o.get("id") or ""), "label": str(o.get("label") or ""),
                           "consequence": str(o.get("consequence") or "")}
    if o.get("needs_text"):
        opt["needs_text"] = True
    if _filled(o.get("impact")):
        opt["impact"] = str(o["impact"]).strip()
    if _filled(o.get("risk")):
        opt["risk"] = str(o["risk"]).strip()
    kept, _ = filter_affects(o.get("affects"), allowed, self_issue)
    if kept:
        opt["affects"] = [dict(a) for a in kept]
    if _adds(o):
        opt["adds_files"] = _adds(o)
        releases = [f for f in o.get("releases") or [] if f in opt["adds_files"]]
        if releases:
            opt["releases"] = releases
    return opt


def _adds(option: Mapping[str, Any]) -> List[str]:
    """The files an option adds to the asking worker's list."""
    raw = option.get("adds_files")
    return [str(f).strip() for f in raw] if isinstance(raw, list) else []


RELEASE_RISK = "The worker could change a protected test, so what that test proves could change."


def _release_words(paths: List[str]) -> str:
    """The sentence an option carries when choosing it lets the worker edit protected tests."""
    return " Choosing this lets the fixer edit the protected test%s %s." % ("" if len(paths) == 1 else "s",
                                                                          ", ".join(paths))


def without_release_words(option: Mapping[str, Any]) -> str:
    """An option's consequence without the sentence _mark_release added."""
    releases = [str(f) for f in option.get("releases") or []]
    text = str(option.get("consequence") or "")
    return text.replace(_release_words(releases), "") if releases else text


def _mark_release(option: Dict[str, Any], releasable: Optional[Callable[[str], bool]]) -> Dict[str, Any]:
    """
    The option with `releases`: the protected spec tests among its `adds_files`, which only the human can release.
    Only the driver sets it, so a value from a model is dropped. The option's consequence says so in plain words.
    """
    out = {k: v for k, v in option.items() if k != "releases"}
    paths = [f for f in _adds(option) if releasable is not None and releasable(f)]
    if paths:
        out["releases"] = paths
        if _release_words(paths).strip() not in str(out.get("consequence") or ""):
            out["consequence"] = str(out.get("consequence") or "").rstrip() + _release_words(paths)
    return out


def check_adds(q: Dict[str, Any], owner: Optional[Owner]) -> Dict[str, Any]:
    """
    The question with only options the driver can honour where they add files (`adds_files`). An option with a
    file the asking step cannot add is left out and named in `refused_options` ({id, label, why}). A question no
    worker asked has no file list, so there the field is dropped and the option stays.
    A question with an option that releases a protected spec test (`releases`) is made one only the human answers.
    """
    if "refused_options" not in q and not any(_adds(o) for o in _options(q)):
        return q
    out = {k: v for k, v in q.items() if k != "refused_options"}
    if owner is None:
        out["options"] = [{k: v for k, v in o.items() if k not in ("adds_files", "releases")} for o in _options(q)]
        return out
    cannot_add = owner.get("cannot_add")
    options: List[Dict[str, Any]] = []
    refused: List[Dict[str, str]] = []
    for o in _options(q):
        whys = []
        for path in _adds(o):
            why = cannot_add(path) if cannot_add is not None else "this step cannot add a file to the list"
            if why:
                whys.append("%s: %s" % (path or "(empty path)", why))
        if whys:
            refused.append({"id": str(o.get("id") or ""), "label": str(o.get("label") or ""), "why": "; ".join(whys)})
        else:
            options.append(_mark_release(o, owner.get("releasable")))
    out["options"] = options
    if any(o.get("releases") for o in options):
        # No principle, earlier answer, panel or low-stakes rule settles a risk question that must be asked.
        out["kind"], out["must_ask"] = "risk", True
        if not _filled(out.get("risk")):
            out["risk"] = RELEASE_RISK
    if refused:
        out["refused_options"] = refused
    return out


def _refused_text(refused: Any) -> str:
    return "; ".join("%s (%s)" % (r.get("id"), r.get("why")) for r in _dicts(refused))


def _with_adds(answer: Answer, options: List[Dict[str, Any]]) -> Answer:
    """The answer with the files its chosen option adds."""
    for o in options:
        if answer.option_id and str(o.get("id") or "") == answer.option_id and _adds(o):
            return dataclasses.replace(answer, adds_files=tuple(_adds(o)))
    return answer


def unhonourable(card: Dict[str, Any], owner: Optional[Owner] = None) -> List[str]:
    """
    Ids of the options that ask for something the driver cannot carry out. Only checked for worker questions (owner
    is not None). An option that names its files in `adds_files` can be carried out: check_adds kept it.
    """
    if owner is None:
        return []
    out: List[str] = []
    for opt in card.get("options") or []:
        if isinstance(opt, dict) and not _adds(opt) and _REORGANISE.search("%s. %s" % (opt.get("label") or "", opt.get("consequence") or "")):
            out.append(str(opt.get("id") or ""))
    return out


def _glossary(card: Dict[str, Any], owner: Optional[Owner]) -> str:
    """Plain words for any driver vocabulary the card uses, or "" when it uses none."""
    parts = [str(card.get("decision") or ""), str(card.get("why") or ""), str(card.get("risk") or ""),
             str(card.get("impact") or "")]
    for opt in card.get("options") or []:
        if isinstance(opt, dict):
            parts += [str(opt.get("label") or ""), str(opt.get("consequence") or ""), str(opt.get("risk") or "")]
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


def _dicts(value: Any) -> List[Dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _panel_missing(card: Dict[str, Any]) -> List[str]:
    """What a card from the rebuttal round lacks. Only checked when card['panel'] is true."""
    missing: List[str] = []
    if not _filled(card.get("outcome")):
        missing.append("outcome")
    reasoning = card.get("reasoning") if isinstance(card.get("reasoning"), dict) else None
    if reasoning is None or not (_filled(reasoning.get("why_this")) and _filled(reasoning.get("would_change_if"))):
        missing.append("reasoning")
    experts = _dicts(card.get("experts"))
    names = {normalise_name(str(e.get("who") or "")) for e in experts}
    relied = _dicts(reasoning.get("relied_on")) if reasoning is not None else []
    option_ids = {str(o.get("id") or "") for o in _dicts(card.get("options"))}
    by_name = {normalise_name(str(e.get("who") or "")): e for e in experts}
    cites_ok = bool(relied)
    for r in relied:
        who = normalise_name(str(r.get("expert") or ""))
        if not who or who not in names:
            cites_ok = False
            continue
        opt = str(r.get("option") or "").strip()
        if opt and opt not in option_ids:
            cites_ok = False
        e = by_name[who]
        part = str(r.get("part") or "")
        if part == "argument" and not _filled(e.get("why")):
            cites_ok = False
        elif part == "criticism" and not any(_filled(c.get("option")) and _filled(c.get("problem"))
                                             for c in _dicts(e.get("criticisms"))):
            cites_ok = False
        elif part == "reply" and not _filled(e.get("reply")):
            cites_ok = False
    if not cites_ok:
        missing.append("relied_on")
    moved_or_held = [e for e in experts if e.get("stance") in ("hold", "moved")]
    for e in moved_or_held:
        crits = [c for c in _dicts(e.get("criticisms")) if _filled(c.get("option")) and _filled(c.get("problem"))]
        if not (_filled(e.get("why")) and crits):
            missing.append("criticisms")
            break
    favoured = {str(e.get("favours") or "") for e in moved_or_held} - {""}
    if len(favoured) >= 2:
        if not _filled(card.get("open_point")):
            missing.append("open_point")
        if reasoning is None or not _filled(reasoning.get("dissent")):
            missing.append("dissent")
    return missing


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
    if card.get("panel"):
        missing += [m for m in _panel_missing(card) if m not in missing]
    if card.get("from_fact") and not _filled(card.get("no_proposal")):
        if not _valid_proposal(card.get("proposal"), ids):
            missing.append("proposal")
    bad = unhonourable(card, owner)
    if bad:
        missing.append("an option the driver cannot carry out (%s)" % ", ".join(bad))
    if card.get("refused_options") and ("options" in missing or "recommended" in missing):
        missing.append("options the driver can carry out; it removed %s" % _refused_text(card["refused_options"]))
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
    # In an epic group: an earlier answer that bears on this question, shown on the card (docs/tower/USING.md "Epic groups"),
    # and the version of the epic's rulings ledger the question was checked against.
    earlier: Optional[Dict[str, Any]] = None
    epic_checked: int = 0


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
        if opt:
            opt_label = str(opt.get("label") or "")
            text = opt_label or shape or str(opt.get("id") or "")
        else:
            text = shape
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
            "options": [{"id": o.get("id"), "label": o.get("label"), "consequence": o.get("consequence"),
                         **({"risk": o["risk"]} if o.get("risk") else {})}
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


def _proposal_decision(text: str) -> str:
    """The decision text of a proposal card for a fact question. Its addendum key hashes this text."""
    return "Proposed answer for: %s" % text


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
        decision = _proposal_decision(decision)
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
    The only place an addendum key is built. The key is '<stage>:<question id>:<digest>:<unit>', where:

    - stage is the flow stage that asked the question.
    - question id is the card's id (qid).
    - digest is the first 10 hex characters of the sha1 of the card's decision text: the question text for
      a fact card, and 'Proposed answer for: <question>' for a proposal card.
    - unit is the owning unit, or '' for a card with no unit, so the key then ends in ':'.

    A missing unit and a unit of '' give the same key. The key no longer means 'stage:question'.
    Two units that both ask 'q1' keep both addenda, because their units differ.
    """
    qid = str(card.get("id") or "")
    return "%s:%s:%s:%s" % (stage, qid, _question_digest(str(card.get("decision") or "")),
                            str(card.get("unit") or ""))


def _fact_addendum_cards(stage: str, q: Dict[str, Any], owner: Optional[Owner]) -> List[Dict[str, Any]]:
    """
    The stub cards whose addendum keys a fact question can have: the plain form (its question text, as a
    settled fact's card has it) and the proposal form (as an accepted proposal card has it). Used to
    drop either addendum on re-entry, so the key rule lives in _addendum_key and _proposal_decision only.
    """
    unit = str((owner or {}).get("unit") or "")
    plain = str(q.get("question") or "")
    qid = str(q.get("id") or "")
    return [{"id": qid, "decision": plain, "unit": unit},
            {"id": qid, "decision": _proposal_decision(plain), "unit": unit}]


def amend_plan_interfaces(ctx: Ctx, stage: str, card: Dict[str, Any], answer: Answer) -> None:
    """
    Record an accepted fact or proposal as an addendum to the plan's interfaces, keyed by _addendum_key.
    Re-answering the same card replaces its own addendum, so a repeat call is safe. A card that no longer
    amends the plan on a re-run has its addendum removed by drop_plan_addendum.
    """
    d = ctx.flow.data("plan")
    plan = d.get("plan")
    if not isinstance(plan, dict):
        return
    qid = str(card.get("id") or "")
    key = _addendum_key(stage, card)
    raw = answer.shape or answer.text
    signature = " ".join(raw.split())
    entry = {"name": str(card.get("decision") or "")[:80], "signature": signature, "file": "",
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


def drop_plan_addendum(ctx: Ctx, stage: str, card: Dict[str, Any]) -> None:
    """
    Remove the plan interface addendum that a card left on an earlier run, found by _addendum_key. Used on
    re-entry when the card no longer amends the plan. Other cards' addenda are left alone.
    """
    d = ctx.flow.data("plan")
    plan = d.get("plan")
    if not isinstance(plan, dict):
        return
    key = _addendum_key(stage, card)
    items = plan.get("interfaces")
    if not isinstance(items, list):
        return
    kept = [item for item in items
            if not (isinstance(item, dict) and isinstance(item.get("addendum"), dict)
                    and item["addendum"].get("key") == key)]
    if len(kept) == len(items):
        return
    plan["interfaces"] = kept
    ctx.flow.set_data("plan", d)


_AMEND_OPTIONS = ("accept", "accept_changes", "provide")
_FIXED_TEXT = {
    "leave_untested": "Do not write a test for this; leave it out of the spec tests.",
    "revisit_plan": "Stop: the human asked to revisit the plan.",
}
# The options typed words on a fact card are followed as, once read clearly (_read_fact_words).
_FACT_FOLLOWS = _AMEND_OPTIONS + tuple(_FIXED_TEXT)
# Of those, the ones that take the words themselves as the fact (or the change to the proposal).
_FACT_WORDS = ("accept_changes", "provide")


def _plan_card(card: Dict[str, Any]) -> Dict[str, Any]:
    """The card whose addendum key a fact card's answer writes: a check card's original question, else the card."""
    made = card.get("followup")
    if not isinstance(made, dict):
        return card
    return dict(card, id=str(made.get("root") or card.get("id") or ""),
                decision=str(made.get("asked") or card.get("decision") or ""))


def _read_fact_words(ctx: Ctx, stage: str, cards: Dict[str, Dict[str, Any]], placed: Dict[str, Dict[str, Any]],
                     rel: str) -> Dict[str, Dict[str, Any]]:
    """
    Typed words on a fact card (#1232), read before anything is amended. Words read clearly as one of the card's
    options are followed as that option, the words kept (`typed`): `provide` or `accept_changes` take the words as
    the fact, recorded `fact_provided`; `accept`, `leave_untested` and `revisit_plan` are followed as if picked.
    Anything else is not acted on: the card leaves `placed`, and its check card ("Is this what you meant?") is
    returned by the id it replaces, recorded `sent_back`. `yes` on a fact check card is the option it read, with the
    words, when that is one of those options. A failed read is a FlowStop before anything is saved.
    """
    def follows(r: FreeTextReading) -> bool:
        return r["clear"] and r["option_id"] in _FACT_FOLLOWS

    def outcome(r: FreeTextReading) -> str:
        if not follows(r):
            return "sent_back"
        return "fact_provided" if r["option_id"] in _FACT_WORDS else "read_as:%s" % r["option_id"]

    checks: Dict[str, Dict[str, Any]] = {}
    for cid in list(placed):
        card, p = cards[cid], placed[cid]
        if not card.get("from_fact"):
            continue
        made = card.get("followup") or {}
        if made and p["option_id"] == made.get("added"):
            if made.get("read_as") in _FACT_FOLLOWS:
                p.update(option_id=str(made["read_as"]), text=str(made["words"]), typed=str(made["words"]))
            continue
        if p["option_id"] or not str(p["text"]).strip():
            continue
        answer = Answer(cid, "", str(p["text"]), "human", reason=str(p.get("reason") or ""), verbatim_path=rel)
        reading = read_free_text(ctx, stage, card, answer, outcome=outcome)
        if follows(reading):
            p.update(option_id=reading["option_id"], typed=str(p["text"]))
            continue
        del placed[cid]
        checks[cid] = clarify_card(card, answer, reading)
    return checks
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


_EDIT_WORD = re.compile(r"\b(?:edit|chang|modif|updat|rewrit|add|remov|delet|amend|writ|replac|renam|set|drop|insert|append)\w*",
                        re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.;!?])\s+")


def protected_named(ctx: Ctx, q: Dict[str, Any]) -> List[str]:
    """
    Protected paths named by the question or its options (the context is not read: it often cites a spec test).
    The always-protected files (the driver config and the principles file) count only in a sentence that says
    to change something: a question or option that merely cites a principle there is not about changing it (#816).
    """
    always = [str(p) for p in repoconfig.always_protected(ctx.cfg)]
    protected = [str(p) for p in list(ctx.cfg.protected_paths) + list(ctx.flow.get("protected") or [])]
    if not protected and not always:
        return []
    parts = [str(q.get("question") or "")]
    for opt in q.get("options") or []:
        if isinstance(opt, dict):
            parts += [str(opt.get("label") or ""), str(opt.get("consequence") or ""), str(opt.get("risk") or "")]
    named: List[str] = []
    for part in parts:
        for sentence in _SENTENCE_END.split(part):
            edits = bool(_EDIT_WORD.search(sentence))
            for token in _PATH_TOKEN.findall(sentence):
                # Trailing punctuation only on the right: a leading dot is part of a path such as .claude/flow.yaml.
                token = token.rstrip(".,;:").lstrip(",;:")
                if ("/" not in token and "." not in token) or token in named:
                    continue
                # Case is ignored, as in every other protected check: `Tests/X.py` names tests/x.py (#922).
                if gitops.match_protected(token, protected) or (edits and gitops.match_protected(token, always)):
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
    """Who answers this question. Last of all, a question bound for the human is checked against the
    answers they have already given in this flow (_reuse_by_rule, then _reuse_by_matcher, #1118), then whether it
    is low stakes with a verified basis (_low_stakes, #1118, #1117; merged cards too), then against the answers in
    the same epic (docs/tower/USING.md "Epic groups")."""
    if q.get("human_only") is True:
        # A suitability card: no principle, scout, rule, low-stakes basis, epic ruling or matcher answers it.
        return _Outcome(question=q)
    if _asked_again(owner, q):
        # The human answered this before, and the worker, told so, asks again (#1553). Only they may answer it now.
        _risk_if_protected(ctx, q)
        return _Outcome(question=q)
    out = _decide_alone(ctx, q, text, by_id, owner, stage, sources, cache, propose)

    def open_single() -> bool:
        """Still bound for the human, and one finding's card (a merged card is never reused)."""
        return out.answer is None and not is_merged(out.question)

    if open_single():
        out.answer = _reuse_by_rule(ctx, out.question)
    if open_single():
        out.answer = _reuse_by_matcher(ctx, out.question)
    if out.answer is None:
        out.answer = _low_stakes(out.question)
    if open_single():
        out.answer, out.earlier, out.epic_checked = _epic().consult(ctx, out.question)
    return out


def _flow_rulings(ctx: Ctx, q: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The human's earlier answers in this flow other than to `q` itself; none when they cannot be read."""
    try:
        rulings = flow_rulings.rulings_of(ctx.flow)
    except (OSError, ValueError):
        return []
    qid = str(q.get("id") or "")
    return [r for r in rulings if r["id"] != qid]


def _reuse_by_rule(ctx: Ctx, q: Dict[str, Any]) -> Optional[Answer]:
    """
    The human's earlier answer in this flow that settles this question by rule, as a `reused` answer naming the
    earlier question, or None (#1118). The question is about a finding that repeats one an answered card covered
    (`repeat_of`), the earlier option is one of this question's, neither question is a kind an earlier answer never
    settles (risk, purpose), and the new finding is no more severe than the one answered (#1117 F22: a finding
    that grew worse is asked again; when either severity is unknown the rule still applies). A driver-built
    `must_ask` card is reused only this way.
    """
    from scripts.flow3 import epic_matcher  # imported late: it imports this module
    if str(q.get("kind") or "") not in epic_matcher.REUSABLE_KINDS:
        return None
    rulings = _flow_rulings(ctx, q)
    twin = flow_rulings.by_finding(rulings, str(q.get("repeat_of") or ""))
    if twin is None or str(twin.get("kind") or "") not in epic_matcher.REUSABLE_KINDS:
        return None
    new, old = finding_route.severity_rank(q.get("severity")), finding_route.severity_rank(twin.get("severity"))
    if new is not None and old is not None and new < old:
        record.journal(ctx.flow, "Finding %s repeats %s, which you answered, but it is now more severe (%s, was %s); "
                                 "asked again." % (q.get("id"), q.get("repeat_of"), q.get("severity"),
                                                   twin.get("severity")))
        return None
    opt = _option(q, str(twin.get("answer") or ""))
    if opt is None:
        return None
    qid = str(q.get("id") or "")
    answer = Answer(qid, str(opt["id"]), str(opt.get("label") or ""), "reused", ruling_id=str(twin["id"]),
                    reason="Finding %s repeats %s, which you answered: \"%s\"."
                           % (qid, q.get("repeat_of"), twin.get("answer_text") or opt.get("label") or ""))
    _journal_reuse(ctx, answer, "rule")
    return answer


def _reuse_by_matcher(ctx: Ctx, q: Dict[str, Any]) -> Optional[Answer]:
    """
    For a question of a reusable kind that is not `must_ask`, the epic matcher reads this flow's answers and may
    apply one, as a `reused` answer (#1118). `questions.epic_answers: off` turns this off. A failed read or matcher
    call is no answer: the question goes to the human.
    """
    from scripts.flow3 import epic_matcher  # imported late: it imports this module
    if str(q.get("kind") or "") not in epic_matcher.REUSABLE_KINDS:
        return None
    if q.get("must_ask") is True or ctx.cfg.questions_epic_answers == "off":
        return None
    rulings = _flow_rulings(ctx, q)
    if not rulings:
        return None
    try:
        found, _note, _checked = epic_matcher.judge_checked(ctx, cast(List[Ruling], rulings),
                                                      epic_matcher.view_of_question(q), "apply")
    except (OSError, ValueError):
        return None
    if found is None:
        return None
    answer = Answer(str(q.get("id") or ""), found.option_id, found.text, "reused", ruling_id=found.ruling_id,
                    reason=found.reason.replace("Taken from your answer", "Taken from your earlier answer", 1))
    _journal_reuse(ctx, answer, "matcher")
    return answer


def _low_stakes(q: Dict[str, Any]) -> Optional[Answer]:
    """
    The recommended option as a `driver` answer, `settled: low_stakes`, when the asking step marked the question
    `low_stakes` AND gave the basis it verified (`basis_verified`, stakes.verify_basis; #1118, #1117), else None.
    A merged card qualifies when the step verified a basis for every member. Never for a risk or purpose question
    (stakes.NEVER_LOW), and never without a recommended option that exists. The reason is the basis lines.
    """
    eligible = str(q.get("low_stakes") or "").strip()
    raw = q.get("basis_verified")
    basis = [str(b).strip() for b in raw if str(b or "").strip()] if isinstance(raw, list) else []
    if not eligible or not basis or str(q.get("kind") or "") in stakes.NEVER_LOW or q.get("no_low_stakes"):
        return None
    opt = _option(q, str(q.get("recommended") or ""))
    if opt is None:
        return None
    return Answer(str(q["id"]), str(opt["id"]), str(opt.get("label") or ""), "driver",
                  reason="; ".join(basis), settled="low_stakes", basis=tuple(basis))


def _journal_reuse(ctx: Ctx, answer: Answer, how: str) -> None:
    """One `answer_reused` event per reuse; the readable journal line is written with the other auto answers."""
    try:
        ctx.flow.event("answer_reused", question=answer.question_id, ruling=answer.ruling_id, option=answer.option_id,
                       match=how)
    except OSError:
        pass  # the event log is unwritable; the answer and its decision record still stand


def _asked_again(owner: Optional[Owner], q: Mapping[str, Any]) -> Dict[str, str]:
    """The human's earlier answer that this question asks again (see Owner), or {}."""
    return dict(((owner or {}).get("asked_again") or {}).get(str(q.get("id") or "")) or {})


def _risk_if_protected(ctx: Ctx, q: Dict[str, Any]) -> None:
    """Make a question that names a protected path a risk one, unless its kind is already the human's alone."""
    named = [] if str(q.get("kind") or "") in NEVER_BY_PRINCIPLE else protected_named(ctx, q)
    if named:
        # Whether a protected file may change is never a detail: it goes to the human as a risk.
        q["kind"] = "risk"
        if not str(q.get("risk") or "").strip():
            q["risk"] = "This question is about a protected path (%s); only you can allow a change there." % ", ".join(named)


def _decide_alone(ctx: Ctx, q: Dict[str, Any], text: str, by_id: Dict[str, Principle],
                  owner: Optional[Owner] = None, stage: str = "", sources: Optional[Sources] = None,
                  cache: Optional[Dict[str, Any]] = None, propose: bool = False) -> _Outcome:
    out = _Outcome(question=q)
    cache = cache if cache is not None else {}
    if q.get("must_ask") is True or q.get("human_only") is True:
        # The driver built this card for the human: no principle, scout or default answers it. Only _decide may still
        # settle it, with the human's own earlier answer (_reuse_by_rule) or a verified low-stakes basis (_low_stakes).
        return out
    _risk_if_protected(ctx, q)
    kind = str(q.get("kind") or "")
    if is_merged(q):
        # One answer for several findings is never given for the human, by a principle, a settle or _assume.
        return out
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
        if q.get("refused_options") and (len(_options(q)) < 2 or _option(q, str(q.get("recommended") or "")) is None):
            # What is left after the options the driver cannot honour is no longer a choice.
            out.answer = _settle(ctx, q, "ownership", "The driver cannot add the file(s) of option %s."
                                 % _refused_text(q["refused_options"]))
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

def source_label(source: str) -> str:
    """Human-readable label for an answer source. "consensus" renders as "the panel"; all others unchanged."""
    if source == "consensus":
        return "the panel"
    if source == "parent":
        return "your answer on the parent ticket"
    if source.startswith("reused:"):
        return "your earlier answer in this flow (%s)" % source[len("reused:"):]
    return source


def _decision_row(ctx: Ctx, stage: str, card: Dict[str, Any], answer: Answer) -> Dict[str, Any]:
    source = "principle:%s" % answer.principle_id if answer.source == "principle" else answer.source
    if answer.source == "epic":
        source = "epic:%s" % answer.ruling_id
    if answer.source == "reused":
        source = "reused:%s" % answer.ruling_id
    pick = card.get("principle_pick")
    row = {
        "recommended": str(card.get("recommended") or "") or None,
        "principle_pick": (answer.option_id or None) if answer.source == "principle"
        else (str(pick.get("option_id") or "") or None if isinstance(pick, dict) else None),
        "ts": _now(), "flow": ctx.flow.name, "issue": ctx.issue, "stage": stage, "id": answer.question_id,
        "question": card.get("decision", ""), "kind": card.get("kind", ""), "themes": card.get("themes", []),
        "options": card.get("options", []), "answer": answer.option_id, "answer_text": answer.text,
        "source": source, "reason": answer.reason, "verbatim": answer.verbatim_path, "overruled": False,
    }
    if answer.settled:
        row["settled"] = answer.settled
        row["basis"] = list(answer.basis)
    if isinstance(card.get("consensus_eval"), dict):
        row["consensus_pick"] = card["consensus_eval"].get("pick")
        row["consensus_voters"] = list(card["consensus_eval"].get("voters") or [])
        # Whether the card the human saw carried the "Panel agrees" marker: False for a held-out agreement, a split,
        # or a question the panel answered itself. Rows written before this field existed are anchored data.
        row["consensus_shown"] = bool(card["consensus_eval"].get("shown"))
        # Added in #708. Rows written before it lack both fields: a missing `answered_in_group` reads as false,
        # and before #708 a split always logged a null pick, so a missing `consensus_split` is not a split.
        row["consensus_split"] = card["consensus_eval"].get("split")
        row["answered_in_group"] = bool(answer.in_group)
    if answer.source == "consensus":
        row["voters"] = list(answer.consensus_experts)
    return row


def _record(ctx: Ctx, stage: str, card: Dict[str, Any], answer: Answer, batch_id: str = "") -> None:
    if answer.option_id == SPLIT_OPTION and is_merged(card):
        # A split decides nothing. The per-finding card that reuses this id later records the real
        # answer; the step keeps which findings the merged card covered (review: `split_groups`).
        return
    record.write_decision(ctx.flow, card, answer, stage, batch_id)
    principles.append_decision(ctx.repo, _decision_row(ctx, stage, card, answer))


def _by_who(answer: Answer) -> str:
    if answer.source == "principle":
        return "principle %s" % answer.principle_id
    if answer.source == "driver":
        if answer.settled == "low_stakes":
            return "the driver (low stakes; overrule it at the merge gate)"
        return "the driver (not a question for a person)"
    if answer.source == "epic":
        return "your earlier answer in this epic (ruling %s)" % answer.ruling_id
    if answer.source == "reused":
        return "your earlier answer in this flow (question %s)" % answer.ruling_id
    if answer.source == "consensus":
        return consensus.panel_label(answer.consensus_experts)
    return answer.source


def _journal_auto(ctx: Ctx, card: Dict[str, Any], answer: Answer) -> None:
    record.journal(ctx.flow, "Question %s (%s) answered by %s: %s. %s"
                   % (answer.question_id, card.get("kind", ""), _by_who(answer), answer.text, answer.reason))


# -- the batch -------------------------------------------------------------------------------

def _batch_path(flow: FlowDir) -> Path:
    return flow.path / "questions.json"


@contextmanager
def _batch_lock(flow: FlowDir) -> Iterator[None]:
    """Hold the flow's question batch for one read-change-write. Blocks: the holder is quick, or is
    reading the human's reply. The reply and the epic sweep both change cards, from different processes."""
    fd = os.open(str(flow.path / "questions.lock"), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _save_batch(flow: FlowDir, batch: Dict[str, Any]) -> None:
    atomic_write_text(_batch_path(flow), json.dumps(batch, indent=2, sort_keys=True) + "\n")
    atomic_write_text(flow.path / "questions.md", render_md(batch))


def _load_batch(flow: FlowDir) -> Optional[Dict[str, Any]]:
    return read_json_object(_batch_path(flow))


def _batch_id(batch: Mapping[str, Any]) -> str:
    """A batch's identity, `stage:created`: question ids repeat from one batch to the next, this does not."""
    return "%s:%s" % (batch.get("stage") or "", batch.get("created") or "")


def open_batch(flow: FlowDir) -> Optional[Dict[str, Any]]:
    """The batch waiting for the human, or None."""
    batch = _load_batch(flow)
    if batch is not None and batch.get("status") == "open":
        return batch
    return None


def save_human_cards(ctx: Ctx, stage: str, cards: List[Dict[str, Any]]) -> None:
    """Park a stage on cards the step built itself, for the human alone (`human_only`). Nothing resolves them: the
    batch is saved as it is, with no automatic answers, and the stage waits for the answer."""
    batch = {"stage": stage, "created": _now(), "status": "open", "cards": cards, "auto": {}}
    with _batch_lock(ctx.flow):
        _save_batch(ctx.flow, batch)
    record.journal(ctx.flow, "Waiting for you at %s: %s." % (
        stage, ", ".join("%s (%s)" % (c["id"], c.get("kind", "")) for c in cards)))


def resolve(ctx: Ctx, stage: str, questions: List[Dict[str, Any]], repair: Optional[Repair] = None,
            owner: Optional[Owner] = None, propose: bool = False,
            preface: str = "") -> Tuple[Dict[str, Answer], List[Dict[str, Any]]]:
    """
    Resolve a step's questions. Returns the answers reached without the human and the cards that need
    the human; when there are cards, questions.json and questions.md are already written. `owner`
    says which unit's worker asked, so bookkeeping questions can be told from real ones. `propose`
    turns a fact nobody can find into a proposal card (a writing step), drafted at most once. `preface`
    is shown above the cards of the human batch (when there is one): who advised, what was decided
    without the human, and what is worth a look. An empty or blank preface is not saved.
    """
    if not questions:
        return {}, []
    questions = [check_adds(q, owner) for q in questions]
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
        card["earlier"] = dict(o.earlier) if o.earlier else None
        card["epic_checked"] = o.epic_checked
        about = (owner or {}).get("about")
        if about is not None:
            card["about"] = about(o.question)
        again = _asked_again(owner, o.question)
        if again:
            card["asked_again"] = again
            card["human_only"] = True  # so no epic sweep answers the open card with the answer being doubted
        return card

    waiting = [o for o in outcomes if o.answer is None]
    cards = {str(o.question["id"]): card_of(o) for o in waiting}
    incomplete = [{"id": cid, "missing": card_missing(c, owner)} for cid, c in cards.items() if card_missing(c, owner)]
    repaired: Set[str] = set()
    if incomplete and repair is not None:
        replacements = {str(r.get("id")): r for r in repair(incomplete) if isinstance(r, dict)}
        for o in waiting:
            cid = str(o.question["id"])
            if cid in replacements and card_missing(cards[cid], owner):
                replacement = dict(replacements[cid])
                # A repair reply restates the gaps; an impact the original already had is kept, not dropped.
                if not _filled(replacement.get("impact")) and _filled(o.question.get("impact")):
                    replacement["impact"] = o.question["impact"]
                o.question = check_adds(replacement, owner)
                o.earlier = None
                o.epic_checked = 0
                cards[cid] = card_of(o)
                repaired.add(cid)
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
    for o in waiting:
        _journal_affects(ctx, stage, o.question)

    # Consensus pass: evaluate panel agreement on questions with stance views
    consensus_cards: Dict[str, Dict[str, Any]] = {}
    overruled: Optional[Set[str]] = None
    overrule_note = ""
    for o in waiting:
        if not has_stance_views(o.question):
            continue  # flag off / no stances: card and row byte-identical
        cid = str(o.question["id"])
        card = cards[cid]
        ev = consensus.evaluate(stage, o.question, card, consensus_seats(o.question),
                               bool(protected_named(ctx, o.question)), cid in repaired)
        if not ev.eligible:
            continue
        card["consensus_eval"] = {"pick": ev.pick, "voters": list(ev.voters), "shown": False, "split": ev.split}
        if ev.agreement is None:
            continue
        c = ev.agreement
        # The overrules apply at every stage and in every mode: a flow may switch questions_consensus between runs,
        # and grouped approval works at review too, so the group must never offer a pick the human overruled.
        if overruled is None:
            overruled, overrule_note = panel_decided.overruled_ids(ctx.repo, ctx.flow.name)
            if overrule_note:
                # Fail closed: without the overrules the panel could put back a pick the human overruled, so
                # every agreement in this batch is shown, as under `show`, and the human answers it.
                # "Not applied" is only worth saying where an agreement could have been applied.
                what = ("the panel's agreements were shown, not applied: %s"
                        if stage == "plan" and ctx.cfg.questions_consensus == "apply"
                        else "earlier overrules could not be read (%s)")
                record.journal(ctx.flow, "Questions: %s; approve-panel is unavailable for this batch"
                               % (what % overrule_note))
        if not overrule_note and cid in overruled:
            # The human overruled the panel on this question in this flow: a re-plan asks them again, it never puts
            # the overruled pick back (decision 63). The card is shown as under `show`.
            card["consensus_eval"]["overruled"] = True
        elif overrule_note:
            # The overrules could not be read: the group must not approve this card (it may have been overruled).
            card["consensus_eval"]["overrule_unknown"] = True
        if stage == "plan" and ctx.cfg.questions_consensus == "apply" and not overrule_note and cid not in overruled:
            card["consensus"] = consensus.to_card(c)
            opt = _option(o.question, c.option_id)
            o.answer = Answer(cid, c.option_id, str((opt or {}).get("label") or ""), "consensus",
                              reason=consensus.marker(c), consensus_experts=tuple(c.voters))
            consensus_cards[cid] = card
            continue
        if consensus.held_out(ctx.flow.name, cid):
            # The 1-in-8 hold-out (decision 63): the agreement is logged but not shown, so the `show` trial has an
            # unanchored sample to compare against.
            continue
        card["consensus"] = consensus.to_card(c)
        card["consensus_eval"]["shown"] = True
    # Rebuild waiting and remove applied cids from cards so the applied question is NOT carded
    waiting = [o for o in waiting if o.answer is None]
    for cid in consensus_cards:
        cards.pop(cid, None)

    auto: Dict[str, Answer] = {}
    settled_outside: List[Tuple[Answer, str]] = []
    amendments: List[Tuple[Dict[str, Any], Answer]] = []
    for o in outcomes:
        if o.answer is None:
            continue
        o.answer = _with_adds(o.answer, _options(o.question))
        # For consensus answers, use the saved card with consensus_eval and consensus keys
        qid = str(o.answer.question_id)
        if o.answer.source == "consensus":
            card = consensus_cards.get(qid, card_of(o))
        else:
            card = card_of(o)
        _record(ctx, stage, card, o.answer)
        _journal_auto(ctx, card, o.answer)
        _journal_affects(ctx, stage, o.question)
        auto[o.answer.question_id] = o.answer
        src = o.answer.settled_from if propose and o.answer.source == "fact" else ""
        if src in _OUTSIDE:
            amendments.append((card, o.answer))
            settled_outside.append((o.answer, src))
    human_cards = list(cards.values())
    for o in waiting:
        if o.proposal is not None:
            ctx.flow.event("proposal_shown", stage=stage, question=str(o.question["id"]))
    # The plan is written before the batch. Amends are keyed and idempotent, so a repeat writes the same
    # addendum. Drops are worked out again from the scout on a re-run, so a crash between the plan write
    # and the batch save converges on the next run. On re-entry each fact card's addendum is replaced by
    # its key when it amends again, and removed when it does not. A question reworded between runs gets a
    # new key, so its old addendum is not removed (a known limit: the key hashes the decision text, the old
    # text is kept nowhere once the question changes, so the old key cannot be rebuilt).
    if propose:
        amended = {_addendum_key(stage, card) for card, _ in amendments}
        for q in questions:
            if q.get("kind") != "fact":
                continue
            # The drop covers both the settled-fact key and the key an accepted proposal card wrote
            # through apply_reply ("Proposed answer for: ...").
            for card in _fact_addendum_cards(stage, q, owner):
                if _addendum_key(stage, card) not in amended:
                    drop_plan_addendum(ctx, stage, card)
    for card, answer in amendments:
        amend_plan_interfaces(ctx, stage, card, answer)
    if human_cards:
        batch = {"stage": stage, "created": _now(), "status": "open", "cards": human_cards,
                 "auto": {qid: dataclasses.asdict(a) for qid, a in auto.items()}}
        if preface.strip():
            batch["preface"] = preface  # shown above the cards: who advised, what was decided, what to look at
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

def _stance_note(e: Dict[str, Any]) -> str:
    stance = str(e.get("stance") or "")
    if stance == "hold":
        return " (held)"
    if stance == "moved":
        return " (moved from `%s`)" % (e.get("was") or "")
    if stance == "absent":
        return " (did not answer the rebuttal round)"
    return ""


def _round_summary(experts: List[Dict[str, Any]], stage: str = "plan") -> str:
    """
    The first line of a rebuttal-round card: who moved, who held, who withdrew and who did not answer. The "no answers"
    line is only for a round where nobody moved, held or withdrew; it points to the report of the stage that ran the
    round (the card's own per-expert lines and journal.md for review, or the plan report's Rebuttal rounds section).
    """
    moved = ["%s moved from `%s` to `%s`" % (e.get("who"), e.get("was") or "", e.get("favours"))
             for e in experts if e.get("stance") == "moved"]
    held = ["%s holds `%s`" % (e.get("who"), e.get("favours")) for e in experts if e.get("stance") == "hold"]
    withdrawn = ["%s withdrew from `%s`" % (e.get("who"), e.get("was") or "") for e in experts
                 if e.get("stance") == "no_stance" and e.get("absent_reason") == ABSENT_WITHDRAWN]
    absent = ["%s did not answer the round" % e.get("who") for e in experts if e.get("stance") == "absent"]
    parts = moved + held + withdrawn + absent
    if not (moved or held or withdrawn):
        if stage == "review":
            return ('No rebuttal answers were recorded for this question; each expert\'s reason is listed below '
                    'and in journal.md.')
        return ('No rebuttal answers were recorded for this question; see the plan report\'s "Rebuttal rounds" '
                'section for why.')
    return "After one rebuttal round: %s." % "; ".join(parts)


def _absent_plain(code: str) -> str:
    """
    The plain words for an expert who did not answer the rebuttal round, from the absence code plan.py stored
    (types.ABSENT_*). The card never shows the stored code itself. An unknown code reads as "its reply could not
    be used".
    """
    return absent_text(str(code or "").strip())


def _render_card(card: Dict[str, Any], shared_risks: Optional[Set[str]] = None) -> List[str]:
    lines: List[str] = []
    ticket = card.get("ticket") or {}
    review_card = str(ticket.get("stage") or "") == "review"  # plan cards keep their own wording
    kind = str(card.get("kind") or "")
    if kind == "risk":
        risk_text = str(card.get("risk", ""))
        if shared_risks and risk_text.strip() in shared_risks:
            risk_text = "same as the shared risk at the top of this page."
        lines += ["## [%s] RISK" % card["id"], "", "**Risk:** %s" % risk_text, ""]
    else:
        lines += ["## [%s] %s" % (card["id"], kind), ""]
    if is_merged(card):
        covers = [c for c in _dicts(card.get("covers"))]
        lines += ["**Covers %d findings:**" % len(covers)]
        for c in covers:
            lines.append("- %s (%s): %s" % (c.get("finding_id"), c.get("lens"), c.get("title")))
        lines += ["", "Your answer applies to all %d findings. Answer `split` to be asked about each one separately."
                  % len(covers), ""]
    lines += ["**Ticket:** #%s %s. %s (stage: %s)" % (ticket.get("issue"), ticket.get("title", ""),
                                                     ticket.get("purpose", ""), ticket.get("stage", "")), ""]
    lines += ["**Decision:** %s" % card.get("decision", ""), ""]
    lines += ["**Why it has come up:** %s" % card.get("why", ""), ""]
    if _filled(card.get("impact")):
        lines += ["**Why it matters:** %s" % card["impact"], ""]
    if card.get("glossary"):
        lines += ["**Terms:** %s" % card["glossary"], ""]
    if _filled(card.get("outcome")):
        lines += ["**What you get under the recommendation:** %s" % card["outcome"], ""]
    proposal = card.get("proposal")
    if isinstance(proposal, dict) and proposal.get("parts"):
        lines += ["**Proposal:**"]
        for p in proposal.get("parts") or []:
            if not isinstance(p, dict):
                continue
            where = str(p.get("where") or "")
            tag = "from %s%s" % (p.get("source"), ", %s" % where if where else "")
            is_guess = p.get("source") == "invented" or bool(p.get("is_guess"))
            guess = " (guess)" if is_guess else ""
            lines.append("- %s: %s%s (%s)" % (p.get("name"), p.get("value"), guess, tag))
        guesses = [str(g) for g in proposal.get("guesses") or [] if str(g).strip()]
        if guesses:
            lines += ["", "**Still a guess:** %s" % "; ".join(guesses)]
        lines.append("")
    if card.get("no_proposal"):
        lines += ["**No proposal:** %s" % card["no_proposal"], ""]
    if isinstance(card.get("consensus"), dict):
        c_obj = consensus.from_card(card["consensus"])
        marker_text = consensus.marker(c_obj)
        option_label = ""
        for opt in card.get("options") or []:
            if isinstance(opt, dict) and opt.get("id") == c_obj.option_id:
                option_label = str(opt.get("label") or "")
                break
        lines += ["%s: %s" % (marker_text, option_label), ""]
    lines += ["**What changes under each option:**"]
    for opt in card.get("options") or []:
        if _filled(opt.get("impact")):
            lines += ["- `%s` %s" % (opt.get("id"), opt.get("label")),
                      "  - What you get or risk: %s" % opt["impact"],
                      "  - What changes: %s" % opt.get("consequence")]
        else:
            lines.append("- `%s` %s: %s" % (opt.get("id"), opt.get("label"), opt.get("consequence")))
        if _filled(opt.get("risk")):
            lines.append("  - **Risk:** %s" % opt["risk"])
        for a in opt.get("affects") or []:
            if isinstance(a, dict):
                lines.append("  - Affects #%s: %s" % (a.get("issue"), a.get("how")))
        if _adds(opt):
            lines.append("  - Adds to the files the worker may change: %s" % ", ".join(_adds(opt)))
    for r in _dicts(card.get("refused_options")):
        lines.append("- Not offered: %s. The driver cannot add its file (%s)." % (r.get("label"), r.get("why")))
    lines.append("- Reversible later: %s" % ("yes" if card.get("reversible") else "no"))
    lines += ["", "**What the experts think:**"]
    experts = [e for e in card.get("experts") or [] if isinstance(e, dict)]
    if any(e.get("origin") == "stance" for e in experts):
        live = [e for e in experts if not gave_no_stance(e)]
        # A withdrawal is an answer to the rebuttal round, so it counts as answered.
        withdrew = [e for e in experts if e.get("stance") == "no_stance" and e.get("absent_reason") == ABSENT_WITHDRAWN]
        suffix = ", %d withdrew" % len(withdrew) if withdrew else ""
        lines += ["**Stances:** %d of %d experts answered%s." % (len(live) + len(withdrew), len(experts), suffix), ""]
        mismatch = panel_mismatch({"expert_views": experts, "recommended": card.get("recommended")})
        if mismatch:
            lines += ["**Panel vs recommendation:** %s" % mismatch, ""]
    if card.get("panel"):
        lines += [_round_summary(experts, str(ticket.get("stage") or "")), ""]
        if _filled(card.get("open_point")):
            lines += ["**Still open:** %s" % card["open_point"], ""]
        lines += ["**Full arguments:**"]
    for e in experts:
        if e.get("stance") == "no_stance" and e.get("absent_reason") == ABSENT_WITHDRAWN:
            lines.append("- %s withdrew (earlier favoured `%s`): %s" % (e.get("who"), e.get("was") or "", e.get("why")))
            if e.get("needs_human"):
                lines.append("  - Asks for a human decision: %s" % e["needs_human"])
            continue
        if e.get("stance") == "no_stance" or (e.get("origin") == "stance" and gave_no_stance(e)):
            lines.append("- %s gave no stance (%s)." % (e.get("who"), _absent_plain(str(e.get("absent_reason") or ""))))
            continue
        lines.append("- %s favours `%s`%s: %s" % (e.get("who"), e.get("favours"), _stance_note(e), e.get("why")))
        if e.get("needs_human"):
            lines.append("  - Asks for a human decision: %s" % e["needs_human"])
        for c in _dicts(e.get("criticisms")):
            lines.append("  - Against `%s`: %s" % (c.get("option"), c.get("problem")))
        if _filled(e.get("reply")):
            lines.append("  - Reply to the strongest opposing point: %s" % e["reply"])
        if e.get("stance") == "absent":
            reason = _absent_plain(str(e.get("absent_reason") or ""))
            head = "  - Did not answer the rebuttal round" + (" (%s)" % reason if reason else "")
            # On a review card the absent expert's stance-pass criticisms are shown above, so they are said to stand.
            if review_card and _dicts(e.get("criticisms")):
                lines.append(head + "; the earlier view and its criticisms stand.")
            else:
                lines.append(head + ", so no criticisms are recorded; the earlier view stands.")
    before = card.get("before") or {}
    lines += ["", "**What we decided before** (context only, nothing is pre-selected):"]
    items = before.get("principles") or []
    prior = before.get("decisions") or []
    for p in items:
        lines.append("- Principle %s (%s): %s" % (p.get("id"), p.get("title"), p.get("statement")))
    for d in prior:
        times = ""
        if int(d.get("count") or 1) > 1:
            times = " (decided this way %d times, latest %s)" % (int(d["count"]), d.get("date"))
        lines.append("- %s, #%s: \"%s\" (%s). %s%s" % (d.get("date"), d.get("issue"), d.get("answer_text"),
                                                      source_label(str(d.get("source") or "")), d.get("reason"), times))
    if not items and not prior:
        lines.append("- Nothing relevant on record.")
    revisit = card.get("revisit")
    if revisit:
        lines += ["", "**A principle applies but this may be the exception:** %s. %s"
                  % (revisit.get("principle_id"), revisit.get("why"))]
    reasoning = card.get("reasoning")
    if isinstance(reasoning, dict):
        text = " ".join(p for p in [str(reasoning.get("why_this") or "").strip(),
                                    str(card.get("while_waiting") or "").strip()] if p)
        lines += ["", "**Recommendation:** `%s`. %s" % (card.get("recommended"), text)]
        relied = ["%s's %s%s" % (r.get("expert"), r.get("part"),
                                 " of `%s`" % r["option"] if r.get("option") else "")
                  for r in _dicts(reasoning.get("relied_on"))]
        if relied:
            lines.append("- Relied on: %s" % "; ".join(relied))
        for cost in reasoning.get("accepted_costs") or []:
            lines.append("- Accepted cost: %s" % cost)
        if _filled(reasoning.get("dissent")):
            lines.append("- Remaining dissent and why it does not win: %s" % reasoning["dissent"])
        elif card.get("stage") == "review":
            # Built cards carry their views as `experts`, not `expert_views`.
            if not live_views({"expert_views": experts}):
                lines.append("- Remaining dissent: none recorded; no expert backs any option after the round.")
            else:
                lines.append("- Remaining dissent: No expert disagreed with this.")
        lines.append("- Would change if: %s" % reasoning.get("would_change_if", ""))
    else:
        lines += ["", "**Recommendation:** `%s`. %s" % (card.get("recommended"), card.get("while_waiting", ""))]
    rec = str(card.get("recommended") or "")
    named = [e for e in experts if _filled(e.get("who")) and _filled(e.get("favours"))]
    backing = [str(e["who"]) for e in named if str(e["favours"]) == rec]
    against = ["%s (favours `%s`)" % (e["who"], e["favours"]) for e in named if str(e["favours"]) != rec]
    if named:
        lines.append("- Backing the recommendation: %s. Against it: %s." % (
            ", ".join(backing) or "nobody", ", ".join(against) or "nobody"))
    pick = card.get("principle_pick")
    if pick:
        lines.append("Principle %s points to option `%s`: %s. Nothing is applied until you answer."
                     % (pick.get("principle_id"), pick.get("option_id"),
                        str(pick.get("reason") or "").strip().rstrip(".")))
    earlier = card.get("earlier")
    if earlier:
        whose = "your own words on" if earlier.get("free_text") else "your answer on"
        where = "your stated rule" if earlier.get("source") == "stated" else (
            "%s #%s to \"%s\"" % (whose, earlier.get("issue"), earlier.get("question")))
        points = " It points to option `%s` here." % earlier["option_id"] if earlier.get("option_id") else ""
        lines += ["", "**You answered something like this earlier in this epic** (%s, %s): \"%s\".%s %s "
                  "Nothing is applied until you answer."
                  % (earlier.get("ruling_id"), where, earlier.get("answer_text"), points,
                     str(earlier.get("reason") or "").strip())]
    again = card.get("asked_again")
    if again:
        why = "The worker was reminded of it and asks again: %s" % again["reason"] if again.get("reason") else (
            "The worker was reminded of it and asks again; the worker gave no reason.")
        lines += ["", "**You answered this before in this ticket** (%s, \"%s\"): \"%s\". %s"
                  % (again.get("id"), again.get("question"), again.get("answer"), why)]
    lines.append("")
    return lines


render_card = _render_card


def render_md(batch: Dict[str, Any]) -> str:
    """The batch as one readable document, one section per card."""
    cards = [c for c in batch.get("cards") or [] if isinstance(c, dict)]
    lines = ["# Questions waiting for you at %s" % batch.get("stage", ""), "",
             "Reply in your own words, or one line per card as `<card id>: <option id>`.", ""]
    group_ids = panel_group(cards)
    group = set(group_ids)
    if group:
        open_count = sum(1 for c in cards if c.get("status") == "open")
        lines += ["%d the panel agreed on, %d need you." % (len(group), open_count - len(group)), ""]
    if str(batch.get("preface") or "").strip():
        lines += [str(batch["preface"]).rstrip(), "", "# The questions", ""]
    if len(group) >= 2:
        lines += ["## The panel agreed on these", "",
                  "Reply `%s` to take the panel's pick on all of them as your answer, `%s except <id> ...` to leave some open, or answer any card alone below."
                  % (GROUP_TOKEN, GROUP_TOKEN), ""]
        by_id = {str(c.get("id")): c for c in cards}
        for gid in group_ids:
            card = by_id[gid]
            pick = _pick_of(card)
            marker = consensus.marker(consensus.from_card(card["consensus"]))
            lines.append("- [%s] %s: `%s` %s (%s)" % (gid, card.get("decision", ""), pick,
                                                      _pick_label(card, pick), marker))
        lines.append("")
    risk_ids: Dict[str, List[str]] = {}
    for card in cards:
        if card.get("status") == "open" and card.get("kind") == "risk" and str(card.get("risk") or "").strip():
            risk_ids.setdefault(str(card["risk"]).strip(), []).append(str(card.get("id") or ""))
    shared = {text for text, ids in risk_ids.items() if len(ids) >= 2}
    if shared:
        lines += ["## Shared risk", ""]
        for text, ids in risk_ids.items():
            if text in shared:
                lines += ["**Risk for %s:** %s" % (", ".join(ids), text), ""]
    for card in cards:
        if card.get("status") == "answered":
            ans = card.get("answer") or {}
            lines += ["## [%s] answered" % card["id"], "", "%s: %s" % (card.get("decision", ""), ans.get("text", "")), ""]
        else:
            lines += _render_card(card, shared)
    auto = batch.get("auto") or {}
    if auto:
        lines += ["## Settled without you", ""]
        for qid, a in auto.items():
            who = a.get("source", "")
            if who == "principle":
                who = "principle %s" % a.get("principle_id", "")
            elif who == "epic":
                who = "your earlier answer in this epic, ruling %s" % a.get("ruling_id", "")
            elif who == "reused":
                who = "your earlier answer in this flow (%s)" % a.get("ruling_id", "")
            elif who == "consensus":
                who = consensus.panel_label(a.get("consensus_experts") or [])
            lines.append("- %s: %s (%s). %s" % (qid, a.get("text", ""), who, a.get("reason", "")))
        lines.append("")
    return "\n".join(lines)


# -- replies ---------------------------------------------------------------------------------

_FAST_LINE = re.compile(r"^\s*([^\s:=]+)\s*[:=]\s*(\S+)\s*$")
GROUP_TOKEN = 'approve-panel'  # reply line; 'approve-panel except <id> [<id> ...]' leaves the named cards open (ids matched to open card ids ignoring case; any unrecognised id means the group approves nothing) (in scripts/flow3/questions.py)
GROUP_REASON = 'approved with the panel group'
_GROUP_LINE = re.compile(r"^\s*approve-panel(?:\s+except\b(.*?))?\s*$", re.IGNORECASE)
# A line that starts like the token (decorated, punctuated, misspelt, or with words after it): quoted back when the
# group was not applied.
_GROUP_START = re.compile(r"^[\s>\-*`'\"_]*approve[\W_]{0,3}panel", re.IGNORECASE)
# Any mention of the token, however decorated. Deliberately broad: it only limits what the interpreter may answer.
_GROUP_MENTION = re.compile(r"approve[\W_]{0,3}panel", re.IGNORECASE)


def panel_group(cards: Iterable[Mapping[str, Any]]) -> List[str]:
    """
    Ids, in input order, of the cards the panel agreed on that the group approval may answer: open, with
    consensus_eval.shown true, not overruled, not a split (even one with a pick), with a 'consensus' dict,
    not merged, and with a pick among the card's options. Held-out, split, overruled and merged cards never
    join. Overrule unknown (earlier overrules could not be read) cards never join either.
    Membership is read from the saved card state and never recomputed.
    """
    out: List[str] = []
    for card in cards:
        if card.get("status") != "open":
            continue
        ev = card.get("consensus_eval")
        if (not isinstance(ev, dict) or ev.get("shown") is not True or ev.get("overruled") or ev.get("split")
                or ev.get("overrule_unknown")):
            continue
        if not isinstance(card.get("consensus"), dict) or is_merged(card):
            continue
        pick = ev.get("pick")
        if pick is None or pick not in [o.get("id") for o in _dicts(card.get("options"))]:
            continue
        out.append(str(card["id"]))
    return out


def _pick_of(card: Mapping[str, Any]) -> str:
    ev = card.get("consensus_eval")
    return str(ev.get("pick") or "") if isinstance(ev, dict) else ""


def _pick_label(card: Mapping[str, Any], oid: str) -> str:
    return next((str(o.get("label") or o.get("id")) for o in _dicts(card.get("options")) if o.get("id") == oid), oid)


@dataclasses.dataclass(frozen=True)
class FastReply:
    picks: Dict[str, str]
    group: bool
    excluded: Tuple[str, ...]
    unknown_excluded: Tuple[str, ...]
    empty_except: bool = False  # 'approve-panel except' named no card id: the group approves nothing


def _group_line(line: str, cards: Mapping[str, Any]) -> "Optional[re.Match[str]]":
    """
    The match when `line` is a correctly written group line: the token alone, or `except` followed only by card ids.
    A word after `except` is an id when it names an open card or holds a digit (so a mistyped id is reported as one);
    any other word makes the line ordinary text, which the interpreter reads in full.
    """
    m = _GROUP_LINE.match(line)
    if m is None:
        return None
    known = {cid.lower() for cid in cards}
    toks = [t for t in re.split(r"[\s,]+", m.group(1) or "") if t]
    return m if all(t.lower() in known or any(ch.isdigit() for ch in t) for t in toks) else None


def _group_not_applied_note(text: str, cards: Dict[str, Dict[str, Any]]) -> str:
    """Why the group token was not applied: name bad card lines, quote near misses, or say it was mixed with free text."""
    reasons: List[str] = []
    free_text = False
    picked: Dict[str, str] = {}
    near: List[str] = []
    for ln in text.splitlines():
        if not ln.strip() or _group_line(ln, cards):
            continue
        if _GROUP_START.match(ln):
            near.append(ln.strip())
            continue
        m = _FAST_LINE.match(ln)
        if m is None:
            free_text = True
            continue
        cid, oid = m.group(1), m.group(2)
        if cid not in cards:
            same = [c for c in cards if c.lower() == cid.lower()]
            hint = " (write it as %s)" % same[0] if same else ""
            reasons.append("unknown card id %s%s" % (cid, hint))
        elif oid not in [o["id"] for o in cards[cid]["options"]]:
            reasons.append("%s has no option %s" % (cid, oid))
        elif picked.get(cid, oid) != oid:
            reasons.append("conflicting picks for %s" % cid)
        else:
            picked[cid] = oid
    if near:
        reasons.append("write the line as exactly `approve-panel` or `approve-panel except <id> ...` (you wrote: %s, "
                       "which was read as ordinary words)" % "; ".join('"%s"' % ln for ln in near))
    if free_text:
        reasons.append("the reply mixed it with free text")
    return ("approve-panel was not applied%s. Reply `approve-panel` alone, or with `<card id>: <option id>` lines."
            % (": " + "; ".join(reasons) if reasons else ""))


def _hold_back_panel_picks(text: str, cards: Dict[str, Dict[str, Any]], placed: Dict[str, Dict[str, str]],
                           unplaced: List[str]) -> None:
    """
    For a reply that mentions the group token but was not a valid fast reply: the interpreter must not turn the
    mention into approvals. On a card showing the panel's agreement it may only choose a different option; the
    panel's pick (or an answer naming no option) is taken only from the human's own `<id>: <option>` line.
    """
    explicit: Dict[str, Set[str]] = {}
    for ln in text.splitlines():
        m = _FAST_LINE.match(ln)
        if m is not None:
            explicit.setdefault(m.group(1), set()).add(m.group(2))
    for cid in list(placed):
        ev = cards[cid].get("consensus_eval")
        if not isinstance(ev, dict) or ev.get("shown") is not True:
            continue
        oid = placed[cid]["option_id"]
        if oid in ("", _pick_of(cards[cid])) and explicit.get(cid) != {oid}:
            del placed[cid]
            unplaced.append("%s: the reply mentions approve-panel, so reply `%s: <option id>` on its own line to "
                            "answer this card" % (cid, cid))


def _fast_path(text: str, cards: Dict[str, Dict[str, Any]]) -> Optional[FastReply]:
    picked: Dict[str, str] = {}
    group = False
    empty_except = False
    excluded: List[str] = []
    unknown: List[str] = []
    open_by_lower = {cid.lower(): cid for cid in cards}
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None
    for line in lines:
        g = _group_line(line, cards)
        if g:
            group = True
            toks = [t for t in re.split(r"[\s,]+", g.group(1) or "") if t]
            if g.group(1) is not None and not toks:
                empty_except = True
            for tok in toks:
                hit = open_by_lower.get(tok.lower())
                if hit is None:
                    unknown.append(tok)
                elif hit not in excluded:
                    excluded.append(hit)
            continue
        m = _FAST_LINE.match(line)
        if not m or m.group(1) not in cards:
            return None
        cid, oid = m.group(1), m.group(2)
        if oid not in [o["id"] for o in cards[cid]["options"]]:
            return None
        if picked.get(cid, oid) != oid:
            return None
        picked[cid] = oid
    if not picked and not group:
        return None
    return FastReply(picks=picked, group=group, excluded=tuple(excluded), unknown_excluded=tuple(unknown),
                     empty_except=empty_except)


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


# -- words addressed to a card (#1232, #1359) -------------------------------------------------

# A reply line that opens with an open card's id: `<card-id>: <words>`. Lines after it, up to a blank line or the
# next card's line, belong to the same card.
_CARD_HEAD = re.compile(r"^\s*([^\s:=]+)\s*[:=]\s*(.*)$")
# `<card-id>: feedback: <words>`: words about the card that are not an answer to it.
_FEEDBACK_BODY = re.compile(r"^feedback\s*:\s*(.*)$", re.IGNORECASE | re.DOTALL)
# `<option-id> — <words>`: what Tower sends for a pick with details typed on it.
_OPTION_WORDS = re.compile(r"^(\S+)\s+\u2014\s+(.+)$", re.DOTALL)
# How many times one question is put again on the human's feedback before the card asks for a decision.
REPOSE_CAP: Final = 3


@dataclasses.dataclass
class Addressed:
    """What a reply said to cards by id, with no model call: free-text answers, feedback, and the rest of the reply."""
    answers: Dict[str, Dict[str, str]] = dataclasses.field(default_factory=dict)
    feedback: Dict[str, str] = dataclasses.field(default_factory=dict)
    unplaced: List[str] = dataclasses.field(default_factory=list)
    unused: Dict[str, str] = dataclasses.field(default_factory=dict)  # the words behind each card's `unplaced` note
    rest: str = ""


def _address(text: str, cards: Dict[str, Dict[str, Any]]) -> Addressed:
    """
    Take out of `text` every `<open-card-id>: <words>` block that is not a bare option pick. The words are the card's
    answer (option "" and the text verbatim; a leading `<option-id> \u2014 ` picks that option), or its feedback when they
    start with `feedback:`. Bare picks, `approve-panel` lines and every other line stay in `rest`, in order.
    A card addressed twice, or a card that cannot take free text, gets an `unplaced` note and stays open.
    """
    out = Addressed()
    kept: List[str] = []
    current: Optional[Tuple[str, List[str], List[str]]] = None  # (card id, raw lines, body lines)
    seen: Dict[str, int] = {}
    blocks: List[Tuple[str, List[str], List[str]]] = []

    def close() -> None:
        nonlocal current
        if current is not None:
            blocks.append(current)
            current = None

    for raw in text.splitlines():
        if not raw.strip():
            close()
            kept.append(raw)
            continue
        head = _CARD_HEAD.match(raw)
        if _group_line(raw, cards):
            close()
            kept.append(raw)
        elif head and head.group(1) in cards:
            close()
            first = head.group(2).strip()
            if first and len(first.split()) == 1 and not first.lower().startswith("feedback:"):
                kept.append(raw)  # one token: a pick (or a mistyped one); the pick path reads it, as before
            else:
                current = (head.group(1), [raw], [head.group(2)])
        elif current is not None:
            current[1].append(raw)
            current[2].append(raw.strip())
        else:
            kept.append(raw)
    close()

    placed_at: List[Tuple[str, List[str], str]] = []
    for cid, raw_lines, body_lines in blocks:
        body = "\n".join(body_lines).strip()
        options = [str(o["id"]) for o in cards[cid].get("options") or []]
        if not body or body in options:
            kept.extend(raw_lines)  # empty, or a bare pick: the pick path reads it
            continue
        placed_at.append((cid, raw_lines, body))
        seen[cid] = seen.get(cid, 0) + 1
    for cid, raw_lines, body in placed_at:
        card = cards[cid]
        if seen[cid] > 1:
            note = "%s: the reply says more than one thing to it; send one answer or one piece of feedback" % cid
            if note not in out.unplaced:
                out.unplaced.append(note)
            out.unused[cid] = out.unused[cid] + "\n" + body if cid in out.unused else body
            continue
        fb = _FEEDBACK_BODY.match(body)
        if fb:
            words = fb.group(1).strip()
            if not words:
                out.unplaced.append("%s: feedback with no words" % cid)
            else:
                out.feedback[cid] = words
            continue
        options = [str(o["id"]) for o in card.get("options") or []]
        withwords = _OPTION_WORDS.match(body)
        if withwords and withwords.group(1) in options:
            out.answers[cid] = {"option_id": withwords.group(1), "text": withwords.group(2).strip(), "reason": ""}
            continue
        if is_merged(card):
            out.unplaced.append("%s: this card covers several findings, so pick one of its options (or split it); "
                                "words alone cannot answer it" % cid)
            out.unused[cid] = body
            continue
        # Words alone, on a fact card too: _read_fact_words reads them before anything is amended (#1232).
        out.answers[cid] = {"option_id": "", "text": body, "reason": ""}
    out.rest = "\n".join(kept)
    return out


def _can_repose(card: Mapping[str, Any]) -> str:
    """"" when feedback may put this card again, else why it may not."""
    if card.get("followup"):
        return "this card asks you to confirm what you typed; pick an option, or answer in your own words"
    if is_merged(card):
        return "this card covers several findings; pick an option or split it"
    if card.get("from_fact"):
        return "this is a proposal for a name or shape; answer it with your changes in words"
    if any(o.get("id") == SPLIT_OPTION for o in card.get("options") or []):
        return "this card offers a split; answer it"
    if len(card.get("feedback_rounds") or []) >= REPOSE_CAP:
        return ("it has been put again %d times on your feedback; pick an option, or answer in your own words"
                % REPOSE_CAP)
    return ""


def _prompt_card(card: Mapping[str, Any]) -> Dict[str, Any]:
    """The card as the reposer reads it: what the human saw, without the driver's bookkeeping."""
    return {
        "id": card.get("id"), "question": card.get("decision"), "context": card.get("why"), "kind": card.get("kind"),
        "options": [{k: o.get(k) for k in ("id", "label", "consequence", "impact", "risk", "adds_files") if o.get(k)}
                    for o in card.get("options") or []],
        "recommended": card.get("recommended"), "risk": card.get("risk"), "impact": card.get("impact"),
        "expert_views": [{"expert": e.get("who"), "favours": e.get("favours"), "why": e.get("why")}
                         for e in card.get("experts") or []],
    }


def _repose(ctx: Ctx, card: Dict[str, Any], feedback: str, rel: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Put an open card again with the human's feedback (#1359). Returns (the new card, "") or (None, why not).
    The new card has the same id and stage, so the step that asked finds its answer where it expects it. It is
    never answered by a principle, a ruling or the panel: the human asked to be asked again. Only a runner stop
    (the model gave nothing usable) becomes "why not"; a budget, limit, permission or kill stop still stops the flow.
    """
    why_not = _can_repose(card)
    if why_not:
        return None, why_not
    stage = str(card.get("stage") or "")
    rounds = [r for r in card.get("feedback_rounds") or [] if isinstance(r, dict)]
    raw = str(ctx.flow.get("worktree") or "")
    cwd = Path(raw) if raw and Path(raw).is_dir() else ctx.repo_root
    prompt = prompts.render(
        "reposer", card=json.dumps(_prompt_card(card), indent=2, sort_keys=True),
        rounds="\n".join("%d. %s (then: %s)" % (n, r.get("text", ""), r.get("what_changed", ""))
                         for n, r in enumerate(rounds, 1)) or "(none)",
        feedback=feedback)
    spec = CallSpec(role="reposer", prompt=prompt, schema=schemas.REPOSE, cwd=cwd, tools=FACT_TOOLS,
                    allowed_tools=FACT_TOOLS, label=str(card.get("id") or ""))
    try:
        out = _call(ctx, spec).output or {}
    except FlowStop as exc:
        if exc.cls != "runner":
            raise
        return None, exc.reason
    question = out.get("question")
    changed = str(out.get("what_changed") or "").strip()
    if not isinstance(question, dict) or not changed:
        return None, "the reposer returned no new question"
    question = strip_driver_fields(question)
    question["id"] = card["id"]
    question["kind"] = card.get("kind") or question.get("kind")
    if card.get("reversible") is False:
        question["reversible"] = False
    if card.get("must_ask"):
        question["must_ask"] = True
    # The new version may offer only the files the step already checked for the old one.
    checked = {f for o in _options(card) for f in _adds(o)}
    released = {str(f) for o in _options(card) for f in o.get("releases") or []}
    owner: Optional[Owner] = {"unit": card["unit"], "cannot_add": lambda path: "" if path in checked else
                              "the step that asked has not checked this file",
                              "releasable": lambda path: path in released} if card.get("unit") else None
    question = check_adds(question, owner)
    if question.get("refused_options"):
        return None, "the new version offers a file the driver cannot add: %s" % _refused_text(question["refused_options"])
    new = build_card(ctx, stage, question, bearing=list((card.get("before") or {}).get("principles") or []),
                     revisit=card.get("revisit"), purpose=str((card.get("ticket") or {}).get("purpose") or ""))
    for key in ("glossary", "unit", "earlier", "epic_checked", "covers", "refused_options", "about", "asked_again",
                "human_only"):
        if key in card:
            new[key] = card[key]
    new["what_changed"] = changed
    new["feedback_rounds"] = rounds + [{
        "ts": _now(), "text": feedback, "verbatim": rel, "what_changed": changed,
        "was": {"decision": card.get("decision"), "why": card.get("why"), "recommended": card.get("recommended"),
                "options": [{"id": o.get("id"), "label": o.get("label")} for o in card.get("options") or []]}}]
    missing = card_missing(new, owner)
    if missing:
        return None, "the new version lacks: %s" % ", ".join(missing)
    return new, ""


def _can_act_on(ctx: Ctx, card: Mapping[str, Any], words: str) -> bool:
    """
    Whether words typed on a card settle it (one model call, no tools). False when they ask something back, doubt the
    question or leave it undecided. A failed call is a FlowStop: the reply is saved, and nothing has been answered.
    """
    prompt = prompts.render("reply_triage", card=json.dumps(_prompt_card(card), indent=2, sort_keys=True),
                            answer=words)
    out = _call(ctx, CallSpec(role="reply_triage", prompt=prompt, schema=schemas.REPLY_TRIAGE, cwd=ctx.repo_root,
                              tools=(), label=str(card.get("id") or ""))).output or {}
    return out.get("proceed") is True


def _interpret_feedback(out: Mapping[str, Any], cards: Mapping[str, Any]) -> Dict[str, str]:
    """Feedback the voice call found in a plain-language reply, by open card id (an unknown id is dropped)."""
    found: Dict[str, str] = {}
    for item in out.get("feedback") or []:
        if isinstance(item, dict) and str(item.get("question_id")) in cards and str(item.get("text") or "").strip():
            cid = str(item["question_id"])
            found[cid] = (found[cid] + "\n" if cid in found else "") + str(item["text"]).strip()
    return found


def _note_typed_answers(flow: FlowDir, stage: str, batch_id: str, rel: str, own: Mapping[str, Any],
                        cards: Mapping[str, Mapping[str, Any]], placed: Mapping[str, Mapping[str, Any]]) -> None:
    """
    Keep each answer given in words (record.note_free_text). Call it before _settle_fact_choices, which rewrites the
    text. `own` holds the cards addressed by id. A pick with no words of its own is not a typed answer. An answer
    with no option has no reading and no outcome yet; what it was read as is recorded by whoever reads it.
    """
    for cid, p in placed.items():
        oid = str(p.get("option_id") or "")
        fact = bool(cards[cid].get("from_fact")) and oid in _AMEND_OPTIONS and oid != "accept"
        if cid not in own and oid and not (fact and p["text"].strip() not in ("", _pick_label(cards[cid], oid))):
            continue
        reading: Dict[str, Any] = {}
        if cid not in own:
            reading = {"option_id": oid, "answer": p["text"], "reason_quote": p["reason"]}
        elif oid:
            reading = {"option_id": oid}
        key = record.note_free_text(flow, {
            "stage": stage, "batch": batch_id, "question_id": cid, "entry": "own" if cid in own else "split",
            "text": p["text"], "human": rel, "reading": reading, "confidence": "high" if reading else None})
        if fact:
            record.note_free_text_outcome(flow, key, "fact_provided")
        elif oid:
            record.note_free_text_outcome(flow, key, "read_as:%s" % oid)


def _note_unplaced(flow: FlowDir, stage: str, batch_id: str, rel: str, text: str, unused: Mapping[str, str],
                   cards: Mapping[str, Any], unplaced: Sequence[str]) -> None:
    """
    Keep the words nothing could be done with. A row's text is what was said to that card, or the whole reply when
    only the voice call knows which part it meant; its `note` says why. Items with the same card and words share a
    row. A reply sent again adds none: by then its answered cards are closed, so it can be read differently.
    """
    for row in record.read_free_text_rows(flow):
        if row.get("batch") == batch_id and row.get("human") not in ("", rel):
            earlier = flow.path / str(row["human"])
            if earlier.is_file() and earlier.read_bytes() == text.encode("utf-8"):
                return
    notes: Dict[Tuple[str, str], List[str]] = {}
    for item in unplaced:
        head = item.split(":", 1)[0]
        cid = head if head in cards else ""
        notes.setdefault((cid, unused.get(cid) or text), []).append(item)
    for (cid, words), why in notes.items():
        key = record.note_free_text(flow, {
            "stage": stage, "batch": batch_id, "question_id": cid, "entry": "own" if cid in unused else "split",
            "text": words, "human": rel, "note": "\n".join(why)})
        record.note_free_text_outcome(flow, key, "unplaced")


def apply_reply(ctx: Ctx, text: str) -> Dict[str, Any]:
    """
    Take the human's reply. It is saved verbatim first. Confident answers close their cards;
    anything unplaced or contradictory leaves its card open; directions bind every later step.
    In an epic group, each answer also becomes a ruling the other tickets can reuse (docs/tower/USING.md "Epic groups").
    """
    with _batch_lock(ctx.flow):
        return _apply_reply(ctx, text)


def _apply_reply(ctx: Ctx, text: str) -> Dict[str, Any]:
    flow = ctx.flow
    rel = record.save_human(flow, text)
    batch = open_batch(flow)
    if batch is None:
        raise RuntimeError("there is no open question batch to answer")
    cards = {str(c["id"]): c for c in batch["cards"] if c.get("status") == "open"}
    resent = _resent_words(flow, cards, text)
    if resent:
        return {"answered": [], "still_open": list(cards), "directions": [], "reposed": [], "complete": False,
                "summary": "Already taken: these words are quoted on %s, which is still open. Answer it with "
                           "`go_ahead` or one of its options." % ", ".join(resent)}
    if not cards:
        voice.say(flow, text, source="reply")
        return {"answered": [], "still_open": [], "directions": [text],
                "summary": "No questions were open; your words were kept as a direction.", "complete": True}
    agreed = panel_group(cards.values())  # before any answer is applied
    # Cards the panel agreed on whose overrules could not be read: shown, but never grouped. A held-out card is
    # not one of them: naming its pick in the reply would break the hold-out.
    unreadable = [cid for cid, c in cards.items()
                  if isinstance(c.get("consensus_eval"), dict) and c["consensus_eval"].get("overrule_unknown")
                  and c["consensus_eval"].get("shown") is True]

    directions: List[str] = []
    unplaced: List[str] = []
    notes: List[str] = []
    grouped: Set[str] = set()
    group_approved: List[str] = []
    # Words addressed to a card by id are that card's answer, or its feedback; the rest of the reply (bare picks,
    # `approve-panel`, loose words) is read as before (#1232, #1359). Words with no option are checked first: ones
    # that do not settle a card that can be put again are feedback, not an answer. A card that cannot be put again
    # (_can_repose) takes them as its answer.
    addressed = _address(text, cards)
    for cid, a in list(addressed.answers.items()):
        if not a["option_id"] and not _can_repose(cards[cid]) and not _can_act_on(ctx, cards[cid], a["text"]):
            addressed.feedback[cid] = addressed.answers.pop(cid)["text"]
    owned = set(addressed.answers) | set(addressed.feedback)
    unplaced.extend(addressed.unplaced)
    pick_text = addressed.rest if owned or addressed.unplaced else text
    pick_cards = {cid: c for cid, c in cards.items() if cid not in owned}
    fast = _fast_path(pick_text, pick_cards)
    placed: Dict[str, Dict[str, Any]]
    if fast is not None:
        picks = dict(fast.picks)
        if fast.group and fast.empty_except:
            notes.append("approve-panel except needs at least one card id; nothing was approved through the group.")
        elif fast.group and fast.unknown_excluded:
            notes.append("approve-panel was not applied: %s is not an open question here. "
                         "Nothing was approved through the group."
                         % ", ".join(fast.unknown_excluded))
        elif fast.group:
            for cid in agreed:
                if cid in fast.excluded or cid in picks or cid in owned:
                    continue
                picks[cid] = _pick_of(cards[cid])
                grouped.add(cid)
                group_approved.append(cid)
        placed = {cid: {"option_id": oid, "text": _pick_label(cards[cid], oid),
                        "reason": GROUP_REASON if cid in grouped else "", "in_group": cid in grouped}
                  for cid, oid in picks.items()}
        interp: Dict[str, Any] = {
            "fast_path": True, "directions": [], "unplaced": [],
            "answers": [{"question_id": cid, "option_id": p["option_id"], "answer": p["text"],
                         "reason_quote": "", "confidence": "high"} for cid, p in placed.items()]}
        if fast.group:
            interp["group_approved"] = list(group_approved)
            interp["excluded"] = list(fast.excluded)
            interp["unknown_excluded"] = list(fast.unknown_excluded)
        record.save_interpretation(flow, rel, interp)
    else:
        # A correctly written group line is a command, not words, so only that whole line is kept from the
        # interpreter. Everything else reaches it exactly as written; what it may answer is limited below.
        interp_text = "\n".join(ln for ln in pick_text.splitlines() if not _group_line(ln, cards))
        if interp_text.strip() and pick_cards:
            out = voice.interpret(ctx, interp_text, list(pick_cards.values()))
        else:
            out = {"fast_path": False, "directions": [], "unplaced": [], "answers": []}
        record.save_interpretation(flow, rel, out)
        placed, voiced = _interpret_items(out, pick_cards)
        unplaced.extend(voiced)
        directions = [str(d.get("text")) for d in out.get("directions") or [] if isinstance(d, dict) and d.get("text")]
        for cid, words in _interpret_feedback(out, pick_cards).items():
            if cid in placed:
                unplaced.append("%s: the reply both answers and gives feedback on it; send one" % cid)
                del placed[cid]
            else:
                addressed.feedback[cid] = words
        if _GROUP_MENTION.search(text):
            _hold_back_panel_picks(text, cards, placed, unplaced)
            notes.append(_group_not_applied_note(text, cards))
    for cid, a in addressed.answers.items():
        if cid in placed:
            unplaced.append("%s: the reply answers it twice; send one answer" % cid)
            del placed[cid]
        else:
            placed[cid] = dict(a)
    for cid in list(addressed.feedback):
        if cid in placed:
            unplaced.append("%s: the reply both answers and gives feedback on it; send one" % cid)
            del placed[cid]
    if addressed.answers or addressed.feedback or addressed.unplaced:
        saved: Dict[str, Any] = dict(interp) if fast is not None else dict(out)
        saved["addressed"] = {"answers": sorted(addressed.answers), "feedback": sorted(addressed.feedback)}
        saved["unplaced"] = list(saved.get("unplaced") or []) + list(addressed.unplaced)
        record.save_interpretation(flow, rel, saved)

    stage = str(batch.get("stage") or "")
    batch_id = _batch_id(batch)
    _note_typed_answers(flow, stage, batch_id, rel, addressed.answers, cards, placed)
    checks = _read_fact_words(ctx, stage, cards, placed, rel)
    _settle_fact_choices(cards, placed, unplaced)
    # A comment on a pick keeps the option's name in front, so a summary that shows only the words still says
    # which was picked. A needs_text option's words are the value itself.
    for cid in addressed.answers:
        p = placed.get(cid)
        if p is None or not p["option_id"] or cards[cid].get("from_fact"):
            continue
        option = _option(cards[cid], p["option_id"])
        if option is not None and not option.get("needs_text"):
            p["text"] = '%s\nYour comment: "%s"' % (_pick_label(cards[cid], p["option_id"]), p["text"])
    for p in placed.values():
        if p.get("typed") and p["option_id"] not in _FACT_WORDS:
            p["text"] = '%s\nYou answered: "%s"' % (p["text"], p["typed"])
    _note_unplaced(flow, stage, batch_id, rel, text, addressed.unused, cards, unplaced)
    answered: List[str] = []
    amend: List[Tuple[Dict[str, Any], Answer]] = []
    for cid, p in placed.items():
        card = cards[cid]
        answer = Answer(cid, p["option_id"], p["text"], "human", reason=p["reason"], verbatim_path=rel,
                        shape=p.get("shape", ""), in_group=bool(p.get("in_group")))
        card["status"] = "answered"
        card["answer"] = dataclasses.asdict(answer)
        _record(ctx, stage, card, answer, batch_id)
        if cid in grouped:
            record.journal(flow, "Question %s answered by you (approved with the panel group): %s" % (cid, answer.text))
        else:
            record.journal(flow, "Question %s answered by you: %s. %s" % (cid, answer.text, answer.reason))
        if card.get("from_fact") and answer.option_id in _AMEND_OPTIONS:
            amend.append((_plan_card(card), answer))
        answered.append(cid)
        if card.get("followup"):
            if answer.option_id == GO_AHEAD:
                _direct_go_ahead(flow, card)
            _note_replaced_words(ctx, card, answer, batch_id)
            continue
        if answer.option_id == SPLIT_OPTION and is_merged(card):
            continue  # a split is not a decision, so it is not a ruling for the epic
        try:
            _epic().note_answer(ctx, card, answer, batch_id)
        except Exception as exc:  # the answer itself is recorded; only its reuse by other tickets is lost (F16)
            record.journal(flow, "Could not add the answer to %s to the epic's rulings: %s" % (cid, exc))
    for d in directions:
        voice.say(flow, d, source="reply")
        record.journal(flow, "Direction from you: %s" % d)
    # Feedback on a card puts that question again, changed by what was said (#1359). The same id keeps the step's
    # answer slot; the card stays open. Words that could not be used are still kept, as a direction.
    reposed: List[str] = []
    for cid, words in addressed.feedback.items():
        if cid in placed or cards[cid].get("status") != "open":
            continue
        key = record.note_free_text(flow, {  # before the call, which can stop the flow
            "stage": stage, "batch": batch_id, "question_id": cid, "entry": "own" if cid in owned else "split",
            "text": words, "human": rel, "note": "feedback"})
        new, why = _repose(ctx, cards[cid], words, rel)
        record.note_free_text_outcome(flow, key, "unplaced" if new is None else "reposed")
        if new is None:
            unplaced.append("%s: your feedback is saved, but the question could not be put again: %s" % (cid, why))
            voice.say(flow, "Feedback on question %s: %s" % (cid, words), source="reply")
            record.journal(flow, "Feedback on %s kept as a direction; the question was not put again: %s" % (cid, why))
            continue
        batch["cards"] = [new if str(c.get("id")) == cid else c for c in batch["cards"]]
        cards[cid] = new
        reposed.append(cid)
        record.journal(flow, "Question %s put again on your feedback: %s" % (cid, new["what_changed"]))
        flow.event("card_reposed", stage=stage, question=cid, round=len(new["feedback_rounds"]),
                   feedback=words[:500], what_changed=str(new["what_changed"])[:500])
    # The plan is written before the batch. Amends are keyed and idempotent, so a repeat writes the same
    # addendum. Drops are worked out again from the scout on a re-run, so a crash between the plan write
    # and the batch save converges on the next run. On re-entry each fact card's addendum is replaced by
    # its key when it amends again, and removed when it does not (the human chose leave_untested or
    # revisit_plan, or the fact is not settled). A question reworded between runs gets a new key, so its
    # old addendum is not removed (a known limit: the key hashes the decision text, the old text is kept
    # nowhere once the question changes, so the old key cannot be rebuilt).
    for cid, p in placed.items():
        card = cards[cid]
        if card.get("from_fact") and p["option_id"] not in _AMEND_OPTIONS:
            drop_plan_addendum(ctx, stage, _plan_card(card))
    for card, answer in amend:
        amend_plan_interfaces(ctx, stage, card, answer)
    # Typed words on a fact card that could not be read clearly: the card is put again as its check card, and
    # nothing was amended or dropped for it.
    for cid, check in checks.items():
        batch["cards"] = [check if str(c.get("id")) == cid else c for c in batch["cards"]]
        del cards[cid]
        cards[str(check["id"])] = check
        record.journal(flow, "Your words on %s were not clear enough to act on; nothing changed, and %s asks whether "
                             "this is what you meant: %s" % (cid, check["id"], check["decision"]))
        flow.event("typed_answer_sent_back", stage=stage, question=cid, card=check["id"])
    if placed and not any(c.get("status") == "open" for c in batch["cards"]):
        batch["answered_at"] = _now()  # the batch's last open card was just closed
    _save_batch(flow, batch)
    for card, answer in amend:
        ctx.flow.event("proposal_answered", stage=stage, question=answer.question_id, option=answer.option_id)

    still_open = [cid for cid, c in cards.items() if c.get("status") == "open"]
    lines: List[str] = []
    for cid in answered:
        ans = cards[cid]["answer"]
        if cid in grouped:
            lines.append("Recorded %s: %s (you approved the panel's pick)" % (cid, ans["text"]))
            continue
        quote = ' (you said: "%s")' % ans["reason"] if ans.get("reason") else ""
        lines.append("Recorded %s: %s%s" % (cid, ans["text"], quote))
    for d in directions:
        lines.append("Direction noted, binding on later steps: %s" % d)
    for u in unplaced:
        lines.append("Could not place: %s" % u)
    lines.extend(notes)
    group_nothing = (fast is not None and fast.group and not fast.empty_except and not fast.unknown_excluded
                     and not grouped)
    if group_nothing and not agreed and unreadable:
        left = ", ".join("%s: %s" % (cid, _pick_of(cards[cid])) for cid in unreadable
                         if cards[cid].get("status") == "open")
        lines.append("approve-panel: your earlier overrules could not be read, so the panel's picks cannot be approved "
                     "as a group%s" % ("; answer these cards one by one: %s" % left if left else "."))
    elif group_nothing and not agreed:
        lines.append("approve-panel: no open card the panel agreed on, nothing approved.")
    elif group_nothing:
        lines.append("approve-panel: every card the panel agreed on was excluded or answered on its own line; "
                     "nothing else to approve.")
    for cid in reposed:
        lines.append("Put again on your feedback: %s. What changed: %s" % (cid, cards[cid]["what_changed"]))
    for cid, check in checks.items():
        lines.append("Not acted on yet: your words on %s. %s asks: %s" % (cid, check["id"], check["decision"]))
    sent = {str(c["id"]) for c in checks.values()}
    for cid in still_open:
        if cid not in reposed and cid not in sent:
            lines.append("Still open: %s" % cid)
    if not lines:
        lines.append("Nothing in the reply could be placed.")
    return {"answered": answered, "still_open": still_open, "directions": directions, "reposed": reposed,
            "sent_back": sorted(sent), "summary": "\n".join(lines), "complete": not still_open}


# -- the epic sweep (docs/tower/USING.md "Epic groups") ------------------------------------------------------

def apply_epic(ctx: Ctx, results: Mapping[str, Tuple[Optional[Answer], Optional[Mapping[str, object]]]],
               version: int, created: str = "", texts: Optional[Mapping[str, str]] = None,
               active_ids: Optional[List[str]] = None, versions: Optional[Mapping[str, int]] = None,
               tries: Optional[Mapping[str, Mapping[str, object]]] = None) -> Dict[str, Any]:
    """
    Give the open cards what the epic matcher concluded: an answer closes the card and is recorded
    like any other; a note (or none) replaces the card's earlier note. Each card named is marked as checked
    against ledger `version`. Cards the human answered in the meantime are left alone. When `created` is
    given and the open batch has since changed, nothing is applied; when `texts` is given, a card whose
    text has changed since is skipped. When `active_ids` is given, an open card's earlier note whose ruling
    is no longer in force is dropped. If the batch lock is held by another process, nothing is applied and the
    empty result is returned: the sweep retries on a later pass (the cards keep their epic_checked).
    `versions` names, per card, a version lower than `version` to mark instead: the card was checked only
    against the rulings up to it, and the rest are checked on a later pass. `tries` is, per card whose
    check could not run, the record of failed tries to keep on the card (`epic_tries`).
    """
    try:
        with nonblocking_flock(ctx.flow.path / "questions.lock"):
            return _apply_epic_locked(ctx, results, version, created, texts, active_ids, versions or {},
                                      tries or {})
    except LockHeld:
        return {"answered": [], "complete": False}


def _apply_epic_locked(ctx: Ctx, results: Mapping[str, Tuple[Optional[Answer], Optional[Mapping[str, object]]]],
                       version: int, created: str, texts: Optional[Mapping[str, str]],
                       active_ids: Optional[List[str]], versions: Mapping[str, int],
                       tries: Mapping[str, Mapping[str, object]]) -> Dict[str, Any]:
    flow = ctx.flow
    batch = open_batch(flow)
    if batch is None or (created and created != str(batch.get("created") or "")):
        return {"answered": [], "complete": False}
    stage = str(batch.get("stage") or "")
    answered: List[str] = []
    for card in batch["cards"]:
        cid = str(card.get("id") or "")
        if card.get("status") != "open":
            continue
        if texts is not None and cid in texts and str(card.get("decision") or "") != texts[cid]:
            continue
        if cid in tries:
            card["epic_tries"] = dict(tries[cid])
        if cid in results:
            answer, note = results[cid]
            card["epic_checked"] = min(version, int(versions.get(cid) or version))
            card.pop("epic_tries", None)
            if answer is not None and not is_merged(card):
                card["status"] = "answered"
                card["answer"] = dataclasses.asdict(answer)
                _record(ctx, stage, card, answer, _batch_id(batch))
                _journal_auto(ctx, card, answer)
                answered.append(cid)
                continue
            if answer is None:
                card["earlier"] = dict(note) if note is not None else None
            # A merged card is never answered by a ruling: it stays open and keeps its earlier note.
        earlier = card.get("earlier")
        if active_ids is not None and isinstance(earlier, dict) \
                and str(earlier.get("ruling_id") or "") not in active_ids:
            card["earlier"] = None
    if answered and not any(c.get("status") == "open" for c in batch["cards"]):
        batch["answered_at"] = _now()  # the batch's last open card was just closed
    _save_batch(flow, batch)
    return {"answered": answered,
            "complete": not any(c.get("status") == "open" for c in batch["cards"])}


def mark_epic_checked(flow: FlowDir, version: int) -> None:
    """
    Mark every open card as checked against ledger `version`, when the check itself could not run. If
    the batch lock is held by another process nothing is marked: the caller is the epic sweep,
    which must not wait on a human's reply, and the next pass comes back to these cards.
    """
    try:
        with nonblocking_flock(flow.path / "questions.lock"):
            batch = open_batch(flow)
            if batch is None:
                return
            for card in batch["cards"]:
                if card.get("status") == "open":
                    card["epic_checked"] = version
            _save_batch(flow, batch)
    except LockHeld:
        return


# -- consuming -------------------------------------------------------------------------------

def _answers_of(batch: Dict[str, Any]) -> Dict[str, Answer]:
    known = {f.name for f in dataclasses.fields(Answer)}

    def make(raw: Dict[str, Any]) -> Answer:
        return Answer(**{k: v for k, v in raw.items() if k in known})

    answers: Dict[str, Answer] = {}
    for qid, raw in (batch.get("auto") or {}).items():
        answers[str(qid)] = make(raw)
    for card in batch["cards"]:
        answer = make(card["answer"])
        if card.get("followup"):
            answer = _followup_answer(card, answer)
        answer = _with_adds(answer, _original_options(card))
        answers[answer.question_id if card.get("followup") else str(card["id"])] = answer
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


def answered_questions(ctx: Ctx, stage: str) -> Dict[str, Dict[str, Any]]:
    """
    What each answered card of a stage's open batch asked, by the id of the step's own question: {question, options}.
    Read it before take_answers; {} when no batch is open.
    """
    batch = open_batch(ctx.flow)
    if batch is None or batch.get("stage") != stage:
        return {}
    return {_root_id(c): {"question": str(c.get("decision") or ""), "options": _original_options(c)}
            for c in batch["cards"]}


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
        added = ["  Added to your allowed files: %s" % ", ".join(a.adds_files)] if a.adds_files else []
        if is_free_text(a):
            lines = ["Question %s" % qid,
                     '  The person answered in their own words (this is the decision): "%s"' % a.text]
            if a.reason:
                lines.append("  Reading: %s" % a.reason)
            blocks.append("\n".join(lines + added + ["  Decided by: %s" % _by_who(a)]))
            continue
        if a.words:  # go_ahead on the follow-up to typed words
            lines = ["Question %s" % qid,
                     '  The person answered in their own words (this is the decision): "%s"' % a.text,
                     "  They then agreed to this plan: %s" % a.plan_instead]
            if a.option_id != GO_AHEAD:
                lines.append("  Chosen option: %s" % a.option_id)
            blocks.append("\n".join(lines + added + ["  Decided by: %s" % _by_who(a)]))
            continue
        blocks.append("\n".join([
            "Question %s" % qid,
            "  Chosen option: %s" % (a.option_id or "(none; free-text answer)"),
            "  Answer: %s" % a.text,
            "  Decided by: %s" % _by_who(a),
            "  Reason: %s" % (a.reason or "(none given)"),
        ] + added))
    return "\n\n".join(blocks)


# -- typed answers: read, follow up, clarify (#1232) ----------------------------------------------

class FreeTextReading(TypedDict):
    """What the reader made of one typed answer (prompts/flow3/read_free_text.md)."""
    option_id: str  # one of the card's option ids, or "" when the words do not name one
    instruction: str
    clear: bool
    heard: str
    plan_instead: str
    pivot: str
    directions: List[str]


GO_AHEAD = "go_ahead"
_CLARIFY_YES = "yes"
_OWN_WORDS = "own_words"  # the `read_as:` outcome of a clear answer that names no option


def is_free_text(answer: Answer) -> bool:
    """True for an answer the human gave in words with no option. An option-less fact is not one."""
    return answer.source == "human" and not answer.option_id


def _root_id(card: Mapping[str, Any]) -> str:
    """The id of the step's own question: a follow-up's original card, else the card itself."""
    return str((card.get("followup") or {}).get("root") or card.get("id") or "")


def _original_options(card: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The step's own options, without the one a follow-up or check card added."""
    added = str((card.get("followup") or {}).get("added") or "")
    return [dict(o) for o in _options(card) if not added or o.get("id") != added]


def read_free_text(ctx: Ctx, stage: str, card: Dict[str, Any], answer: Answer, gated: bool = False,
                   outcome: Optional[Callable[[FreeTextReading], str]] = None) -> FreeTextReading:
    """
    Read a typed answer against its card's options (one model call) and record the reading and what becomes of the
    answer: `followup` on a `gated` card, which never acts on words, else `read_as:<option>` (`read_as:own_words`
    when clear without an option) or `sent_back` when unclear. `outcome`, when given, names it instead, from the
    reading. An option the card does not have is dropped, and a reading with neither an option nor an instruction is
    never clear. A failed call is a FlowStop; the answer stays in the batch, so a resume reads it again.
    """
    cid = str(card.get("id") or "")
    options = _original_options(card)
    shown = dict(_prompt_card(card), options=[{k: o.get(k) for k in ("id", "label", "consequence")} for o in options])
    prompt = prompts.render("read_free_text", card=json.dumps(shown, indent=2, sort_keys=True), stage=stage,
                            answer=answer.text)
    out = _call(ctx, CallSpec(role="free_text_reader", prompt=prompt, schema=schemas.READ_FREE_TEXT,
                              cwd=ctx.repo_root, tools=(), label=cid)).output or {}

    def text(key: str) -> str:
        return str(out.get(key) or "").strip()

    option = text("option_id") if text("option_id") in {str(o.get("id") or "") for o in options} else ""
    reading: FreeTextReading = {
        "option_id": option, "instruction": text("instruction"),
        "clear": out.get("clear") is True and bool(option or text("instruction")),
        "heard": text("heard"), "plan_instead": text("plan_instead"), "pivot": text("pivot"),
        "directions": [str(d).strip() for d in out.get("directions") or [] if str(d).strip()],
    }
    # The row was written when the reply was taken; the same batch, card and words give its key back.
    key = record.note_free_text(ctx.flow, {
        "stage": stage, "batch": _batch_id(_load_batch(ctx.flow) or {}), "question_id": cid, "entry": "own",
        "text": answer.text, "human": answer.verbatim_path})
    if outcome is not None:
        became = outcome(reading)
    else:
        became = "followup" if gated else "read_as:%s" % (option or _OWN_WORDS) if reading["clear"] else "sent_back"
    record.note_free_text_outcome(ctx.flow, key, became, reading)
    return reading


def _words_card(card: Dict[str, Any], answer: Answer, reading: FreeTextReading, first: Dict[str, Any],
                plan: str) -> Dict[str, Any]:
    """What a follow-up and a check card share: the next id, `first` before the card's own options, driver marks."""
    before = card.get("followup") or {}
    root, n = _root_id(card), int(before.get("n") or 0) + 1
    new = dict(card, id="%s-words-%d" % (root, n), options=[first] + _original_options(card),
               recommended=first["id"], must_ask=True, no_low_stakes=True, status="open", answer=None,
               panel=False, principle_pick=None, revisit=None,
               followup={"root": root, "n": n, "of": str(card.get("id") or ""), "added": first["id"],
                         "asked": str(before.get("asked") or card.get("decision") or ""),
                         "words": answer.text, "human": answer.verbatim_path, "read_as": reading["option_id"],
                         "plan_instead": plan, "asked_why": str(before.get("asked_why") or card.get("why") or "")},
               followup_of=str(card.get("id") or ""))
    for key in ("open_reason", "consensus_eval", "feedback_rounds", "what_changed", "low_stakes", "epic_checked", "epic_tries"):
        new.pop(key, None)
    return new


def followup_card(card: Dict[str, Any], answer: Answer, reading: FreeTextReading) -> Dict[str, Any]:
    """
    The card that puts a plan back to the person after they typed an answer at a gate, which grants nothing: their
    words, what the flow will do instead, any bigger pivot, then `go_ahead` and the card's own options. When the
    words were read as an option, `go_ahead` is that option, and the card says so.
    """
    plan = reading["plan_instead"] or reading["instruction"] or reading["heard"] or answer.text
    body = ['You answered in your own words: "%s"' % answer.text, "Nothing has been done on those words yet."]
    if not reading["clear"]:
        body.append("I am not sure I read them right. I heard: %s" % (reading["heard"] or "(nothing clear)"))
    body.append("This is what we're going to do instead: %s" % plan)
    if reading["pivot"]:
        body.append("This is a bigger change than this card: %s" % reading["pivot"])
    if reading["directions"]:
        body.append("You also asked for: %s" % "; ".join(reading["directions"]))
    consequence = plan
    named = _option(card, reading["option_id"])
    if named is not None:
        consequence += ' This picks "%s": %s' % (named.get("label"), named.get("consequence"))
    first = {"id": GO_AHEAD, "label": "Go ahead with this", "consequence": consequence}
    new = _words_card(card, answer, reading, first, plan)
    if new["followup"]["asked_why"]:
        body.append("What was asked: %s" % new["followup"]["asked_why"])
    new["followup"]["directions"] = list(reading["directions"])
    new["why"] = "\n\n".join(body)
    return new


def clarify_card(card: Dict[str, Any], answer: Answer, reading: FreeTextReading) -> Dict[str, Any]:
    """
    The check card for a typed answer that could not be read clearly: "Is this what you meant? I read: ...", with
    `yes` and the card's own options. Nothing changes until the person answers it.
    """
    heard = reading["heard"] or reading["instruction"] or "(nothing clear)"
    plan = reading["plan_instead"] or reading["instruction"] or heard
    new = _words_card(card, answer, reading,
                      {"id": _CLARIFY_YES, "label": "Yes, that is what I meant", "consequence": plan}, plan)
    new["decision"] = "Is this what you meant? I read: %s" % heard
    new["open_reason"] = "This is what I heard: %s" % heard
    new["why"] = 'You answered in your own words: "%s"' % answer.text
    if new["followup"]["asked_why"]:
        new["why"] += "\n\nWhat was asked: %s" % new["followup"]["asked_why"]
    return new


FOLLOW, CLARIFY, FOLLOWUP = "follow", "clarify", "followup"  # what settle_typed may do with one typed answer
READ_PREFIX = "Read from your words: "  # the reason settle_typed gives an answer it follows
# The free-text outcome each action records when the caller gives none (record.FREE_TEXT_OUTCOMES).
_ACTION_OUTCOME = {CLARIFY: "sent_back", FOLLOWUP: "followup"}


def settle_typed(ctx: Ctx, stage: str, decide: Callable[[Dict[str, Any], FreeTextReading], Tuple[str, str]],
                 only: Callable[[str], bool] = lambda qid: True) -> bool:
    """
    Read every typed answer in the stage's fully answered batch (read_free_text) and do what `decide(card, reading)`
    allows (#1232). Call it before take_answers. `only` limits it to the cards whose question id it accepts.

    - (FOLLOW, option): the answer stays, now as `option`, with the words as its text and the reading's
      instruction as its reason ("Read from your words: ..."); recorded as `read_as:<option>`.
    - (CLARIFY, ""): the card is replaced by its check card ("Is this what you meant?"); recorded as `sent_back`.
    - (FOLLOWUP, ""): the card is replaced by its follow-up card, which grants nothing; recorded as `followup`.

    True when any card was replaced, and the stage must wait for the person again. The other cards keep their answers
    in the same batch, and a stop while reading leaves the batch as it was. take_answers later gives a follow-up's or
    check card's answer under the original question id. `decide` must be pure: it is called once for the record and
    once to act.
    """
    batch = open_batch(ctx.flow)
    if not peek_answers(ctx, stage) or batch is None:
        return False
    new: Dict[str, Dict[str, Any]] = {}
    followed: Dict[str, Tuple[str, str]] = {}
    for card in batch["cards"]:
        raw = card["answer"]
        if raw.get("source") != "human" or raw.get("option_id") or not only(_root_id(card)):
            continue
        answer = Answer(str(card["id"]), "", str(raw.get("text") or ""), "human", reason=str(raw.get("reason") or ""),
                        verbatim_path=str(raw.get("verbatim_path") or ""))

        def outcome(r: FreeTextReading, card: Dict[str, Any] = card) -> str:
            action, option = decide(card, r)
            return "read_as:%s" % option if action == FOLLOW else _ACTION_OUTCOME[action]

        reading = read_free_text(ctx, stage, card, answer, gated=False, outcome=outcome)
        action, option = decide(card, reading)
        if action == FOLLOW:
            followed[str(card["id"])] = (option, reading["instruction"])
        elif action == FOLLOWUP:
            new[str(card["id"])] = followup_card(card, answer, reading)
        else:
            new[str(card["id"])] = clarify_card(card, answer, reading)
    if not new and not followed:
        return False
    with _batch_lock(ctx.flow):
        latest = open_batch(ctx.flow)
        if latest is None or _batch_id(latest) != _batch_id(batch):
            raise RuntimeError("the question batch at %s changed while a typed answer was read" % stage)
        for card in latest["cards"]:
            if str(card["id"]) in followed:
                option, instruction = followed[str(card["id"])]
                card["answer"] = dict(card["answer"], option_id=option,
                                      reason=READ_PREFIX + instruction if instruction else "")
        latest["cards"] = [new.get(str(c["id"]), c) for c in latest["cards"]]
        if new:
            latest.pop("answered_at", None)
        _save_batch(ctx.flow, latest)
    for cid, (option, _) in followed.items():
        record.journal(ctx.flow, "Your words on %s were read clearly as %s, and that is what happens." % (cid, option))
        ctx.flow.event("typed_answer_followed", stage=stage, question=cid, option=option)
    for cid, card in new.items():
        if card["followup"]["added"] == GO_AHEAD:
            record.journal(ctx.flow, "Your words on %s granted nothing by themselves; %s asks you to confirm: %s"
                           % (cid, card["id"], card["followup"]["plan_instead"]))
            ctx.flow.event("typed_answer_followup", stage=stage, question=cid, card=card["id"])
        else:
            record.journal(ctx.flow, "Your words on %s were not clear enough to act on; nothing changed, and %s asks "
                                     "whether this is what you meant: %s" % (cid, card["id"], card["decision"]))
            ctx.flow.event("typed_answer_sent_back", stage=stage, question=cid, card=card["id"])
    return bool(new)


def _reply_entry(rows: Sequence[Mapping[str, Any]], card: Mapping[str, Any], now: Optional[Mapping[str, Any]],
                 successor: Optional[Mapping[str, Any]],
                 interp: Callable[[str], Mapping[str, Any]]) -> Optional[Tuple[str, str]]:
    """How one card's answer was taken and the person's words for it; None when the reply did not touch the card."""
    cid = str(card.get("id") or "")
    if now is None:
        if successor is None:
            return None
        made = successor.get("followup") or {}
        return ("sent_back" if successor.get("open_reason") else "followup"), str(made.get("words") or "")
    if now.get("status") != "answered":
        rounds = now.get("feedback_rounds") or []
        if len(rounds) <= len(card.get("feedback_rounds") or []):
            return None
        return "reposed", str(rounds[-1].get("text") or "")
    answer = now.get("answer") or {}
    text, reason = str(answer.get("text") or ""), str(answer.get("reason") or "")
    if not answer.get("option_id"):
        return "own_words", text
    # Only words a model read are "read as" an option: `a - but keep it small` names its option itself.
    read_keys = {r.get("key") for r in rows if r.get("kind") == "outcome" and r.get("reading")}
    for row in reversed(rows):
        if row.get("kind") == "answer" and row.get("question_id") == cid \
                and row.get("human") == answer.get("verbatim_path") \
                and (row.get("entry") == "split" or row.get("key") in read_keys):
            return "read_as", str(row.get("text") or "")
    if reason and not answer.get("in_group"):
        return "read_as", reason  # the voice call's quote of the words it read as this option
    # No quote, but a model read the reply: the card was not addressed by id and the reply was not a bare pick.
    saved = interp(str(answer.get("verbatim_path") or ""))
    if saved and not saved.get("fast_path") and cid not in (saved.get("addressed") or {}).get("answers", []):
        return "read_as", text
    return "option", text


def reply_entries(flow: FlowDir, before: Sequence[Mapping[str, Any]],
                  after: Sequence[Mapping[str, Any]]) -> List[Dict[str, str]]:
    """
    What a reply did to each card that was open `before` it, as {question_id, how, text}, for Tower's receipt. `how`
    is `option` (an option was picked), `read_as` (words read as an option), `own_words` (words passed on with no
    option; the step reads them later), `sent_back` (a check card asks if the words were heard right), `followup`
    (a follow-up card asks before acting on them) or `reposed` (asked again with the feedback). `text` is what the
    person said, or the picked option's label. Cards the reply did not touch have no entry. Reads files, writes none.
    """
    rows = record.read_free_text_rows(flow)
    current = {str(c.get("id")): c for c in after}
    successors = {str(c["followup_of"]): c for c in after if c.get("followup_of")}
    entries: List[Dict[str, str]] = []
    for card in before:
        cid = str(card.get("id") or "")
        taken = _reply_entry(rows, card, current.get(cid), successors.get(cid),
                             lambda rel: record.read_interpretation(flow, rel) if rel else {})
        if taken is not None:
            entries.append({"question_id": cid, "how": taken[0], "text": taken[1]})
    return entries


def put_back_typed(ctx: Ctx, stage: str, gated: Callable[[str], bool]) -> bool:
    """
    A gate never acts on typed words (#1232). Call this before take_answers: in the stage's fully answered batch,
    every card answered in words whose question id `gated` accepts is replaced by its follow-up card (settle_typed).
    True when any was, and the stage must wait for the person again.
    """
    return settle_typed(ctx, stage, lambda card, reading: (FOLLOWUP, ""), only=gated)


def _followup_answer(card: Mapping[str, Any], answer: Answer) -> Answer:
    """
    The answer to a follow-up card as an answer to the step's own question. `go_ahead` becomes the option the words
    were read as, or stays `go_ahead` when they named none; it carries the words and the agreed plan. An original
    option picked instead is just that option.
    """
    made = card["followup"]
    if answer.option_id != made["added"]:
        return dataclasses.replace(answer, question_id=made["root"])
    extra = answer.text if answer.text and answer.text != _pick_label(dict(card), made["added"]) else ""
    return dataclasses.replace(answer, question_id=made["root"], option_id=made["read_as"] or GO_AHEAD,
                               text="\n".join(t for t in (made["words"], extra) if t), words=made["words"],
                               plan_instead=made["plan_instead"])


def _direct_go_ahead(flow: FlowDir, card: Mapping[str, Any]) -> None:
    """Bind every later step to the words and plan the person agreed to on a follow-up card."""
    made = card["followup"]
    text = 'On "%s" the person said: "%s". They agreed to this plan: %s' % (
        card.get("decision"), made["words"], made["plan_instead"])
    if made.get("directions"):
        text += " They also asked for: %s" % "; ".join(made["directions"])
    voice.say(flow, text, source="reply")


def _note_replaced_words(ctx: Ctx, card: Dict[str, Any], answer: Answer, batch_id: str) -> None:
    """
    A follow-up or check card answered with one of the step's own options (picked, or agreed to with `go_ahead` or
    `yes`), or with new typed words, replaces the earlier words in the epic's rulings: it is recorded under the
    original question and batch. A `go_ahead` or `yes` with no such option agrees to words already recorded.
    """
    root = _followup_answer(card, answer)
    options = _original_options(card)
    if (root.option_id and root.option_id not in {str(o.get("id")) for o in options}) \
            or (root.option_id == SPLIT_OPTION and is_merged(card)):
        return
    asked = dict(card, decision=card["followup"]["asked"], options=options)
    try:
        _epic().note_answer(ctx, asked, root, batch_id)
    except Exception as exc:  # the answer itself is recorded; only its reuse by other tickets is lost (F16)
        record.journal(ctx.flow, "Could not add the answer to %s to the epic's rulings: %s" % (root.question_id, exc))


def _resent_words(flow: FlowDir, cards: Mapping[str, Mapping[str, Any]], text: str) -> List[str]:
    """
    The open follow-up cards this reply already produced: the same reply sent again, still addressed to the card it
    answered. It is not read a second time, where "yes" could pass for `go_ahead`.
    """
    found: List[str] = []
    for cid, card in cards.items():
        made = card.get("followup") or {}
        earlier = flow.path / str(made.get("human") or "")
        if made.get("human") and re.search(r"(?m)^\s*%s\s*:" % re.escape(str(made["of"])), text) \
                and earlier.is_file() and earlier.read_text(encoding="utf-8").strip() == text.strip():
            found.append(cid)
    return found
