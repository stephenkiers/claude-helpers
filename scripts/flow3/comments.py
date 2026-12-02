"""
Issue comments: selection and rendering for the planning stage.

The driver decides which issue comments the planners see and how they are framed (PROGRESS.md decision 51).
The two markers are copied from v1 (scripts/workflow/issue_comments.py) on purpose, not imported, and a
test pins them equal until v1 is removed.
"""

import secrets
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence, Tuple

from scripts.flow3.provider import IssueComment

SUPERSEDED_PLAN_MARKER = "## Superseded Plan"        # size bound from decision 51: keeps the comments block well under a planning prompt's budget
IMPLEMENTATION_PLAN_MARKER = "## Implementation Plan"  # size bound from decision 51: keeps the comments block well under a planning prompt's budget
MAX_COMMENTS = 30         # per group (project members, others); size bound from decision 51
MAX_COMMENT_CHARS = 6000  # one comment's body is cut here; size bound from decision 51
MAX_TOTAL_CHARS = 30000   # all shown bodies together, filled newest-first, members first then others; size bound from decision 51


def trusted_associations(trust_org_members: bool = False) -> Tuple[str, ...]:
    """GitHub author associations that mark a commenter as part of the project."""
    if trust_org_members:
        return ("owner", "collaborator", "member")
    return ("owner", "collaborator")


def is_trusted(comment: IssueComment, trust_org_members: bool = False) -> bool:
    """True when the comment's author is a project member (by association)."""
    return comment.association in trusted_associations(trust_org_members)


def _starts_with(body: str, marker: str) -> bool:
    """Test whether body (after stripping BOM and line endings) starts with marker."""
    return body.lstrip("﻿").rstrip("\r\n").startswith(marker)


@dataclass(frozen=True)
class Shown:
    """A comment selected for display."""
    comment: IssueComment
    trusted: bool
    earlier_plan: bool


@dataclass(frozen=True)
class Selection:
    """The result of selecting comments: shown comments and counts of dropped ones."""
    shown: Tuple[Shown, ...]     # oldest first
    superseded: int              # comments dropped by a superseded-plan watermark
    older_plans: int             # older trusted implementation-plan comments dropped
    capped_trusted: int          # member comments dropped by MAX_COMMENTS or MAX_TOTAL_CHARS
    capped_other: int            # other comments dropped by MAX_COMMENTS or MAX_TOTAL_CHARS


def select(comments: Sequence[IssueComment], trust_org_members: bool = False) -> Selection:
    """
    Select which comments to show, in oldest-first order. Apply all filters:
    a. Drop empty comments.
    b. Mark trusted vs. untrusted.
    c. Find newest trusted SUPERSEDED_PLAN comment and drop that one and all older comments.
    d. Among the remaining, keep only the newest trusted IMPLEMENTATION_PLAN comment.
    e. Cap per group (members, others) to MAX_COMMENTS newest.
    f. Cap total to MAX_TOTAL_CHARS, filling newest-first (members first, then others).
    Returns Selection with shown (oldest first) and drop counts.
    """
    # a. Drop empty comments.
    non_empty = [c for c in comments if c.body.strip()]

    # b. Mark trusted vs. untrusted and prepare list for filtering.
    marked = [
        (c, is_trusted(c, trust_org_members), _starts_with(c.body, IMPLEMENTATION_PLAN_MARKER))
        for c in non_empty
    ]

    # c. Find newest trusted SUPERSEDED_PLAN comment and drop that one and all older comments.
    superseded_count = 0
    superseded_index = -1
    for i in range(len(marked) - 1, -1, -1):
        c, trusted, is_impl_plan = marked[i]
        if trusted and _starts_with(c.body, SUPERSEDED_PLAN_MARKER):
            superseded_index = i
            break

    if superseded_index >= 0:
        superseded_count = superseded_index + 1
        marked = marked[superseded_index + 1 :]

    # d. Among remaining, keep only the newest trusted IMPLEMENTATION_PLAN comment.
    older_plans_count = 0
    newest_plan_index = -1
    for i in range(len(marked) - 1, -1, -1):
        c, trusted, is_impl_plan = marked[i]
        if trusted and is_impl_plan:
            newest_plan_index = i
            break

    if newest_plan_index >= 0:
        # Mark this one as earlier_plan=True, drop all older plan comments
        kept_marked = []
        for i, (c, trusted, is_impl_plan) in enumerate(marked):
            if trusted and is_impl_plan and i < newest_plan_index:
                older_plans_count += 1
            else:
                kept_marked.append((c, trusted, is_impl_plan))
        marked = kept_marked

    # e & f. Cap per group (members first, then others) to MAX_COMMENTS and MAX_TOTAL_CHARS total.
    members = [
        (c, trusted, is_impl_plan)
        for c, trusted, is_impl_plan in marked
        if trusted
    ]
    others = [(c, trusted, is_impl_plan) for c, trusted, is_impl_plan in marked if not trusted]

    # Keep newest MAX_COMMENTS per group.
    capped_trusted_count = max(0, len(members) - MAX_COMMENTS)
    capped_other_count = max(0, len(others) - MAX_COMMENTS)

    members = members[-MAX_COMMENTS:]
    others = others[-MAX_COMMENTS:]

    # Cap total to MAX_TOTAL_CHARS, filling newest-first (members first, then others).
    total_chars = 0
    shown_members: List[Tuple[IssueComment, bool, bool]] = []
    for c, trusted, is_impl_plan in reversed(members):
        body_len = len(c.body)
        if body_len > MAX_COMMENT_CHARS:
            body_len = MAX_COMMENT_CHARS
        if total_chars + body_len > MAX_TOTAL_CHARS:
            # This comment and all older ones in this group are dropped
            capped_trusted_count += len(members) - len(shown_members)
            break
        shown_members.append((c, trusted, is_impl_plan))
        total_chars += body_len

    shown_members.reverse()

    shown_others: List[Tuple[IssueComment, bool, bool]] = []
    for c, trusted, is_impl_plan in reversed(others):
        body_len = len(c.body)
        if body_len > MAX_COMMENT_CHARS:
            body_len = MAX_COMMENT_CHARS
        if total_chars + body_len > MAX_TOTAL_CHARS:
            # This comment and all older ones in this group are dropped
            capped_other_count += len(others) - len(shown_others)
            break
        shown_others.append((c, trusted, is_impl_plan))
        total_chars += body_len

    shown_others.reverse()

    # Combine in original (oldest-first) order.
    combined = shown_members + shown_others

    # Build Shown objects, with earlier_plan marked on the newest trusted IMPLEMENTATION_PLAN.
    shown_list: List[Shown] = []
    newest_plan_found = False
    for c, trusted, is_impl_plan in reversed(combined):
        if trusted and is_impl_plan and not newest_plan_found:
            shown_list.append(Shown(c, trusted, True))
            newest_plan_found = True
        else:
            shown_list.append(Shown(c, trusted, False))

    shown_list.reverse()

    return Selection(
        shown=tuple(shown_list),
        superseded=superseded_count,
        older_plans=older_plans_count,
        capped_trusted=capped_trusted_count,
        capped_other=capped_other_count,
    )


def new_tag(comments: Sequence[IssueComment], token: Optional[Callable[[], str]] = None) -> str:
    """
    Generate a unique tag by calling token() until c-{tag} is not a substring of any comment body.
    """
    token_func = token if token is not None else lambda: secrets.token_hex(8)

    all_bodies = "\n".join(c.body for c in comments)
    while True:
        tag = token_func()
        if ("c-" + tag) not in all_bodies:
            return tag


def render(selection: Selection, tag: str) -> str:
    """
    Render the selection as a markdown block for including in a planning prompt.
    Format:
    - If no comments and all counts zero: exactly "(no comments)".
    - Otherwise: drop-count lines, then numbered comments, all parts joined with blank lines.
    """
    if not selection.shown and selection.superseded == 0 and selection.older_plans == 0 and \
       selection.capped_trusted == 0 and selection.capped_other == 0:
        return "(no comments)"

    lines = []

    # Count lines
    if selection.superseded > 0:
        lines.append(f"({selection.superseded} comments before a superseded plan are not shown)")
    if selection.older_plans > 0:
        lines.append(f"({selection.older_plans} older implementation plans are not shown)")
    if selection.capped_trusted > 0:
        lines.append(f"({selection.capped_trusted} older comments from project members are not shown)")
    if selection.capped_other > 0:
        lines.append(f"({selection.capped_other} older comments from others are not shown)")

    # Comments
    for i, shown in enumerate(selection.shown, 1):
        c = shown.comment
        label = "project member"
        if shown.earlier_plan:
            label = "project member, earlier plan"
        elif not shown.trusted:
            label = "not a project member"

        created = c.created[:10] if c.created else "date unknown"

        header = f"### Comment {i} of {len(selection.shown)}, by {c.author} ({label}), {created} [c-{tag}]"
        lines.append(header)
        lines.append("")

        # Format body with every line prefixed with >
        body = c.body.strip()
        if len(body) > MAX_COMMENT_CHARS:
            body = body[:MAX_COMMENT_CHARS]
            body_lines = body.split("\n")
            body_lines.append("(comment cut here; it is longer)")
            body = "\n".join(body_lines)

        for line in body.split("\n"):
            lines.append("> " + line if line else ">")

    return "\n\n".join(lines)


def comments_text(
    comments: Sequence[IssueComment],
    trust_org_members: bool = False,
    tag: Optional[str] = None,
) -> str:
    """
    One-shot: select comments, generate a tag if needed, and render.
    """
    selection = select(comments, trust_org_members)
    if tag is None:
        tag = new_tag(comments)
    return render(selection, tag)
