#!/usr/bin/env python3
"""precedents.set_retired never writes over a bad precedents-retired.json; listing still works."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-unreadable-precedents-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower-home")
os.environ["FLOW3_HOME"] = str(TMP / "flow3-home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import precedents, store  # noqa: E402

H = Harness("Tower: unreadable precedents-retired.json")

ROW = {"ts": "2026-12-01T10:00:00+00:00", "issue": 1, "id": "q1", "kind": "design",
       "themes": ["auth"], "answer": "a"}
KEY = "1:q1:2026-12-01T10:00:00+00:00"


def check(name: str, fn: Any) -> None:
    try:
        fn()
        H.test_result(name, True)
    except Exception as exc:  # noqa: BLE001
        H.test_result(name, False, "%s: %s" % (type(exc).__name__, exc))


def setup(repo: str) -> Path:
    """Give `repo` one decision row; return the path of its retire overlay."""
    decisions = TMP / "flow3-home" / repo / "decisions.jsonl"
    decisions.parent.mkdir(parents=True)
    decisions.write_text(json.dumps(ROW) + "\n", encoding="utf-8")
    overlay = TMP / "tower-home" / repo / "precedents-retired.json"
    overlay.parent.mkdir(parents=True)
    return overlay


BAD = (  # (label, file bytes, file mode)
    ("malformed JSON", b'["a", ', 0o644),
    ("a non-list", b'{"a": 1}', 0o644),
    ("a mode-000 file", json.dumps([KEY]).encode("utf-8"), 0o000),
)


def check_bad(repo: str, data: bytes, mode: int, retired: bool) -> None:
    path = setup(repo)
    path.write_bytes(data)
    path.chmod(mode)
    try:
        try:
            precedents.set_retired(repo, KEY, retired)
        except store.UnreadableJson as exc:
            assert exc.path == path, exc.path
            assert "precedents-retired.json" in str(exc), str(exc)
        else:
            raise AssertionError("set_retired did not raise")
        listed = [r["key"] for r in precedents.load(repo)]
        assert listed == [KEY], listed
    finally:
        path.chmod(0o644)
    assert path.read_bytes() == data, "the bad file was changed"


def t_missing_file_accepts_a_retire() -> None:
    path = setup("fresh")
    precedents.set_retired("fresh", KEY, True)
    assert json.loads(path.read_text(encoding="utf-8")) == [KEY]


_n = 0
for _label, _data, _mode in BAD:
    if _mode == 0 and hasattr(os, "geteuid") and os.geteuid() == 0:
        continue  # root reads a mode-000 file anyway
    for _action, _retired in (("Retire", True), ("Restore", False)):
        _n += 1
        check("%s over %s raises and leaves the bytes unchanged" % (_action, _label),
              lambda r="bad-%d" % _n, d=_data, m=_mode, v=_retired: check_bad(r, d, m, v))
check("A missing overlay file accepts a retire", t_missing_file_accepts_a_retire)

H.summarize_and_exit()
