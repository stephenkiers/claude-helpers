"""Tower's closed colour palette: red, orange, yellow, green, teal, blue, purple, pink.

The web app keeps a matching ``as const`` list in tower-web/src/components/repoColors.ts;
tests/test_tower_colors.py checks that the two lists are equal, in order.
"""
from __future__ import annotations

VIEW_COLORS: tuple[str, ...] = ("red", "orange", "yellow", "green", "teal", "blue", "purple", "pink")


def valid_color(value: object) -> str | None:
    """Return value only when it is a string in VIEW_COLORS, else None."""
    if isinstance(value, str) and value in VIEW_COLORS:
        return value
    return None
