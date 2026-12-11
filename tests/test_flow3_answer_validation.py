#!/usr/bin/env python3
"""Tests that Answer construction rejects inconsistent source, settled_from and ruling_id."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import _test_harness  # noqa: E402,F401  (isolates direct runs)

from scripts.flow3.types import Answer  # noqa: E402


def make(source, **kw):
    return Answer(question_id="q1", option_id="a", text="yes", source=source, **kw)


def expect_error(fragment, source, **kw):
    try:
        make(source, **kw)
    except ValueError as e:
        assert fragment in str(e), f"wanted {fragment!r} in {e!s}"
        return
    raise AssertionError(f"no ValueError for {source!r} {kw!r}")


def test_unknown_source():
    expect_error("unknown answer source", "oracle")


def test_unknown_settled_from():
    expect_error("unknown settled_from", "fact", settled_from="rumor")


def test_settled_from_on_non_fact():
    expect_error("is only valid for a fact", "human", settled_from="repo")


def test_epic_needs_ruling_id():
    expect_error("an epic answer requires the ruling_id", "epic")


def test_ruling_id_on_non_epic():
    expect_error("only an epic answer may name a ruling_id", "human", ruling_id="r1")


def test_valid_answers():
    assert make("fact", settled_from="repo").settled_from == "repo"
    assert make("epic", ruling_id="r1").ruling_id == "r1"
    assert make("human").source == "human"


def test_consensus_fewer_than_three_experts():
    expect_error("at least 3", "consensus", consensus_experts=("a", "b"))


def test_consensus_zero_experts():
    expect_error("at least 3", "consensus", consensus_experts=())


def test_non_consensus_with_consensus_experts():
    expect_error("only consensus", "human", consensus_experts=("a", "b", "c"))


def test_consensus_blank_voter():
    expect_error("must all be named", "consensus", consensus_experts=("a", " ", "c"))


def test_consensus_duplicate_voters():
    expect_error("must be distinct", "consensus", consensus_experts=("alice", "bob", " Alice"))


def test_consensus_needs_option_id():
    try:
        Answer(question_id="q1", option_id="", text="yes", source="consensus", consensus_experts=("a", "b", "c"))
    except ValueError as e:
        assert "option_id" in str(e), str(e)
        return
    raise AssertionError("no ValueError for a consensus answer without an option_id")


def test_consensus_experts_from_any_iterable():
    ans = make("consensus", consensus_experts=(name for name in ["a", "b", "c"]))
    assert ans.consensus_experts == ("a", "b", "c")


def test_consensus_experts_rejects_plain_string():
    expect_error("not one string", "consensus", consensus_experts="abc")


def test_consensus_experts_serialized_as_tuple():
    import json
    ans = make("consensus", consensus_experts=("a", "b", "c"))
    assert ans.consensus_experts == ("a", "b", "c")
    # Simulate JSON round-trip
    data = json.loads(json.dumps({
        "question_id": "q1",
        "option_id": "a",
        "text": "yes",
        "source": "consensus",
        "consensus_experts": ["alice", "bob", "carol"]
    }))
    ans2 = Answer(**data)
    assert ans2.consensus_experts == ("alice", "bob", "carol")
    assert isinstance(ans2.consensus_experts, tuple)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("ok")
