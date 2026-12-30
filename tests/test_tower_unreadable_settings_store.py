#!/usr/bin/env python3
"""store.read_json_strict: only a missing file gives the default; a bad one raises UnreadableJson."""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-unreadable-")).resolve()

from _test_harness import Harness  # noqa: E402

from scripts.tower import store  # noqa: E402

H = Harness("Tower: strict JSON reads")


def check(name: str, fn: Any) -> None:
    try:
        fn()
        H.test_result(name, True)
    except Exception as exc:  # noqa: BLE001
        H.test_result(name, False, "%s: %s" % (type(exc).__name__, exc))


def t_missing_file_gives_default() -> None:
    default = {"fallback": True}
    got = store.read_json_strict(TMP / "missing.json", default, dict)
    assert got == default, got


def t_valid_file_gives_value() -> None:
    for name, text, kind, want in (
        ("object.json", '{"a": 1}', dict, {"a": 1}),
        ("empty-object.json", "{}", dict, {}),
        ("list.json", "[1, 2]", list, [1, 2]),
    ):
        path = TMP / name
        path.write_text(text, encoding="utf-8")
        got = store.read_json_strict(path, "default", kind)
        assert got == want, "%s: %r" % (name, got)


BAD = (  # (label, file bytes, or None for a directory; expected kind)
    ("truncated JSON", b'{"a": ', dict),
    ("an empty file", b"", dict),
    ("invalid UTF-8", b'{"a": "\xff\xfe"}', dict),
    ("null", b"null", dict),
    ("a list where an object is expected", b"[]", dict),
    ("an object where a list is expected", b"{}", list),
    ("a directory", None, dict),
)


def check_bad(index: int, data: Any, kind: type) -> None:
    folder = TMP / ("bad-%d" % index)
    folder.mkdir()
    path = folder / "view.json"
    if data is None:
        path.mkdir()
    else:
        path.write_bytes(data)
    try:
        got = store.read_json_strict(path, {}, kind)
    except store.UnreadableJson as exc:
        want = ("view.json cannot be read or is not valid. "
                "Repair it or move it aside, then try again: %s" % path)
        assert str(exc) == want, str(exc)
        assert exc.path == path, exc.path
        assert "delet" not in str(exc).replace(str(path), "").lower(), str(exc)
    else:
        raise AssertionError("no UnreadableJson; got %r" % (got,))
    if data is not None:
        assert path.read_bytes() == data, "the bad file was changed"


check("A missing file gives the default", t_missing_file_gives_default)
check("A valid file gives its value", t_valid_file_gives_value)
for _i, (_label, _data, _kind) in enumerate(BAD):
    check("Raises UnreadableJson for %s" % _label,
          lambda i=_i, d=_data, k=_kind: check_bad(i, d, k))

H.summarize_and_exit()
