#!/usr/bin/env python3
"""#1237: finding file entries written as prose or combined are resolved by the fix stage. Fake claude only."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402
from scripts.flow3 import context, gitops  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import fix  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

h = Harness("flow3 fix file entry tests")
DONE = {"status": "done", "summary": "did it"}
PROSE = "docs/adr (ADR file holding the amendment)"
NO_PATH = "whichever notes describe the amendment"
NO_PATH_2 = "wherever the other wording lives"


class Box:
    """A sandbox repo with one review round; finding r0-<n> has triage files [entries[n-1]] and no file."""

    def __init__(self, name: str, entries: List[str]) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        files = {".claude/flow.yaml": "provider: local\ncheck:\n  fast: 'true'\n  full: 'true'\n"
                                      "protected_paths: [secrets/]\n",
                 "docs/adr/0001-a.md": "one\n", "src/a.py": "x = 0\n", "src/b.py": "x = 0\n"}
        self.clone = TMP / name
        fresh_repo(TMP, TMP / (name + "-origin.git"), self.clone, files, set_head=True)
        self.flow = FlowDir.create(name, 1, "Ticket " + name, self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        base = gitops.head_sha(self.clone)
        self.flow.set_data("worktree", {"base_sha": base})
        ids = ["r0-%d" % n for n in range(1, len(entries) + 1)]
        findings = [{"id": i, "lens": "Uncle Bob", "file": "", "line": None, "severity": "high", "title": "Title " + i,
                     "detail": "Detail " + i, "suggestion": "Suggest " + i, "status": "confirmed",
                     "bucket": "doing_it"} for i in ids]
        triage = {"doing_it": [{"finding_id": i, "fix": "Do " + i, "files": [e]} for i, e in zip(ids, entries)],
                  "needs_you": [], "needs_measurement": [], "deferred": [], "gut_check": ""}
        self.flow.set_data("review", {"rounds": [{"round": 0, "from": base, "to": base, "findings": findings,
                                                  "triage": triage, "measurements": []}], "phase": "done"})
        self.ctx = context.build(self.flow)

    def script(self, calls: List[Dict[str, Any]]) -> None:
        path = self.ctl / "script.json"
        path.write_text(json.dumps({"calls": calls, "default": {"output": DONE}}))
        self.log = self.ctl / "log.jsonl"
        os.environ["FLOW3_FAKE_SCRIPT"] = str(path)
        os.environ["FLOW3_FAKE_LOG"] = str(self.log)

    def launches(self) -> List[Dict[str, Any]]:
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []


def scenario_round() -> None:
    b = Box("ff-round", [NO_PATH, PROSE])
    b.script([{"role": "fixer", "label": "unit-a1-1", "write_files": {"docs/adr/0002-x.md": "two\n"}, "output": DONE},
              {"role": "fix_verify", "output": {"results": [
                  {"finding_id": "r0-2", "addressed": True, "evidence": "ev"}]}}])
    try:
        out = fix.run(b.ctx).kind
    except FlowStop as stop:
        out = "stop: %s %s" % (stop.cls, stop.reason)
    labels = [str(x.get("label")) for x in b.launches()]
    prompt = str(b.launches()[0]["prompt"]) if b.launches() else ""
    allowed = prompt.split("## Files you may change (and no others)")[-1].split("## Protected paths")[0]
    protected = [e for e in b.flow.events() if e.get("kind") == "heal" and e.get("cls") == "protected"]
    h.test_result("a prose directory entry gives the unit docs/adr/ and the edit there is kept",
                  out == "done" and "docs/adr/" in allowed and PROSE not in allowed and protected == []
                  and (b.clone / "docs/adr/0002-x.md").is_file(), "%s %s %s" % (out, allowed, protected))
    rounds = b.flow.data("fix").get("rounds") or [{}]
    h.test_result("a pure-prose finding is left open with no unit of its own, and the other is fixed",
                  labels == ["unit-a1-1", "fix-verify-1"] and rounds[-1].get("open") == ["r0-1"]
                  and rounds[-1].get("fixed") == ["r0-2"], "%s %s" % (labels, rounds))
    lines = [x for p in b.flow.path.rglob("*.md") for x in p.read_text().splitlines() if NO_PATH in x]
    h.test_result("the log line quotes the pure-prose entry and does not say protected",
                  bool(lines) and not any("protected" in x.lower() for x in lines), str(lines))


def scenario_retry_and_stored_progress() -> None:
    b = Box("ff-retry", [NO_PATH, NO_PATH_2, "src/a.py"])
    b.flow.set_data("mustdo", {"items": [
        {"id": i, "source": "answer", "text": "Title " + i, "severity": "high", "status": "open", "reason": "",
         "disposition": "", "issue": None} for i in ("r0-1", "r0-3")]})
    p = fix._fresh(b.ctx, retry=True)
    dumped, log = json.dumps(p), "\n".join(p["log"])
    h.test_result("a retry lists and logs only the unresolved findings that are open must-do items",
                  NO_PATH in log and "r0-1" not in p["items"] and "r0-2" not in dumped and NO_PATH_2 not in dumped,
                  dumped)

    # progress stored before this change still holds the entry as it was written
    p["items"]["r0-3"]["files"] = ["src/a.py, src/b.py (test mod)"]
    units = fix._Stage(b.ctx, p).units()
    h.test_result("a combined entry in stored fix progress is resolved when units are built",
                  [u["files"] for u in units] == [["src/a.py", "src/b.py"]], str(units))


def scenario_unresolved_keeps_unit_ids() -> None:
    b = Box("ff-ids", ["src/a.py"])
    p = fix._fresh(b.ctx)
    good = p["items"]["r0-1"]
    # stored progress: r0-9 comes first and its entry no longer resolves; r0-1 is the next unit and is not done
    p["items"] = {"r0-9": dict(good, id="r0-9", files=[NO_PATH]), "r0-1": good}
    p["todo"] = ["r0-9", "r0-1"]
    b.flow.set_data(fix.PROGRESS, p)
    units = fix._Stage(b.ctx, p).units()
    ids = [u["id"] for u in units]
    h.test_result("a stored unresolved item is dropped, its unit's id is not reused, and the other unit keeps its id",
                  ids == ["a1-2"] and all("r0-9" not in u["ids"] for u in units)
                  and [u["entry"] for u in p.get("unresolved") or []] == [NO_PATH]
                  and "r0-9" not in p["todo"] and "r0-9" not in p["fixed"]
                  and any(NO_PATH in x for x in p["log"]), repr((ids, p.get("unresolved"), p["todo"])))

    b.script([{"role": "fixer", "label": "unit-a1-2", "write_files": {"src/a.py": "x = 1\n"}, "output": DONE},
              {"role": "fix_verify", "output": {"results": [
                  {"finding_id": "r0-1", "addressed": True, "evidence": "ev"}]}}])
    try:
        out = fix.run(b.ctx).kind
    except FlowStop as stop:
        out = "stop: %s %s" % (stop.cls, stop.reason)
    rounds = b.flow.data("fix").get("rounds") or [{}]
    h.test_result("the round record lists the unresolved item under open and the other item as fixed",
                  out == "done" and "r0-9" in (rounds[-1].get("open") or []) and rounds[-1].get("fixed") == ["r0-1"],
                  "%s %s" % (out, rounds))


def scenario_gate_card_names_unresolved() -> None:
    rows = [{"id": "r0-9", "source": "answer", "text": "Title r0-9", "severity": "high", "status": "open",
             "reason": "", "disposition": "", "issue": None}]
    card = fix.gate_question("mustdo-1-1", rows, False, "", [fix._unresolved_text("r0-9", NO_PATH, "is not a path")])
    h.test_result("the must-do card names the unresolved entry and does not recommend a bare retry",
                  NO_PATH in card["context"] and card["recommended"] != fix.GATE_RETRY, repr(card["recommended"]))


scenario_round()
scenario_retry_and_stored_progress()
scenario_unresolved_keeps_unit_ids()
scenario_gate_card_names_unresolved()

if __name__ == "__main__":
    h.summarize_and_exit()
