"""
Answering in your own words (PLAN.md section 6): read a free-text reply against the open question
cards, and keep the directions the human gives, which bind every later step of the flow.
"""

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from scripts.flow3 import prompts, record, schemas
from scripts.flow3.context import Ctx
from scripts.flow3.state import FlowDir
from scripts.flow3.types import CallSpec, FlowStop


def _compact(card: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": card.get("id"),
        "decision": card.get("decision"),
        "options": [{"id": o.get("id"), "label": o.get("label")} for o in card.get("options") or []],
        "recommended": card.get("recommended"),
    }


def interpret(ctx: Ctx, text: str, cards: List[Dict[str, Any]]) -> Dict[str, Any]:
    """One `voice` call (no tools): the reply read against the open cards. Raises FlowStop on failure."""
    from scripts.flow3.questions import _call  # questions imports this module at the top

    prompt = prompts.render(
        "voice", reply=text, cards=json.dumps([_compact(c) for c in cards], indent=2, sort_keys=True))
    spec = CallSpec(role="voice", prompt=prompt, schema=schemas.VOICE, cwd=ctx.repo_root,
                    tools=(), label="reply")
    result = _call(ctx, spec)
    if not result.ok or not isinstance(result.output, dict):
        raise FlowStop("runner", "could not read the reply against the open questions",
                       evidence=result.subtype or result.result_text[:300] or None)
    return result.output


def norm(text: Any) -> str:
    """Whitespace collapsed: the form a span is matched in, and a direction is keyed by."""
    return " ".join(str(text or "").split())


def direction_key(text: Any, card: Optional[str]) -> str:
    """The key of a direction: its normalised text and the card it came from ("general" when none)."""
    return hashlib.sha1(json.dumps([norm(text), card or "general"]).encode("utf-8")).hexdigest()


def binding_key(batch: str, card: str, text: Any) -> str:
    """The key of a card's binding: the batch, the card id and the normalised text."""
    return "%s:%s:%s" % (batch, card, hashlib.sha1(norm(text).encode("utf-8")).hexdigest())


def say(flow: FlowDir, text: str, source: str = "say", card: Optional[str] = None) -> bool:
    """
    Save a direction verbatim and add it to the flow's directions (reaches the next step to start). `card` is the
    card the direction came from, None for a general one. A direction with the same key already on the flow is not
    saved again, so a resent reply writes nothing new. Returns whether it was saved.
    """
    key = direction_key(text, card)
    if any(isinstance(d, dict) and direction_key(d.get("text"), d.get("card")) == key
           for d in flow.get("directions") or []):
        return False
    rel = record.save_human(flow, text, kind="direction")
    entry = {"text": text, "source": source, "ts": datetime.now(timezone.utc).isoformat(), "verbatim": rel,
             "card": card or "general", "key": key}
    if card:
        entry["question_id"] = card
    wrote: List[bool] = []

    def apply(doc: Dict[str, Any]) -> None:
        existing = doc.setdefault("directions", [])
        if any(isinstance(d, dict) and direction_key(d.get("text"), d.get("card")) == key for d in existing):
            return
        existing.append(entry)
        wrote.append(True)

    flow.update(apply)
    return bool(wrote)


def read_remainder(ctx: Ctx, flow: FlowDir, text: str, source: str) -> List[str]:
    """
    A reply when no card is open: the whole reply is read by the voice agent with no cards, and only the directions it
    returns are saved (each tagged with the card it came from, or general). The caller saves the reply first.
    Returns the directions saved.
    """
    out = interpret(ctx, text, [])
    saved: List[str] = []
    for d in out.get("directions") or []:
        if not isinstance(d, dict) or not norm(d.get("text")):
            continue
        card = str(d.get("question_id") or "").strip() or None
        if say(flow, str(d["text"]).strip(), source=source, card=card):
            saved.append(str(d["text"]).strip())
    return saved


def directions_text(flow: FlowDir) -> str:
    """A numbered list for step prompts, or "" when the human has given no directions."""
    items = [d for d in (flow.get("directions") or []) if isinstance(d, dict) and str(d.get("text") or "").strip()]
    if not items:
        return ""
    lines = ["Directions from the human, binding on this step:"]
    for n, d in enumerate(items, 1):
        lines.append("%d. %s" % (n, str(d["text"]).strip()))
    return "\n".join(lines)
