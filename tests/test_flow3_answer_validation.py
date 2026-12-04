#!/usr/bin/env python3
"""Tests that Answer construction rejects inconsistent source, settled_from and ruling_id."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("ok")
