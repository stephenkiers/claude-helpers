#!/usr/bin/env python3
"""Tower T11: precedents rows carry recommended, principle_pick and took_recommendation."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-precedents-extra-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower-home")
os.environ["FLOW3_HOME"] = str(TMP / "flow3-home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()
(TMP / "flow3-home" / "alpha").mkdir(parents=True)

from _test_harness import Harness  # noqa: E402

from scripts.tower import precedents  # noqa: E402

H = Harness("Tower T11: precedents recommendation")


def base(qid: str, **extra: object) -> dict:  # type: ignore[type-arg]
    row = {"ts": "2026-12-01T10:00:00+00:00", "issue": 1, "id": qid, "kind": "design", "themes": ["a"],
           "answer": "a", "answer_text": "A", "source": "human"}
    row.update(extra)
    return row


rows = [
    base("took", recommended="a", principle_pick="b"),
    base("differs", recommended="b"),
    base("none", recommended=None, principle_pick=None),
    base("old"),
    base("empty", recommended=""),
]
(TMP / "flow3-home" / "alpha" / "decisions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
by_id = {r["id"]: r for r in precedents.load("alpha")}

H.test_result("took the recommendation", by_id["took"]["took_recommendation"] is True
              and by_id["took"]["recommended"] == "a" and by_id["took"]["principle_pick"] == "b")
H.test_result("answer differs from the recommendation", by_id["differs"]["took_recommendation"] is False
              and by_id["differs"]["principle_pick"] is None)
H.test_result("no recommendation gives None",
              all(by_id[i]["took_recommendation"] is None and by_id[i]["recommended"] is None
                  for i in ("none", "old", "empty")))
H.summarize_and_exit()
