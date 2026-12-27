#!/usr/bin/env python3
"""Tests for scripts/flow3/consensus.py: the consensus rule and marker."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import _test_harness  # noqa: E402,F401  (isolates direct runs)

from scripts.flow3.consensus import Consensus, Seat, evaluate, marker  # noqa: E402


def test_consensus_blocked_when_stage_not_plan_or_review():
    """Test: stages other than plan or review are blocked."""
    card = {}
    views = [
        Seat(name="Alice", key="alice", origin="stance", live=True, favours="a", criticised=()),
    ]
    question = {
        "id": "q1",
        "reversible": True,
        "kind": "architecture",
        "options": [{"id": "a", "label": "A"}],
    }

    for stage in ["implement", "spec_tests", "fix", "ship", "merge"]:
        result = evaluate(stage, question, card, views, protected_hit=False, repaired=False)
        assert not result.eligible, f"Expected ineligible for stage {stage}, got {result}"
        assert result.blocked == "stage", f"Expected stage reason, got {result}"


def test_consensus_blocked_when_kind_not_allowed():
    """Test: kinds outside the allow-list (architecture, behaviour, detail) are blocked."""
    # Test kinds that are blocked on "kind" (risk, purpose, unknown)
    # Note: "fact" kind is blocked on "fact_or_proposal" instead
    for kind in ["risk", "purpose", "unknown_kind"]:
        card = {}
        views = [
            Seat(name="Alice", key="alice", origin="stance", live=True, favours="a", criticised=()),
        ]
        question = {
            "id": "q1",
            "reversible": True,
            "kind": kind,
            "options": [{"id": "a", "label": "A"}],
        }

        result = evaluate("plan", question, card, views, protected_hit=False, repaired=False)
        assert not result.eligible, f"Expected ineligible for kind {kind}, got {result}"
        assert result.blocked in ("kind", "fact_or_proposal"), f"Expected kind or fact_or_proposal reason, got {result}"


def test_consensus_blocked_when_irreversible():
    """Test: a question with raw reversible == False is blocked."""
    card = {}
    views = [
        Seat(name="Alice", key="alice", origin="stance", live=True, favours="a", criticised=()),
    ]
    question = {
        "id": "q1",
        "reversible": False,
        "kind": "architecture",
        "options": [{"id": "a", "label": "A"}],
    }

    result = evaluate("plan", question, card, views, protected_hit=False, repaired=False)
    assert not result.eligible, f"Expected ineligible, got {result}"
    assert result.blocked == "irreversible", f"Expected irreversible reason, got {result}"


def test_consensus_blocked_when_panel_exists():
    """Test: a card carrying a driver panel (rebuttal round ran) is blocked."""
    card = {"panel": [{"name": "alice"}]}
    views = [
        Seat(name="Alice", key="alice", origin="stance", live=True, favours="a", criticised=()),
    ]
    question = {
        "id": "q1",
        "reversible": True,
        "kind": "architecture",
        "options": [{"id": "a", "label": "A"}],
    }

    result = evaluate("plan", question, card, views, protected_hit=False, repaired=False)
    assert not result.eligible, f"Expected ineligible, got {result}"
    assert result.blocked == "rebuttal_round", f"Expected rebuttal_round reason, got {result}"


def test_consensus_blocked_when_protected_hit():
    """Test: a protected path hit blocks consensus."""
    card = {}
    views = [
        Seat(name="Alice", key="alice", origin="stance", live=True, favours="a", criticised=()),
    ]
    question = {
        "id": "q1",
        "reversible": True,
        "kind": "architecture",
        "options": [{"id": "a", "label": "A"}],
    }

    result = evaluate("plan", question, card, views, protected_hit=True, repaired=False)
    assert not result.eligible, f"Expected ineligible, got {result}"
    assert result.blocked == "protected", f"Expected protected reason, got {result}"


def test_consensus_blocked_when_repaired():
    """Test: a question that repair rewrote is blocked."""
    card = {}
    views = [
        Seat(name="Alice", key="alice", origin="stance", live=True, favours="a", criticised=()),
    ]
    question = {
        "id": "q1",
        "reversible": True,
        "kind": "architecture",
        "options": [{"id": "a", "label": "A"}],
    }

    result = evaluate("plan", question, card, views, protected_hit=False, repaired=True)
    assert not result.eligible, f"Expected ineligible, got {result}"
    assert result.blocked == "repaired", f"Expected repaired reason, got {result}"


def test_consensus_allows_eligible_kinds():
    """Test: eligible kinds (architecture, behaviour, detail) are not blocked on kind."""
    for kind in ["architecture", "behaviour", "detail"]:
        card = {}
        views = [
            Seat(name="Alice", key="alice", origin="stance", live=True, favours="a", criticised=()),
        ]
        question = {
            "id": "q1",
            "reversible": True,
            "kind": kind,
            "options": [{"id": "a", "label": "A"}],
        }

        result = evaluate("plan", question, card, views, protected_hit=False, repaired=False)
        # May not agree, but should not be blocked on kind
        assert result.blocked != "kind", f"Should not block on kind {kind}, got {result}"


def test_consensus_marker_no_no_stance():
    """Test: marker gives 'Panel agrees 3/3' with no no_stance views."""
    c = Consensus(option_id="a", voters=("alice", "bob", "carol"), live=3, no_stance=0, seated=3)
    m = marker(c)
    assert m == "Panel agrees 3/3"


def test_consensus_marker_with_no_stance():
    """Test: marker gives 'Panel agrees 3/3, 2 gave no stance' with no_stance > 0."""
    c = Consensus(option_id="a", voters=("alice", "bob", "carol"), live=3, no_stance=2, seated=5)
    m = marker(c)
    assert "Panel agrees 3/3" in m and "2 gave no stance" in m


def test_consensus_no_live_views_no_agreement():
    """Test: insufficient live views prevents agreement."""
    card = {}
    views = [
        Seat(name="Alice", key="alice", origin="stance", live=False, favours="a", criticised=()),
    ]
    question = {
        "id": "q1",
        "reversible": True,
        "kind": "architecture",
        "options": [{"id": "a", "label": "A"}],
    }

    result = evaluate("plan", question, card, views, protected_hit=False, repaired=False)
    # Either blocked on no_views or cannot agree due to insufficient views
    assert not result.agrees, f"Expected no agreement, got {result}"


def test_consensus_blocked_by_an_earlier_answer_in_own_words():
    """Test: the person's earlier words name no option, so the panel may not answer past them."""
    card = {"recommended": "a", "earlier": {"free_text": True, "option_id": "", "answer_text": "timber indoors"}}
    views = [Seat(name=n, key=n.lower(), origin="stance", live=True, favours="a", criticised=())
             for n in ("Alice", "Bob", "Carl")]
    question = {"id": "q1", "reversible": True, "kind": "architecture", "options": [{"id": "a", "label": "A"}]}

    result = evaluate("plan", question, card, views, protected_hit=False, repaired=False)
    assert result.blocked == "earlier_answer", result


def test_to_card_from_card_round_trip():
    """Test: to_card writes every Consensus field, and from_card reads the same Consensus back."""
    from scripts.flow3.consensus import from_card, to_card
    c = Consensus(option_id="a", voters=("alice", "bob", "carl"), live=3, no_stance=1, seated=5)
    entry = to_card(c)
    assert entry["seated"] == 5, entry
    assert from_card(entry) == c, (from_card(entry), c)


def test_from_card_reads_an_entry_without_seated_as_live_plus_no_stance():
    """Test: a card entry written before `seated` existed reads seated as live + no_stance."""
    from scripts.flow3.consensus import from_card
    c = from_card({"option": "a", "voters": ["alice", "bob", "carl"], "live": 3, "no_stance": 2})
    assert c.seated == 5 and c.option_id == "a" and c.voters == ("alice", "bob", "carl"), c


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("ok")
