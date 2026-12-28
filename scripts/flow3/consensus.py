"""
The driver's rule for whether a unanimous stance panel that includes Contrarian Carl agrees on an
option (docs/v3/PROGRESS.md decision 63). Pure module: no I/O, no model calls, no questions.py imports.
"""

import hashlib
from dataclasses import dataclass
from typing import Any, Dict, Literal, Mapping, Optional, Sequence, Tuple


# Consensus question kinds and stages
CONSENSUS_KINDS = ("architecture", "behaviour", "detail")
CONSENSUS_STAGES = ("plan", "review")

# Blocked reason codes
BlockedReason = Literal[
    "stage", "must_ask", "kind", "irreversible", "protected", "fact_or_proposal",
    "beyond_or_file_it", "deferral_option", "not_stance_views", "rebuttal_round",
    "revisit", "principle_conflict", "earlier_answer", "repaired", "duplicate_seat", "no_views"
]

# Split reason codes
SplitReason = Literal[
    "not_unanimous", "recommended_differs", "below_three", "no_carl", "criticised", "needs_human"
]

# Agreement status
Agreement = Literal["agrees", "split"]

# One agreeing card in HOLD_OUT_EVERY has its "Panel agrees" marker withheld under `show` (decision 63), so the trial
# keeps an unanchored sample. The same 1-in-8 as Precedent Pat's hold-out.
HOLD_OUT_EVERY = 8


@dataclass(frozen=True)
class Seat:
    """One expert's stance on a question."""
    name: str  # expert name
    key: str  # normalised name
    origin: str  # source ("stance")
    live: bool  # whether this view is usable
    favours: str  # option id this expert favours
    criticised: Tuple[str, ...] = ()  # option ids this view criticises
    needs_human: bool = False  # expert marked this as needing human attention
    is_carl: bool = False  # whether this is Contrarian Carl


@dataclass(frozen=True)
class Consensus:
    """Panel agreement on an option."""
    option_id: str  # the agreed option
    voters: Tuple[str, ...] # names of experts who agree
    live: int  # count of experts with a usable stance
    no_stance: int  # count of experts who gave no stance
    seated: int  # total count of experts seated


@dataclass(frozen=True)
class Evaluation:
    """Result of evaluating whether the panel can agree on an option."""
    blocked: Optional[BlockedReason] = None  # if blocked, the reason why
    split: Optional[SplitReason] = None  # if split (not unanimous), the reason why
    agreement: Optional[Consensus] = None  # if agreement, the consensus details
    pick: Optional[str] = None  # the option id when the panel agrees, or when the live panel is unanimous on an option other than `recommended` (split `recommended_differs`); None otherwise. `agrees` and `agreement` are unchanged.
    voters: Tuple[str, ...] = ()  # names of voters (experts with live stances)

    @property
    def eligible(self) -> bool:
        """True when the question is eligible for consensus evaluation (not blocked)."""
        return self.blocked is None

    @property
    def agrees(self) -> bool:
        """True when the panel agrees on an option."""
        return self.agreement is not None


def panel_label(voters: Sequence[Any]) -> str:
    """How a consensus answer names who decided it: "the panel (a, b, c)", or "the panel" with no voters."""
    names = ", ".join(str(v) for v in voters)
    return "the panel (%s)" % names if names else "the panel"


def evaluate(stage: str, question: Mapping[str, Any], card: Mapping[str, Any],
             views: Sequence[Seat], protected_hit: bool, repaired: bool) -> Evaluation:
    """
    Evaluate whether a question is eligible for panel consensus and whether the panel agrees.

    Returns Evaluation with blocked set if the question is not eligible, split set if the
    panel does not unanimously agree, or agreement set if they do.
    """

    # Blocking check 1: stage
    if stage not in CONSENSUS_STAGES:
        return Evaluation(blocked="stage")

    # Blocking check 2: must_ask
    if question.get("must_ask") is True:
        return Evaluation(blocked="must_ask")

    # Blocking check 3: fact or proposal
    if card.get("from_fact") or card.get("proposal") or card.get("no_proposal") or \
       question.get("kind") == "fact":
        return Evaluation(blocked="fact_or_proposal")

    # Blocking check 4: kind
    kind = str(question.get("kind") or card.get("kind") or "")
    if kind not in CONSENSUS_KINDS:
        return Evaluation(blocked="kind")

    # Blocking check 5: beyond-ticket or file_it
    options = question.get("options") or []
    if any(str(opt.get("id") or "") in ("file_it", "file_start", "file_blocked", "fix_here", "leave_it") for opt in options if isinstance(opt, dict)):
        return Evaluation(blocked="beyond_or_file_it")
    themes = question.get("themes") or card.get("themes") or []
    if "beyond-ticket" in themes:
        return Evaluation(blocked="beyond_or_file_it")

    # Blocking check 6: deferral
    if "deferral" in themes or (stage == "review" and question.get("deferral")):
        return Evaluation(blocked="deferral_option")

    # Blocking check 7: irreversible. `reversible` is declared per question by the synthesis (the schema's option
    # object has only id, label and consequence), so there is no per-option check. `kind`, `reversible` and the
    # paths a question names are all model-declared; decision 63 records that residual.
    if question.get("reversible") is not True:
        return Evaluation(blocked="irreversible")

    # Blocking check 8: protected_hit
    if protected_hit:
        return Evaluation(blocked="protected")

    # Blocking check 9: repaired
    if repaired:
        return Evaluation(blocked="repaired")

    # Blocking check 10: rebuttal_round (panel question)
    if card.get("panel") or question.get("panel"):
        return Evaluation(blocked="rebuttal_round")

    # Blocking check 11: revisit
    if card.get("revisit"):
        return Evaluation(blocked="revisit")

    # Blocking check 12: no_views
    if not views:
        return Evaluation(blocked="no_views")

    # Blocking check 13: not_stance_views
    if any(v.origin != "stance" for v in views):
        return Evaluation(blocked="not_stance_views")

    # Blocking check 14: duplicate_seat
    keys_seen = set()
    for v in views:
        if v.key in keys_seen:
            return Evaluation(blocked="duplicate_seat")
        keys_seen.add(v.key)

    # Compute candidate for blocking checks 15/16
    live = [v for v in views if v.live]
    candidate: Optional[str] = None
    if live and all(v.favours == live[0].favours for v in live):
        candidate = live[0].favours
    else:
        candidate = str(card.get("recommended") or "")

    # Blocking check 15: principle_conflict
    principle_pick = card.get("principle_pick")
    if isinstance(principle_pick, dict):
        principle_option = str(principle_pick.get("option_id") or "")
        if principle_option and candidate and principle_option != candidate:
            return Evaluation(blocked="principle_conflict")
        elif principle_option and not candidate:
            return Evaluation(blocked="principle_conflict")

    # Blocking check 16: earlier_answer
    earlier = card.get("earlier")
    if isinstance(earlier, dict):
        # The person's own words name no option, so no agreement can be said to follow them.
        if earlier.get("free_text"):
            return Evaluation(blocked="earlier_answer")
        earlier_option = str(earlier.get("option_id") or "")
        if earlier_option and candidate and earlier_option != candidate:
            return Evaluation(blocked="earlier_answer")
        elif earlier_option and not candidate:
            return Evaluation(blocked="earlier_answer")

    # Eligible: compute voters
    seated = len(views)
    no_stance = seated - len(live)
    voters = tuple(v.name for v in live)

    # Split check a: not_unanimous
    if not live or any(v.favours != live[0].favours for v in live):
        return Evaluation(split="not_unanimous", pick=None, voters=voters)

    # Split check b: recommended_differs
    X = live[0].favours
    if str(card.get("recommended") or "") != X:
        return Evaluation(split="recommended_differs", pick=X, voters=voters)

    # Split check c: below_three
    if len(live) < 3:
        return Evaluation(split="below_three", pick=None, voters=voters)

    # Split check d: no_carl
    if not any(v.is_carl for v in live):
        return Evaluation(split="no_carl", pick=None, voters=voters)

    # Split check e: criticised
    if any(X in v.criticised for v in live):
        return Evaluation(split="criticised", pick=None, voters=voters)

    # Split check f: needs_human
    if any(v.needs_human for v in views):
        return Evaluation(split="needs_human", pick=None, voters=voters)

    # Agreement
    consensus = Consensus(option_id=X, voters=voters, live=len(live), no_stance=no_stance, seated=seated)
    return Evaluation(agreement=consensus, pick=X, voters=voters)


def marker(c: Consensus) -> str:
    """Format a consensus result for display."""
    result = "Panel agrees %d/%d" % (len(c.voters), c.live)
    if c.no_stance > 0:
        result += ", %d gave no stance" % c.no_stance
    return result


def held_out(flow_name: str, question_id: str) -> bool:
    """True for the deterministic 1-in-HOLD_OUT_EVERY agreements whose marker is withheld (decision 63). Keyed on the
    flow and question id, so a re-run of the same question in the same flow makes the same choice."""
    digest = hashlib.sha256(("%s\0%s" % (flow_name, question_id)).encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % HOLD_OUT_EVERY == 0


def to_card(c: Consensus) -> Dict[str, Any]:
    """The card's `consensus` entry for an agreement. `from_card` reads it back."""
    return {"option": c.option_id, "voters": list(c.voters), "live": c.live, "no_stance": c.no_stance,
            "seated": c.seated}


def from_card(d: Mapping[str, Any]) -> Consensus:
    """A card's `consensus` entry as a Consensus. An entry written before `seated` existed reads it as live plus
    no_stance, which is what seated counted."""
    live = int(d.get("live") or 0)
    no_stance = int(d.get("no_stance") or 0)
    seated = int(d.get("seated") or 0) or live + no_stance
    return Consensus(option_id=str(d.get("option") or ""), voters=tuple(str(v) for v in d.get("voters") or []),
                     live=live, no_stance=no_stance, seated=seated)
