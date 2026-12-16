"""The Needs You score: one whole number per waiting card, highest first (#1130).

    score = priority + age + quick_return + kind + broken_merge

- priority: the ticket's effective (inherited) priority, used as given (callers pass
  `tickets.effective_priorities`).
- age: `5 * (2^days - 1)`, days since the current card arrived. No cap, but the exponent is clamped at
  MAX_AGE_DAYS so the value stays finite. A missing or future arrival gives 0.
- quick_return: with t = minutes from the human's last answer to the card's arrival, +30 when t <= 1,
  `30 * (1 - log10(t))` for 1 < t < 10, 0 from 10 minutes (or with no answer, or an answer after arrival).
  It is fixed when the card arrives and does not decay while the card waits.
- kind: +10 for a merge gate, 0 for a question or stop (or any other kind).
- broken_merge: +100 for a stop that came back from an approved merge (`is_broken_merge`).

Each part is rounded half up to a whole number, and the score is the sum of the rounded parts.

Order (`order_key`): score, highest first; then merge gates, then questions before stops; then fewer open
cards; then the longest wait.

Pure and stdlib-only. Tower and the flow3 inbox both call it, and neither re-implements it.
"""
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Literal, Mapping, Optional, Tuple

from scripts.flow3.types import STOP_CLASSES

CardKind = Literal["merge_gate", "question", "stop"]

KIND_BONUS: Mapping[str, int] = {"merge_gate": 10, "question": 0, "stop": 0}
BROKEN_MERGE_BONUS = 100
QUICK_RETURN_MAX = 30
QUICK_RETURN_WINDOW_MIN = 10.0
MAX_AGE_DAYS = 1000.0

BROKEN_MERGE_STAGES = frozenset({"merge", "merge_gate"})


def round_half_up(x: float) -> int:
    """Round to the nearest whole number, halves up (the built-in `round` rounds half to even)."""
    return int(math.floor(x + 0.5))


def parse_moment(value: object) -> Optional[datetime]:
    """An ISO-8601 time as an aware UTC-comparable datetime, or None. A trailing Z is accepted; a naive
    time is taken as UTC."""
    if not isinstance(value, str) or not value:
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def age_bonus(arrived: Optional[datetime], now: datetime) -> float:
    """`5 * (2^days - 1)` since arrival; 0 with no arrival or a future one. Clamped so it stays finite."""
    if arrived is None:
        return 0.0
    days = (now - arrived).total_seconds() / 86400
    if days <= 0:
        return 0.0
    days = min(days, MAX_AGE_DAYS)
    return 5 * (2.0 ** days - 1)


def quick_return_bonus(arrived: Optional[datetime], answered: Optional[datetime]) -> float:
    """The quick-return bonus, fixed at arrival: t = minutes from the answer to the arrival."""
    if arrived is None or answered is None:
        return 0.0
    t = (arrived - answered).total_seconds() / 60
    if t < 0:
        return 0.0
    if t <= 1:
        return float(QUICK_RETURN_MAX)
    if t < QUICK_RETURN_WINDOW_MIN:
        return QUICK_RETURN_MAX * (1 - math.log10(t))
    return 0.0


def is_broken_merge(kind: str, stage: object, cls: object) -> bool:
    """A stop that came back from the merge after the human approved it. A stop the human chose (`human`)
    and a usage pause (`limit`) are not; neither is Tower's stalled-question entry (`answered`). A driver
    that died during the merge itself is."""
    if kind != "stop":
        return False
    if cls == "driver-died":
        return stage == "merge"
    if stage not in BROKEN_MERGE_STAGES:
        return False
    return cls in STOP_CLASSES and cls not in ("human", "limit")


@dataclass(frozen=True)
class ScoreParts:
    priority: int
    age: int
    quick_return: int
    kind: int
    broken_merge: int

    @property
    def total(self) -> int:
        return self.priority + self.age + self.quick_return + self.kind + self.broken_merge

    def as_dict(self) -> Dict[str, int]:
        return {"priority": self.priority, "age": self.age, "quick_return": self.quick_return,
                "kind": self.kind, "broken_merge": self.broken_merge}


def score(priority: int, kind: str, arrived_at: Optional[datetime], answered_at: Optional[datetime],
          now: datetime, broken_merge: bool = False) -> ScoreParts:
    """The score's parts, each a whole number."""
    return ScoreParts(
        priority=int(priority),
        age=round_half_up(age_bonus(arrived_at, now)),
        quick_return=round_half_up(quick_return_bonus(arrived_at, answered_at)),
        kind=KIND_BONUS.get(kind, 0),
        broken_merge=BROKEN_MERGE_BONUS if broken_merge else 0,
    )


def score_item(item: Mapping[str, Any], kind: str, priority: int, now: datetime) -> ScoreParts:
    """Score one card as `inbox.item_for` builds it: `since` is the arrival, `last_answer` the answer."""
    return score(priority, kind, parse_moment(item.get("since")), parse_moment(item.get("last_answer")), now,
                 broken_merge=is_broken_merge(kind, item.get("stage"), item.get("cls")))


def order_key(score: int, kind: str, open_cards: int, waiting_secs: float) -> Tuple[int, int, int, int, float]:
    """The shared sort key: score (highest first), merge gates first, questions before stops, fewer open
    cards, then the longest wait."""
    return (-score, 0 if kind == "merge_gate" else 1, 1 if kind == "stop" else 0, open_cards, -waiting_secs)
