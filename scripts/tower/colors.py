"""Tower's repo colours: a closed palette of names (red, orange, yellow, green, teal, blue,
purple, pink) plus any #rrggbb hex colour, which is stored in lowercase.

The web app keeps a matching ``as const`` list in tower-web/src/components/repoColors.ts;
tests/test_tower_colors.py checks that the two lists are equal, in order.
"""
from __future__ import annotations

import re

VIEW_COLORS: tuple[str, ...] = ("red", "orange", "yellow", "green", "teal", "blue", "purple", "pink")

HEX_COLOR_PATTERN = re.compile(r"#[0-9a-fA-F]{6}")


def valid_color(value: object) -> str | None:
    """Return a palette name unchanged, or a #rrggbb hex colour lowercased; otherwise None."""
    if not isinstance(value, str):
        return None
    if value in VIEW_COLORS:
        return value
    if HEX_COLOR_PATTERN.fullmatch(value):
        return value.lower()
    return None
