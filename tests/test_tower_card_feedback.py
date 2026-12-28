#!/usr/bin/env python3
"""#1395: the out-of-date marker on a stop card, and "This card isn't helping" feedback.

A stop counts the commits its worktree gained after the HEAD recorded in stop.json (falling back to the stop
time when that HEAD is unknown); Needs you passes `stale` and `commits_since` through to the card. Feedback is
one JSON line per note under the Tower home, written by POST /api/card-feedback and listed by
`python3 -m scripts.tower feedback`. Nothing is sent anywhere.
"""
from __future__ import annotations

import _test_harness  # noqa: F401  (isolates direct runs)

import io
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="tower-card-feedback-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "claude-helpers")
for _d in ("flow3", "tower", "userhome"):
    (TMP / _d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import record  # noqa: E402
from scripts.tower import cli as tower_cli  # noqa: E402
from scripts.tower import feedback, needs  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

h = Harness("Tower card feedback and out-of-date marker (#1395)")
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


class _FakeFlow:
    def __init__(self, worktree: str) -> None:
        self._wt = worktree

    def get(self, key, default=None):
        return self._wt if key == "worktree" else default


def git(args, cwd, when=None):
    env = dict(os.environ)
    if when is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when.isoformat()
    return subprocess.run(["git"] + args, cwd=str(cwd), env=env, check=True, capture_output=True,
                          text=True).stdout.strip()


def commit(wt: Path, name: str, when: datetime) -> str:
    (wt / name).write_text(name + "\n")
    git(["add", "-A"], wt)
    git(["commit", "-q", "-m", name], wt, when)
    return git(["rev-parse", "HEAD"], wt)


WT = TMP / "wt"
git(["init", "-q", str(WT)], TMP)
git(["config", "user.name", "t"], WT)
git(["config", "user.email", "t@example.invalid"], WT)
old = datetime.now(timezone.utc) - timedelta(days=3)
stopped_head = commit(WT, "a.txt", old)
commit(WT, "b.txt", old + timedelta(hours=1))
commit(WT, "c.txt", old + timedelta(hours=2))
flow = _FakeFlow(str(WT))

# --- commits_since_stop ---------------------------------------------------------------------------------
h.test_result("a recorded stop head counts the commits made after it",
              record.commits_since_stop(flow, {"head": stopped_head}, None) == 2)  # type: ignore[arg-type]
h.test_result("the current head counts zero commits",
              record.commits_since_stop(flow, {"head": git(["rev-parse", "HEAD"], WT)}, None) == 0)  # type: ignore[arg-type]
h.test_result("an unknown head falls back to commits after the stop time",
              record.commits_since_stop(flow, {"head": "0" * 40}, old + timedelta(minutes=30)) == 2)  # type: ignore[arg-type]
h.test_result("no head and a time after every commit counts zero",
              record.commits_since_stop(flow, {}, datetime.now(timezone.utc)) == 0)  # type: ignore[arg-type]
h.test_result("no head and no time is unknown",
              record.commits_since_stop(flow, {}, None) is None)  # type: ignore[arg-type]
h.test_result("a stop's own worktree wins over the flow's",
              record.commits_since_stop(_FakeFlow(""), {"head": stopped_head, "worktree": str(WT)},  # type: ignore[arg-type]
                                        None) == 2)
h.test_result("no worktree is unknown",
              record.commits_since_stop(_FakeFlow(str(TMP / "gone")), {"head": stopped_head}, NOW) is None)  # type: ignore[arg-type]


# --- Needs you passes stale and commits_since through ---------------------------------------------------
def stop_item(issue, **extra):
    return {"flow": "%d-x-abc" % issue, "repo": "alpha", "issue": issue, "title": "T%d" % issue,
            "stage": "implement", "since": "2026-12-01T11:00:00+00:00", "cls": "check",
            "reason": "the check failed", **extra}


stops = [stop_item(1, stale=True, commits_since=3), stop_item(2, stale=False, commits_since=0),
         stop_item(3), stop_item(4, stale=True, commits_since="3")]
snap = {"repo": "alpha", "questions": [], "merge_gates": [], "stops": stops,
        "flows": [{"name": s["flow"], "issue": s["issue"], "held_by": []} for s in stops]}
out = needs.queue({"alpha": snap}, {}, {}, NOW, top=3, with_entries=True)
by_issue = {e["issue"]: e for e in out["entries"]}
h.test_result("a moved stop keeps stale and its commit count",
              by_issue[1]["stale"] is True and by_issue[1]["commits_since"] == 3)
h.test_result("an unmoved stop is not stale and counts zero",
              by_issue[2]["stale"] is False and by_issue[2]["commits_since"] == 0)
h.test_result("a stop with no marker fields reads as not stale, count unknown",
              by_issue[3]["stale"] is False and by_issue[3]["commits_since"] is None)
h.test_result("a count that is not an integer is dropped, not shown",
              by_issue[4]["stale"] is True and by_issue[4]["commits_since"] is None)

# --- the store ------------------------------------------------------------------------------------------
STORE = TMP / "store"
note = feedback.append("alpha", 7, "stop", "  says   nothing\nI can act on ", {"cls": "check", "issue": 7},
                       home=STORE, now=NOW)
h.test_result("a note is one trimmed line", note["text"] == "says nothing I can act on")
lines = feedback.feedback_path(STORE).read_text().splitlines()
saved = json.loads(lines[0])
h.test_result("a note is saved as one JSON line with time, repo, issue, kind and snapshot",
              len(lines) == 1 and saved["ts"] == NOW.isoformat(timespec="seconds") and saved["repo"] == "alpha"
              and saved["issue"] == 7 and saved["kind"] == "stop" and saved["entry"] == {"cls": "check", "issue": 7})
big = feedback.append("alpha", 8, "question", "too big", {"blob": "x" * (feedback.MAX_SNAPSHOT + 1)},
                      home=STORE, now=NOW)
h.test_result("an oversize snapshot keeps only its size", set(big["entry"]) == {"omitted"})
for bad_text in ("", "   ", 5, "x" * (feedback.MAX_TEXT + 1)):
    try:
        feedback.append("alpha", 9, "stop", bad_text, {}, home=STORE)
        h.test_result("bad text %r is refused" % (bad_text if not isinstance(bad_text, str) else bad_text[:8]), False)
    except ValueError:
        h.test_result("bad text %r is refused" % (bad_text if not isinstance(bad_text, str) else bad_text[:8]), True)
try:
    feedback.append("alpha", 9, "stop", "ok", ["not", "a", "dict"], home=STORE)
    h.test_result("a snapshot that is not an object is refused", False)
except ValueError:
    h.test_result("a snapshot that is not an object is refused", True)
with open(feedback.feedback_path(STORE), "a") as fh:
    fh.write("not json\n")
notes, bad = feedback.read_all(STORE)
h.test_result("read_all returns readable notes oldest first and counts bad lines",
              [n["issue"] for n in notes] == [7, 8] and bad == 1)
buf = io.StringIO()
feedback.write_list(buf, STORE)
listing = buf.getvalue()
h.test_result("the listing shows repo#issue, kind/class and the note",
              "alpha#7" in listing and "stop/check" in listing and "says nothing I can act on" in listing
              and "1 unreadable line" in listing)
buf = io.StringIO()
feedback.write_list(buf, TMP / "empty-store")
h.test_result("an empty store says so", "no card feedback yet" in buf.getvalue())

bad = []
for value in ("a\x00b", "a\x1b[31mb", "a\x07", "a\x7f"):
    try:
        feedback.clean_text(value)
        bad.append(value)
    except ValueError:
        pass
h.test_result("feedback text with control characters is refused; line breaks collapse",
              bad == [] and feedback.clean_text("a\n\tb") == "a b", repr(bad))

# --- the endpoint ---------------------------------------------------------------------------------------
TOWER = TMP / "tower"
(TOWER / "alpha").mkdir()
(TOWER / "alpha" / "control.json").write_text(json.dumps({"paused": False}))
PORT = 8787
app = tower_server.TowerApp(PORT, dist_dir=TMP / "no-dist")
GOOD = {"Host": "127.0.0.1:%d" % PORT, "X-Tower-Token": app.token}


def post(body, headers=None):
    raw = json.dumps(body).encode()
    s, _hd, d = app.handle("POST", "/api/card-feedback", GOOD if headers is None else headers, raw)
    return s, d


ok_body = {"repo": "alpha", "issue": 12, "kind": "stop", "text": "which file?", "entry": {"cls": "check"}}
s, _ = post(ok_body, {"Host": "127.0.0.1:%d" % PORT})
h.test_result("feedback without the token is refused", s == 401 and not feedback.feedback_path(TOWER).exists())
s, d = post(ok_body)
h.test_result("feedback with the token is saved", s == 200 and json.loads(d) == {"ok": True})
saved = [json.loads(x) for x in feedback.feedback_path(TOWER).read_text().splitlines()]
h.test_result("the saved note carries the posted card",
              len(saved) == 1 and saved[0]["issue"] == 12 and saved[0]["entry"] == {"cls": "check"})
for label, bad_body in [("an unknown repo", dict(ok_body, repo="nope")),
                        ("a non-integer issue", dict(ok_body, issue="12")),
                        ("issue zero", dict(ok_body, issue=0)),
                        ("an unknown kind", dict(ok_body, kind="board")),
                        ("empty text", dict(ok_body, text=" ")),
                        ("a non-object entry", dict(ok_body, entry="x"))]:
    s, _ = post(bad_body)
    h.test_result("%s is a 400 and writes nothing" % label,
                  s == 400 and len(feedback.feedback_path(TOWER).read_text().splitlines()) == 1)

for real_kind in ("human_steps", "launch_failed", "ready_to_close"):
    s, _ = post(dict(ok_body, kind=real_kind))
    saved_kinds = [json.loads(x)["kind"] for x in feedback.feedback_path(TOWER).read_text().splitlines()]
    h.test_result("a note on a %s card is saved under that kind" % real_kind,
                  s == 200 and saved_kinds[-1] == real_kind)

# --- the CLI --------------------------------------------------------------------------------------------
buf = io.StringIO()
rc = tower_cli.main(["feedback"], stdout=buf)
h.test_result("`tower feedback` lists the notes from the Tower home",
              rc == 0 and "alpha#12" in buf.getvalue() and "which file?" in buf.getvalue())

h.summarize_and_exit()
