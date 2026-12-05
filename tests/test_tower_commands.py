#!/usr/bin/env python3
"""Tower command queue (T05): submit / pending / complete, validation, ordering, atomicity.

Assumed interface (the implementation in scripts/tower/commands.py must conform; this file is fixed):

  submit(repo: str, kind: str, payload: dict) -> str
      Validates, then writes $TOWER_HOME/<repo>/commands/<ts>-<id>.json and returns the id (a non-empty
      str). The write is temp file then rename. Temp files live in the same directory and their names
      START WITH '.' (e.g. '.<ts>-<id>.json.tmp'). Final files never start with '.' and end in '.json'.
      A refused submit raises ValueError and leaves NO file anywhere under $TOWER_HOME/<repo>
      (the directory may be absent or empty).
  pending(repo: str) -> list[dict]
      Returns one dict per final command file, {"id", "kind", "payload", "ts"}, in submit order
      (including many submits within one second, and the same order on every call). It must ignore every
      non-final file in commands/: any name starting with '.' or not ending in '.json' (so a half-written
      temp file, even one with invalid JSON, is never returned and never raises). An absent directory
      gives []. A command already completed is not returned.
  complete(repo: str, id: str, result: dict) -> None
      Moves the command to $TOWER_HOME/<repo>/commands-done/ (the file keeps its '<ts>-<id>.json' name)
      with content {"id", "kind", "payload", "ts", "result", "done_ts"}; the file is gone from commands/.
      Calling it again for the same id is fine (no error) and leaves exactly one done file for that id.

Payload requirements (extra keys are allowed; a missing required key raises ValueError):
  reply            issue, text
  answer_option    issue, card, option
  merge            issue, action in {merge, send_back, stop}; notes optional
  resume           issue
  add              issue, title; priority (default normal), depends_on, epic optional
  set_priority     issue, priority in {urgent, high, normal, low}
  pause            paused
  retire_precedent decision_key, retired
Priorities (in add and set_priority) are exactly urgent|high|normal|low; anything else is a ValueError.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="tower-commands-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import commands  # noqa: E402

HOME = Path(os.environ["TOWER_HOME"])
h = Harness("Tower command queue")

VALID = {
    "reply": {"issue": 1, "text": "go with option b"},
    "answer_option": {"issue": 1, "card": "c1", "option": "a"},
    "merge": {"issue": 1, "action": "merge", "notes": ""},
    "resume": {"issue": 1},
    "add": {"issue": 2, "title": "T", "priority": "normal", "depends_on": [1], "epic": "e"},
    "set_priority": {"issue": 1, "priority": "high"},
    "pause": {"paused": True},
    "retire_precedent": {"decision_key": "k1", "retired": True},
}
REQUIRED = {
    "reply": ["issue", "text"],
    "answer_option": ["issue", "card", "option"],
    "merge": ["issue", "action"],
    "resume": ["issue"],
    "add": ["issue", "title"],
    "set_priority": ["issue", "priority"],
    "pause": ["paused"],
    "retire_precedent": ["decision_key", "retired"],
}
_n = [0]


def fresh() -> str:
    _n[0] += 1
    return "repo%d" % _n[0]


def files_under(repo):
    d = HOME / repo
    return [p for p in d.rglob("*") if p.is_file()] if d.exists() else []


def raises_value_error(fn):
    try:
        fn()
    except ValueError:
        return True
    except Exception as exc:  # noqa: BLE001
        return "wrong exception %r" % exc
    return False


def refused_and_clean(repo, kind, payload):
    r = raises_value_error(lambda: commands.submit(repo, kind, payload))
    return r is True and files_under(repo) == []


# --- every kind submits and round-trips ---
for kind, payload in VALID.items():
    repo = fresh()
    try:
        cid = commands.submit(repo, kind, dict(payload))
        got = commands.pending(repo)
        ok = (isinstance(cid, str) and cid and len(got) == 1 and got[0]["id"] == cid
              and got[0]["kind"] == kind and got[0]["payload"] == payload and "ts" in got[0])
        h.test_result("submit %s returns an id and pending shows it" % kind, ok, repr(got))
    except Exception as exc:  # noqa: BLE001
        h.test_result("submit %s returns an id and pending shows it" % kind, False, repr(exc))

repo = fresh()
cid = commands.submit(repo, "resume", {"issue": 4})
names = [p.name for p in (HOME / repo / "commands").iterdir()]
h.test_result("final file is commands/<ts>-<id>.json with no temp left",
              len(names) == 1 and names[0].endswith("-%s.json" % cid) and not names[0].startswith("."),
              repr(names))
h.test_result("pending on a repo with no commands directory is empty", commands.pending(fresh()) == [])

# --- scope: merge actions ---
for action in ("merge", "send_back", "stop"):
    repo = fresh()
    try:
        commands.submit(repo, "merge", {"issue": 1, "action": action, "notes": "n"})
        h.test_result("merge action %s accepted" % action, len(commands.pending(repo)) == 1)
    except Exception as exc:  # noqa: BLE001
        h.test_result("merge action %s accepted" % action, False, repr(exc))
for bad in ("approve", "", "MERGE", None):
    repo = fresh()
    h.test_result("merge action %r refused, nothing written" % (bad,),
                  refused_and_clean(repo, "merge", {"issue": 1, "action": bad, "notes": ""}))

# --- scope: missing required fields ---
for kind, req in REQUIRED.items():
    for field in req:
        repo = fresh()
        payload = {k: v for k, v in VALID[kind].items() if k != field}
        h.test_result("%s without %s is refused, nothing written" % (kind, field),
                      refused_and_clean(repo, kind, payload))

# --- acceptance: unknown kind / bad priority ---
for kind in ("explode", "", "Reply", "merge ", None):
    repo = fresh()
    h.test_result("unknown kind %r raises ValueError and writes nothing" % (kind,),
                  refused_and_clean(repo, kind, {"issue": 1}))  # type: ignore[arg-type]
for bad in ("critical", "", "URGENT", None, 3):
    repo = fresh()
    h.test_result("add with bad priority %r raises ValueError and writes nothing" % (bad,),
                  refused_and_clean(repo, "add", {"issue": 2, "title": "T", "priority": bad}))
    repo = fresh()
    h.test_result("set_priority with bad priority %r raises ValueError and writes nothing" % (bad,),
                  refused_and_clean(repo, "set_priority", {"issue": 1, "priority": bad}))
for good in ("urgent", "high", "normal", "low"):
    repo = fresh()
    try:
        commands.submit(repo, "set_priority", {"issue": 1, "priority": good})
        commands.submit(repo, "add", {"issue": 2, "title": "T", "priority": good})
        h.test_result("priority %s accepted in add and set_priority" % good, len(commands.pending(repo)) == 2)
    except Exception as exc:  # noqa: BLE001
        h.test_result("priority %s accepted in add and set_priority" % good, False, repr(exc))
repo = fresh()
commands.submit(repo, "add", {"issue": 9, "title": "no priority given"})
h.test_result("a refused submit after good ones leaves only the good ones",
              raises_value_error(lambda: commands.submit(repo, "nope", {})) is True
              and len(commands.pending(repo)) == 1)

# --- acceptance: half-written temp file never returned ---
repo = fresh()
good = commands.submit(repo, "resume", {"issue": 1})
cdir = HOME / repo / "commands"
(cdir / ".1700000000-half.json.tmp").write_text('{"id": "half", "kind": "rep')
(cdir / ".1700000001-dot.json").write_text('{"id": "dot", "kind": "resume", "payload": {"issue": 3}}')
(cdir / "1700000002-x.json.tmp").write_text('{"id": "x", "kind": "resume", "payload": {"issue": 3}}')
(cdir / "1700000003-y.tmp").write_text("{")
try:
    ids = [c["id"] for c in commands.pending(repo)]
    h.test_result("a half-written temp file is never returned by pending()", ids == [good], repr(ids))
except Exception as exc:  # noqa: BLE001
    h.test_result("a half-written temp file is never returned by pending()", False, repr(exc))
h.test_result("temp files are left alone by pending()", len(list(cdir.iterdir())) == 5)

# --- acceptance: submit order ---
repo = fresh()
ids = [commands.submit(repo, "resume", {"issue": i}) for i in range(60)]
got = commands.pending(repo)
h.test_result("commands come back in submit order (60 in a burst)", [c["id"] for c in got] == ids,
              repr([c["payload"]["issue"] for c in got][:12]))
h.test_result("pending order is stable across calls",
              [c["id"] for c in commands.pending(repo)] == ids)
repo = fresh()
a = commands.submit(repo, "pause", {"paused": True})
b = commands.submit(repo, "pause", {"paused": False})
c = commands.submit(repo, "resume", {"issue": 1})
h.test_result("order holds across kinds", [x["id"] for x in commands.pending(repo)] == [a, b, c])
h.test_result("ids are unique", len(set(ids)) == 60)

# --- acceptance: complete is idempotent; done file content ---
repo = fresh()
keep = commands.submit(repo, "resume", {"issue": 1})
cid = commands.submit(repo, "reply", {"issue": 2, "text": "hi"})
later = commands.submit(repo, "resume", {"issue": 3})
commands.complete(repo, cid, {"ok": True})
done_dir = HOME / repo / "commands-done"
done = [json.loads(p.read_text()) for p in done_dir.iterdir() if p.is_file() and not p.name.startswith(".")]
mine = [d for d in done if d.get("id") == cid]
h.test_result("complete moves the command to commands-done with result and done_ts",
              len(mine) == 1 and mine[0].get("result") == {"ok": True} and "done_ts" in mine[0]
              and mine[0].get("kind") == "reply" and mine[0].get("payload") == {"issue": 2, "text": "hi"}
              and "ts" in mine[0], repr(done))
h.test_result("a completed command leaves commands/ and pending()",
              [c["id"] for c in commands.pending(repo)] == [keep, later]
              and not any(p.name.endswith("-%s.json" % cid) for p in (HOME / repo / "commands").iterdir()))
try:
    commands.complete(repo, cid, {"ok": True})
    commands.complete(repo, cid, {"ok": True})
    err = None
except Exception as exc:  # noqa: BLE001
    err = exc
count = len([p for p in done_dir.iterdir() if p.name.endswith("-%s.json" % cid)])
h.test_result("complete() twice is fine and leaves one done file", err is None and count == 1,
              repr(err) + " count=%d" % count)
h.test_result("the other commands are untouched by complete",
              [c["id"] for c in commands.pending(repo)] == [keep, later])

h.summarize_and_exit()
