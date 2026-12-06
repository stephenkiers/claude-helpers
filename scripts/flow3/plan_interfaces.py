"""
The plan's interfaces, as text for prompts. A low-level module: it imports neither steps nor questions,
so the question resolver and the step modules can both use it.
"""

from typing import Any, Dict, List

from scripts.flow3.context import Ctx


def interfaces_text(plan: Dict[str, Any]) -> str:
    """The plan's interface signatures, one per line."""
    rows: List[str] = []
    for item in plan.get("interfaces") or []:
        if not isinstance(item, dict):
            continue
        where = " (in %s)" % item["file"] if item.get("file") else ""
        addendum = item.get("addendum")
        added = ""
        if isinstance(addendum, dict):
            added = " (added at %s, question %s)" % (addendum.get("stage"), addendum.get("question_id"))
        rows.append("- %s: %s%s%s" % (item.get("name"), item.get("signature"), where, added))
    return "\n".join(rows) if rows else "(none)"


def plan_of(ctx: Ctx) -> Dict[str, Any]:
    """The flow's stored plan dict, or {} when there is none."""
    plan = ctx.flow.data("plan").get("plan")
    return plan if isinstance(plan, dict) else {}
