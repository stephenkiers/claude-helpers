"""
Defaults for Flow v3: which model each role runs on and the per-call limits (PLAN.md section 7).

A repo overrides models in its flow.yaml under `models:` (role -> model). The key "*" replaces
every role's model at once, which is how a sandbox run is kept cheap.
"""

from typing import Dict, Mapping, Tuple

# role -> default model alias
MODELS: Dict[str, str] = {
    # Reads the ticket and the whole expert index, states what the ticket puts at stake, and seats the experts.
    "plan_selector": "sonnet",
    "plan_expert": "sonnet",
    # Contrarian Carl, after the others: he reads every expert's advice before he writes his own.
    # One rule for Carl in both stages: opus, since he makes one judgment call per stage (plan and review).
    "plan_carl": "opus",
    "plan_synthesis": "opus",
    # Resumes the synthesis session to split an oversized plan, so it runs on the synthesis model (#944).
    "plan_split": "opus",
    # Reads only the composed split ticket texts (fresh session); a gap check, not a plan judgement.
    "plan_split_ready": "sonnet",
    "plan_auditor": "sonnet",
    "plan_rebuttal": "sonnet",
    "plan_stances": "sonnet",
    "review_stances": "sonnet",
    "review_rebuttal": "sonnet",
    "test_author": "sonnet",
    "implementer": "haiku",
    "fixer": "haiku",
    "judge": "sonnet",
    "edit_judge": "sonnet",
    "approval_reader": "sonnet",
    "approval_judge": "sonnet",
    "conflict_resolver": "sonnet",
    "review_scout": "haiku",
    "reviewer": "sonnet",
    "reviewer_mech": "haiku",
    "review_carl": "opus",
    "verifier": "sonnet",
    "triage": "opus",
    "fix_verify": "sonnet",
    "fix_review": "sonnet",
    "resolver": "sonnet",
    "epic_matcher": "sonnet",
    # Reads a ticket once at the start and says whether flow3 should build it (suitability.py).
    "suitability": "sonnet",
    # Writes the card for a stop nobody planned for (stop_card.py).
    "stop_card": "sonnet",
    "card_matcher": "sonnet",
    "dup_judge": "haiku",
    "fact_scout": "haiku",
    # North Star Nick's three lens scouts (adrs, docs, in-flight): they sweep sources and quote, no judgement.
    "north_star_scout": "haiku",
    "proposer": "sonnet",
    "voice": "sonnet",
    "reposer": "sonnet",
    "free_text_reader": "sonnet",
    # Says whether words typed on a card can be acted on, or the question goes back (questions._can_act_on).
    "reply_triage": "sonnet",
    "pr_text": "haiku",
    "finding_summary": "sonnet",
}

# The model a role escalates to when the cheap one falls short (PLAN.md section 5).
STRONGER: Dict[str, str] = {"haiku": "sonnet", "sonnet": "opus", "opus": "opus"}

# role -> (max_turns, timeout_secs)
LIMITS: Dict[str, Tuple[int, int]] = {
    "plan_selector": (8, 300),
    "plan_expert": (30, 900),
    "plan_carl": (30, 900),
    "plan_synthesis": (30, 1200),
    "plan_split": (10, 600),
    "plan_split_ready": (10, 600),
    "plan_auditor": (25, 900),
    # one expert, all of that expert's split questions, per call; a judgement call with no tool use expected.
    "plan_rebuttal": (8, 600),
    "plan_stances": (8, 600),
    "review_stances": (8, 600),
    # one expert, all of that expert's split review questions, per call; a judgement call with no tool use expected.
    "review_rebuttal": (8, 600),
    "test_author": (40, 1200),
    "implementer": (60, 1800),
    "fixer": (40, 1200),
    "judge": (20, 600),
    "edit_judge": (10, 300),
    "approval_reader": (6, 200),
    "approval_judge": (10, 300),
    "conflict_resolver": (30, 900),
    "review_scout": (15, 600),
    "reviewer": (25, 900),
    "reviewer_mech": (25, 900),
    "review_carl": (25, 900),
    "verifier": (30, 900),
    "triage": (15, 900),
    "fix_verify": (20, 600),
    "fix_review": (20, 600),
    "resolver": (10, 300),
    "epic_matcher": (10, 300),
    # One ticket, no tools: a reading and a short answer.
    "suitability": (3, 120),
    # One stop, no tools, on the stop path: short, because the ticket stays locked while it runs.
    "stop_card": (3, 90),
    "card_matcher": (10, 300),
    "dup_judge": (6, 120),
    "fact_scout": (15, 300),
    # The adrs lens sweeps about 28 records, so it needs more turns than fact_scout's (15, 300).
    "north_star_scout": (30, 600),
    "proposer": (15, 300),
    "voice": (6, 300),
    "reposer": (20, 600),
    "free_text_reader": (20, 600),
    "reply_triage": (6, 200),
    "pr_text": (6, 180),
    "finding_summary": (6, 180),
}
DEFAULT_LIMITS: Tuple[int, int] = (20, 600)
# Same-model retries after a turn-cap stop that committed new in-bounds work; together with hard_usd it
# bounds a unit that keeps making a little progress.
SHORTFALL_CONTINUATIONS = 3
# The turn budget of spec_tests' confirm call for a file whose author call ran out of turns.
CONFIRM_TURNS = 12
# North Star: an open issues/PR snapshot older than this is refreshed before a scout reads it (seconds).
IN_FLIGHT_MAX_AGE_SECS = 3600
# North Star: attempts at a review-stage scout call before its lens is raised rather than retried again.
NORTH_STAR_REVIEW_ATTEMPTS = 2

# Shared cap on concurrent model calls across every flow on this machine (PLAN.md section 10).
DEFAULT_SLOTS = 6
# How long a `limit` failure may wait before the flow stops (seconds).
LIMIT_WAIT_CEILING_SECS = 6 * 3600
# Notional spend per ticket (USD): soft adds an inbox line, hard is a `budget` stop.
SOFT_BUDGET_USD = 15.0
HARD_BUDGET_USD = 40.0
# Review rounds: the first, plus at most one more after fixes (PLAN.md section 7.6). The later round reads only
# the fix delta (one fix_review call, #1117).
MAX_REVIEW_ROUNDS = 2
# A first review round reading this many changed lines or fewer takes the light path (#945).
LIGHT_DIFF_LINES = 300
# Attempts at the merge when base keeps moving (PLAN.md section 7.8).
MAX_MERGE_ATTEMPTS = 3


def model_for(role: str, overrides: Mapping[str, str]) -> str:
    """The model for a role: the repo's override for that role, else its "*" override, else the default."""
    if role in overrides:
        return overrides[role]
    if "*" in overrides:
        return overrides["*"]
    if role not in MODELS:
        raise KeyError(f"unknown role: {role}")
    return MODELS[role]


def stronger(model: str) -> str:
    """The next model up, for escalation. An unknown model escalates to sonnet."""
    return STRONGER.get(model, "sonnet")


def limits_for(role: str) -> Tuple[int, int]:
    """(max_turns, timeout_secs) for a role."""
    return LIMITS.get(role, DEFAULT_LIMITS)
