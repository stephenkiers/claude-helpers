#!/usr/bin/env python3
"""Tower's ways forward on a stop card (#1398): the `recheck`, `resume_note`, `raise_budget`, `read_note` and
`say_note` commands.

recheck runs a detached `flow3 recheck` (no model call, no resume). resume_note saves the note with `flow3 say`, then
resumes; a held ticket is refused before the note is saved, and a failed say does not resume. A dry-run gateway only
records the argv. Runs against temporary FLOW3_HOME, TOWER_HOME and HOME.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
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
h.test_result("raise_budget needs a person's confirmation",
              not rejects("raise_budget", {"issue": 3, "usd": 40, "confirmed": True})
              and rejects("raise_budget", {"issue": 3, "usd": 40})
              and rejects("raise_budget", {"issue": 3, "usd": 40, "confirmed": "yes"}))
bad_usd = [v for v in (0, -5, "40", None, True, float("nan"), 1e9)
           if not rejects("raise_budget", {"issue": 3, "usd": v, "confirmed": True})]
h.test_result("raise_budget refuses anything but an amount in range", bad_usd == [], repr(bad_usd))
h.test_result("read_note and say_note refuse a blank note",
              rejects("read_note", {"issue": 3, "text": " "}) and rejects("say_note", {"issue": 3, "text": ""}))
h.test_result("an action kind outside the table is refused", rejects("delete_branch", {"issue": 3}))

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
raised = dry.raise_budget("alpha", 4, 40.0)
h.test_result("a raise names one ticket and one amount",
              raised["argv"][-5:] == ["raise-budget", "4", "--repo", "alpha", "--usd=40.0"], repr(raised["argv"]))
checked = dry.resume_check("alpha", 4)
h.test_result("the resume pre-check starts nothing",
              checked["argv"][-4:] == ["resume", "alpha", "4", "--check-only"], repr(checked["argv"]))
noted = dry.read_note("alpha", 4, "--usd=900; rm -rf /")
h.test_result("read_note passes the words on stdin, never on the command line",
              noted["argv"][-4:] == ["read-note", "4", "--repo", "alpha"] and noted["stdin"] == b"--usd=900; rm -rf /",
              repr(noted["argv"]))


# ---- the orchestrator ---------------------------------------------------------------------------
class FakeGateway:
    dry_run = False

    def __init__(self, say_exit=0, reading=None, refusal=""):
        self.calls = []
        self.refusal = refusal  # what `flow3 resume --check-only` refuses with
        self.say_exit = say_exit
        self.reading = reading  # what `flow3 read-note` prints; None makes it fail

    def _res(self, code=0, err=""):
        return {"argv": [], "exit": code, "stdout": "", "stderr": err, "dry_run": False}

    def recheck(self, repo, issue):
        self.calls.append(("recheck", issue))
        return self._res()

    def resume_check(self, repo, issue):
        return self._res(1 if self.refusal else 0, self.refusal)

    def say(self, repo, issue, text):
        self.calls.append(("say", issue, text))
        return self._res(self.say_exit, "no flow for #%d" % issue if self.say_exit else "")

    def raise_budget(self, repo, issue, usd):
        self.calls.append(("raise_budget", issue, usd))
        return self._res()

    def read_note(self, repo, issue, text, **flags):
        self.calls.append(("read_note", issue, text) + ((flags,) if flags.get("from_suggestion") else ()))
        if self.reading is None:
            return self._res(1, "another process is already running it")
        return dict(self._res(), stdout=json.dumps(self.reading))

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

gw = FakeGateway(refusal="another process is already running it")
out = handle(gw, "resume_note", {"issue": 5, "text": "go on"}, cid="c3b")
h.test_result("a resume flow3 would refuse saves no note",
              not out["ok"] and gw.calls == [] and "not saved" in str(out.get("error"))
              and "already running" in str(out.get("error")), repr(out))

hold.place("alpha", "ticket", 7, "waiting on a design")
gw = FakeGateway()
out = handle(gw, "resume_note", {"issue": 7, "text": "go on"}, cid="c4")
h.test_result("a held ticket is refused before the note is saved",
              not out["ok"] and gw.calls == [] and "held" in str(out.get("error")), repr(out))


def receipt(cid):
    found = list((TMP / "tower").rglob("receipts/%s.json" % cid))
    return json.loads(found[0].read_text(encoding="utf-8")) if found else {}


gw = FakeGateway()
out = handle(gw, "raise_budget", {"issue": 5, "usd": 40, "confirmed": True}, cid="c5")
h.test_result("a raise does not resume the ticket", out["ok"] and gw.calls == [("raise_budget", 5, 40.0)], repr(gw.calls))

proposed = {"action": {"kind": "resume", "label": "Resume", "effect": "Starts it.", "recommended": True},
            "heard": "Go again.", "saved": False, "why": ""}
gw = FakeGateway(reading=proposed)
out = handle(gw, "read_note", {"issue": 5, "text": "go again"}, cid="c6")
h.test_result("typed words run nothing: the proposed action is only put on the receipt",
              out["ok"] and gw.calls == [("read_note", 5, "go again")] and receipt("c6").get("proposal") == proposed,
              "%r %r" % (gw.calls, receipt("c6")))

for n, (label, given) in enumerate({
        "a failed reading": None,
        "a proposal outside the table": dict(proposed, action={"kind": "delete_branch"})}.items()):
    gw = FakeGateway(reading=given)
    out = handle(gw, "read_note", {"issue": 5, "text": "go again"}, cid="d%d" % n)
    got = receipt("d%d" % n).get("proposal") or {}
    h.test_result("%s saves the words instead" % label,
                  out["ok"] and gw.calls[1:] == [("say", 5, "go again")] and got.get("saved") is True
                  and got.get("action") is None and bool(got.get("why")), "%r %r" % (gw.calls, got))

gw = FakeGateway(say_exit=1)
out = handle(gw, "read_note", {"issue": 5, "text": "go again"}, cid="c7")
h.test_result("words that were neither read nor saved are an error",
              not out["ok"] and "not saved" in str(out.get("error")), repr(out))

gw = FakeGateway()
out = handle(gw, "say_note", {"issue": 5, "text": "remember this"}, cid="c8")
h.test_result("say_note only saves the words", out["ok"] and gw.calls == [("say", 5, "remember this")], repr(gw.calls))

# #1420: words that started as the model's suggestion are never saved without the person's confirmation
h.test_result("read_note refuses a from_suggestion that is not true or false",
              rejects("read_note", {"issue": 3, "text": "x", "from_suggestion": "yes"})
              and not rejects("read_note", {"issue": 3, "text": "x", "from_suggestion": True}))
h.test_result("read_note tells flow3 that the words came from a suggestion",
              dry.read_note("alpha", 4, "x", from_suggestion=True)["argv"][-1] == "--from-suggestion"
              and "--from-suggestion" not in dry.read_note("alpha", 4, "x")["argv"])
gw = FakeGateway(reading=None)
out = handle(gw, "read_note", {"issue": 5, "text": "pin the zone", "from_suggestion": True}, cid="c9")
h.test_result("a suggestion that could not be read is not saved, and the receipt says so",
              [c[0] for c in gw.calls] == ["read_note"] and gw.calls[0][3] == {"from_suggestion": True}
              and (receipt("c9").get("proposal") or {}).get("saved") is False, "%r %r" % (gw.calls, receipt("c9")))

h.summarize_and_exit()
