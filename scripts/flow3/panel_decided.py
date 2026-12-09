"""
The answers the panel decided (source `consensus`, decision 63) that the human has not overruled. One reader for
the merge gate, the epic board and `questions.resolve`, so the backstop listings and the apply step agree on what
an overrule means.

Overrules key on (flow, question id), not on the batch: `overrule` takes only the question id, and the decision log
row carries no batch. A question id the human overruled in a flow is therefore never answered by the panel again in
that flow (resolve skips it and shows the card), so a listing that hides it hides nothing that still stands.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Set, Tuple

from scripts.flow3 import principles, record
from scripts.flow3.state import FlowDir


@dataclass(frozen=True)
class PanelDecision:
    """One standing panel answer, as the gate and the board list it."""
    question_id: str
    decision: str
    option_id: str
    voters: Tuple[str, ...]
    reason: str
    other_options: Tuple[str, ...]


def overruled_ids(repo: str, flow_name: str) -> Tuple[Set[str], str]:
    """The question ids overruled in this flow, and an error note ("" when the log was read).

    Only OSError is caught: `principles.read_decisions` already skips unreadable lines. On a read error the set is
    empty and the note says so, so a caller shows it rather than silently listing overruled answers as standing."""
    try:
        rows = principles.read_decisions(repo)
    except OSError as e:
        return set(), "the decision log could not be read, so overrules are not reflected here: %s" % e
    return {str(r.get("id")) for r in rows
            if r.get("overruled") and r.get("flow") == flow_name and r.get("id")}, ""


def decided(flow: FlowDir, repo: str) -> Tuple[List[PanelDecision], str]:
    """Every consensus answer in the flow's record that has no overrule, in record order, and the read-error note."""
    overruled, note = overruled_ids(repo, flow.name)
    out: List[PanelDecision] = []
    for doc in record.read_decisions(flow):
        raw_ans = doc.get("answer")
        ans: Dict[str, Any] = raw_ans if isinstance(raw_ans, dict) else {}
        if ans.get("source") != "consensus":
            continue
        qid = str(doc.get("question_id") or "")
        if qid in overruled:
            continue
        raw_card = doc.get("card")
        card: Dict[str, Any] = raw_card if isinstance(raw_card, dict) else {}
        option_id = str(ans.get("option_id") or "")
        others = tuple(str(o.get("id")) for o in card.get("options") or []
                       if isinstance(o, dict) and o.get("id") and str(o.get("id")) != option_id)
        out.append(PanelDecision(
            question_id=qid, decision=str(card.get("decision") or card.get("question") or ""),
            option_id=option_id, voters=tuple(str(v) for v in ans.get("consensus_experts") or []),
            reason=str(ans.get("reason") or ""), other_options=others))
    return out, note
