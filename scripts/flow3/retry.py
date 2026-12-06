"""
The retry policy for one expert's call in a round (plan's rebuttal and stance rounds, review's stance pass).

A resumable stop lets the expert be called again on resume. Every resumable stop of an expert's call counts as an
attempt, whether or not the call used any turns, except a stop about the whole run (RUN_LEVEL_CLASSES). That way a
failure that repeats at launch (a broken runner, a bad environment) cannot stall the stage. MAX_RESUMABLE_ATTEMPTS
counts attempts, not retries: the first counted stop is retried once, and the second ends that expert as not
answering, so a call that keeps being cut off cannot stall the stage. Why 2: 1 would end an expert at its first
interruption, and each retry costs one more call, so 2 gives one retry and caps the cost of a call that keeps failing.
"""
from __future__ import annotations

from scripts.flow3.types import FlowStop

MAX_RESUMABLE_ATTEMPTS = 2
# Stops about the run, not the call: a usage limit or the budget. They stop the stage but never use up an expert's attempts.
RUN_LEVEL_CLASSES = ("limit", "budget")


def counts_as_attempt(exc: FlowStop) -> bool:
    """
    True when a resumable stop uses up one of the expert's attempts. Every resumable stop counts, whether or not the
    call used any turns, except a stop about the run (RUN_LEVEL_CLASSES, typed by `cls`): that never counts.
    """
    return exc.cls not in RUN_LEVEL_CLASSES
