#!/usr/bin/env python3
"""Tower's ways forward on a stop card (#1398): the `recheck` and `resume_note` commands.

recheck runs a detached `flow3 recheck` (no model call, no resume). resume_note saves the note with `flow3 say`, then
resumes; a held ticket is refused before the note is saved, and a failed say does not resume. A dry-run gateway only
records the argv. Runs against temporary FLOW3_HOME, TOWER_HOME and HOME.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-ways-forward-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for d in ("userhome", "flow3", "tower", "root"):
    (TMP / d).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import hold  # noqa: E402
from scripts.tower import commands  # noqa: E402
from scripts.tower.flow3cli import Gateway  # noqa: E402
from scripts.tower.orchestrator import Orchestrator  # noqa: E402

h = Harness("Tower ways forward")


def rejects(kind, payload):
    try:
        commands.validate(kind, payload)
    except ValueError:
        return True
    return False


# ---- validation ---------------------------------------------------------------------------------
h.test_result("recheck needs an integer issue",
              not rejects("recheck", {"issue": 3}) and rejects("recheck", {}) and rejects("recheck", {"issue": "3"}))
h.test_result("resume_note takes an issue and a note, newlines allowed",
              not rejects("resume_note", {"issue": 3, "text": "use the old parser\nand keep the API"}))
h.test_result("resume_note refuses a blank, missing, too long or control-character note",
              rejects("resume_note", {"issue": 3, "text": "   "}) and rejects("resume_note", {"issue": 3})
              and rejects("resume_note", {"issue": 3, "text": "x" * (commands.HOLD_TEXT_MAX + 1)})
              and rejects("resume_note", {"issue": 3, "text": "bad\x07bell"}))

# ---- the gateway --------------------------------------------------------------------------------
dry = Gateway(dry_run=True)
rc = dry.recheck("alpha", 4)
h.test_result("recheck is a detached flow3 recheck, and a dry run runs nothing",
              rc["argv"][-5:] == ["recheck", "4", "--repo", "alpha", "--detach"] and rc["dry_run"] and rc["exit"] is None,
              repr(rc["argv"]))
said = dry.say("alpha", 4, "use the old parser")
h.test_result("say passes the note on stdin, never on the command line",
              said["argv"][-4:] == ["say", "4", "--repo", "alpha"] and said["stdin"] == b"use the old parser"
              and "use the old parser" not in said["argv"], repr(said["argv"]))


# ---- the orchestrator ---------------------------------------------------------------------------
class FakeGateway:
    dry_run = False

    def __init__(self, say_exit=0):
        self.calls = []
        self.say_exit = say_exit

    def _res(self, code=0, err=""):
        return {"argv": [], "exit": code, "stdout": "", "stderr": err, "dry_run": False}

    def recheck(self, repo, issue):
        self.calls.append(("recheck", issue))
        return self._res()

    def say(self, repo, issue, text):
        self.calls.append(("say", issue, text))
        return self._res(self.say_exit, "no flow for #%d" % issue if self.say_exit else "")

    def resume(self, repo, issue, priority=None, auto=False):
        self.calls.append(("resume", issue))
        return self._res()


def handle(gw, kind, payload, cid="c1"):
    o = Orchestrator("alpha", TMP / "root", gw, cfg={}, issue_states=lambda ns: {n: "open" for n in ns})
    return o._handle({"id": cid, "kind": kind, "payload": payload})


gw = FakeGateway()
out = handle(gw, "recheck", {"issue": 5})
h.test_result("recheck calls only the recheck gateway", out["ok"] and gw.calls == [("recheck", 5)], repr(gw.calls))

gw = FakeGateway()
out = handle(gw, "resume_note", {"issue": 5, "text": "use the old parser"}, cid="c2")
h.test_result("resume_note saves the note, then resumes",
              out["ok"] and gw.calls == [("say", 5, "use the old parser"), ("resume", 5)], repr(gw.calls))

gw = FakeGateway(say_exit=1)
out = handle(gw, "resume_note", {"issue": 6, "text": "try again"}, cid="c3")
h.test_result("a failed say does not resume, and the error says so",
              not out["ok"] and gw.calls == [("say", 6, "try again")] and "not resumed" in str(out.get("error")),
              repr(out))

hold.place("alpha", "ticket", 7, "waiting on a design")
gw = FakeGateway()
out = handle(gw, "resume_note", {"issue": 7, "text": "go on"}, cid="c4")
h.test_result("a held ticket is refused before the note is saved",
              not out["ok"] and gw.calls == [] and "held" in str(out.get("error")), repr(out))

h.summarize_and_exit()
