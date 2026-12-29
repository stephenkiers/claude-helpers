"""
The one home for the strings flow3 writes in a check stop's `tried`, and for reading them back.

Writers build entries with these constants and builders; readers call `classify`, which matches whole entries only.
Nothing else in flow3 should spell these strings out.
"""

import re
from typing import Any, Literal, NamedTuple

REFUSAL_PREFIX = "resume refused"
MERGED_BASE = "merged the base into the branch"
USED_RECORDED_RED = "used the failing result already recorded for this tree"
RERAN_FAILED = "re-ran the check once; it failed again"
RERAN_AFTER_TIMEOUT = "re-ran the check once after the timeout"
RERAN_AFTER_INSTALL = "re-ran the check after the install"
ONE_FIXER_ROUND = "one fixer round"
SPEC_TESTS_AGAIN_RED = "ran the spec tests again (red)"
RAN_ON_MERGE_TREE = "ran it on the exact tree that would merge"
JUDGE_FIXES = "the fixes the judge called for"
JUDGE_TEST_EDIT = "the judge's test edit"
SPEC_TESTS_NO_FIXER = "measured the spec tests; no fixer"
FAST_CHECK_NO_FIXER = "the fast check, with no fixer"

_FIXER_ROUND_RE = re.compile(r"fixer round \d+")
_JUDGE_ROUNDS_RE = re.compile(r"\d+ judge rounds")
_RAN_EXIT_RE = re.compile(r"ran `.*` \(exit \d+\)", re.DOTALL)
_RAN_RED_RE = re.compile(r"ran `.*` \(red\)", re.DOTALL)

_KNOWN_NON_FIX = frozenset({
    MERGED_BASE, USED_RECORDED_RED, RERAN_FAILED, RERAN_AFTER_TIMEOUT, RERAN_AFTER_INSTALL,
    SPEC_TESTS_AGAIN_RED, RAN_ON_MERGE_TREE,
})


def fixer_round(n: int) -> str:
    return f"fixer round {n}"


def judge_rounds(n: int) -> str:
    return f"{n} judge rounds"


def ran_exit(command: str, code: int) -> str:
    return f"ran `{command}` (exit {code})"


def ran_red(command: str) -> str:
    return f"ran `{command}` (red)"


class Attempts(NamedTuple):
    kind: Literal["unknown", "none", "rounds", "judge", "no_fixer"]
    rounds: int  # 0 unless kind is "rounds"


def _is_fixer_round(entry: str) -> bool:
    return entry == ONE_FIXER_ROUND or _FIXER_ROUND_RE.fullmatch(entry) is not None


def _is_judge(entry: str) -> bool:
    return entry in (JUDGE_FIXES, JUDGE_TEST_EDIT) or _JUDGE_ROUNDS_RE.fullmatch(entry) is not None


def _is_known_non_fix(entry: str) -> bool:
    return (entry in _KNOWN_NON_FIX or _RAN_EXIT_RE.fullmatch(entry) is not None
            or _RAN_RED_RE.fullmatch(entry) is not None)


def classify(tried: Any) -> Attempts:
    """What the fixers did for a check stop, read from its `tried` list. Whole entries only."""
    if not isinstance(tried, (list, tuple)) or not all(isinstance(e, str) for e in tried):
        return Attempts("unknown", 0)
    entries = [e for e in tried if not e.startswith(REFUSAL_PREFIX)]
    rounds = sum(1 for e in entries if _is_fixer_round(e))
    if rounds:
        return Attempts("rounds", rounds)
    if any(e in (SPEC_TESTS_NO_FIXER, FAST_CHECK_NO_FIXER) for e in entries):
        return Attempts("no_fixer", 0)
    if any(_is_judge(e) for e in entries):
        return Attempts("judge", 0)
    if any(not _is_known_non_fix(e) for e in entries):
        return Attempts("unknown", 0)
    return Attempts("none", 0)
