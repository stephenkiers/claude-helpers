"""
The epic layer (docs/tower/USING.md "Epic groups"): the tickets one epic ticket requires, treated as one piece
of work. This module is a facade over two:

- epic_rulings: the rulings ledger (every answer the human gives in an epic group, and every rule they
  state up front), and which group a ticket is in;
- epic_matcher: the matcher (one model call that says whether a ruling already decides a new question)
  and the sweep (after a new ruling, re-check the open cards of the group's other parked tickets).

Nothing here merges, edits a worktree, or answers a card from anything but a ruling.
"""

from scripts.flow3.epic_matcher import (
    NEVER_REUSED,
    REUSABLE_KINDS,
    SWEEP_CALLS_PER_PASS,
    BuildCtx,
    Launch,
    Verdict,
    consult,
    judge,
    judge_checked,
    sweep,
    unchecked,
)
from scripts.flow3.epic_rulings import (
    AnsweredRuling,
    EpicNote,
    RuleError,
    Ruling,
    RulingSource,
    StatedRule,
    active_rulings,
    add_ruling,
    check_rule_text,
    epic_dir,
    epic_dir_path,
    group_doc,
    group_of,
    groups,
    ledger_version,
    note_answer,
    note_overrule,
    read_rulings,
    reusers,
    state_rule,
)

__all__ = [
    "AnsweredRuling",
    "BuildCtx",
    "EpicNote",
    "Launch",
    "NEVER_REUSED",
    "REUSABLE_KINDS",
    "SWEEP_CALLS_PER_PASS",
    "RuleError",
    "Ruling",
    "RulingSource",
    "StatedRule",
    "Verdict",
    "active_rulings",
    "add_ruling",
    "check_rule_text",
    "consult",
    "ledger_version",
    "epic_dir",
    "epic_dir_path",
    "group_doc",
    "group_of",
    "groups",
    "judge",
    "judge_checked",
    "note_answer",
    "note_overrule",
    "read_rulings",
    "reusers",
    "state_rule",
    "sweep",
    "unchecked",
]
