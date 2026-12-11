"""
The light review path for small tickets (#945).

Small tickets cost too much in review: on small flow3 tickets most of the cost went to review, and most of
that to later review rounds. The human decided that a ticket whose first review round reads a diff of
`config.LIGHT_DIFF_LINES` changed lines or fewer takes the light path: the small panel (the always-on
lenses plus the lenses with the most scout candidates, Contrarian Carl after them), one review round, one
fix round that is not reviewed again, then ship.

The decision is made once, from round 0's diff, and recorded in that round's `size.light`, so later rounds
and resumes read it back instead of recomputing it from a different diff. A flow with no recorded decision
(one started before this rule) keeps the full path. Pure: no I/O.
"""

from typing import Any, Mapping, Optional, Sequence

from scripts.flow3 import config


def is_light(first_round_lines: int) -> bool:
    """True when a first review round of this many changed lines takes the light path."""
    return 0 <= first_round_lines <= config.LIGHT_DIFF_LINES


def round_cap(light: bool) -> int:
    """How many review rounds a flow gets: 1 on the light path, else config.MAX_REVIEW_ROUNDS."""
    return 1 if light else config.MAX_REVIEW_ROUNDS


def is_last_round(n: int, light: bool) -> bool:
    """True when review round `n` (0-based) is the last one: its fixes are not reviewed again."""
    return n >= round_cap(light) - 1


def small_panel(lines: int, n: int, small_lines: int) -> bool:
    """
    True when round `n`'s diff of `lines` changed lines gets the small panel. Round 0 is small at
    config.LIGHT_DIFF_LINES or fewer; a later round at `small_lines` or fewer (the follow-up rule).
    """
    return lines <= (config.LIGHT_DIFF_LINES if n == 0 else small_lines)


def light_of(rounds: Sequence[Mapping[str, Any]], cur: Optional[Mapping[str, Any]]) -> bool:
    """
    The recorded decision: round 0's `size.light`, read from `rounds[0]` when it exists, else from `cur`
    when `cur` is round 0. False when no record has it, so old flows keep the full path.
    """
    first = rounds[0] if rounds else (cur if cur is not None and int(cur.get("round", -1)) == 0 else None)
    if first is None:
        return False
    return bool((first.get("size") or {}).get("light"))


def summary_line(lines: int) -> str:
    """One sentence for the review report saying this ticket took the light path."""
    return ("Light path: the first review read %d changed lines (%d or fewer), so this ticket gets one review "
            "round and one fix round, then ships." % (lines, config.LIGHT_DIFF_LINES))
