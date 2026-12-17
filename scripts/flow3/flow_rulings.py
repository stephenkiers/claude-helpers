"""
The human's earlier answers in this flow, as rulings (#1118). A question the human already answered in this flow is
not asked again: `questions._decide` matches a new question against these before it parks a card, first by rule
(the new question's finding is a repeat of a finding an answered card covered), then with the epic matcher.

Only answers the human gave count. An answer the driver, a principle, a scout, the panel, an epic ruling or an
earlier reuse gave is never a ruling here, so a reuse never chains off another reuse.
"""

from typing import Any, Dict, List, Optional

from scripts.flow3 import record
from scripts.flow3.state import FlowDir

__all__ = ["rulings_of", "finding_ids", "by_finding"]


def _dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def finding_ids(card: Dict[str, Any]) -> List[str]:
    """The finding ids a card stands for: its own id, and every finding a merged card covers."""
    ids = [str(card.get("id") or "")]
    ids += [str(c.get("finding_id") or "") for c in card.get("covers") or [] if isinstance(c, dict)]
    return [i for i in dict.fromkeys(ids) if i]


def rulings_of(flow: FlowDir) -> List[Dict[str, Any]]:
    """
    The human's answers in this flow, oldest first, in the shape `epic_matcher` reads (`_ruling_view`), plus
    `findings` (the finding ids of the answered card) and `stage`. An answer without a chosen option is kept: the
    matcher shows it, and `_may_apply` refuses to apply it.
    """
    rows: List[Dict[str, Any]] = []
    for doc in sorted(record.read_decisions(flow), key=lambda d: str(d.get("ts") or "")):
        ans, card = _dict(doc.get("answer")), _dict(doc.get("card"))
        if ans.get("source") != "human":
            continue
        qid = str(doc.get("question_id") or ans.get("question_id") or "")
        if not qid:
            continue
        rows.append({"id": qid, "issue": flow.get("issue") or 0, "kind": str(card.get("kind") or ""),
                     "question": str(card.get("decision") or card.get("question") or ""),
                     "options": list(card.get("options") or []), "answer": str(ans.get("option_id") or ""),
                     "answer_text": str(ans.get("text") or ""), "reason": str(ans.get("reason") or ""),
                     "source": "human", "stage": str(doc.get("stage") or ""),
                     "severity": str(card.get("severity") or ""),
                     "findings": finding_ids({**card, "id": card.get("id") or qid})})
    return rows


def by_finding(rulings: List[Dict[str, Any]], finding_id: str) -> Optional[Dict[str, Any]]:
    """The newest ruling whose card covered `finding_id`, or None."""
    if not finding_id:
        return None
    return next((r for r in reversed(rulings) if finding_id in (r.get("findings") or [])), None)
