#!/usr/bin/env python3
"""Tower T09: precedents (a repo's decisions, the retire overlay, similar decisions).

Assumed interface (the implementer must conform; this file is fixed):

Module location
  scripts/tower/precedents.py:  load, similar, set_retired

Source data (read only, flow3's format)
  <FLOW3_HOME>/<repo>/decisions.jsonl, one JSON object per line, as written by
  scripts.flow3.principles.append_decision. Fields used: ts (ISO-8601 string with offset), flow,
  issue (int), stage, id (question id str), question, kind, themes (list of str), options, answer,
  answer_text, source, reason, verbatim, overruled. Blank or unparseable lines are skipped. The
  file is read directly: nothing under FLOW3_HOME is created, changed or touched, not even the repo
  directory when it is missing (do not call flow3's repo_dir, which creates it).

load(repo: str) -> list[dict]
  Every decision row of that repo and no other, each a copy of the row's fields plus two added keys:
    "key": str   the stable key, "%s:%s:%s" % (issue, id, ts), e.g. "12:q-auth:2026-11-01T10:00:00+00:00".
                 Built from the row's own values, so it does not change between calls or when other
                 rows are added or removed; rows that differ in issue, id or ts have different keys.
    "retired": bool  True when the key is in the repo's retired overlay.
  Retired rows are still listed. Ordered most recent first (by ts, descending). Missing file -> [].
  Bad repo names raise ValueError (as paths.repo_dir does).

set_retired(repo: str, key: str, retired: bool) -> None
  Retire (True) or restore (False) one decision for suggestion. Stored in
  $TOWER_HOME/<repo>/precedents-retired.json as a JSON list of key strings (no duplicates, so
  retiring twice keeps one entry). Writes only under TOWER_HOME, never under FLOW3_HOME. The overlay
  is per repo: a key retired in 'alpha' says nothing about 'beta'. Restoring a key that is not
  retired is a no-op. A missing overlay file means nothing is retired.

similar(repo: str, card: dict, limit: int = 3, now: datetime | None = None) -> list[dict]
  card is a flow3 question card; only card["kind"] (str) and card["themes"] (list of str) are used,
  other keys are ignored. Returns up to `limit` rows from load(repo) (same dict shape, with "key" and
  "retired" False) such that:
    - the row's kind equals the card's kind;
    - the row shares at least one theme with the card;
    - the row is not retired;
    - the card's kind is neither "risk" nor "purpose" (for those it returns [] whatever the rows are;
      such rows are still shown by load()).
  Ranked best first by score = (number of shared themes) * 0.5 ** (age_days / 30) (half-life 30 days),
  where age is `now` minus the row's ts. `now` is an aware datetime, injectable for tests; default is
  the current UTC time. Ties in score keep the more recent row first. Rows of another repo can never
  appear. Missing decisions file -> []. No model call, no network.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-precedents-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower-home")
os.environ["FLOW3_HOME"] = str(TMP / "flow3-home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3-home").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import precedents  # noqa: E402

H = Harness("Tower T09: precedents")

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)
FLOW3 = TMP / "flow3-home"
TOWER = TMP / "tower-home"


def check(name: str, fn: Any) -> None:
    try:
        ok = fn()
        H.test_result(name, ok is not False)
    except Exception as exc:  # noqa: BLE001
        H.test_result(name, False, "%s: %s" % (type(exc).__name__, exc))


def ts(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat()


def row(issue: int, qid: str, days_ago: float, kind: str = "design",
        themes: Optional[List[str]] = None, **extra: Any) -> Dict[str, Any]:
    """A decision row in the exact shape flow3's questions._decision_row writes."""
    base: Dict[str, Any] = {
        "ts": ts(days_ago), "flow": "%d-thing-abc" % issue, "issue": issue, "stage": "plan", "id": qid,
        "question": "Question %s?" % qid, "kind": kind, "themes": themes if themes is not None else ["auth"],
        "options": [{"id": "a", "label": "Option A"}, {"id": "b", "label": "Option B"}],
        "answer": "a", "answer_text": "Option A", "source": "human", "reason": "because",
        "verbatim": "", "overruled": False,
    }
    base.update(extra)
    return base


def write_rows(repo: str, rows: List[Dict[str, Any]], raw_extra: str = "") -> Path:
    d = FLOW3 / repo
    d.mkdir(parents=True, exist_ok=True)
    path = d / "decisions.jsonl"
    path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows) + raw_extra, encoding="utf-8")
    return path


def reset(repo: str) -> None:
    for p in ((FLOW3 / repo / "decisions.jsonl"), (TOWER / repo / "precedents-retired.json")):
        if p.exists():
            p.unlink()


def card(kind: str = "design", themes: Optional[List[str]] = None) -> Dict[str, Any]:
    return {"id": "q-new", "kind": kind, "themes": themes if themes is not None else ["auth"],
            "decision": "A new question?"}


def keys(rows: List[Dict[str, Any]]) -> List[str]:
    return [r["key"] for r in rows]


def ids(rows: List[Dict[str, Any]]) -> List[str]:
    return [r["id"] for r in rows]


def key_of(r: Dict[str, Any]) -> str:
    return "%s:%s:%s" % (r["issue"], r["id"], r["ts"])


def tree(root: Path) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for p in sorted(root.rglob("*")):
        st = p.stat()
        out[str(p.relative_to(root))] = (st.st_mtime_ns, st.st_size, p.is_dir())
    return out


# ---- acceptance -------------------------------------------------------------

def t_retired_never_suggested_but_listed() -> bool:
    reset("alpha")
    rows = [row(1, "q-keep", 5), row(2, "q-gone", 3)]
    write_rows("alpha", rows)
    gone = key_of(rows[1])
    precedents.set_retired("alpha", gone, True)
    listed = precedents.load("alpha")
    suggested = precedents.similar("alpha", card(), now=NOW)
    return ("q-gone" in ids(listed) and ids(suggested) == ["q-keep"]
            and all(r["key"] != gone for r in suggested))


def t_more_recent_ranks_first_between_equal_matches() -> bool:
    reset("alpha")
    # file order deliberately puts the older row first
    write_rows("alpha", [row(1, "q-old", 40), row(2, "q-new", 2), row(3, "q-mid", 15)])
    return ids(precedents.similar("alpha", card(), now=NOW)) == ["q-new", "q-mid", "q-old"]


def t_other_repo_never_returned() -> bool:
    reset("alpha")
    reset("beta")
    write_rows("alpha", [row(1, "q-alpha", 5, themes=["auth", "cache"])])
    write_rows("beta", [row(9, "q-beta", 1, themes=["auth", "cache"]), row(10, "q-beta2", 2, themes=["auth"])])
    c = card(themes=["auth", "cache"])
    a = ids(precedents.similar("alpha", c, now=NOW))
    b = set(ids(precedents.similar("beta", c, now=NOW)))
    write_rows("alpha", [])
    return (a == ["q-alpha"] and b == {"q-beta", "q-beta2"}
            and precedents.similar("alpha", c, now=NOW) == [] and precedents.load("alpha") == [])


# ---- scope: similar ---------------------------------------------------------

def t_same_kind_required() -> bool:
    reset("alpha")
    write_rows("alpha", [row(1, "q-design", 3, kind="design"), row(2, "q-scope", 2, kind="scope")])
    return (ids(precedents.similar("alpha", card(kind="design"), now=NOW)) == ["q-design"]
            and ids(precedents.similar("alpha", card(kind="scope"), now=NOW)) == ["q-scope"]
            and precedents.similar("alpha", card(kind="other"), now=NOW) == [])


def t_one_shared_theme_required() -> bool:
    reset("alpha")
    write_rows("alpha", [row(1, "q-share", 3, themes=["auth", "ui"]), row(2, "q-none", 1, themes=["db"]),
                         row(3, "q-empty", 1, themes=[])])
    return ids(precedents.similar("alpha", card(themes=["auth"]), now=NOW)) == ["q-share"]


def t_card_without_themes_matches_nothing() -> bool:
    reset("alpha")
    write_rows("alpha", [row(1, "q1", 3, themes=["auth"]), row(2, "q2", 3, themes=[])])
    return precedents.similar("alpha", card(themes=[]), now=NOW) == []


def t_more_shared_themes_rank_higher() -> bool:
    reset("alpha")
    # same age, so only the theme count differs; the one-theme row is written last and is no older
    write_rows("alpha", [row(1, "q-two", 10, themes=["auth", "cache"]),
                         row(2, "q-three", 10, themes=["auth", "cache", "ui"]),
                         row(3, "q-one", 10, themes=["auth"])])
    got = ids(precedents.similar("alpha", card(themes=["auth", "cache", "ui"]), now=NOW))
    return got == ["q-three", "q-two", "q-one"]


def t_risk_and_purpose_never_suggested() -> bool:
    reset("alpha")
    write_rows("alpha", [row(1, "q-risk", 3, kind="risk"), row(2, "q-purpose", 3, kind="purpose")])
    shown = ids(precedents.load("alpha"))
    return (precedents.similar("alpha", card(kind="risk"), now=NOW) == []
            and precedents.similar("alpha", card(kind="purpose"), now=NOW) == []
            and set(shown) == {"q-risk", "q-purpose"})


def t_limit_default_three_and_explicit() -> bool:
    reset("alpha")
    write_rows("alpha", [row(i, "q%d" % i, i) for i in range(1, 7)])
    default = ids(precedents.similar("alpha", card(), now=NOW))
    two = ids(precedents.similar("alpha", card(), limit=2, now=NOW))
    five = ids(precedents.similar("alpha", card(), limit=5, now=NOW))
    return default == ["q1", "q2", "q3"] and two == ["q1", "q2"] and five == ["q1", "q2", "q3", "q4", "q5"]


def t_similar_rows_have_load_shape() -> bool:
    reset("alpha")
    r = row(4, "q-x", 6, themes=["auth", "ui"])
    write_rows("alpha", [r])
    got = precedents.similar("alpha", card(), now=NOW)
    if len(got) != 1:
        return False
    g = got[0]
    return (g["key"] == key_of(r) and g["retired"] is False and g["question"] == r["question"]
            and g["answer_text"] == "Option A" and g["themes"] == ["auth", "ui"])


def t_similar_ignores_extra_card_keys_and_does_not_mutate() -> bool:
    reset("alpha")
    write_rows("alpha", [row(1, "q1", 3)])
    c = card()
    c["options"] = [{"id": "z", "label": "Z"}]
    before = json.dumps(c, sort_keys=True)
    got = precedents.similar("alpha", c, now=NOW)
    return ids(got) == ["q1"] and json.dumps(c, sort_keys=True) == before


def t_recency_decays_with_age() -> bool:
    reset("alpha")
    # one theme each: a fresh row beats a year-old row regardless of file order
    write_rows("alpha", [row(1, "q-year", 365), row(2, "q-week", 7)])
    return ids(precedents.similar("alpha", card(), now=NOW)) == ["q-week", "q-year"]


def t_now_is_injectable() -> bool:
    reset("alpha")
    write_rows("alpha", [row(1, "q1", 3)])
    later = NOW + timedelta(days=3650)
    return (ids(precedents.similar("alpha", card(), now=NOW)) == ["q1"]
            and ids(precedents.similar("alpha", card(), now=later)) == ["q1"])


def t_similar_missing_file_is_empty() -> bool:
    return precedents.similar("nodecisions", card(), now=NOW) == []


# ---- scope: load ------------------------------------------------------------

def t_load_missing_file_gives_empty_list() -> bool:
    return precedents.load("nodecisions") == []


def t_load_missing_file_creates_nothing() -> bool:
    before = tree(FLOW3)
    got = precedents.load("never-seen")
    precedents.similar("never-seen", card(), now=NOW)
    return got == [] and tree(FLOW3) == before and not (FLOW3 / "never-seen").exists()


def t_load_writes_nothing_under_flow3_home() -> bool:
    reset("alpha")
    write_rows("alpha", [row(1, "q1", 3), row(2, "q2", 4)])
    before = tree(FLOW3)
    precedents.load("alpha")
    precedents.similar("alpha", card(), now=NOW)
    return tree(FLOW3) == before


def t_retire_writes_nothing_under_flow3_home() -> bool:
    reset("alpha")
    r = row(1, "q1", 3)
    write_rows("alpha", [r])
    before = tree(FLOW3)
    precedents.set_retired("alpha", key_of(r), True)
    precedents.set_retired("alpha", key_of(r), False)
    return tree(FLOW3) == before


def t_load_key_format() -> bool:
    reset("alpha")
    r = row(12, "q-auth", 3)
    write_rows("alpha", [r])
    got = precedents.load("alpha")
    return len(got) == 1 and got[0]["key"] == "12:q-auth:%s" % r["ts"]


def t_load_keys_unique_and_stable() -> bool:
    reset("alpha")
    a = row(1, "q1", 3)
    b = row(1, "q1", 9)          # same issue and id, later asked again: different ts
    c = row(2, "q1", 3)          # same id and ts, different issue
    d = row(1, "q2", 3)
    write_rows("alpha", [a, b, c, d])
    first = keys(precedents.load("alpha"))
    write_rows("alpha", [a, b, c, d, row(5, "q9", 1)])
    second = keys(precedents.load("alpha"))
    return (len(set(first)) == 4 and set(first) <= set(second)
            and set(first) == {key_of(a), key_of(b), key_of(c), key_of(d)})


def t_load_keeps_row_fields() -> bool:
    reset("alpha")
    r = row(7, "q7", 3, themes=["auth", "ui"], answer="b", answer_text="Option B", reason="why")
    write_rows("alpha", [r])
    g = precedents.load("alpha")[0]
    return all(g[k] == v for k, v in r.items())


def t_load_most_recent_first() -> bool:
    reset("alpha")
    write_rows("alpha", [row(1, "q-old", 30), row(2, "q-new", 1), row(3, "q-mid", 10)])
    return ids(precedents.load("alpha")) == ["q-new", "q-mid", "q-old"]


def t_load_retired_flag() -> bool:
    reset("alpha")
    rows = [row(1, "q1", 3), row(2, "q2", 4)]
    write_rows("alpha", rows)
    precedents.set_retired("alpha", key_of(rows[0]), True)
    by_id = {r["id"]: r["retired"] for r in precedents.load("alpha")}
    return by_id == {"q1": True, "q2": False}


def t_load_skips_bad_lines() -> bool:
    reset("alpha")
    write_rows("alpha", [row(1, "q1", 3)], raw_extra="not json\n\n{\"half\":\n" + json.dumps(row(2, "q2", 2)) + "\n")
    return set(ids(precedents.load("alpha"))) == {"q1", "q2"}


def t_load_only_that_repo() -> bool:
    reset("alpha")
    reset("beta")
    write_rows("alpha", [row(1, "q-a", 3)])
    write_rows("beta", [row(1, "q-b", 3)])
    return ids(precedents.load("alpha")) == ["q-a"] and ids(precedents.load("beta")) == ["q-b"]


def t_load_bad_repo_name_raises() -> bool:
    for bad in ("", "..", "a/b"):
        try:
            precedents.load(bad)
        except ValueError:
            continue
        return False
    return True


# ---- scope: retire overlay --------------------------------------------------

def t_retire_overlay_file_location_and_format() -> bool:
    reset("alpha")
    r = row(1, "q1", 3)
    write_rows("alpha", [r])
    precedents.set_retired("alpha", key_of(r), True)
    precedents.set_retired("alpha", key_of(r), True)
    path = TOWER / "alpha" / "precedents-retired.json"
    return path.exists() and json.loads(path.read_text(encoding="utf-8")) == [key_of(r)]


def t_restore_makes_suggestible_again() -> bool:
    reset("alpha")
    rows = [row(1, "q1", 3), row(2, "q2", 4)]
    write_rows("alpha", rows)
    precedents.set_retired("alpha", key_of(rows[0]), True)
    hidden = ids(precedents.similar("alpha", card(), now=NOW))
    precedents.set_retired("alpha", key_of(rows[0]), False)
    back = ids(precedents.similar("alpha", card(), now=NOW))
    flags = {r["id"]: r["retired"] for r in precedents.load("alpha")}
    return hidden == ["q2"] and back == ["q1", "q2"] and flags == {"q1": False, "q2": False}


def t_restore_unretired_is_noop() -> bool:
    reset("alpha")
    r = row(1, "q1", 3)
    write_rows("alpha", [r])
    precedents.set_retired("alpha", key_of(r), False)
    return ids(precedents.similar("alpha", card(), now=NOW)) == ["q1"]


def t_retire_persists_across_calls_and_keeps_others() -> bool:
    reset("alpha")
    rows = [row(1, "q1", 3), row(2, "q2", 4), row(3, "q3", 5)]
    write_rows("alpha", rows)
    precedents.set_retired("alpha", key_of(rows[0]), True)
    precedents.set_retired("alpha", key_of(rows[1]), True)
    precedents.set_retired("alpha", key_of(rows[0]), False)
    return ids(precedents.similar("alpha", card(), now=NOW)) == ["q1", "q3"]


def t_retire_is_per_repo() -> bool:
    reset("alpha")
    reset("beta")
    ra = row(1, "q1", 3)
    rb = row(1, "q1", 3)       # identical row, so the identical key, in the other repo
    write_rows("alpha", [ra])
    write_rows("beta", [rb])
    precedents.set_retired("alpha", key_of(ra), True)
    return (precedents.similar("alpha", card(), now=NOW) == []
            and ids(precedents.similar("beta", card(), now=NOW)) == ["q1"]
            and precedents.load("beta")[0]["retired"] is False)


def t_retired_key_for_missing_row_is_harmless() -> bool:
    reset("alpha")
    write_rows("alpha", [row(1, "q1", 3)])
    precedents.set_retired("alpha", "99:q-ghost:2020-01-01T00:00:00+00:00", True)
    return ids(precedents.similar("alpha", card(), now=NOW)) == ["q1"]


TESTS = [
    ("A retired decision is never suggested but is still listed", t_retired_never_suggested_but_listed),
    ("Between two equal matches the more recent ranks first", t_more_recent_ranks_first_between_equal_matches),
    ("similar() for 'alpha' returns nothing from 'beta' even with identical themes", t_other_repo_never_returned),
    ("similar() requires the same kind", t_same_kind_required),
    ("similar() requires at least one shared theme", t_one_shared_theme_required),
    ("similar() with a card without themes matches nothing", t_card_without_themes_matches_nothing),
    ("More shared themes rank higher", t_more_shared_themes_rank_higher),
    ("Kind risk or purpose is never suggested but still listed by load", t_risk_and_purpose_never_suggested),
    ("similar() limit defaults to 3 and honours an explicit limit", t_limit_default_three_and_explicit),
    ("similar() rows have the load() shape with key and retired False", t_similar_rows_have_load_shape),
    ("similar() ignores extra card keys and does not mutate the card", t_similar_ignores_extra_card_keys_and_does_not_mutate),
    ("Recency decays with age", t_recency_decays_with_age),
    ("similar() accepts an injected now", t_now_is_injectable),
    ("similar() with no decisions file is []", t_similar_missing_file_is_empty),
    ("load() with no decisions file is []", t_load_missing_file_gives_empty_list),
    ("load() and similar() on a missing repo create nothing under FLOW3_HOME", t_load_missing_file_creates_nothing),
    ("load() and similar() write nothing under FLOW3_HOME", t_load_writes_nothing_under_flow3_home),
    ("set_retired writes nothing under FLOW3_HOME", t_retire_writes_nothing_under_flow3_home),
    ("load() key is issue:id:ts", t_load_key_format),
    ("load() keys are unique and stable when rows are added", t_load_keys_unique_and_stable),
    ("load() keeps every row field", t_load_keeps_row_fields),
    ("load() lists the most recent first", t_load_most_recent_first),
    ("load() marks retired rows", t_load_retired_flag),
    ("load() skips blank and unparseable lines", t_load_skips_bad_lines),
    ("load() returns only that repo's rows", t_load_only_that_repo),
    ("load() rejects bad repo names", t_load_bad_repo_name_raises),
    ("The retire overlay is a JSON key list in TOWER_HOME/<repo>/precedents-retired.json", t_retire_overlay_file_location_and_format),
    ("Restoring a retired decision makes it suggestible again", t_restore_makes_suggestible_again),
    ("Restoring a decision that is not retired is a no-op", t_restore_unretired_is_noop),
    ("Retiring and restoring several decisions keeps the others intact", t_retire_persists_across_calls_and_keeps_others),
    ("The retire overlay is per repo", t_retire_is_per_repo),
    ("Retiring a key with no row is harmless", t_retired_key_for_missing_row_is_harmless),
]

for _name, _fn in TESTS:
    check(_name, _fn)

H.summarize_and_exit()
