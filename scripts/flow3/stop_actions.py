"""The actions a stop card offers (#1397, #1398): one closed table of kinds, and a default list per stop class.

``actions_for`` returns what a person can do about a stop, each entry ``{kind, label, effect, recommended}`` plus
``note`` (a direction to start from, on ``resume_note``) or ``usd`` (a suggested limit, on ``raise_budget``). Every
class gets at least one action that can move the flow forward (``FORWARD``). The list is computed when the stop is
read, so stops already on disk get it too. No model call, no I/O.

A ``stop.json`` may carry its own ``actions`` and ``headline``. That text is data: an entry is used only when its
kind is in the table, its values have the right types and its strings are within the bounds here. An entry with a
kind this table does not have is kept with its label and ``unknown: True``, so the card can say it exists without
offering a button. Nothing here, and nothing that reads it, runs a string from a stop.
"""
from __future__ import annotations

import math
import re
import unicodedata
from typing import Any, Dict, List, Mapping, Optional, Tuple

from . import stop_copy
from .stop_copy import DRIVER_DIED

# kind -> (label, effect). The only kinds a card gives a button to.
KINDS: Dict[str, Tuple[str, str]] = {
    "recheck": ("Recheck", "Runs the fast check again in the worktree. No model call, and the ticket is not resumed."),
    "resume": ("Resume", "Starts the ticket again from its last saved point. This can spend money on model calls."),
    "resume_note": ("Resume with a note", "Saves your note as a direction for every later step, then resumes."),
    "raise_budget": ("Raise this ticket's limit", "Raises the spending limit for this ticket only. It does not "
                                                  "resume the ticket or change the repo's settings."),
    "abandon": ("Put away", "Closes this flow and keeps its record. Nothing is deleted."),
    "claude_prompt": ("Copy a Claude prompt", "Copies this stop's facts for a Claude session that fixes it by hand. "
                                              "Nothing runs."),
}
# The kinds that move the flow on (a raise is what lets a resume past the limit).
FORWARD = frozenset({"resume", "resume_note", "raise_budget"})

LABEL_MAX = 80
EFFECT_MAX = 300
NOTE_MAX = 2000
HEADLINE_MAX = 120
MAX_ACTIONS = 8
MAX_USD = 1000.0  # a raise above this is more likely a typing slip than a decision

_KIND_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
_SPENT_RE = re.compile(r"\bspend (\d+(?:\.\d+)?) USD")
_LIMIT_RE = re.compile(r"\bhard ceiling of (\d+(?:\.\d+)?) USD")

_BY_HAND = ("claude_prompt", "recheck", "resume", "resume_note", "abandon")
_AGAIN = ("resume", "resume_note", "recheck", "claude_prompt", "abandon")
# class -> kinds in the order shown; the first is the recommended one.
_DEFAULTS: Dict[str, Tuple[str, ...]] = {
    "limit": _AGAIN,
    "runner": _AGAIN,
    "environment": _BY_HAND,
    "conflict": _BY_HAND,
    "check": _BY_HAND,
    "implement": _BY_HAND,
    "permission": _BY_HAND,
    "protected": _BY_HAND,
    "base-red": _BY_HAND,
    "budget": ("raise_budget", "resume", "resume_note", "recheck", "claude_prompt", "abandon"),
    "merge-contended": _AGAIN,
    "merge": _BY_HAND,
    "dependency": _AGAIN,
    "config": _BY_HAND,
    "human": ("resume_note", "resume", "recheck", "claude_prompt", "abandon"),
    # A held ticket refuses a recheck and a note until its hold is released.
    "held": ("resume", "claude_prompt", "abandon"),
    "split": ("resume", "claude_prompt", "abandon"),
    # A not_fit stop is answered by run-anyway or remove, which Tower's own block offers; the closed table has no
    # kind for them, so this list only keeps the class from falling back to the generic one by accident.
    "not_fit": ("resume", "claude_prompt", "abandon"),
    # Not stopped as far as flow3 knows, so only a resume is accepted.
    DRIVER_DIED: ("resume", "claude_prompt"),
}
_GENERIC = _AGAIN
_ALREADY_MERGED = ("abandon", "resume", "claude_prompt")


def known_classes() -> List[str]:
    """Every class with its own default list (for tests)."""
    return sorted(_DEFAULTS)


def _kinds(cls: str, reason: str) -> Tuple[str, ...]:
    if cls == "merge" and stop_copy.already_merged(reason):
        return _ALREADY_MERGED
    if stop_copy.special_id(cls, reason) in ("kept-asking", "test-edit-questions"):
        return _AGAIN  # a plain resume asks the questions: saved ones, or those of a fresh test-edit call
    return _DEFAULTS.get(cls, _GENERIC)


def kinds_for(cls: Optional[str], reason: Optional[str] = "") -> Tuple[str, ...]:
    """The kinds a stop of this class may offer, in the order shown; the first is the default recommendation."""
    return _kinds(str(cls or ""), str(reason or ""))


def _entry(kind: str, recommended: bool) -> Dict[str, Any]:
    label, effect = KINDS[kind]
    return {"kind": kind, "label": label, "effect": effect, "recommended": recommended}


def valid_usd(value: Any) -> bool:
    """True for a finite amount above 0 and at most MAX_USD (a bool is not an amount)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return 0 < value <= MAX_USD and math.isfinite(value)


def _amount(pattern: "re.Pattern[str]", reason: str) -> Optional[float]:
    m = pattern.search(reason)
    return float(m.group(1)) if m else None


def _with_budget(entry: Dict[str, Any], reason: str, raised: Optional[float]) -> Dict[str, Any]:
    """The raise action with the spend and limit the stop recorded, and a suggested limit half as high again."""
    spent, limit = _amount(_SPENT_RE, reason), _amount(_LIMIT_RE, reason)
    if raised is not None:
        limit = max(raised, limit or 0.0)
    if limit is None:
        return entry
    facts = "The limit is $%.2f" % limit
    if spent is not None:
        facts += " and the ticket had spent $%.2f when it stopped" % spent
    suggested = float(math.ceil(max(limit, spent or 0.0) * 1.5))
    out = dict(entry, effect="%s. %s" % (facts, entry["effect"]))
    if valid_usd(suggested) and suggested > limit:
        out["usd"] = suggested
    return out


def hidden_chars(text: str, multiline: bool = False) -> bool:
    """True when `text` holds a control or format character (Unicode Cc and Cf, so C1 and bidi marks too): it could
    hide or reorder what a person reads. `multiline` allows tabs and new lines."""
    return any(unicodedata.category(c) in ("Cc", "Cf") and not (multiline and c in "\t\n") for c in text)


def _text(value: Any, limit: int, multiline: bool = False) -> Optional[str]:
    """`value` trimmed when it is a non-empty string within `limit` and free of hidden characters; else None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text and len(text) <= limit and not hidden_chars(text, multiline) else None


def _own_values(stop: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    """The stop when its own `headline` and `actions` may be used, else nothing.

    The three card fields are written together, so a `card` that is not valid means the other two are not to be
    trusted either. A stop with no `card` key is judged value by value."""
    if not stop:
        return {}
    if "card" in stop:
        from . import stop_card  # stop_card imports this module
        if stop_card.view(stop) is None:
            return {}
    return stop


def _own_entry(raw: Any, allowed: Tuple[str, ...]) -> Optional[Dict[str, Any]]:
    """One entry of a stop's own `actions`, or None when any part of it is not valid.

    A known kind this class cannot run (a recheck on a held ticket, a raise off a budget stop) is not valid."""
    if not isinstance(raw, Mapping):
        return None
    kind, label = raw.get("kind"), _text(raw.get("label"), LABEL_MAX)
    if not isinstance(kind, str) or not _KIND_RE.fullmatch(kind) or label is None:
        return None
    effect = _text(raw.get("effect"), EFFECT_MAX)
    if kind not in KINDS:
        return {"kind": kind, "label": label, "effect": effect or "", "recommended": False, "unknown": True}
    if kind not in allowed or ("effect" in raw and effect is None):
        return None
    if "recommended" in raw and not isinstance(raw["recommended"], bool):
        return None
    # What a button does is this table's to say: the stop's own effect is added to it, never put in its place.
    fixed = KINDS[kind][1]
    out: Dict[str, Any] = {"kind": kind, "label": label, "effect": "%s %s" % (fixed, effect) if effect else fixed,
                           "recommended": raw.get("recommended") is True}
    if "note" in raw:
        note = _text(raw["note"], NOTE_MAX, multiline=True)
        if kind != "resume_note" or note is None:
            return None
        out["note"] = note
    if "usd" in raw:
        if kind != "raise_budget" or not valid_usd(raw["usd"]):
            return None
        out["usd"] = float(raw["usd"])
    return out


def _own_actions(stop: Mapping[str, Any], allowed: Tuple[str, ...]) -> List[Dict[str, Any]]:
    raw = stop.get("actions")
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    recommended = False
    for item in raw[:MAX_ACTIONS]:
        entry = _own_entry(item, allowed)
        if entry is None or any(e["kind"] == entry["kind"] for e in out):
            continue
        entry["recommended"] = entry["recommended"] and not recommended  # one recommendation at most
        recommended = recommended or entry["recommended"]
        out.append(entry)
    return out


def actions_for(cls: Optional[str], reason: Optional[str] = "", stop: Optional[Mapping[str, Any]] = None,
                raised_usd: Optional[float] = None) -> List[Dict[str, Any]]:
    """What a person can do about a stop of class `cls`, in the order to show it.

    The stop's own valid actions come first; the class's defaults follow for every kind they leave out, so a stop
    can add to its card but never leave it without a way forward. `raised_usd` is the ticket's recorded budget raise:
    once there is one, a budget stop recommends resuming."""
    key, text = str(cls or ""), str(reason or "")
    kinds = _kinds(key, text)
    own = _own_actions(_own_values(stop), kinds)
    limit = _amount(_LIMIT_RE, text)
    if key == "budget" and raised_usd is not None and raised_usd > (limit or 0.0):
        kinds = ("resume",) + tuple(k for k in kinds if k != "resume")
    has_pick = any(e["recommended"] for e in own)
    taken = {e["kind"] for e in own}
    out = own + [_entry(k, i == 0 and not has_pick) for i, k in enumerate(kinds) if k not in taken]
    if not any(e["recommended"] for e in out):  # the default pick is one the stop named without recommending it
        for e in out:
            if e["kind"] == kinds[0]:
                e["recommended"] = True
    return [_with_budget(e, text, raised_usd) if e["kind"] == "raise_budget" else e for e in out]


def headline_for(stop: Optional[Mapping[str, Any]]) -> Optional[str]:
    """The stop's own headline when it is one valid line; None keeps the class's wording."""
    return _text(_own_values(stop).get("headline"), HEADLINE_MAX)
