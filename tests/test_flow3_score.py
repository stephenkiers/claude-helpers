#!/usr/bin/env python3
"""The Needs You score (#1130): parts, rounding, timestamps, ordering, and Tower's hidden-repo reader."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import math
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402

from datetime import datetime, timedelta, timezone  # noqa: E402

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import score, tower_view  # noqa: E402

h = Harness("flow3 score (#1130)")
NOW = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)


def q(arrived=None, answered=None, priority=30, kind="question", now=NOW, broken=False):
    return score.score(priority, kind, arrived, answered, now, broken_merge=broken)


# 1-3: age
p = q(arrived=NOW)
h.test_result("1: an arrival of now has age 0 and score 30", p.age == 0 and p.total == 30, repr(p))
for label, delta, want in [("1 hour", timedelta(hours=1), 0), ("6 hours", timedelta(hours=6), 1),
                           ("12 hours", timedelta(hours=12), 2), ("1 day", timedelta(days=1), 5),
                           ("2 days", timedelta(days=2), 15), ("3 days", timedelta(days=3), 35),
                           ("4 days", timedelta(days=4), 75)]:
    got = q(arrived=NOW - delta).age
    h.test_result(f"2: age at {label} is {want}", got == want, f"got {got}")
h.test_result("3: an arrival in the future gives age 0", q(arrived=NOW + timedelta(hours=1)).age == 0)
none = q()
h.test_result("3: no arrival gives age 0 and quick return 0", none.age == 0 and none.quick_return == 0, repr(none))

# 4: huge age is guarded
old = q(arrived=NOW - timedelta(days=5000))
h.test_result("4: an arrival 5000 days ago gives a finite int equal to the capped formula",
              isinstance(old.age, int) and old.age == score.round_half_up(5 * (2.0 ** 1000 - 1))
              and math.isfinite(float(old.age)))
h.test_result("4: the parts of a 5000-day-old card serialise without Infinity",
              "Infinity" not in json.dumps(old.as_dict()))

# 5: quick return
ARR = NOW - timedelta(hours=1)
for t, want in [(0, 30), (0.5, 30), (1, 30), (1.5, 25), (2, 21), (5, 9), (9.99, 0), (10, 0), (60, 0), (-3, 0)]:
    got = q(arrived=ARR, answered=ARR - timedelta(minutes=t)).quick_return
    h.test_result(f"5: quick return with the answer {t} min before arrival is {want}", got == want, f"got {got}")
h.test_result("5: no answer gives quick return 0", q(arrived=ARR).quick_return == 0)

# 6: quick return does not decay
a = q(arrived=ARR, answered=ARR - timedelta(minutes=2), now=ARR).quick_return
b = q(arrived=ARR, answered=ARR - timedelta(minutes=2), now=ARR + timedelta(days=3)).quick_return
h.test_result("6: quick return is fixed at arrival (21 now and 3 days later)", a == 21 and b == 21, f"{a} {b}")

# 7: kind
h.test_result("7: merge_gate gives kind 10, question and stop 0, an unknown kind 0",
              [q(arrived=NOW, kind=k).kind for k in ("merge_gate", "question", "stop", "nonsense")] == [10, 0, 0, 0])

# 8: broken merge
for args in [("stop", "merge", "merge-contended"), ("stop", "merge", "merge"), ("stop", "merge", "check"),
             ("stop", "merge_gate", "conflict"), ("stop", "merge", "driver-died")]:
    h.test_result(f"8: is_broken_merge{args} is True", score.is_broken_merge(*args) is True)
for args in [("stop", "merge_gate", "human"), ("stop", "merge_gate", "driver-died"), ("stop", "merge", "limit"),
             ("stop", "merge", "answered"), ("stop", "merge", "base-red"),
             ("stop", "implement", "merge"), ("merge_gate", "merge", "merge")]:
    h.test_result(f"8: is_broken_merge{args} is False", score.is_broken_merge(*args) is False)
br = q(arrived=NOW, kind="stop", broken=True)
h.test_result("8: a broken merge gives 100 and adds 100 to the score",
              br.broken_merge == 100 and br.total == q(arrived=NOW, kind="stop").total + 100, repr(br))

# 9: sum of rounded parts
ex = q(arrived=NOW - timedelta(days=2), answered=NOW - timedelta(days=2, minutes=2), kind="merge_gate")
h.test_result("9: the worked example has the stated parts and score 76",
              ex.as_dict() == {"priority": 30, "age": 15, "quick_return": 21, "kind": 10, "broken_merge": 0}
              and ex.total == 76, repr(ex))
h.test_result("9: every part is an int and the score is their sum",
              all(type(v) is int for v in ex.as_dict().values()) and ex.total == sum(ex.as_dict().values()))

# 10: rounding
h.test_result("10: round_half_up rounds halves up",
              (score.round_half_up(0.5), score.round_half_up(2.5), score.round_half_up(2.4999)) == (1, 3, 2))

# 11: parse_moment
h.test_result("11: Z and +00:00 parse to the same moment",
              score.parse_moment("2026-12-14T10:00:00Z") == score.parse_moment("2026-12-14T10:00:00+00:00")
              and score.parse_moment("2026-12-14T10:00:00Z") is not None)
h.test_result("11: a naive string is UTC",
              score.parse_moment("2026-12-14T10:00:00") == datetime(2026, 12, 14, 10, tzinfo=timezone.utc))
h.test_result("11: empty, garbage and None parse to None",
              [score.parse_moment(v) for v in ("", "garbage", None)] == [None, None, None])

# 12: priority 100 is not pinned
old30 = q(arrived=NOW - timedelta(days=4))
new100 = q(arrived=NOW, priority=100)
h.test_result("12: a priority-30 question 4 days old (105) sorts above a fresh priority-100 one (100)",
              old30.total == 105 and new100.total == 100
              and score.order_key(old30.total, "question", 1, 0) < score.order_key(new100.total, "question", 1, 0))

# 13: tie-breakers
keys = sorted([("stop", score.order_key(50, "stop", 1, 10)), ("question", score.order_key(50, "question", 1, 10)),
               ("merge_gate", score.order_key(50, "merge_gate", 1, 10))], key=lambda kv: kv[1])
h.test_result("13: at an equal score, merge_gate before question before stop",
              [k for k, _ in keys] == ["merge_gate", "question", "stop"])
h.test_result("13: at an equal score and kind, fewer open cards first",
              score.order_key(50, "question", 1, 10) < score.order_key(50, "question", 2, 999))
h.test_result("13: then the longer wait first",
              score.order_key(50, "question", 1, 500) < score.order_key(50, "question", 1, 10))

# 29: tower_view.hidden_repos and tower_home parity
TMP = Path(temp_dir(prefix="flow3-score-")).resolve()
cases = {"missing": None, "invalid": "{not json", "list": "[]", "repos-not-dict": '{"repos": []}'}
for name, body in cases.items():
    home = TMP / name
    home.mkdir()
    if body is not None:
        (home / "view.json").write_text(body)
    try:
        got = tower_view.hidden_repos(home)
        ok = got == frozenset()
    except Exception as exc:  # noqa: BLE001
        ok, got = False, exc
    h.test_result(f"29: hidden_repos is empty and raises nothing for {name} view.json", ok, repr(got))
mixed = TMP / "mixed"
mixed.mkdir()
(mixed / "view.json").write_text(json.dumps({"repos": {
    "a": {"shown": False}, "b": {"shown": 0}, "c": {"shown": None}, "d": {}, "e": {"shown": True}, "f": "x"}}))
h.test_result("29: only repos whose shown is exactly False are hidden",
              tower_view.hidden_repos(mixed) == frozenset({"a"}), repr(tower_view.hidden_repos(mixed)))
os.environ["TOWER_HOME"] = str(mixed)
h.test_result("29: hidden_repos reads TOWER_HOME by default", tower_view.hidden_repos() == frozenset({"a"}))

from scripts.tower import paths  # noqa: E402

h.test_result("29: Tower's tower_home equals flow3's with TOWER_HOME set",
              paths.tower_home() == tower_view.tower_home() == mixed)
del os.environ["TOWER_HOME"]
h.test_result("29: Tower's tower_home equals flow3's without TOWER_HOME",
              paths.tower_home() == tower_view.tower_home())

h.summarize_and_exit()
