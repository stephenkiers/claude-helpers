"""
The one test for a finished split: a flow that was split into sub-tickets and stopped on purpose.

plan_split_step.file_and_stop raises the `split` stop only after `done` is set. A half-filed split stops
as `environment` instead, and an unsaved record stops as `human`. Neither of those is a finished split.
"""

from typing import Optional


def finished_split(status: str, stop_cls: Optional[str]) -> bool:
    """True exactly when the flow is stopped with the `split` class (its split was filed and finished)."""
    return status == "stopped" and stop_cls == "split"
