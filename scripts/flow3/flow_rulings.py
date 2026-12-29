"""
The human's earlier answers in this flow, as rulings (#1118). A question the human already answered in this flow is
not asked again: `questions._decide` matches a new question against these before it parks a card, first by rule
(the new question's finding is a repeat of a finding an answered card covered), then with the epic matcher.

Only answers the human gave count. An answer the driver, a principle, a scout, the panel, an epic ruling or an
earlier reuse gave is never a ruling here, so a reuse never chains off another reuse.
"""

from typing import Any, Dict, Iterable, List, Optional

from scripts.flow3 import principles, record
from scripts.flow3.state import FlowDir

__all__ = ["rulings_of", "finding_ids", "by_finding", "relevant"]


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
    `findings` (the finding ids of the answered card), `stage`, and `about_findings` and `about_files` (what a fix
    worker's question concerned; empty for any other card). The last two are kept apart from `findings` because a
    worker's question about a finding is not the ruling on that finding (`by_finding`). An answer without a chosen option is kept: the
    matcher shows it, and `_may_apply` refuses to apply it.
    """
    return [row for row in _rows(flow) if row["source"] == "human"]


def _rows(flow: FlowDir) -> List[Dict[str, Any]]:
    """Every recorded answer in this flow, whoever gave it, oldest first, in the shape `rulings_of` describes."""
    rows: List[Dict[str, Any]] = []
    for doc in sorted(record.read_decisions(flow), key=lambda d: str(d.get("ts") or "")):
        ans, card = _dict(doc.get("answer")), _dict(doc.get("card"))
        qid = str(doc.get("question_id") or ans.get("question_id") or "")
        if not qid:
            continue
        about = _dict(card.get("about"))
        rows.append({"id": qid, "issue": flow.get("issue") or 0, "kind": str(card.get("kind") or ""),
                     "question": str(card.get("decision") or card.get("question") or ""),
                     "options": list(card.get("options") or []), "answer": str(ans.get("option_id") or ""),
                     "answer_text": str(ans.get("text") or ""), "reason": str(ans.get("reason") or ""),
                     "source": str(ans.get("source") or ""), "stage": str(doc.get("stage") or ""),
                     "severity": str(card.get("severity") or ""),
                     "findings": finding_ids({**card, "id": card.get("id") or qid}),
                     "about_findings": [str(x) for x in about.get("findings") or []],
                     "about_files": [str(x) for x in about.get("files") or []],
                     "ts": str(doc.get("ts") or ""), "words": str(ans.get("words") or ""),
                     "plan_instead": str(ans.get("plan_instead") or ""),
                     "replaces": str(_dict(card.get("asked_again")).get("id") or "")})
    return rows


def _overrules(repo: str, flow_name: str) -> Dict[str, Dict[str, Any]]:
    """The latest overrule of each question of this flow (principles.mark_overruled), by question id."""
    return {str(r.get("id")): r for r in principles.read_decisions(repo)
            if r.get("overruled") is True and r.get("flow") == flow_name}


def relevant(flow: FlowDir, repo: str, findings: Iterable[str], files: Iterable[str]) -> List[Dict[str, Any]]:
    """
    The human's answers in this flow that concern any of these findings or files, newest first (#1553), as
    `rulings_of` rows. Each is in its latest form only: an overrule replaces the answer it overruled (whoever gave
    that one, the human gave the new one), and an answer to a question asked again replaces the one before it.
    Choosing to split a merged card decides nothing, so it is left out. Answers that cannot be read are none.
    """
    want_ids, want_files = set(findings), set(files)
    try:
        rows, overrules = _rows(flow), _overrules(repo, flow.name)
    except (OSError, ValueError):
        return []
    for row in rows:
        new = overrules.get(row["id"])
        if new is None or str(new.get("ts") or "") <= row["ts"]:
            continue
        option = str(new.get("answer") or "")
        label = next((str(o.get("label") or "") for o in row["options"]
                      if isinstance(o, dict) and str(o.get("id")) == option), "")
        row.update(answer=option, answer_text=label or str(new.get("answer_text") or option), source="human",
                   reason=str(new.get("reason") or ""), ts=str(new.get("ts") or ""), words="", plan_instead="")
    human = [r for r in rows if r["source"] == "human" and r["answer"] != "split"]
    replaced = {r["replaces"] for r in human if r["replaces"] != r["id"]}
    return sorted((r for r in human if r["id"] not in replaced
                   and (want_ids & {*r["findings"], *r["about_findings"]} or want_files & set(r["about_files"]))),
                  key=lambda r: str(r["ts"]), reverse=True)


def by_finding(rulings: List[Dict[str, Any]], finding_id: str) -> Optional[Dict[str, Any]]:
    """The newest ruling whose card covered `finding_id`, or None."""
    if not finding_id:
        return None
    return next((r for r in reversed(rulings) if finding_id in (r.get("findings") or [])), None)
