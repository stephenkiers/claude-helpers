#!/usr/bin/env python3
"""The saved quick filters file (#1508): the reader in scripts/flow3/tower_view.py and the writer in
scripts/tower/views.py. Every home is a temporary directory."""

import _test_harness  # noqa: F401  (isolates direct runs)
import copy
import errno
import json
import re
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
from _test_harness import Harness  # noqa: E402

from scripts.flow3.tower_view import default_filter, read_views  # noqa: E402
from scripts.tower import store, views  # noqa: E402

h = Harness("Tower saved filters file")
BOARD = default_filter()["board"]
NEEDS = default_filter()["needs"]


def new_home():
    return Path(temp_dir(prefix="tower-views-"))


def refused(kind, fn, *args, **kw):
    """The message of the refusal, or None when ``fn`` was not refused with exactly ``kind``."""
    try:
        fn(*args, **kw)
    except views.ViewsError as exc:
        return str(exc) if type(exc) is kind else None
    return None


def doc_with(*extra, **over):
    return {"version": 1, "filters": [default_filter(), *extra], **over}


def saved(fid="f-00000001", name="Alpha", **over):
    return {**default_filter(), "id": fid, "name": name, **over}


# ---- no file ------------------------------------------------------------------------------------
home = new_home()
got = read_views(home)
h.test_result("no file is missing, with one Default filter for all repos",
              (got.state, got.filters, got.error) == ("missing", [default_filter()], None)
              and got.filters[0]["name"] == "Default" and got.filters[0]["repos"] is None, repr(got))
h.test_result("reading creates nothing", list(home.iterdir()) == [])

# ---- files that must never be written over ----------------------------------------------------------
BAD = {
    "invalid JSON": "{nope",
    "a list": "[]",
    "version true": json.dumps(doc_with(version=True)),
    "version 0": json.dumps(doc_with(version=0)),
    "no version": json.dumps({"filters": [default_filter()]}),
    "an unknown key in the file": json.dumps(doc_with(extra=1)),
    "an unknown key in a filter": json.dumps(doc_with(saved(color="red"))),
    "an unknown key in board": json.dumps(doc_with(saved(board={**BOARD, "x": 1}))),
    "a missing key in needs": json.dumps(doc_with(saved(needs={"q": ""}))),
    "a number for a flag": json.dumps(doc_with(saved(board={**BOARD, "needsMe": 1}))),
    "a bool for minPriority": json.dumps(doc_with(saved(board={**BOARD, "minPriority": True}))),
    "minPriority 101": json.dumps(doc_with(saved(board={**BOARD, "minPriority": 101}))),
    "a repeated repo": json.dumps(doc_with(saved(repos=["alpha", "alpha"]))),
    "an empty repo name": json.dumps(doc_with(saved(repos=[""]))),
    "a name with spaces around it": json.dumps(doc_with(saved(name=" Alpha"))),
    "two names differing only in case": json.dumps(doc_with(saved(), saved("f-00000002", "ALPHA"))),
    "a repeated id": json.dumps(doc_with(saved(), saved(name="Beta"))),
    "an id the server does not make": json.dumps(doc_with(saved("alpha"))),
    "no default filter": json.dumps({"version": 1, "filters": [saved()]}),
    "a renamed default": json.dumps({"version": 1, "filters": [{**default_filter(), "name": "Mine"}]}),
}
ID = "f-00000001"
OPS = {"create": lambda home: views.create(home, "New", None, BOARD, NEEDS),
       "update": lambda home: views.update(home, "default", ["alpha"], BOARD, NEEDS),
       "rename": lambda home: views.rename(home, ID, "New"),
       "delete": lambda home: views.delete(home, ID)}


def check_locked(label, home, state):
    file = home / "views.json"
    before = file.read_bytes() if file.exists() else file.readlink()
    got = read_views(home)
    h.test_result("%s is %s, shown as Default with a reason" % (label, state),
                  got.state == state and got.filters == [default_filter()] and bool(got.error), repr(got))
    said = {op: refused(views.ViewsConflict, fn, home) for op, fn in OPS.items()}
    h.test_result("%s: every change is refused" % label, all(said.values()), repr(said))
    after = file.read_bytes() if file.exists() else file.readlink()
    h.test_result("%s: the file is as it was" % label, before == after)


for label, text in BAD.items():
    home = new_home()
    (home / "views.json").write_text(text)
    check_locked(label, home, "unreadable")
home = new_home()
(home / "views.json").symlink_to(home / "gone.json")
check_locked("a link to nothing", home, "unreadable")
h.test_result("a link to nothing: its target was not made", not (home / "gone.json").exists())
home = new_home()
(home / "views.json").write_text(json.dumps({"version": 2, "filters": "whatever that version holds"}))
check_locked("version 2", home, "newer")

# ---- migrations ----------------------------------------------------------------------------------------
home = new_home()
file, backup = home / "views.json", home / "views.v1.bak.json"
old = json.dumps(doc_with(saved(name="Old")), indent=4).encode()
file.write_bytes(old)


def to_two(doc):
    doc = copy.deepcopy(doc)
    for f in doc["filters"]:
        f["needs"]["q"] = "migrated"
    return doc


V2 = {"current_version": 2, "migrations": {1: to_two}}
got = read_views(home, **V2)
h.test_result("an older file reads as ok, migrated", got.state == "ok" and got.version == 1
              and [f["needs"]["q"] for f in got.filters] == ["migrated"] * 2, repr(got))
h.test_result("migrating to read changes nothing on disk",
              file.read_bytes() == old and [p.name for p in home.iterdir()] == ["views.json"])
views.rename(home, ID, "Newer", **V2)
now = json.loads(file.read_text())
h.test_result("the next save writes the current version", now["version"] == 2 and now["filters"][1]["name"] == "Newer"
              and now["filters"][1]["needs"]["q"] == "migrated", repr(now))
h.test_result("the old file is backed up byte for byte", backup.read_bytes() == old)
views.rename(home, ID, "Newest", **V2)
h.test_result("a later save leaves the backup alone", backup.read_bytes() == old)
home = new_home()
(home / "views.json").write_bytes(old)
views.rename(home, ID, "Once", **V2)
(home / "views.json").write_text(json.dumps(doc_with()))  # an old file put back by hand
views.create(home, "Again", None, BOARD, NEEDS, **V2)
h.test_result("an existing backup is never written over", (home / "views.v1.bak.json").read_bytes() == old)
h.test_result("a version with no migration is unreadable",
              read_views(home, current_version=4, migrations={3: to_two}).state == "unreadable")


def broken(_doc):
    raise KeyError("boom")


(home / "views.json").write_bytes(old)
h.test_result("a migration that fails is unreadable, and does not raise",
              read_views(home, current_version=2, migrations={1: broken}).state == "unreadable")

# ---- history ---------------------------------------------------------------------------------------------
home = new_home()
history = home / "views-history"
fid = views.create(home, "Alpha", None, BOARD, NEEDS)
h.test_result("the first save has nothing to copy", not history.exists())
history.mkdir()
mine = history / "views-before-the-move.json"
mine.write_text("mine")
contents = []
for n in range(25):
    contents.append((home / "views.json").read_bytes())
    views.rename(home, fid, "Alpha %d" % n)
copies = sorted(p for p in history.iterdir() if p != mine)
h.test_result("25 saves leave 20 copies", len(copies) == 20, str(len(copies)))
h.test_result("they are the newest 20, oldest name first", [p.read_bytes() for p in copies] == contents[-20:])
h.test_result("a file the user put there survives", mine.read_text() == "mine")

home = new_home()
views.create(home, "Alpha", None, BOARD, NEEDS)
before = (home / "views.json").read_bytes()
(home / "views-history").write_text("not a folder")
said = refused(views.ViewsConflict, views.create, home, "Beta", None, BOARD, NEEDS)
h.test_result("with no place for the copy the save is refused", bool(said) and "nothing was saved" in said, repr(said))
h.test_result("and the file is unchanged", (home / "views.json").read_bytes() == before)

# ---- how the file is written ------------------------------------------------------------------------------
home, elsewhere = new_home(), new_home()
(elsewhere / "real.json").write_text(json.dumps(doc_with()))
(home / "views.json").symlink_to(elsewhere / "real.json")
views.create(home, "Alpha", None, BOARD, NEEDS)
h.test_result("a linked views.json stays a link, and its target is written",
              (home / "views.json").is_symlink() and "Alpha" in (elsewhere / "real.json").read_text())
h.test_result("the file is written over several lines, 2 spaces deep",
              (elsewhere / "real.json").read_text().startswith('{\n  "version": 1,\n  "filters": [\n    {'))
store.atomic_write_json(home / "plain.json", {"a": [1, 2]})
h.test_result("atomic_write_json without indent writes one line", (home / "plain.json").read_text() == '{"a": [1, 2]}')

# ---- the rules -----------------------------------------------------------------------------------------------
home = new_home()
fid = views.create(home, "  Alpha ", ["alpha", "not-known-to-tower"], {**BOARD, "minPriority": 100}, NEEDS)
got = read_views(home)
h.test_result("create gives a server-made id", re.fullmatch(r"f-[0-9a-f]{8}", fid) is not None, fid)
h.test_result("the first save keeps Default first and adds the filter after it",
              [f["id"] for f in got.filters] == ["default", fid] and got.state == "ok", repr(got))
h.test_result("the name is trimmed", got.filters[1]["name"] == "Alpha")
h.test_result("a repo Tower does not know is stored", got.filters[1]["repos"] == ["alpha", "not-known-to-tower"])
before = (home / "views.json").read_bytes()
for label, name in (("61 characters", "x" * 61), ("empty", ""), ("only spaces", "   "), ("a number", 5)):
    h.test_result("a name that is %s is refused" % label,
                  bool(refused(views.InvalidFilter, views.create, home, name, None, BOARD, NEEDS)))
said = refused(views.ViewsConflict, views.create, home, "alpha", None, BOARD, NEEDS)
h.test_result("a second alpha is refused by name", said == 'A filter named "Alpha" already exists.', repr(said))
h.test_result("a second default is refused", bool(refused(views.ViewsConflict, views.create, home, "default", None,
                                                         BOARD, NEEDS)))
h.test_result("renaming default is refused", bool(refused(views.InvalidFilter, views.rename, home, "default", "Mine")))
h.test_result("deleting default is refused", bool(refused(views.InvalidFilter, views.delete, home, "default")))
h.test_result("bad settings are refused",
              bool(refused(views.InvalidFilter, views.update, home, fid, None, {**BOARD, "q": 1}, NEEDS)))
for op in (lambda: views.update(home, "f-ffffffff", None, BOARD, NEEDS),
           lambda: views.rename(home, "f-ffffffff", "X"), lambda: views.delete(home, "f-ffffffff")):
    h.test_result("a change to an unknown id is refused", bool(refused(views.UnknownFilter, op)))
h.test_result("no refusal wrote anything", (home / "views.json").read_bytes() == before)

second = views.create(home, "x" * 60, [], BOARD, NEEDS)
before = (home / "views.json").read_bytes()
said = refused(views.ViewsConflict, views.rename, home, second, "aLPHA")
h.test_result("renaming to another filter's name in another case is refused",
              said == 'A filter named "Alpha" already exists.', repr(said))
h.test_result("renaming to only spaces is refused", bool(refused(views.InvalidFilter, views.rename, home, second, "   ")))
h.test_result("no refused rename wrote anything", (home / "views.json").read_bytes() == before)
views.rename(home, fid, "ALPHA")  # its own name in another case is not a duplicate
views.update(home, "default", ["beta"], BOARD, {"q": "roof", "byEpic": True})
got = read_views(home)
h.test_result("changes keep every filter's id and place",
              [(f["id"], f["name"]) for f in got.filters]
              == [("default", "Default"), (fid, "ALPHA"), (second, "x" * 60)], repr(got))
h.test_result("an update replaces the settings",
              got.filters[0]["repos"] == ["beta"] and got.filters[0]["needs"] == {"q": "roof", "byEpic": True})
views.delete(home, fid)
h.test_result("delete removes only that filter", [f["id"] for f in read_views(home).filters] == ["default", second])

# ---- a disk that refuses the write ---------------------------------------------------------------
home = new_home()
(home / "views.lock").mkdir()
said = refused(views.ViewsWriteFailed, views.create, home, "Alpha", None, BOARD, NEEDS)
h.test_result("a lock file that cannot be opened is refused in words",
              said == "The saved filters could not be written (Is a directory), so nothing was saved.", repr(said))
h.test_result("and nothing was written", [p.name for p in home.iterdir()] == ["views.lock"])
home = new_home()
with mock.patch.object(store.os, "replace", side_effect=OSError(errno.ENOSPC, "No space left on device")):
    said = refused(views.ViewsWriteFailed, views.create, home, "Alpha", None, BOARD, NEEDS)
h.test_result("a first save on a full disk is refused in words",
              said == "The saved filters could not be written (No space left on device), so nothing was saved.",
              repr(said))
h.test_result("and leaves no filters file and no part of one", [p.name for p in home.iterdir()] == ["views.lock"])
h.summarize_and_exit()
