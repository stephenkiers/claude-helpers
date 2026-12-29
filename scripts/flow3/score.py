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

Queues (#1131): the per-repo check queue and the flow3 model-slot queue order their waiters by the same
score. A waiter's `QueueScore` snapshot holds its ticket's fresh priority plus the boosts its last answered
card carried (`carried_parts`, frozen at the answer); the picker adds only `queue_wait_bonus` for the time
spent waiting (`queue_total`). A waiter with no ticket counts as UNSCORED_PRIORITY plus its wait.
"""
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Mapping, Optional, Sequence, Tuple

from scripts.flow3.types import HUMAN_ANSWER, STOP_CLASSES

CardKind = Literal["merge_gate", "question", "stop", "human_steps"]

# A human_steps card is neither a question card nor a stop: no kind bonus, no broken-merge bonus, and no open-card
# count (order_key counts cards only for questions).
KIND_BONUS: Mapping[str, int] = {"merge_gate": 10, "question": 0, "stop": 0, "human_steps": 0}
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
    if cls == "not_fit":
        return False
    if cls == "base-red":
        # A merge held because main is red is main's problem, not this ticket's broken merge.
        return False
    if cls == "driver-died":
        return stage == "merge"
    if stage == "merge_repair":
        # A repair that ends with the full check still red is a broken merge; a base-red pause is main's, not the ticket's.
        return cls == "check"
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
    """Score one card as `inbox.item_for` builds it: `since` is the arrival, `last_answer` the answer.
    A not_fit stop ranks like a question."""
    if kind == "stop" and item.get("cls") == "not_fit":
        kind = "question"
    return score(priority, kind, parse_moment(item.get("since")), parse_moment(item.get("last_answer")), now,
                 broken_merge=is_broken_merge(kind, item.get("stage"), item.get("cls")))


def order_key(score: int, kind: str, open_cards: int, waiting_secs: float) -> Tuple[int, int, int, int, float]:
    """The shared sort key: score (highest first), merge gates first, questions before stops, fewer open
    cards, then the longest wait."""
    return (-score, 0 if kind == "merge_gate" else 1, 1 if kind == "stop" else 0, open_cards, -waiting_secs)


# --- Queues (#1131) -------------------------------------------------------------------------------------

# Today's model-slot pace, one band (35 points) per 120 s; not retuned (#1131 Q1).
QUEUE_WAIT_POINTS = 35
# Today's model-slot pace, one band (35 points) per 120 s; not retuned (#1131 Q1).
QUEUE_WAIT_INTERVAL_SECS = 120.0
# Equal to tickets.PRIORITY_DEFAULT; score.py must not import tickets.
UNSCORED_PRIORITY = 30
QUEUE_SCORE_VERSION = 1

_ARRIVAL_KINDS: Mapping[str, str] = {"park": "question", "merge_gate": "merge_gate", "stop": "stop"}


def queue_wait_bonus(waited_secs: float) -> int:
    """Points for time spent waiting in a queue: QUEUE_WAIT_POINTS per QUEUE_WAIT_INTERVAL_SECS, linear, no
    cap, rounded half up. A negative wait counts as 0; a non-finite or non-number input gives 0."""
    if isinstance(waited_secs, bool) or not isinstance(waited_secs, (int, float)):
        return 0
    if not math.isfinite(waited_secs):
        return 0
    return round_half_up(QUEUE_WAIT_POINTS * max(0.0, float(waited_secs)) / QUEUE_WAIT_INTERVAL_SECS)


@dataclass(frozen=True)
class QueueScore:
    """One waiter's score inputs, written by the waiter when it joins a queue. Everything except the wait
    term: `base()` is fixed until the priority is refreshed; readers add `queue_wait_bonus` at the pick."""
    repo: Optional[str]
    issue: Optional[int]
    priority: int
    age: int
    quick_return: int
    kind: int
    broken_merge: int

    def parts(self) -> ScoreParts:
        return ScoreParts(self.priority, self.age, self.quick_return, self.kind, self.broken_merge)

    def base(self) -> int:
        return self.priority + self.age + self.quick_return + self.kind + self.broken_merge

    def with_priority(self, p: int) -> "QueueScore":
        return QueueScore(self.repo, self.issue, int(p), self.age, self.quick_return, self.kind,
                          self.broken_merge)

    def as_record(self) -> Dict[str, object]:
        return {"v": QUEUE_SCORE_VERSION, "repo": self.repo, "issue": self.issue, "priority": self.priority,
                "age": self.age, "quick_return": self.quick_return, "kind": self.kind,
                "broken_merge": self.broken_merge}

    @property
    def scored(self) -> bool:
        return self.issue is not None


_QUEUE_PARTS = ("priority", "age", "quick_return", "kind", "broken_merge")


def _plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def parse_queue_score(value: object) -> Optional[QueueScore]:
    """A QueueScore from its `as_record()` dict, or None for anything else. Total: never raises.
    Priority is clamped to 0..100; the other parts must be whole numbers >= 0."""
    try:
        if not isinstance(value, dict) or value.get("v") != QUEUE_SCORE_VERSION \
                or isinstance(value.get("v"), bool):
            return None
        parts: Dict[str, int] = {}
        for key in _QUEUE_PARTS:
            part = value.get(key)
            if not _plain_int(part):
                return None
            assert isinstance(part, int)
            if key == "priority":
                part = min(100, max(0, part))
            elif part < 0:
                return None
            parts[key] = part
        repo = value.get("repo")
        issue = value.get("issue")
        if repo is not None and not isinstance(repo, str):
            return None
        if issue is not None and not _plain_int(issue):
            return None
        return QueueScore(repo, issue, parts["priority"], parts["age"], parts["quick_return"], parts["kind"],
                          parts["broken_merge"])
    except Exception:
        return None


def queue_total(record: Optional[QueueScore], waited_secs: float,
                fallback_priority: int = UNSCORED_PRIORITY) -> int:
    """A waiter's total at the pick: its base (or the fallback priority with no record) plus the wait bonus."""
    base = record.base() if record is not None else int(fallback_priority)
    return base + queue_wait_bonus(waited_secs)


def carried_parts(events: Sequence[Mapping[str, Any]], question_created: Optional[str] = None) -> ScoreParts:
    """The boosts a running ticket carries from its last answered card, frozen at the answer; priority 0.

    Arrivals are `park` (a question), `merge_gate` and `stop` events; answers are `human_answer` events; each
    needs a parseable `ts`. With no answer, or an arrival later than the last answer (the ticket waits again,
    or a card was resolved without a human answer), every part is 0. Otherwise the card is the latest arrival
    C at or before the last answer A, and its arrival R is read as `inbox.item_for` reads it: a question uses
    the batch's `question_created` when that parses, is at or before C and after the previous arrival, with
    the latest answer at or before R as the previous answer; with no such batch time R is C's ts and there is
    no previous answer (no quick-return bonus). Merge gates and stops use C's ts and the latest answer at or
    before it. A partial answer does not move R; the age runs from R to A. Never raises; bad rows are skipped.
    """
    zeros = ScoreParts(0, 0, 0, 0, 0)
    try:
        arrivals: List[Tuple[datetime, Mapping[str, Any]]] = []
        answers: List[datetime] = []
        for row in events:
            if not isinstance(row, Mapping):
                continue
            kind = row.get("kind")
            if kind == HUMAN_ANSWER:
                when = parse_moment(row.get("ts"))
                if when is not None:
                    answers.append(when)
            elif isinstance(kind, str) and kind in _ARRIVAL_KINDS:
                when = parse_moment(row.get("ts"))
                if when is not None:
                    arrivals.append((when, row))
        if not answers:
            return zeros
        last_answer = max(answers)
        if any(when > last_answer for when, _ in arrivals):
            return zeros
        before = [(when, row) for when, row in arrivals if when <= last_answer]
        if not before:
            return zeros
        before.sort(key=lambda pair: pair[0])
        card_at, card = before[-1]
        previous_arrival = before[-2][0] if len(before) > 1 else None
        card_kind = _ARRIVAL_KINDS[str(card.get("kind"))]

        def answer_before(limit: datetime) -> Optional[datetime]:
            found = [a for a in answers if a <= limit]
            return max(found) if found else None

        arrived: datetime = card_at
        prior: Optional[datetime]
        if card_kind == "question":
            created = parse_moment(question_created)
            if created is not None and created <= card_at \
                    and (previous_arrival is None or created > previous_arrival):
                arrived = created
                prior = answer_before(created)
            else:
                prior = None
        else:
            prior = answer_before(card_at)
        return score(0, card_kind, arrived, prior, now=last_answer,
                     broken_merge=is_broken_merge(card_kind, card.get("stage"), card.get("cls")))
    except Exception:
        return zeros
