"""The card a stop writes for itself (#1420): why it stopped, why that matters, what to decide, what each choice does.

``planned`` decides from the stop alone, with no model, which of three things happens: the fixed wording is enough
(``"fixed"``), code composes the card (a card id), or nobody planned for this stop (``None``) and one bounded model
call writes it. ``problems`` checks both kinds of card before they are stored, and ``view`` checks them again each
time they are read. The card is stored only on ``stop.json``, as ``headline``, ``actions`` and ``card``:

    headline  one line
    actions   [{kind, label, effect, recommended}]; the label is always the one in ``stop_actions.KINDS``
    card      {source: "code"|"model", why_blocked, why_matters, decision, recommended_why, suggestion?}

``StopInfo``, ``FlowStop`` and ``Event`` do not carry it, so a stop that is rebuilt or replaced never inherits an old
card. A card can only add to a stop: ``write`` runs after the stop is on disk and swallows every failure, and without
a valid card readers show the wording in ``stop_copy``.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import stop_actions, stop_copy
from .stop_actions import EFFECT_MAX, HEADLINE_MAX, KINDS, MAX_ACTIONS, NOTE_MAX
from .types import CallSpec, StopInfo

FIXED = "fixed"
TEXT_MAX = 600       # each card text other than the headline, an effect and the suggestion
FILES_SHOWN = 5
SLOT_WAIT_SECS = 15.0
SWITCH_ENV = "FLOW3_STOP_CARD"  # "0" turns the model call off; composed cards are not affected
WHILE_WAITING = "This ticket waits. Its branch and worktree are kept and other tickets go on."

_RESUMES = frozenset({"resume", "resume_note"})
_NOT_A_MODELS_PICK = frozenset({"abandon", "raise_budget"})
_CARD_TEXTS = ("why_blocked", "why_matters", "decision", "recommended_why")
_CARD_KEYS = frozenset(_CARD_TEXTS) | {"source", "suggestion"}
_ACTION_KEYS = frozenset({"kind", "label", "effect", "recommended"})
_EXPERT = {"code": "flow3's fixed rules", "model": "the model that read this stop"}

# -- the registry ----------------------------------------------------------------------------

_FIXED_CLASSES = frozenset({"limit", "budget", "config", "held", "split", "not_fit"})
# A runner stop where the model call itself failed: another call would most likely fail too. Anchored at the start,
# so an exception whose message quotes one of these phrases ("ValueError: the x call failed") is not taken for one.
_CALL_FAILED_RE = re.compile(
    r"^(?:the \S+ call (?:failed|timed out|ran out of turns)\b"
    r"|the [\w #-]{1,60} call did not return a usable result"
    r"|the [\w #-]{1,60} returned no usable result"
    r"|claude reported (?:an API|a server) error"
    r"|claude returned no parseable result"
    r"|the driver passed a bad argument to claude"
    r"|the claude process was killed"
    r"|the session to resume no longer exists"
    r"|output did not match the schema"
    r"|could not read the reply against the open questions)", re.I)
_BY_CLASS = {"base-red": "base-red", "merge-contended": "merge-contended", "dependency": "dependency"}
_BLOCKED_IDS = {("implement", "shell"): "blocked-shell", ("implement", "other_file"): "blocked-other-file",
                ("environment", "environment"): "blocked-environment"}
_SHAPES = frozenset({"test-edit-questions", "kept-asking", "hand-edit-uncommitted", "already-merged"})


def _needs(blocked: Any) -> str:
    needs = blocked.get("needs") if isinstance(blocked, Mapping) else None
    return needs if isinstance(needs, str) else ""


def planned(cls: Optional[str], reason: Optional[str], stage: Optional[str],
            blocked: Optional[Mapping[str, Any]]) -> Optional[str]:
    """``"fixed"`` (no card), the id of a composed card, or None for a stop nobody planned for. First match wins."""
    key, text = str(cls or ""), str(reason or "")
    if key in _FIXED_CLASSES or (key == "runner" and _CALL_FAILED_RE.match(text)):
        return FIXED
    shape = stop_copy.special_id(key, text)
    if shape == "dirty-worktree":  # first: the engine puts the previous stop's `blocked` record on this one
        return shape
    card_id = _BLOCKED_IDS.get((key, _needs(blocked)))
    if card_id is not None:
        return card_id
    if key == "human" and stage == "merge_gate":
        return "stopped-at-gate"
    if shape in _SHAPES:
        return shape
    return _BY_CLASS.get(key)


# -- composed cards --------------------------------------------------------------------------

def _clean(value: Any, limit: int) -> str:
    """`value` as one line of plain text within `limit`, without hidden characters."""
    text = "".join(" " if unicodedata.category(c) == "Cc" else c for c in str(value or "")
                   if unicodedata.category(c) != "Cf")
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _ticket(facts: Mapping[str, Any]) -> str:
    number, title = facts.get("issue"), _clean(facts.get("title"), 100)
    name = "Ticket #%s" % number if number else "This ticket"
    return '%s ("%s")' % (name, title) if title else name


def _files(facts: Mapping[str, Any]) -> str:
    raw = facts.get("files")
    names = [_clean(f, 80) for f in raw if isinstance(f, str) and f.strip()] if isinstance(raw, (list, tuple)) else []
    if not names:
        return ""
    more = len(names) - FILES_SHOWN
    return ", ".join(names[:FILES_SHOWN]) + (" and %d more" % more if more > 0 else "")


class _Text:
    """The fixed sentences of one composed card. `effects` says what a choice means here; a kind left out gets
    the sentence in `_EFFECTS`."""

    def __init__(self, pick: str, headline: str, why: str, matters: str, decision: str, pick_why: str,
                 effects: Mapping[str, str]) -> None:
        self.pick, self.headline, self.why, self.matters = pick, headline, why, matters
        self.decision, self.pick_why, self.effects = decision, pick_why, effects


# What each kind means for a ticket when the card has nothing more exact to say.
_EFFECTS = {
    "recheck": "It tells you whether the worktree passes now; this ticket stays stopped either way.",
    "resume": "This ticket tries the same step again.",
    "resume_note": "This ticket tries the same step again with what you wrote.",
    "raise_budget": "Only this ticket's limit changes.",
    "abandon": "This ticket's work stops here; its branch and worktree stay where they are.",
    "claude_prompt": "Use it to sort this out in the ticket's worktree with Claude's help, then resume.",
}

_CARDS: Dict[str, _Text] = {
    "blocked-shell": _Text(
        "resume_note", "A step needs a command the agent cannot run",
        "A step of the plan can only be finished by running a command. The agent that builds the code is not "
        "allowed to run any, so it stopped.",
        "{ticket} cannot get past {stage} while the plan holds that step. The same try again would stop here again.",
        "Should the plan drop or move the step that needs a command, or should you run it yourself first?",
        "A note that drops or moves the step lets the rest of the plan go on. The setup is not at fault.",
        {"resume": "With nothing changed, this ticket is likely to stop at the same step again.",
         "resume_note": "Say which step to drop or move, or that you ran the command yourself."}),
    "blocked-other-file": _Text(
        "claude_prompt", "The agent needs a change in a file it may not edit",
        "The work needs a change in a file that is closed to the agent{files}.",
        "{ticket} cannot get past {stage} until that change is made. The agent may not make it.",
        "Will you make that change by hand, or is the change not wanted?",
        "The change has to be made by hand and committed in the worktree. The prompt gives a Claude session the facts "
        "to do that; resume after it.",
        {"resume": "It is refused until something in the worktree changes.",
         "resume_note": "It is refused until something in the worktree changes."}),
    "blocked-environment": _Text(
        "recheck", "The ticket needs a tool or setting that is missing",
        "The work needs a tool, a dependency or a setting that this machine does not have.",
        "{ticket} cannot get past {stage} until it is there. Nothing in the code will fix it.",
        "Will you set it up on this machine, or should this ticket be put away?",
        "Set the missing piece up first, then recheck if you want proof that it works. A recheck does not resume the "
        "ticket, so resume after it.",
        {"resume": "Do this once the missing piece is set up.",
         "resume_note": "Do this once the missing piece is set up, and say what you did."}),
    "dirty-worktree": _Text(
        "claude_prompt", "The worktree has uncommitted changes",
        "The worktree has changes that are not committed, and flow3 will not go on over work it did not make.",
        "{ticket} cannot get past {stage} until the worktree is clean. Going on could mix or lose those changes.",
        "Do the uncommitted changes belong to this ticket?",
        "Commit the changes if they belong to this ticket, or remove them. The prompt gives a Claude session the facts "
        "to do that; resume after it.",
        {"resume": "It is refused until the changes are committed or removed.",
         "resume_note": "It is refused until the changes are committed or removed."}),
    "stopped-at-gate": _Text(
        "resume_note", "You stopped this ticket at the merge gate",
        "A person chose to stop at the merge gate instead of merging.",
        "{ticket} is built but not merged. It stays out of the main branch until someone decides.",
        "What should change before this ticket is merged, or is it no longer wanted?",
        "A note tells the next steps what to change. Without one the ticket comes back to the same gate.",
        {"resume": "This ticket goes back to the merge gate as it is.",
         "resume_note": "Say what should change before the merge."}),
    "test-edit-questions": _Text(
        "claude_prompt", "The implementer has questions about changing tests",
        "While changing existing tests, the agent asked questions instead of finishing. Changing tests needs a "
        "person's say.",
        "{ticket} cannot get past {stage} until the test change is decided. A wrong change could hide a real fault.",
        "Should the existing tests change, and how?",
        "Read the questions in Details. If you agree with the test change, make it by hand with the prompt's help, "
        "commit it, then resume.",
        {"resume": "With nothing changed, the agent is likely to ask the same questions again.",
         "resume_note": "Say how the tests should change, or that they must stay as they are."}),
    "kept-asking": _Text(
        "resume_note", "The implementer kept asking questions",
        "One part of the plan kept raising questions instead of being finished.",
        "{ticket} cannot get past {stage} while that part is unclear.",
        "What should the agent do in the part it keeps asking about?",
        "The questions are in Details. A note that answers them clears up the plan for every later step.",
        {"resume": "With nothing changed, the agent is likely to ask again.",
         "resume_note": "Answer the questions shown in Details."}),
    "hand-edit-uncommitted": _Text(
        "claude_prompt", "A hand edit is not committed",
        "A part of this ticket was handed to a person, and no commit for it is in the worktree yet.",
        "{ticket} cannot get past {stage} until that part is committed.",
        "Is the hand edit finished and ready to commit?",
        "Finish the edit and commit it in the worktree. The prompt gives a Claude session the facts to do that; resume "
        "after it.",
        {"resume": "Do this after the hand edit is committed.",
         "resume_note": "Do this after the hand edit is committed."}),
    "already-merged": _Text(
        "abandon", "Already merged",
        "The pull request was merged outside the flow, so flow3 has nothing left to merge.",
        "{ticket} is done, but it stays in your list until it is put away.",
        "Is there anything left to do here, or can this ticket be put away?",
        "The work is already merged. Putting the ticket away only takes it off your list.",
        {"resume": "flow3 looks at the pull request again.",
         "abandon": "The merged work is not touched."}),
    "base-red": _Text(
        "resume", "The main branch is failing its checks",
        "The checks fail on the main branch itself, without this ticket's changes.",
        "{ticket} cannot be judged at {stage} while main fails, and neither can any other ticket.",
        "Is the main branch fixed, so that this ticket can go on?",
        "Get main green first. Then recheck if you want proof, and resume; a recheck does not resume the ticket.",
        {"resume": "Do this once main is green. Before that it stops here again.",
         "resume_note": "Do this once main is green. Before that it stops here again."}),
    "merge-contended": _Text(
        "resume", "Other merges kept getting in first",
        "The main branch kept moving while this ticket was being merged, so its checked result was out of date "
        "each time.",
        "{ticket} is ready but not merged. Nothing is wrong with the work itself.",
        "Should the merge be tried again now, or later when main is quieter?",
        "Trying again when main is quieter is all it needs. Nothing has to be changed first.",
        {"resume": "The merge is tried again."}),
    "dependency": _Text(
        "resume", "Waiting on another ticket",
        "This ticket depends on {dependency}, which is not merged yet.",
        "{ticket} builds on that work, so it cannot go past {stage} before it.",
        "Is {dependency} merged, or does this ticket no longer need it?",
        "Resume once {dependency} is merged. Before that it stops here again.",
        {"resume": "Do this once {dependency} is merged."}),
}

_STAGE_WORDS = {"merge_gate": "the merge gate"}


def _stage(facts: Mapping[str, Any]) -> str:
    stage = _clean(facts.get("stage"), 40)
    return _STAGE_WORDS.get(stage) or ("the %s step" % stage.replace("_", " ") if stage else "this step")


def composed_ids() -> List[str]:
    """Every card id `compose` knows (for tests)."""
    return sorted(_CARDS)


def compose(card_id: str, facts: Mapping[str, Any]) -> Dict[str, Any]:
    """The card for a planned stop: fixed sentences plus this stop's facts.

    `facts`: ``cls``, ``reason``, ``stage``, ``issue``, ``title``, ``files`` (the blocked files), ``dependency`` (an
    issue number), ``resume_blocked`` and ``resume_blocker`` (why a resume would be refused now)."""
    text = _CARDS[card_id]
    number, files = facts.get("dependency"), _files(facts)
    words = {"ticket": _ticket(facts), "stage": _stage(facts), "files": ": " + files if files else "",
             "dependency": "#%s" % number if number else "another ticket"}

    def fill(sentence: str) -> str:
        return re.sub(r"\{(\w+)\}", lambda m: words[m.group(1)], sentence)

    kinds = stop_actions.kinds_for(facts.get("cls"), facts.get("reason"))
    pick = text.pick if text.pick in kinds else kinds[0]
    pick_why = fill(text.pick_why)
    effects = {k: fill(text.effects.get(k, _EFFECTS[k])) for k in kinds}
    if facts.get("resume_blocked"):
        blocker = _clean(facts.get("resume_blocker"), 200) or "The worktree is not ready for a resume."
        for kind in _RESUMES & set(kinds):
            if kind not in text.effects or "refused" not in text.effects[kind]:
                effects[kind] = "It is refused for now. %s" % blocker
        if pick in _RESUMES:
            pick = "claude_prompt"
            pick_why = "%s A resume is refused until that is sorted out. The prompt gives a Claude session the facts " \
                       "to do that; resume after it." % blocker
    headline = "Waiting on #%s" % number if card_id == "dependency" and number else text.headline
    order = [pick] + [k for k in kinds if k != pick]
    return _document(headline, [(k, effects[k]) for k in order], pick,
                     {"source": "code", "why_blocked": fill(text.why), "why_matters": fill(text.matters),
                      "decision": fill(text.decision), "recommended_why": pick_why})


def _document(headline: Any, options: Sequence[Tuple[Any, Any]], pick: Any, card: Dict[str, Any]) -> Dict[str, Any]:
    """The stored shape. The labels come from the table, never from whoever wrote the card."""
    return {"headline": headline, "card": card,
            "actions": [{"kind": k, "label": KINDS[k][0] if k in KINDS else "", "effect": effect,
                         "recommended": k == pick} for k, effect in options]}


# -- the checks ------------------------------------------------------------------------------

def _text_problem(name: str, value: Any, limit: int, multiline: bool = False) -> Optional[str]:
    if not isinstance(value, str) or not value.strip():
        return "%s is empty" % name
    if len(value) > limit:
        return "%s is longer than %d characters" % (name, limit)
    if stop_actions.hidden_chars(value, multiline):
        return "%s holds a control or format character" % name
    return None


def problems(doc: Any, cls: Optional[str], reason: Optional[str], *, resume_blocked: bool,
             facts: Mapping[str, Any]) -> List[str]:
    """What is wrong with a card in the stored shape; empty when it may be stored and shown."""
    if not isinstance(doc, Mapping):
        return ["the card is not an object"]
    card, actions = doc.get("card"), doc.get("actions")
    if not isinstance(card, Mapping) or not isinstance(actions, list):
        return ["the card or its options are missing"]
    out: List[Optional[str]] = [_text_problem("headline", doc.get("headline"), HEADLINE_MAX)]
    source = card.get("source")
    if not isinstance(source, str) or source not in _EXPERT:
        out.append("source is not code or model")
    out += ["unknown card field %s" % _clean(k, 40) for k in card if k not in _CARD_KEYS]
    out += [_text_problem(name, card.get(name), TEXT_MAX) for name in _CARD_TEXTS]
    if "suggestion" in card:
        out.append(_text_problem("suggestion", card["suggestion"], NOTE_MAX, multiline=True))
    if not 2 <= len(actions) <= MAX_ACTIONS:
        out.append("a card needs 2 to %d options" % MAX_ACTIONS)
    allowed = stop_actions.kinds_for(cls, reason)
    kinds: List[str] = []
    picks: List[str] = []
    for action in actions:
        kind = action.get("kind") if isinstance(action, Mapping) else None
        if not isinstance(action, Mapping) or not isinstance(kind, str) or kind not in KINDS:
            out.append("an option is not a known kind")
            continue
        if kind not in allowed:
            out.append("%s is not offered for this stop" % kind)
        if kind in kinds:
            out.append("%s is offered twice" % kind)
        kinds.append(kind)
        if set(action) != _ACTION_KEYS:
            out.append("%s has missing or extra fields" % kind)
        if action.get("label") != KINDS[kind][0]:
            out.append("%s has a label that is not the table's" % kind)
        out.append(_text_problem("the effect of %s" % kind, action.get("effect"), EFFECT_MAX))
        if not isinstance(action.get("recommended"), bool):
            out.append("%s does not say whether it is recommended" % kind)
        elif action["recommended"]:
            picks.append(kind)
    if len(picks) != 1:
        out.append("exactly one option must be recommended")
    for pick in picks:
        if source == "model" and pick in _NOT_A_MODELS_PICK:
            out.append("a model may not recommend %s" % pick)
        if resume_blocked and pick in _RESUMES:
            out.append("%s would be refused now" % pick)
    found = [p for p in out if p]
    return found or _question_problems(doc, facts, picks[0])


def _question_problems(doc: Mapping[str, Any], facts: Mapping[str, Any], pick: str) -> List[str]:
    """What the card lacks as a question card (`questions.card_missing`), the same bar every question passes."""
    from . import questions  # questions imports most of flow3; this module is imported by small readers
    card = doc["card"]
    title = _clean(facts.get("title"), 200) or "this ticket"
    return ["the card lacks: %s" % m for m in questions.card_missing({
        "ticket": {"title": title, "purpose": _clean(facts.get("purpose"), TEXT_MAX) or title,
                   "stage": _clean(facts.get("stage"), 40) or "unknown"},
        "decision": card["decision"], "why": "%s %s" % (card["why_blocked"], card["why_matters"]),
        "options": [{"id": a["kind"], "label": a["label"], "consequence": a["effect"]} for a in doc["actions"]],
        "experts": [{"who": _EXPERT[card["source"]], "why": card["recommended_why"]}],
        "recommended": pick, "while_waiting": WHILE_WAITING})]


def view(stop: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """The stop's stored `card` for a reader, or None when there is none or it fails a rule the stop record alone can
    show. Never raises, and reads nothing but `stop`."""
    try:
        if not isinstance(stop, Mapping) or not isinstance(stop.get("card"), Mapping):
            return None
        bad = problems(stop, stop.get("cls"), stop.get("reason"),
                       resume_blocked=_needs(stop.get("blocked")) == "other_file", facts={"stage": stop.get("stage")})
        return None if bad else dict(stop["card"])
    except Exception:  # a hand-edited record must never break the list it is shown in
        return None
