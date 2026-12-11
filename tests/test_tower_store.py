#!/usr/bin/env python3
"""Tower T01: paths and the atomic store (TOWER_HOME is always a temporary directory).

Assumed interface (the implementer must conform; this file is fixed):

Module locations
  scripts/tower/paths.py:  tower_home, repo_dir
  scripts/tower/store.py:  atomic_write_json, read_json, append_jsonl, read_jsonl
  scripts/tower/__init__.py exists (package skeleton).

paths.py
  tower_home() -> pathlib.Path
      $TOWER_HOME if set and non-empty, else Path.home() / ".claude" / "tower". Read from the
      environment on every call (not cached at import). Does not create the directory.
  repo_dir(repo: str) -> pathlib.Path
      Returns tower_home() / repo. Does not create the directory. Raises ValueError for: empty
      string, any name containing '/' or a backslash or a NUL, '.', '..', any dots-only name,
      or a name starting with '-'. Ordinary names such as 'alpha', 'my-repo', 'repo_2', 'a.b'
      are accepted.

store.py
  atomic_write_json(path: str | os.PathLike, data: Any) -> None
      Creates missing parent directories. Writes JSON to a temp file in the SAME directory, then
      os.replace(temp, path) (looked up as the attribute `replace` on the `os` module at call
      time, so patching os.replace works). The data round-trips through json. If the write or
      the replace raises, the exception propagates, the old file is untouched, and no temp
      file is left behind in the directory.
  read_json(path, default=None) -> Any
      Parsed JSON of the file, or `default` when the file does not exist.
  append_jsonl(path, row: Any) -> None
      Creates missing parent directories. Appends exactly one line (json.dumps(row) + "\\n")
      under an flock, so concurrent processes never interleave or lose rows.
  read_jsonl(path) -> tuple[list[Any], list[int]]
      Returns (rows, bad_line_numbers). Blank lines are skipped silently (not reported). A line
      that is not valid JSON is skipped and its 1-based line number is put in bad_line_numbers.
      A missing file gives ([], []).
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-store-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower-home")
os.environ["FLOW3_HOME"] = str(TMP / "flow3-home")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import paths, store  # noqa: E402

H = Harness("Tower T01: paths and atomic store")


def check(name: str, fn: Any) -> None:
    try:
        ok = fn()
        H.test_result(name, ok is not False)
    except Exception as exc:  # noqa: BLE001
        H.test_result(name, False, "%s: %s" % (type(exc).__name__, exc))


def raises_value_error(repo: str) -> bool:
    try:
        paths.repo_dir(repo)
    except ValueError:
        return True
    return False


def fresh(name: str) -> Path:
    d = TMP / name
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---- acceptance: repo names -------------------------------------------------

def t_slash_rejected() -> bool:
    return all(raises_value_error(r) for r in ("a/b", "/abs", "alpha/", "../beta", "a/../b"))


def t_dotdot_rejected() -> bool:
    return all(raises_value_error(r) for r in ("..", "a..", "..a/x")) or False


def t_dotdot_exact_rejected() -> bool:
    return raises_value_error("..")


# ---- scope: repo_dir --------------------------------------------------------

def t_repo_dir_rejects_other_bad_names() -> bool:
    bad = ["", ".", "...", "-rf", "-", "--x", "a\\b", "a\x00b"]
    return all(raises_value_error(r) for r in bad)


def t_repo_dir_accepts_normal_names() -> bool:
    for r in ("alpha", "my-repo", "repo_2", "a.b", "Beta"):
        if paths.repo_dir(r) != paths.tower_home() / r:
            return False
    return True


def t_repo_dir_does_not_create() -> bool:
    p = paths.repo_dir("never-created")
    return not p.exists()


def t_repo_dir_stays_inside_home() -> bool:
    return paths.repo_dir("alpha").parent == paths.tower_home()


# ---- scope: tower_home ------------------------------------------------------

def t_tower_home_from_env() -> bool:
    return paths.tower_home() == Path(os.environ["TOWER_HOME"])


def t_tower_home_env_read_each_call() -> bool:
    old = os.environ["TOWER_HOME"]
    try:
        os.environ["TOWER_HOME"] = str(TMP / "other-home")
        return paths.tower_home() == TMP / "other-home"
    finally:
        os.environ["TOWER_HOME"] = old


def t_tower_home_default() -> bool:
    old = os.environ.pop("TOWER_HOME")
    try:
        return paths.tower_home() == Path.home() / ".claude" / "tower"
    finally:
        os.environ["TOWER_HOME"] = old


def t_tower_home_default_under_tmp_home() -> bool:
    old = os.environ.pop("TOWER_HOME")
    try:
        return str(paths.tower_home()).startswith(str(TMP / "userhome"))
    finally:
        os.environ["TOWER_HOME"] = old


# ---- acceptance: crash between temp write and rename -------------------------

def t_crash_before_rename_keeps_old_file() -> bool:
    d = fresh("crash")
    target = d / "tickets.json"
    store.atomic_write_json(target, {"v": 1})
    raised = False
    with mock.patch("os.replace", side_effect=OSError("simulated crash")):
        try:
            store.atomic_write_json(target, {"v": 2, "big": "x" * 1000})
        except OSError:
            raised = True
    return raised and json.loads(target.read_text()) == {"v": 1}


def t_crash_before_rename_leaves_no_temp_files() -> bool:
    d = fresh("crash-temp")
    target = d / "tickets.json"
    store.atomic_write_json(target, {"v": 1})
    with mock.patch("os.replace", side_effect=OSError("simulated crash")):
        try:
            store.atomic_write_json(target, {"v": 2})
        except OSError:
            pass
    return sorted(p.name for p in d.iterdir()) == ["tickets.json"]


def t_crash_on_first_write_creates_no_target() -> bool:
    d = fresh("crash-first")
    target = d / "new.json"
    with mock.patch("os.replace", side_effect=OSError("simulated crash")):
        try:
            store.atomic_write_json(target, {"v": 1})
        except OSError:
            pass
    return not target.exists()


def t_unserialisable_data_keeps_old_file() -> bool:
    d = fresh("unserialisable")
    target = d / "x.json"
    store.atomic_write_json(target, {"v": 1})
    try:
        store.atomic_write_json(target, {"v": object()})
    except (TypeError, ValueError):
        pass
    return json.loads(target.read_text()) == {"v": 1} and [p.name for p in d.iterdir()] == ["x.json"]


# ---- scope: atomic_write_json / read_json ------------------------------------

def t_write_then_read_roundtrip() -> bool:
    target = fresh("rt") / "a.json"
    data = {"a": [1, 2, {"b": None}], "s": "quote \" backslash \\ $ \n unicode é"}
    store.atomic_write_json(target, data)
    return store.read_json(target) == data


def t_write_overwrites() -> bool:
    target = fresh("ow") / "a.json"
    store.atomic_write_json(target, {"v": 1})
    store.atomic_write_json(target, {"v": 2})
    return store.read_json(target) == {"v": 2}


def t_write_creates_parent_dirs() -> bool:
    target = TMP / "deep" / "er" / "still" / "a.json"
    store.atomic_write_json(target, [1])
    return target.is_file() and store.read_json(target) == [1]


def t_write_leaves_only_target() -> bool:
    d = fresh("only")
    store.atomic_write_json(d / "a.json", {"v": 1})
    return [p.name for p in d.iterdir()] == ["a.json"]


def t_write_accepts_str_path() -> bool:
    target = fresh("strpath") / "a.json"
    store.atomic_write_json(str(target), {"v": 1})
    return store.read_json(str(target)) == {"v": 1}


def t_read_json_missing_returns_default() -> bool:
    missing = fresh("rj") / "nope.json"
    return (store.read_json(missing) is None
            and store.read_json(missing, default={"x": 1}) == {"x": 1}
            and store.read_json(missing, []) == [])


def t_read_json_existing_ignores_default() -> bool:
    target = fresh("rj2") / "a.json"
    store.atomic_write_json(target, {"v": 1})
    return store.read_json(target, default="nope") == {"v": 1}


def t_read_json_corrupt_returns_default() -> bool:
    d = fresh("rj3")
    bad, binary = d / "bad.json", d / "bin.json"
    bad.write_text("{not json")
    binary.write_bytes(b"\xff\xfe\x00garbage")
    return (store.read_json(bad, {"d": 1}) == {"d": 1} and store.read_json(binary) is None
            and bad.read_text() == "{not json")


# ---- scope: append_jsonl / read_jsonl ----------------------------------------

def t_append_and_read_in_order() -> bool:
    target = fresh("jl") / "events.jsonl"
    rows = [{"i": i, "s": "line\nbreak \"q\""} for i in range(5)]
    for r in rows:
        store.append_jsonl(target, r)
    got, bad = store.read_jsonl(target)
    return got == rows and bad == []


def t_append_writes_one_line_per_row() -> bool:
    target = fresh("jl-lines") / "events.jsonl"
    store.append_jsonl(target, {"s": "a\nb"})
    store.append_jsonl(target, {"s": "c"})
    text = target.read_text()
    return text.endswith("\n") and len(text.splitlines()) == 2


def t_append_creates_parent_dirs() -> bool:
    target = TMP / "jl-deep" / "x" / "events.jsonl"
    store.append_jsonl(target, {"i": 1})
    return store.read_jsonl(target) == ([{"i": 1}], [])


def t_read_jsonl_missing_file() -> bool:
    return store.read_jsonl(fresh("jl-miss") / "none.jsonl") == ([], [])


def t_read_jsonl_skips_and_reports_bad_lines() -> bool:
    target = fresh("jl-bad") / "events.jsonl"
    target.write_text('{"i": 1}\nnot json\n{"i": 2}\n{"torn": \n\n{"i": 3}\n')
    rows, bad = store.read_jsonl(target)
    return rows == [{"i": 1}, {"i": 2}, {"i": 3}] and bad == [2, 4]


def t_read_jsonl_blank_lines_are_not_bad() -> bool:
    target = fresh("jl-blank") / "events.jsonl"
    target.write_text('\n{"i": 1}\n\n   \n{"i": 2}\n')
    rows, bad = store.read_jsonl(target)
    return rows == [{"i": 1}, {"i": 2}] and bad == []


def t_read_jsonl_torn_last_line_without_newline() -> bool:
    target = fresh("jl-torn") / "events.jsonl"
    target.write_text('{"i": 1}\n{"i": 2')
    rows, bad = store.read_jsonl(target)
    return rows == [{"i": 1}] and bad == [2]


# ---- acceptance: two processes, 200 rows each --------------------------------

CHILD = (
    "import sys\n"
    "from scripts.tower import store\n"
    "who, path = sys.argv[1], sys.argv[2]\n"
    "pad = 'x' * 300\n"
    "for i in range(200):\n"
    "    store.append_jsonl(path, {'who': who, 'i': i, 'pad': pad})\n"
)


def t_two_processes_append_200_each_lose_none() -> bool:
    target = fresh("concurrent") / "events.jsonl"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    procs = [
        subprocess.Popen([sys.executable, "-c", CHILD, who, str(target)], cwd=str(ROOT), env=env,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        for who in ("p1", "p2")
    ]
    errs = []
    for p in procs:
        _, err = p.communicate(timeout=60)
        if p.returncode != 0:
            errs.append(err)
    if errs:
        raise AssertionError("child failed: " + errs[0][-500:])
    rows, bad = store.read_jsonl(target)
    if bad or len(rows) != 400:
        raise AssertionError("rows=%d bad=%r" % (len(rows), bad))
    for who in ("p1", "p2"):
        mine = [r["i"] for r in rows if r["who"] == who]
        if mine != list(range(200)):  # none lost, none duplicated, each process's order kept
            raise AssertionError("%s rows wrong: %d" % (who, len(mine)))
    return True


TESTS = [
    ("A repo name containing '/' raises ValueError", t_slash_rejected),
    ("A repo name of '..' raises ValueError", t_dotdot_exact_rejected),
    ("A repo name containing '..' raises ValueError", t_dotdot_rejected),
    ("repo_dir rejects empty, dots-only, leading-dash, backslash and NUL names", t_repo_dir_rejects_other_bad_names),
    ("repo_dir accepts ordinary names under tower_home", t_repo_dir_accepts_normal_names),
    ("repo_dir does not create the directory", t_repo_dir_does_not_create),
    ("repo_dir result is a direct child of tower_home", t_repo_dir_stays_inside_home),
    ("tower_home reads TOWER_HOME", t_tower_home_from_env),
    ("tower_home reads the environment on each call", t_tower_home_env_read_each_call),
    ("tower_home defaults to ~/.claude/tower", t_tower_home_default),
    ("tower_home default follows HOME", t_tower_home_default_under_tmp_home),
    ("A crash between temp write and rename leaves the old file intact", t_crash_before_rename_keeps_old_file),
    ("A crash between temp write and rename leaves no temp file behind", t_crash_before_rename_leaves_no_temp_files),
    ("A crash on the first write leaves no target file", t_crash_on_first_write_creates_no_target),
    ("Unserialisable data keeps the old file and leaves no temp file", t_unserialisable_data_keeps_old_file),
    ("atomic_write_json then read_json round-trips", t_write_then_read_roundtrip),
    ("atomic_write_json overwrites an existing file", t_write_overwrites),
    ("atomic_write_json creates parent directories", t_write_creates_parent_dirs),
    ("atomic_write_json leaves only the target file", t_write_leaves_only_target),
    ("atomic_write_json accepts a str path", t_write_accepts_str_path),
    ("read_json returns the default for a missing file", t_read_json_missing_returns_default),
    ("read_json ignores the default for an existing file", t_read_json_existing_ignores_default),
    ("read_json gives the default for corrupt JSON or bad UTF-8 and leaves the file", t_read_json_corrupt_returns_default),
    ("append_jsonl rows come back from read_jsonl in order", t_append_and_read_in_order),
    ("append_jsonl writes exactly one line per row", t_append_writes_one_line_per_row),
    ("append_jsonl creates parent directories", t_append_creates_parent_dirs),
    ("read_jsonl of a missing file is empty with no bad lines", t_read_jsonl_missing_file),
    ("read_jsonl skips bad lines and reports their line numbers", t_read_jsonl_skips_and_reports_bad_lines),
    ("read_jsonl does not report blank lines as bad", t_read_jsonl_blank_lines_are_not_bad),
    ("read_jsonl reports a torn last line without a newline", t_read_jsonl_torn_last_line_without_newline),
    ("Two processes appending 200 rows each to one jsonl lose none", t_two_processes_append_200_each_lose_none),
]

for _name, _fn in TESTS:
    check(_name, _fn)

H.summarize_and_exit()
