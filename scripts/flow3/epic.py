"""
The epic layer (docs/v3/EPIC.md): a fleet run as one piece of work. This module is a facade over three:

- epic_rulings: the rulings ledger (every answer the human gives in a fleet, and every rule they state
  up front), and which fleet a ticket is in;
- epic_matcher: the matcher (one model call that says whether a ruling already decides a new question)
  and the sweep (after a new ruling, re-check the open cards of the fleet's other parked tickets);
- epic_board: the board (one list of everything the fleet needs from the human, grouped by theme, with a
  `wait` that blocks until something new is on it) and the supervisor's pulse.

Nothing here merges, edits a worktree, or answers a card from anything but a ruling.
"""

from scripts.flow3.epic_board import (
    DRIVER,
    WAIT_POLL_SECS,
    WAIT_TIMEOUT_SECS,
    board,
    ensure_supervisor,
    kick,
    mark_shown,
    read_shown,
    render,
    supervisor_alive,
    verdict,
    wait,
)
from scripts.flow3.epic_matcher import (
    NEVER_REUSED,
    REUSABLE_KINDS,
    BuildCtx,
    Launch,
    Verdict,
    consult,
    judge,
    judge_checked,
    stalled_answered,
    sweep,
    unchecked,
)
from scripts.flow3.epic_rulings import (
    AnsweredRuling,
    EpicNote,
    Ruling,
    RulingSource,
    StatedRule,
    active_rulings,
    add_ruling,
    check_rule_text,
    default_fleet,
    epic_dir,
    epic_dir_path,
    fleet_of,
    flow3_fleet_of,
    group_doc,
    group_of,
    groups,
    ledger_version,
    note_answer,
    note_overrule,
    read_rulings,
    reusers,
    ruling_line,
    state_rule,
)

__all__ = [
    "AnsweredRuling",
    "BuildCtx",
    "DRIVER",
    "EpicNote",
    "Launch",
    "NEVER_REUSED",
    "REUSABLE_KINDS",
    "Ruling",
    "RulingSource",
    "StatedRule",
    "Verdict",
    "WAIT_POLL_SECS",
    "WAIT_TIMEOUT_SECS",
    "active_rulings",
    "add_ruling",
    "board",
    "check_rule_text",
    "consult",
    "default_fleet",
    "ensure_supervisor",
    "ledger_version",
    "epic_dir",
    "epic_dir_path",
    "fleet_of",
    "flow3_fleet_of",
    "group_doc",
    "group_of",
    "groups",
    "judge",
    "judge_checked",
    "kick",
    "mark_shown",
    "note_answer",
    "note_overrule",
    "read_rulings",
    "reusers",
    "read_shown",
    "render",
    "ruling_line",
    "stalled_answered",
    "state_rule",
    "supervisor_alive",
    "sweep",
    "unchecked",
    "verdict",
    "wait",
]
