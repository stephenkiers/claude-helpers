#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/fix.py: grouping, the verify and second-round loop, send-back notes,
re-entry, healing a red check, and the protected-path rule (PLAN.md section 7.6). Fake claude binary only.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
HOME = TMP / "home"
os.environ["FLOW3_HOME"] = str(HOME)
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)

from _test_harness import Harness  # noqa: E402
from _template_repo import fresh_repo  # noqa: E402

from scripts.flow3 import context, gitops, heal, runner  # noqa: E402
from scripts.flow3 import finding_summary  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import fix, review, work  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)  # restored before the summary
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
_counter = {"n": 0}

CHECK_PY = '''
import sys
d = sys.argv[1]
with open(d + "/runs", "a") as fh:
    fh.write("x\\n")
lines = []
try:
    lines = [x for x in open(d + "/results").read().split("\\n") if x]
except OSError:
    pass
cur = lines.pop(0) if lines else "pass"
open(d + "/results", "w").write("\\n".join(lines) + "\\n")
if cur == "pass":
    sys.exit(0)
print("FAILED tests/test_a.py::test_one - assert 1 == 2")
sys.exit(1)
'''


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def finding(fid: str, file: str, bucket: str = "doing_it", rnd: int = 0) -> Dict[str, Any]:
    return {"id": fid, "lens": "Uncle Bob", "file": file, "line": 3, "severity": "high", "title": "Title " + fid,
            "detail": "Detail " + fid, "suggestion": "Suggest " + fid, "status": "confirmed", "bucket": bucket}


class Box:
    def __init__(self, name: str, findings: Optional[List[Dict[str, Any]]] = None, notes: str = "",
                 spec: bool = False) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "spec").mkdir()
        (self.ctl / "check.py").write_text(CHECK_PY)
        check = "python3 %s/check.py %s" % (self.ctl, self.ctl)
        # The scripted results count check runs, including the confirm re-run, so it is pinned on (#983).
        yml = ["provider: local", "check:", "  fast: '%s'" % check, "  full: '%s'" % check, "  timeout_secs: 60",
               "  confirm_red: true", "budget:", "  soft_usd: 15.0", "  hard_usd: 40.0", "protected_paths: [docs/]"]
        # check.tests: with `spec` the same script against its own results file, ctl/spec/results; else always green.
        yml.insert(4, "  tests: 'python3 %s/check.py %s/spec {files}'" % (self.ctl, self.ctl) if spec
                   else "  tests: 'true {files}'")
        origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        files = {".claude/flow.yaml": "\n".join(yml) + "\n", "README.md": "hi\n", "docs/spec.md": "spec\n"}
        fresh_repo(TMP, origin, self.clone, files, set_head=True)  # flow.yaml embeds this case's ctl path
        self.flow = FlowDir.create(name, 1, "Ticket " + name, self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        base = gitops.head_sha(self.clone)
        self.flow.set_data("worktree", {"base_sha": base})
        fl = findings or []
        triage = {"doing_it": [{"finding_id": f["id"], "fix": "Do " + f["id"], "files": [f["file"]] if f["file"] else []}
                               for f in fl if f["bucket"] == "doing_it"],
                  "needs_you": [], "needs_measurement": [], "deferred": [], "gut_check": ""}
        self.flow.set_data("review", {"rounds": [{"round": 0, "from": base, "to": base, "findings": fl,
                                                  "triage": triage, "measurements": []}], "phase": "done"})
        if notes:
            self.flow.set_data("sendback", {"notes": notes, "handled": False})
        self.ctx = context.build(self.flow)
        self._log = self.ctl / "log-none.jsonl"

    def results(self, *lines: str) -> None:
        (self.ctl / "results").write_text("\n".join(lines) + "\n")

    def runs(self) -> int:
        p = self.ctl / "runs"
        return len(p.read_text().split()) if p.exists() else 0

    def spec_results(self, *lines: str) -> None:
        (self.ctl / "spec" / "results").write_text("\n".join(lines) + "\n")

    def spec_runs(self) -> int:
        p = self.ctl / "spec" / "runs"
        return len(p.read_text().split()) if p.exists() else 0

    def script(self, calls: List[Dict[str, Any]], default: Optional[Dict[str, Any]] = None) -> None:
        _counter["n"] += 1
        path = self.ctl / ("script%d.json" % _counter["n"])
        doc: Dict[str, Any] = {"calls": calls}
        if default is not None:
            doc["default"] = default
        path.write_text(json.dumps(doc))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(path)
        self._log = self.ctl / ("log%d.jsonl" % _counter["n"])
        os.environ["FLOW3_FAKE_LOG"] = str(self._log)

    def launches(self) -> List[Dict[str, Any]]:
        if not self._log.exists():
            return []
        return [json.loads(x) for x in self._log.read_text().splitlines() if x.strip()]

    def labels(self) -> List[str]:
        return [str(x.get("label")) for x in self.launches()]

    def subjects(self) -> List[str]:
        return sh(["git", "log", "--format=%s"], self.clone).splitlines()

    def rounds(self) -> List[Dict[str, Any]]:
        return list(self.flow.data("fix").get("rounds") or [])


DONE = {"status": "done", "summary": "did it"}


def w(label: str, rel: str, text: str = "x = 1\n", role: str = "fixer") -> Dict[str, Any]:
    return {"role": role, "label": label, "write_files": {rel: text}, "output": DONE}


def verdicts(*pairs: Any) -> Dict[str, Any]:
    return {"role": "fix_verify", "output": {"results": [
        {"finding_id": fid, "addressed": ok, "evidence": "ev-" + fid} for fid, ok in pairs]}}


h = Harness("flow3 fix tests")

# -- grouping ---------------------------------------------------------------------------------
items = [{"id": "f1", "files": ["a.py"]}, {"id": "f2", "files": ["b.py"]}, {"id": "f3", "files": ["a.py", "c.py"]},
         {"id": "f4", "files": []}, {"id": "f5", "files": ["c.py"]}, {"id": "f6", "files": []}]
units = fix.group_units(items, "u")
h.test_result("findings sharing a file (transitively) form one unit; each file-less finding is its own",
              [(u["ids"], u["files"]) for u in units] == [
                  (["f1", "f3", "f5"], ["a.py", "c.py"]), (["f2"], ["b.py"]), (["f4"], []), (["f6"], [])],
              str(units))
bridge = fix.group_units([{"id": "x", "files": ["a"]}, {"id": "y", "files": ["b"]}, {"id": "z", "files": ["a", "b"]}], "u")
h.test_result("a finding that bridges two groups merges them", len(bridge) == 1 and sorted(bridge[0]["ids"]) == ["x", "y", "z"],
              str(bridge))

# -- a happy round ----------------------------------------------------------------------------
b = Box("happy", [finding("r0-1", "src/a.py"), finding("r0-2", "src/b.py"), finding("r0-3", "src/c.py", "deferred"),
                  finding("r0-4", "src/d.py", "needs_you")])
b.script([w("unit-a1-1", "src/a.py"), w("unit-a1-2", "src/b.py"), verdicts(("r0-1", True), ("r0-2", True))])
res = fix.run(b.ctx)
h.test_result("a round fixes each doing_it finding in its own unit, then verifies once",
              res.kind == "done" and b.labels() == ["unit-a1-1", "unit-a1-2", "fix-verify-1"], str(b.labels()))
r = b.rounds()
h.test_result("data.fix records review_round, fixed ids, no open ids, and the head",
              len(r) == 1 and r[0]["review_round"] == 0 and r[0]["fixed"] == ["r0-1", "r0-2"] and r[0]["open"] == []
              and r[0]["head"] == gitops.head_sha(b.clone), str(r))
h.test_result("each unit made a plain commit", len([s for s in b.subjects() if s.startswith("flow3 #1 fix a1-")]) == 2,
              str(b.subjects()))
h.test_result("review.open_findings no longer lists the fixed findings", review.open_findings(b.flow) == [])
h.test_result("working state is cleared and a record exists", b.flow.data("fix_progress") == {}
              and any("fix" in p.name for p in b.flow.path.rglob("*")))
vp = [x for x in b.launches() if x["label"] == "fix-verify-1"][0]["prompt"]
h.test_result("the verify prompt carries both findings and the diff of the fix",
              "r0-1" in vp and "r0-2" in vp and "src/a.py" in vp and "r0-3" not in vp)
up = b.launches()[0]["prompt"]
h.test_result("a unit prompt holds its finding text and the protected path",
              "Detail r0-1" in up and "Do r0-1" in up and "docs/" in up and "Detail r0-2" not in up)

# -- a second round ---------------------------------------------------------------------------
b = Box("second", [finding("r0-1", "src/a.py"), finding("r0-2", "src/b.py")])
b.script([w("unit-a1-1", "src/a.py"), w("unit-a1-2", "src/b.py"), verdicts(("r0-1", True), ("r0-2", False)),
          w("unit-a2-1", "src/b.py", "x = 2\n"), verdicts(("r0-2", True))])
res = fix.run(b.ctx)
h.test_result("an unaddressed finding gets one more round and a second verify",
              res.kind == "done" and b.labels() == ["unit-a1-1", "unit-a1-2", "fix-verify-1", "unit-a2-1", "fix-verify-2"],
              str(b.labels()))
r = b.rounds()
h.test_result("both end up fixed and nothing is open", r[0]["fixed"] == ["r0-1", "r0-2"] and r[0]["open"] == []
              and review.open_findings(b.flow) == [], str(r))
p2 = [x for x in b.launches() if x["label"] == "unit-a2-1"][0]["prompt"]
h.test_result("the second-round prompt covers only the missed finding and says why it was missed",
              "Detail r0-2" in p2 and "Detail r0-1" not in p2 and "ev-r0-2" in p2)

# -- still unaddressed ------------------------------------------------------------------------
b = Box("open", [finding("r0-1", "src/a.py"), finding("r0-2", "src/b.py")])
b.script([w("unit-a1-1", "src/a.py"), w("unit-a1-2", "src/b.py"), verdicts(("r0-1", True), ("r0-2", False)),
          w("unit-a2-1", "src/b.py", "x = 2\n"), verdicts(("r0-2", False))])
res = fix.run(b.ctx)
r = b.rounds()
h.test_result("after two rounds a still-unaddressed finding is recorded open, with no third round",
              res.kind == "done" and r[0]["fixed"] == ["r0-1"] and r[0]["open"] == ["r0-2"]
              and b.labels().count("fix-verify-2") == 1 and len(b.launches()) == 5, str(r))
op = review.open_findings(b.flow)
h.test_result("review.open_findings reports it as not fixed",
              [(f["id"], f["reason"]) for f in op] == [("r0-2", "not fixed")], str(op))

# -- a fixer that cannot finish leaves its findings open; it does not stop the flow ------------
PART = {"status": "partial", "summary": "did the part I may", "remaining": ["the test file is protected"]}
b = Box("unfinished", [finding("r0-1", "src/a.py"), finding("r0-2", "src/a.py")])
part = {"role": "fixer", "write_files": {"src/a.py": "x = 1\n"}, "output": PART}
b.script([part, part, verdicts(("r0-1", True), ("r0-2", False)), part, part, verdicts(("r0-2", False))])
try:
    res = fix.run(b.ctx)
    stopped: Optional[FlowStop] = None
except FlowStop as exc:
    stopped = exc
r = b.rounds()
h.test_result("an unfinished fixer is not a stop: the verifier rules and the rest stays open",
              stopped is None and res.kind == "done" and r[0]["fixed"] == ["r0-1"] and r[0]["open"] == ["r0-2"],
              "%s %s" % (stopped, r))
h.test_result("its partial work is kept", (b.clone / "src" / "a.py").exists()
              and any("(partial)" in x for x in b.subjects()), str(b.subjects()))

# -- send-back notes --------------------------------------------------------------------------
b = Box("sendback", [], notes="Please rename the helper in src/a.py to something clearer.")
b.script([w("unit-sendback", "src/a.py"), verdicts(("sb1-1", True))])
res = fix.run(b.ctx)
h.test_result("send-back notes become one unit, and the verifier rules on each point",
              res.kind == "done" and b.labels() == ["unit-sendback", "fix-verify-1"], str(b.labels()))
h.test_result("the notes are marked handled once the verifier rules every point fixed",
              b.flow.data("sendback")["handled"] is True and b.flow.data("sendback")["items"] == ["sb1-1"]
              and any("fix sendback" in s for s in b.subjects()), str(b.flow.data("sendback")))
sp = b.launches()[0]["prompt"]
h.test_result("the prompt shows the notes as data and allows any file but protected ones",
              "rename the helper" in sp and "Any file except the protected paths" in sp)
h.test_result("the round entry is empty of finding ids", b.rounds()[0]["fixed"] == [] and b.rounds()[0]["open"] == []
              and b.rounds()[0]["sendback_fixed"] == ["sb1-1"], str(b.rounds()))

b = Box("sendback-mixed", [finding("r0-1", "src/a.py")], notes="Also tidy the README.")
b.script([w("unit-a1-1", "src/a.py"), w("unit-sendback", "README.md"), verdicts(("r0-1", True), ("sb1-1", True))])
fix.run(b.ctx)
h.test_result("notes and findings run together: finding units, then the notes unit, then one verify",
              b.labels() == ["unit-a1-1", "unit-sendback", "fix-verify-1"] and b.flow.data("sendback")["handled"] is True,
              str(b.labels()))

b = Box("sendback-two", [], notes="- Rename the helper in src/a.py.\n- Add a docstring to src/b.py.")
b.script([w("unit-sendback", "src/a.py"), verdicts(("sb1-1", True), ("sb1-2", False)),
          w("unit-sendback-a2", "src/b.py"), verdicts(("sb1-2", False))])
res = fix.run(b.ctx)
h.test_result("a send-back point the verifier rules unfixed keeps the send-back unhandled and stops at the gate",
              res.kind == "needs_human" and b.flow.data("sendback")["handled"] is False
              and b.rounds()[0]["sendback_fixed"] == ["sb1-1"] and b.rounds()[0]["sendback_open"] == ["sb1-2"],
              "%s %s %s" % (res, b.flow.data("sendback"), b.rounds()))

# -- nothing to fix ---------------------------------------------------------------------------
b = Box("nothing", [finding("r0-1", "src/c.py", "deferred")])
b.script([])
res = fix.run(b.ctx)
h.test_result("nothing to fix returns done at once and records an empty round",
              res.kind == "done" and b.launches() == [] and b.rounds()[0]["fixed"] == [] and b.rounds()[0]["open"] == []
              and b.rounds()[0]["review_round"] == 0, str(b.rounds()))

b = Box("already", [finding("r0-1", "src/a.py")])
b.flow.set_data("fix", {"rounds": [{"review_round": 0, "fixed": ["r0-1"], "open": [], "head": "x"}]})
b.script([])
fix.run(b.ctx)
h.test_result("a finding an earlier fix round fixed is not fixed again", b.launches() == [] and len(b.rounds()) == 2)

# -- protected path, then re-entry ------------------------------------------------------------
b = Box("protected", [finding("r0-1", "src/a.py"), finding("r0-2", "src/b.py")])
b.script([w("unit-a1-1", "src/a.py"),
          {"role": "fixer", "label": "unit-a1-2", "write_files": {"docs/spec.md": "changed\n"}, "output": DONE},
          {"role": "fixer", "label": "unit-a1-2", "write_files": {"docs/spec.md": "changed again\n"}, "output": DONE}])
stop = None
try:
    fix.run(b.ctx)
except FlowStop as exc:
    stop = exc
h.test_result("writing a protected path twice is refused as a protected stop with a reason",
              stop is not None and stop.cls == "protected" and stop.reason.strip() != ""
              and (b.clone / "docs/spec.md").read_text() == "spec\n", str(stop and (stop.cls, stop.reason)))
h.test_result("the first unit is remembered as done", b.flow.data("fix_progress")["units"]["a1-1"].get("done") is True)
b.script([w("unit-a1-2", "src/b.py"), verdicts(("r0-1", True), ("r0-2", True))])
res = fix.run(b.ctx)
h.test_result("re-entry does not redo the finished unit",
              res.kind == "done" and b.labels() == ["unit-a1-2", "fix-verify-1"] and b.rounds()[0]["fixed"] == ["r0-1", "r0-2"],
              str(b.labels()))

# -- a red check the fixer heals --------------------------------------------------------------
b = Box("heal", [finding("r0-1", "src/a.py")])
b.results("fail", "fail", "pass")
b.script([w("unit-a1-1", "src/a.py"), w("fix-r1", "src/a.py", "x = 3\n"), verdicts(("r0-1", True))])
res = fix.run(b.ctx)
h.test_result("a red check after a unit is healed by a fixer round, then the verify runs",
              res.kind == "done" and b.labels() == ["unit-a1-1", "fix-r1", "fix-verify-1"]
              and b.rounds()[0]["fixed"] == ["r0-1"], str(b.labels()))

# -- a fixer's question parks, then resumes ---------------------------------------------------
b = Box("ask", [finding("r0-1", "src/a.py")])
q = {"id": "q1", "question": "Which name?", "context": "Naming a helper.", "kind": "risk", "reversible": True,
     "risk": "Wrong name renames a public helper.", "recommended": "a",
     "options": [{"id": "a", "label": "A", "consequence": "Uses A."}, {"id": "b", "label": "B", "consequence": "Uses B."}]}
b.script([{"role": "fixer", "label": "unit-a1-1", "output": {"status": "needs_answers", "summary": "asked",
                                                              "questions": [q]}}])
res = fix.run(b.ctx)
h.test_result("a fixer's question parks the stage", res.kind == "needs_human" and b.rounds() == [], str(res))
from scripts.flow3 import questions  # noqa: E402
questions.apply_reply(b.ctx, "q1: a")
b.script([w("unit-a1-1-answers", "src/a.py"), verdicts(("r0-1", True))])
res = fix.run(b.ctx)
h.test_result("after the answer the worker resumes and the round completes",
              res.kind == "done" and b.rounds()[0]["fixed"] == ["r0-1"], str(b.labels()))

# -- a finding in a protected file is left open, never sent to a fixer ------------------------
def allowed_of(prompt: str) -> str:
    return prompt.split("## Files you may change (and no others)")[1].split("## Protected paths")[0]


# #1067: a finding naming only a spec test releases it automatically; an edit that weakens it is put back.
SPEC_PY = "def test_a():\n    assert f() == 1\n"


def spec_box(name: str) -> Box:
    box = Box(name, [finding("r0-1", "tests/spec_test.py"), finding("r0-2", "src/b.py")])
    (box.clone / "tests").mkdir(exist_ok=True)
    (box.clone / "tests" / "spec_test.py").write_text(SPEC_PY)
    sh(["git", "add", "-A"], box.clone)
    sh(["git", "commit", "-q", "-m", "spec"], box.clone)
    box.flow.set("protected", ["tests/spec_test.py"])
    return box


b = spec_box("auto-tighten")
b.script([w("unit-a1-1", "tests/spec_test.py", SPEC_PY + "    assert f() > 0\n"), w("unit-a1-2", "src/b.py"),
          verdicts(("r0-1", True), ("r0-2", True))])
res = fix.run(b.ctx)
h.test_result("an automatic release: the fixer's edit adding an assertion is kept and the finding is fixed",
              res.kind == "done" and b.rounds()[0]["fixed"] == ["r0-1", "r0-2"]
              and "f() > 0" in (b.clone / "tests" / "spec_test.py").read_text()
              and b.rounds()[0]["spec_auto_edited"] == ["tests/spec_test.py"], str(b.rounds()))

b = spec_box("auto-weaken")
b.script([w("unit-a1-1", "tests/spec_test.py", "def test_a():\n    f()\n"), w("unit-a1-2", "src/b.py"),
          verdicts(("r0-2", True))])
res = fix.run(b.ctx)
rnd0 = b.rounds()[0]
h.test_result("an automatic release: an edit deleting an assertion is put back and the finding is left open",
              res.kind == "done" and (b.clone / "tests" / "spec_test.py").read_text() == SPEC_PY
              and rnd0["fixed"] == ["r0-2"] and rnd0["open"] == ["r0-1"]
              and "spec test edit reverted: it would weaken the test" in rnd0["reasons"].get("r0-1", "")
              and "r0-1" not in [x for x in b.launches() if x["label"] == "fix-verify-1"][0]["prompt"], str(rnd0))
h.test_result("the merge gate lists it open with the reverted reason",
              [f["id"] for f in review.open_findings(b.flow)] == ["r0-1"]
              and "spec test edit reverted" in finding_summary.open_reason("r0-1", rnd0), str(rnd0))

b = Box("prot-config", [finding("r0-1", "docs/spec.md")])
b.script([])
fix.run(b.ctx)
h.test_result("a path from protected_paths in flow.yaml blocks the same way",
              b.launches() == [] and b.rounds()[0]["open"] == ["r0-1"], str(b.rounds()))

b = Box("prot-plus-normal", [finding("r0-1", "docs/spec.md"), finding("r0-2", "src/b.py")])
b.script([w("unit-a1-1", "src/b.py"), verdicts(("r0-2", True))])
res = fix.run(b.ctx)
h.test_result("a protected-only finding beside a normal one: the normal one is fixed, the protected one is open",
              res.kind == "done" and b.labels() == ["unit-a1-1", "fix-verify-1"] and b.rounds()[0]["fixed"] == ["r0-2"]
              and b.rounds()[0]["open"] == ["r0-1"], str((b.labels(), b.rounds())))
vp = [x for x in b.launches() if x["label"] == "fix-verify-1"][0]["prompt"]
h.test_result("the verify call does not see the blocked finding", "r0-1" not in vp)

# After the last review round every doing_it finding is fixed, as after an earlier round; a send-back too.
b = Box("capped", [finding("r0-1", "src/a.py"), finding("r0-2", "src/b.py")])
rd = b.flow.data("review")
rd["rounds"][0]["last_round"] = True
rd["rounds"][0]["answers"] = {"r0-2": {"option_id": "fix", "source": "human", "text": "fix it"},
                              "r0-1": {"option_id": "fix", "source": "assumed", "text": "fix"}}
b.flow.set_data("review", rd)
h.test_result("last round: every doing_it finding is a candidate, not only the human-answered one",
              [i["id"] for i in fix.candidates(b.ctx)[1]] == ["r0-1", "r0-2"], str(fix.candidates(b.ctx)))
b.flow.set_data("sendback", {"notes": "do them all", "handled": False})
h.test_result("last round with a send-back: every doing_it finding is a candidate",
              [i["id"] for i in fix.candidates(b.ctx)[1]] == ["r0-1", "r0-2"], str(fix.candidates(b.ctx)))

# #767: a finding filed against one file whose fix lies in another file its text names may edit that file too.
named = finding("r0-1", "src/a.py")
named["detail"] = "The numbering in src/a.py comes from README.md; docs/spec.md and .claude/flow.yaml repeat it."
b = Box("text-named", [named])
h.test_result("#767: a repo file named in the finding's text joins the fixer's files; protected ones do not",
              fix.candidates(b.ctx)[1][0]["files"] == ["src/a.py", "README.md"], str(fix.candidates(b.ctx)))
b.script([w("unit-a1-1", "README.md", "renumbered\n"), verdicts(("r0-1", True))])
try:
    res = fix.run(b.ctx)
    got = (res.kind, b.rounds()[0]["fixed"], b.clone.joinpath("README.md").read_text())
except FlowStop as stop:
    got = ("stop", stop.cls, stop.reason)
h.test_result("#767: the fixer's edit to that file is kept and the finding is fixed",
              got == ("done", ["r0-1"], "renumbered\n"), str(got))

mixed = finding("r0-1", "src/a.py")
b = Box("prot-mixed", [mixed])
b.flow.set("protected", ["tests/spec_test.py"])
rd = b.flow.data("review")
rd["rounds"][0]["triage"]["doing_it"][0]["files"] = ["src/a.py", "tests/spec_test.py"]
rd["rounds"][0]["answers"] = {"r0-1": {"option_id": "fix", "source": "human", "text": "Let a fixer edit the test"}}
b.flow.set_data("review", rd)
b.script([w("unit-a1-1", "src/a.py"), verdicts(("r0-1", True))])
res = fix.run(b.ctx)
al = allowed_of(b.launches()[0]["prompt"]) if b.launches() else ""
h.test_result("#1067: a human `fix` on a finding naming src.py and a spec test gives its unit both, the spec released",
              res.kind == "done" and "src/a.py" in al and "tests/spec_test.py" in al and b.rounds()[0]["open"] == []
              and "tests/spec_test.py" not in b.launches()[0]["prompt"].split("## Protected paths")[1], al)

# -- one check per attempt, not one per fix unit (#571) ------------------------------------------
b = Box("onecheck", [finding("r0-1", "src/a.py"), finding("r0-2", "src/b.py"), finding("r0-3", "src/c.py")])
b.script([w("unit-a1-1", "src/a.py"), w("unit-a1-2", "src/b.py"), w("unit-a1-3", "src/c.py"),
          verdicts(("r0-1", True), ("r0-2", True), ("r0-3", True))])
res = fix.run(b.ctx)
h.test_result("three fix units, one check, run after the last of them",
              res.kind == "done" and b.runs() == 1 and b.rounds()[0]["open"] == [], "runs=%d" % b.runs())

b = Box("onecheck-red", [finding("r0-1", "src/a.py"), finding("r0-2", "src/b.py")])
b.results("fail", "fail", "pass")
b.script([w("unit-a1-1", "src/a.py"), w("unit-a1-2", "src/b.py"), w("fix-r1", "src/a.py", "x = 7\n"),
          verdicts(("r0-1", True), ("r0-2", True))])
res = fix.run(b.ctx)
fr = [x for x in b.launches() if x["label"] == "fix-r1"]
h.test_result("a red check after the fixes gets a fixer that may edit any of the fixed files",
              res.kind == "done" and b.runs() == 3 and len(fr) == 1
              and "src/a.py" in allowed_of(fr[0]["prompt"]) and "src/b.py" in allowed_of(fr[0]["prompt"]),
              "runs=%d %s" % (b.runs(), b.labels()))

# -- a fixer that cannot fix from here (#572) ----------------------------------------------------
b = Box("blocked", [finding("r0-1", "src/a.py"), finding("r0-2", "src/b.py")])
b.script([{"role": "fixer", "label": "unit-a1-1",
           "output": {"status": "blocked", "summary": "could not",
                      "blocked": {"reason": "The schema is generated; I cannot run the generator.",
                                  "needs": "shell", "what": "make schema"}}},
          w("unit-a1-2", "src/b.py"), verdicts(("r0-2", True))])
res = fix.run(b.ctx)
launched = [x for x in b.launches() if x["label"] == "unit-a1-1"]
log = (b.flow.path / "journal.md").read_text()
h.test_result("a blocked fixer is launched once: no retry on a stronger model",
              len(launched) == 1 and "unit-a1-2" in b.labels(), str(b.labels()))
h.test_result("the other fix still lands and the blocked finding stays open, with the fixer's reason kept",
              res.kind == "done" and "r0-1" in b.rounds()[-1]["open"] and "r0-2" not in b.rounds()[-1]["open"]
              and "make schema" in log and "I cannot run the generator." in log, str(b.rounds()))

# -- F9: check_attempt branches ------------------------------------------------------------------
# Test check_attempt branch 1: fixer succeeds, check passes
b1 = Box("check_attempt_pass", [finding("r0-1", "src/a.py")])
b1.results("fail", "pass")  # First run fails, fixer succeeds, check passes
b1.script([w("unit-a1-1", "src/a.py"), w("fix-r1", "src/a.py", "x = 1\n"),
           verdicts(("r0-1", True))])
res1 = fix.run(b1.ctx)
h.test_result("F9: check_attempt branch 1 - fixer fixes check and it passes",
              res1.kind == "done" and b1.runs() == 2 and b1.rounds()[0]["open"] == [],
              "runs=%d, rounds=%s" % (b1.runs(), b1.rounds()))

# Test check_attempt branch 2: fixer blocked (raises Blocked exception)
# When a fixer is blocked, the check is still attempted by the fix step
b2 = Box("check_attempt_blocked", [finding("r0-1", "src/a.py")])
b2.results("fail", "fail")  # Fixer blocked, check runs but fails
b2.script([w("unit-a1-1", "src/a.py"),
           {"role": "fixer", "label": "fix-r1",
            "output": {"status": "blocked", "summary": "cannot fix",
                       "blocked": {"reason": "Need a tool", "needs": "environment", "what": "npm"}}},
           verdicts(("r0-1", False)),  # Finding stays open after blocked fixer
           w("unit-a2-1", "src/a.py"),
           {"role": "fixer", "label": "fix-r1",
            "output": {"status": "blocked", "summary": "cannot fix",
                       "blocked": {"reason": "Need a tool", "needs": "environment", "what": "npm"}}},
           verdicts(("r0-1", False))])
res2 = fix.run(b2.ctx)
# When fixer is blocked, the check still runs but stays red, finding remains open
h.test_result("F9: check_attempt branch 2 - fixer blocked, check still attempted",
              res2.kind == "done" and "r0-1" in b2.rounds()[-1]["open"] and b2.runs() == 2,
              "runs=%d, open=%s" % (b2.runs(), b2.rounds()[-1].get("open", [])))

# -- a spec test the human released: one fixer may edit it, for that unit only --------------------
def human_fix(box: Box, fid: str, source: str = "human") -> None:
    d = box.flow.data("review")
    d["rounds"][0]["answers"] = {fid: {"option_id": "fix", "source": source, "text": "Let a fixer edit the test"}}
    box.flow.set_data("review", d)


b = Box("spec-released", [finding("r0-1", "tests/spec_test.py"), finding("r0-2", "src/b.py")])
b.flow.set("protected", ["tests/spec_test.py"])
human_fix(b, "r0-1")
b.script([w("unit-a1-1", "tests/spec_test.py", "def test_a():\n    assert 1 == 1\n"), w("unit-a1-2", "src/b.py"),
          verdicts(("r0-1", True), ("r0-2", True))])
res = fix.run(b.ctx)
prompts_by = {x["label"]: x["prompt"] for x in b.launches()}
h.test_result("a human `fix` on a spec-test finding lets that unit's fixer edit the spec test",
              res.kind == "done" and b.rounds()[0]["fixed"] == ["r0-1", "r0-2"] and b.rounds()[0]["open"] == []
              and "tests/spec_test.py" in allowed_of(prompts_by["unit-a1-1"])
              and "tests/spec_test.py" not in prompts_by["unit-a1-1"].split("## Protected paths")[1].split("##")[0]
              and "assert 1 == 1" in (b.clone / "tests" / "spec_test.py").read_text(),
              str((b.labels(), b.rounds())))
h.test_result("the release ends with the unit: the next unit sees the spec test protected again",
              "tests/spec_test.py" in prompts_by["unit-a1-2"].split("## Protected paths")[1]
              and "tests/spec_test.py" not in allowed_of(prompts_by["unit-a1-2"])
              and "tests/spec_test.py" in work.protected_paths(b.ctx), "")

b = Box("spec-released-stop", [finding("r0-1", "tests/spec_test.py")])
b.flow.set("protected", ["tests/spec_test.py"])
human_fix(b, "r0-1")
b.script([{"role": "fixer", "label": "unit-a1-1", "output": {"status": "done", "summary": "did it"},
           "write_files": {"tests/spec_test.py": "def test_a():\n    pass\n", "docs/x.md": "touched a protected path\n"}}],
         default={"role": "fixer", "label": "unit-a1-1", "output": {"status": "done", "summary": "did it"},
                  "write_files": {"docs/x.md": "touched a protected path\n"}})
stop: Optional[FlowStop] = None
try:
    fix.run(b.ctx)
except FlowStop as exc:
    stop = exc
live = [x["prompt"] for x in b.launches() if x["label"] == "unit-a1-1"]
h.test_result("the release was live while the unit ran: its fixer may edit the spec test",
              len(live) >= 1 and "tests/spec_test.py" in allowed_of(live[0]), str(b.labels()))
h.test_result("the unit stopped as protected, caused by the out-of-unit write to docs/x.md",
              stop is not None and stop.cls == "protected" and "docs/x.md" in stop.reason, str(stop and (stop.cls, stop.reason)))
h.test_result("a fix unit that stops leaves the release cleared: the spec test is protected again",
              stop is not None and "tests/spec_test.py" not in stop.reason
              and "tests/spec_test.py" in work.protected_paths(b.ctx)
              and work.released_paths(b.flow) == [],
              "stop=%s %s" % (stop and (stop.cls, stop.reason), work.released_paths(b.flow)))

b = Box("spec-not-human",[finding("r0-1", "tests/spec_test.py")])
b.flow.set("protected", ["tests/spec_test.py"])
human_fix(b, "r0-1", source="principle")
cand = fix.candidates(b.ctx)[1]
h.test_result("an answer that is not the human's own gives an automatic release, which the weakening check guards",
              [(i["release"], i["auto_release"]) for i in cand] == [(["tests/spec_test.py"], ["tests/spec_test.py"])],
              str(cand))

b = Box("config-never-released", [finding("r0-1", "docs/spec.md")])
b.flow.set("protected", ["docs/spec.md"])
human_fix(b, "r0-1")
b.script([])
fix.run(b.ctx)
h.test_result("a path the repo's flow.yaml protects is never released, even with a human `fix`",
              b.launches() == [] and b.rounds()[0]["open"] == ["r0-1"], str(b.rounds()))

# -- the flow's spec tests run alone after the fixes, beside the fast check -------------------------
b = Box("spec-after-fix", [finding("r0-1", "src/a.py")], spec=True)
b.flow.set_data("spec_tests", {"files": ["tests/spec_test.py"], "commit": "", "skipped": False})
b.script([w("unit-a1-1", "src/a.py"), verdicts(("r0-1", True))])
res = fix.run(b.ctx)
h.test_result("after the fix attempt the spec tests run once, alone", res.kind == "done" and b.spec_runs() == 1
              and b.runs() == 1, "spec=%d fast=%d" % (b.spec_runs(), b.runs()))

b = Box("spec-after-fix-none", [finding("r0-1", "src/a.py")], spec=True)
b.script([w("unit-a1-1", "src/a.py"), verdicts(("r0-1", True))])
fix.run(b.ctx)
h.test_result("a flow with no spec tests runs none", b.spec_runs() == 0)

b = Box("spec-red-healed", [finding("r0-1", "src/a.py")], spec=True)
b.flow.set_data("spec_tests", {"files": ["tests/spec_test.py"], "commit": "", "skipped": False})
b.spec_results("fail", "fail", "pass")  # a red is confirmed by one re-run before it counts
b.script([w("unit-a1-1", "src/a.py"), w("fix-r1", "src/a.py", "x = 2\n"), verdicts(("r0-1", True))])
res = fix.run(b.ctx)
h.test_result("red spec tests after a fix get one fixer round and a second run",
              res.kind == "done" and b.spec_runs() == 3 and "fix-r1" in b.labels(), str(b.labels()))

b = Box("spec-red-stays", [finding("r0-1", "src/a.py")], spec=True)
b.flow.set_data("spec_tests", {"files": ["tests/spec_test.py"], "commit": "", "skipped": False})
b.spec_results("fail", "fail", "fail", "fail")
b.script([w("unit-a1-1", "src/a.py"), w("fix-r1", "src/a.py", "x = 2\n")])
stop = None
try:
    fix.run(b.ctx)
except FlowStop as exc:
    stop = exc
h.test_result("spec tests still red after the fixer round stop the flow as a check stop",
              stop is not None and stop.cls == "check" and "the ticket's own tests" in stop.reason and b.spec_runs() == 4,
              str(stop))

# -- a fixer's resume hits the turn cap after every file is written (done_when wiring) ----------------
def fixer_question(qid: str, kind: str) -> Dict[str, Any]:
    return {"id": qid, "question": "Which name?", "context": "Naming a helper in src/a.py.", "kind": kind,
            "reversible": True, "risk": "Wrong name renames a public helper." if kind == "risk" else "",
            "recommended": "a",
            "options": [{"id": "a", "label": "A", "consequence": "Uses A."},
                        {"id": "b", "label": "B", "consequence": "Uses B."}]}


# (1) parked on a risk question; the answer arrives; the resume returns max_turns with the file written
b = Box("resume-done-parked", [finding("r0-1", "src/a.py")])
b.script([{"role": "fixer", "label": "unit-a1-1", "output": {"status": "needs_answers", "summary": "asked",
                                                              "questions": [fixer_question("q-park", "risk")]}},
          {"role": "fixer", "label": "unit-a1-1-answers", "mode": "max_turns",
           "write_files": {"src/a.py": "x = 2\n"}},
          verdicts(("r0-1", True))])
r_park = fix.run(b.ctx)
h.test_result("a fixer's risk question parks the stage before any resume", r_park.kind == "needs_human"
              and b.labels() == ["unit-a1-1"], "%s %s" % (r_park.kind, b.labels()))
questions.apply_reply(b.ctx, "q-park: a")
res = fix.run(b.ctx)
h.test_result("resumed with answers, a turn cap after the unit's files are written goes on to verify: "
              "one resume, no continuation, no escalation, the check runs, and the stage is done",
              res.kind == "done" and b.labels() == ["unit-a1-1", "unit-a1-1-answers", "fix-verify-1"]
              and b.labels().count("unit-a1-1-answers") == 1 and b.runs() == 1
              and b.rounds()[0]["fixed"] == ["r0-1"] and b.rounds()[0]["open"] == []
              and any("every file present" in str(e.get("action")) for e in b.flow.events() if e.get("kind") == "heal"),
              "%s %s runs=%d" % (res.kind, b.labels(), b.runs()))

# (2) the same outcome on the auto-answered resume: the question is bookkeeping (it asks to widen the
# unit), so the driver settles it without a card and the resume runs on its own
b = Box("resume-done-auto", [finding("r0-1", "src/a.py")])
auto_q = fixer_question("q-auto", "detail")
auto_q["options"][0] = {"id": "a", "label": "Widen the unit to cover src/b.py", "consequence": "Edits src/b.py too."}
b.script([{"role": "fixer", "label": "unit-a1-1", "output": {"status": "needs_answers", "summary": "asked",
                                                              "questions": [auto_q]}},
          {"role": "fixer", "label": "unit-a1-1-answers", "mode": "max_turns",
           "write_files": {"src/a.py": "x = 2\n"}},
          verdicts(("r0-1", True))])
res = fix.run(b.ctx)
h.test_result("an auto-answered resume with a turn cap after the unit's files are written goes on to verify: "
              "one resume, no continuation, no escalation, the check runs, and the stage is done",
              res.kind == "done" and b.labels() == ["unit-a1-1", "unit-a1-1-answers", "fix-verify-1"]
              and b.labels().count("unit-a1-1-answers") == 1 and b.runs() == 1
              and b.rounds()[0]["fixed"] == ["r0-1"] and b.rounds()[0]["open"] == []
              and any("every file present" in str(e.get("action")) for e in b.flow.events() if e.get("kind") == "heal"),
              "%s %s runs=%d" % (res.kind, b.labels(), b.runs()))

# -- the light path (#945): done says whether the round fixed was the last review round ---------


def _mark_last(box: Box, last: bool) -> None:
    d = box.flow.data("review")
    d["rounds"][-1]["last_round"] = last
    box.flow.set_data("review", d)


for label, last, want in (("after a last round", True, True), ("after an earlier round", False, False)):
    b = Box("after-last-%s" % str(last).lower(), [finding("r0-1", "src/a.py")])
    _mark_last(b, last)
    b.script([w("unit-a1-1", "src/a.py"), verdicts(("r0-1", True))])
    res = fix.run(b.ctx)
    h.test_result("after_last_review is %s %s" % (want, label),
                  res.kind == "done" and res.info == {"after_last_review": want}, str(res))

b = Box("after-last-nothing", [finding("r0-1", "src/a.py", "deferred")])
_mark_last(b, True)
res = fix.run(b.ctx)
h.test_result("after_last_review is true when the last round left nothing to fix",
              res.kind == "done" and res.info == {"after_last_review": True}, str(res))

b = Box("after-last-old", [finding("r0-1", "src/a.py", "deferred")])
res = fix.run(b.ctx)
h.test_result("after_last_review is false for a review round with no last_round recorded",
              res.kind == "done" and res.info == {"after_last_review": False}, str(res))

b = Box("after-last-sendback", [], notes="Rename the helper in src/a.py.")
_mark_last(b, True)
b.script([w("unit-sendback", "src/a.py"), verdicts(("sb1-1", True))])
res = fix.run(b.ctx)
h.test_result("after_last_review is false when a send-back drove the fix, even after a last round",
              res.kind == "done" and res.info == {"after_last_review": False}, str(res))

# -- "finish" from the merge gate (#1176): every open fix item, all rounds, on the chosen model, not reviewed ----

b = Box("finish", [finding("r0-1", "src/a.py")])
d = b.flow.data("review")
d["rounds"].append({"round": 1, "from": "x", "to": "x", "findings": [finding("r1-1", "README.md", rnd=1)],
                    "triage": {"doing_it": [{"finding_id": "r1-1", "fix": "Do r1-1", "files": ["README.md"]}],
                               "needs_you": [], "needs_measurement": [], "deferred": [], "gut_check": ""},
                    "measurements": [], "last_round": True})
b.flow.set_data("review", d)
_, items, _ = fix.candidates(b.ctx)
_, items_all, _ = fix.candidates(b.ctx, all_rounds=True)
h.test_result("candidates takes the latest round only, or every round for a finish",
              [i["id"] for i in items] == ["r1-1"] and sorted(i["id"] for i in items_all) == ["r0-1", "r1-1"],
              str([i["id"] for i in items_all]))
b.flow.set_data("finish", {"model": "sonnet", "done": False})
fresh = fix._fresh(b.ctx)
h.test_result("a pending finish makes the round a finish round on the chosen model",
              fresh["finish"] == "sonnet" and sorted(fresh["items"]) == ["r0-1", "r1-1"], str(fresh["finish"]))
b.flow.set_data("finish", {"model": "sonnet", "done": True})
h.test_result("a finished finish no longer widens the round", fix._fresh(b.ctx)["finish"] == "",
              str(b.flow.data("finish")))
b = Box("finish-empty", [finding("r0-1", "src/a.py", "deferred")])
b.flow.set_data("finish", {"model": "sonnet", "done": False})
res = fix.run(b.ctx)
h.test_result("a finish with nothing open ships (after_last_review) and is marked done",
              res.kind == "done" and res.info == {"after_last_review": True}
              and b.flow.data("finish") == {"model": "sonnet", "done": True}
              and b.flow.data("fix")["rounds"][-1].get("finished_by") == "sonnet",
              str(res) + str(b.flow.data("finish")))

# -- the must-do list and its pre-ship gate (#1176) --------------------------------------------
from scripts.flow3 import human_steps, mustdo  # noqa: E402
from scripts.flow3.types import Answer  # noqa: E402


def gate_cards(box: Box) -> List[Dict[str, Any]]:
    batch = questions.open_batch(box.flow) or {}
    return [c for c in batch.get("cards", []) if c.get("status") == "open"]


def parked(name: str) -> Box:
    """A box whose last review round left r0-1 unfixed after both attempts: the gate is waiting on one card."""
    bx = Box(name, [finding("r0-1", "src/a.py")])
    _mark_last(bx, True)
    bx.flow.set_data("mustdo", {"items": [{"id": "r0-1", "source": "answer", "text": "Title r0-1", "severity": "high",
                                           "status": "open", "reason": "", "disposition": "", "issue": None}]})
    bx.script([w("unit-a1-1", "src/a.py"), verdicts(("r0-1", False)), w("unit-a2-1", "src/a.py"),
               verdicts(("r0-1", False))])
    bx.parked = fix.run(bx.ctx)  # type: ignore[attr-defined]
    return bx


def status(box: Box) -> Dict[str, Any]:
    return {str(i["id"]): i for i in mustdo.items(box.flow)}


b = parked("gate-one-card")
cards = gate_cards(b)
h.test_result("an open must-do item blocks ship with one card that lists it",
              b.parked.kind == "needs_human" and len(cards) == 1 and cards[0]["id"].startswith("mustdo-")  # type: ignore
              and "r0-1" in json.dumps(cards[0]), "%s %s" % (b.parked, cards))  # type: ignore[attr-defined]
h.test_result("the card offers try again, do first, file blocked, file for later, leave as-is and take over by hand",
              [o["id"] for o in cards[0]["options"]] == ["retry", "do_first", "file_blocked", "file_it", "leave", "hand"],
              str(cards[0]["options"]))

b = parked("gate-file")
questions.apply_reply(b.ctx, "%s: file_it" % gate_cards(b)[0]["id"])
res = fix.run(b.ctx)
row = status(b)["r0-1"]
h.test_result("file a follow-up files an issue and records the followup disposition with its number",
              res.kind == "done" and row["status"] == "dispositioned" and row["disposition"] == "followup"
              and isinstance(row["issue"], int), "%s %s" % (res, row))

# #1290: timing, a filing that fails, and a crash halfway
from scripts.flow3 import tickets  # noqa: E402
from scripts.flow3.provider import ProviderError  # noqa: E402


def queued(box: Box, issue: Any) -> Any:
    row = next((r for r in tickets.load(box.ctx.repo) if r["issue"] == issue), None)
    return None if row is None else list(row.get("requires") or [])


for picked, label, wait in (("file_it", "file for later", None), ("file_blocked", "file blocked", "ticket"),
                            ("file_start", "a saved start now", "ticket")):
    b = parked("gate-%s" % picked)
    b.ctx.provider.create_issue = lambda title, body: 900  # type: ignore[method-assign]
    p = b.flow.data(fix.PROGRESS)
    fix._apply_gate(b.ctx, p, Answer("x", picked, "", "human"), ["r0-1"])
    row = status(b)["r0-1"]
    h.test_result("%s queues %s" % (label, "the issue behind this ticket" if wait else "nothing"),
                  row["issue"] == 900 and queued(b, 900) == ([b.ctx.issue] if wait else None), str(row))

b = parked("gate-named")
p = b.flow.data(fix.PROGRESS)
fix._apply_gate(b.ctx, p, Answer("x", "file_blocked", "", "human", reason="use #4321"), ["r0-1"])
row = status(b)["r0-1"]
h.test_result("naming an existing issue with file blocked links it and queues it blocked",
              row["issue"] == 4321 and "you named" in row["reason"] and queued(b, 4321) == [b.ctx.issue], str(row))

b = parked("gate-file-fails")
real_create = b.ctx.provider.create_issue


def refuse(title: str, body: str) -> int:
    raise ProviderError("no network")


b.ctx.provider.create_issue = refuse  # type: ignore[method-assign]
questions.apply_reply(b.ctx, "%s: file_blocked" % gate_cards(b)[0]["id"])
res = fix.run(b.ctx)
cards = gate_cards(b)
h.test_result("a failed filing records nothing and asks again with the error and the draft",
              res.kind == "needs_human" and status(b)["r0-1"]["status"] == "open" and len(cards) == 1
              and "no network" in json.dumps(cards[0]) and "draft is at" in json.dumps(cards[0]), "%s %s" % (res, cards))
b.ctx.provider.create_issue = real_create  # type: ignore[method-assign]
questions.apply_reply(b.ctx, "%s: file_blocked" % cards[0]["id"])
res = fix.run(b.ctx)
h.test_result("a retry after a failed filing files it",
              res.kind == "done" and isinstance(status(b)["r0-1"]["issue"], int), "%s %s" % (res, status(b)))

b = parked("gate-refused")
real_hits = human_steps.private_hits
human_steps.private_hits = lambda flow, text: ("s1",)
try:
    questions.apply_reply(b.ctx, "%s: file_blocked" % gate_cards(b)[0]["id"])
    res = fix.run(b.ctx)
finally:
    human_steps.private_hits = real_hits
gate = b.flow.data(fix.PROGRESS)["gate"]
h.test_result("a filing whose text is refused asks again with the reason, not replayed forever",
              res.kind == "needs_human" and not gate.get("applying") and status(b)["r0-1"]["status"] == "open"
              and "s1" in json.dumps(gate_cards(b)[0]), "%s %s" % (res, gate))

b = parked("gate-crash")
made: List[int] = []
real_create = b.ctx.provider.create_issue


def create_then_die(title: str, body: str) -> int:
    made.append(real_create(title, body))
    raise KeyboardInterrupt()


b.ctx.provider.create_issue = create_then_die  # type: ignore[method-assign]
questions.apply_reply(b.ctx, "%s: file_blocked" % gate_cards(b)[0]["id"])
try:
    fix.run(b.ctx)
except KeyboardInterrupt:
    pass
b.ctx.provider.create_issue = real_create  # type: ignore[method-assign]
h.test_result("a crash while filing keeps the answer", status(b)["r0-1"]["status"] == "open"
              and bool(b.flow.data(fix.PROGRESS)["gate"].get("applying")), str(b.flow.data(fix.PROGRESS).get("gate")))
res = fix.run(b.ctx)
h.test_result("a resume uses the issue the crashed run created, and asks nothing again",
              res.kind == "done" and status(b)["r0-1"]["issue"] == made[0] and len(made) == 1, "%s %s" % (res, made))

# "Do this first, then rebase": the items land in their own pull request, and this ticket waits for it
from scripts.flow3 import stop_copy  # noqa: E402
from scripts.flow3.provider import IssueClosure, dependency_near_misses  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402


def run_stop(box: Box) -> Any:
    """The FlowStop the fix stage raises, or its result when it raises none."""
    try:
        return fix.run(box.ctx)
    except FlowStop as exc:
        return exc


def pick_first(box: Box, reason: str = "", source: str = "human") -> Dict[str, Any]:
    """Apply the do_first answer on its own; returns the gate state."""
    p = box.flow.data(fix.PROGRESS)
    fix._apply_gate(box.ctx, p, Answer("x", "do_first", "", source, reason=reason), ["r0-1"])
    return p["gate"]


b = parked("first")
b.ctx.provider.create_issue("The ticket", "")  # takes #1, this ticket's own number
questions.apply_reply(b.ctx, "%s: do_first" % gate_cards(b)[0]["id"])
got = run_stop(b)
n = b.flow.data(fix.PROGRESS)["gate"]["prereq"]["issue"]
made_issue = b.ctx.provider.get_issue(n)
h.test_result("do this first files an issue, queues it to start now, and stops this ticket waiting on it",
              isinstance(got, FlowStop) and got.cls == "dependency" and stop_copy.waiting_on(got.reason) == n != b.ctx.issue
              and queued(b, n) == [] and status(b)["r0-1"]["status"] == "open", "%s" % got)
h.test_result("the issue names the work and the commit it may be taken from, and reads as no dependency of its own",
              "Title r0-1" in made_issue.title and "Do r0-1" in made_issue.body
              and gitops.head_sha(b.clone) in made_issue.body and not made_issue.depends_on
              and dependency_near_misses(made_issue.body) == (), "%s\n%s" % (made_issue.title, made_issue.body))
again = run_stop(b)
h.test_result("resuming before it is merged stops the same way, files nothing more and asks nothing",
              isinstance(again, FlowStop) and again.reason == got.reason and gate_cards(b) == []
              and b.flow.data(fix.PROGRESS)["gate"]["prereq"]["issue"] == n, str(again))
b.ctx.provider.close_issue(n)
b.ctx.provider.record_closure(IssueClosure(issue=n, kind="pr", pr=77))
res = run_stop(b)
row = status(b)["r0-1"]
h.test_result("once a pull request closed it, the items are recorded as landed there and the ticket goes on to ship",
              getattr(res, "kind", "") == "done" and row["disposition"] == "first" and row["issue"] == n
              and mustdo.state_text(row) == "landed first in #%d" % n, "%s %s" % (res, row))

b = parked("first-unproven")
b.ctx.provider.create_issue("The ticket", "")  # takes #1, this ticket's own number
questions.apply_reply(b.ctx, "%s: do_first" % gate_cards(b)[0]["id"])
run_stop(b)
n = b.flow.data(fix.PROGRESS)["gate"]["prereq"]["issue"]
b.ctx.provider.close_issue(n)
res = run_stop(b)
cards = gate_cards(b)
h.test_result("an issue closed without a merge does not let the ticket through: it asks again and says why",
              getattr(res, "kind", "") == "needs_human" and status(b)["r0-1"]["status"] == "open" and len(cards) == 1
              and "nothing shows a merge closed it" in json.dumps(cards[0]), "%s %s" % (res, cards))
gate = pick_first(b, "use #%d" % n)
h.test_result("naming that issue again accepts it", gate["prereq"]["issue"] == n and gate["prereq"]["accepted"] is True,
              str(gate))

b = parked("first-refused")
gate = pick_first(b, "use #%d" % b.ctx.issue)
h.test_result("this ticket cannot wait on itself", "prereq" not in gate and "is this ticket" in gate["note"], str(gate))
tickets.queue_followup(b.ctx.repo, 4400, "Later work", blocker=b.ctx.issue)
gate = pick_first(b, "use #4400")
h.test_result("this ticket cannot wait on a ticket that waits on it",
              "prereq" not in gate and "already waits on this ticket" in gate["note"], str(gate))
gate = pick_first(b, source="assumed")
h.test_result("only a person's own answer files work ahead of this ticket",
              "prereq" not in gate and "only you" in gate["note"] and not gate.get("filed"), str(gate))
b.ctx.provider.create_issue = refuse  # type: ignore[method-assign]
gate = pick_first(b)
h.test_result("a filing that fails sets up no wait and says so on the next card",
              "prereq" not in gate and "no network" in gate["note"], str(gate))

for words, want in (("Ship the tables first, in their own pull request", True), ("Splitting it into a separate PR", True),
                    ("Rename the helper", False)):
    got_rec = fix._wants_own_pr({"items": {"r0-1": {"fix": words}}, "units": {}}, ["r0-1"])
    h.test_result("%r %s the card's recommendation" % (words, "sets" if want else "leaves"), got_rec is want, str(got_rec))
q = fix.gate_question("c", [{"id": "r0-1", "text": "t", "source": "answer"}], True, own_pr=True)
h.test_result("work that needs its own pull request is recommended to go first, even after a retry",
              q["recommended"] == "do_first" and q["expert_views"][0]["favours"] == "do_first"
              and "brings the merged work" in q["outcome"], str(q))

b = parked("gate-leave-bare")
questions.apply_reply(b.ctx, "%s: leave" % gate_cards(b)[0]["id"])
res = fix.run(b.ctx)
h.test_result("leave as-is without a reason is asked again and records nothing",
              res.kind == "needs_human" and status(b)["r0-1"]["status"] == "open" and len(gate_cards(b)) == 1,
              "%s %s" % (res, status(b)))

b = parked("gate-leave")
p = b.flow.data(fix.PROGRESS)
fix._apply_gate(b.ctx, p, Answer("x", "leave", "Leave as-is (say why)", "human", reason="the old name is public API"),
                ["r0-1"])
row = status(b)["r0-1"]
h.test_result("leave as-is with a reason records the left disposition and the reason",
              row["disposition"] == "left" and row["reason"] == "the old name is public API", str(row))

b = parked("gate-hand")
questions.apply_reply(b.ctx, "%s: hand" % gate_cards(b)[0]["id"])
try:
    fix.run(b.ctx)
    stop: Optional[FlowStop] = None
except FlowStop as exc:
    stop = exc
h.test_result("take over by hand records the hand disposition and stops with the worktree and resume command",
              stop is not None and status(b)["r0-1"]["disposition"] == "hand" and str(b.clone) in stop.reason
              and "resume" in stop.reason, "%s %s" % (stop, status(b)))

b = parked("gate-retry")
b.script([w("unit-a1-1", "src/a.py", "y = 2\n"), verdicts(("r0-1", True))])
questions.apply_reply(b.ctx, "%s: retry" % gate_cards(b)[0]["id"])
res = fix.run(b.ctx)
h.test_result("try again runs one more fix round on the open items, and ships once they are fixed",
              res.kind == "done" and status(b)["r0-1"]["status"] == "fixed" and b.labels() == ["unit-a1-1", "fix-verify-1"]
              and res.info == {"after_last_review": True}, "%s %s %s" % (res, b.labels(), status(b)))

b = Box("cap-critical", [dict(finding("r0-1", "src/a.py"), severity="critical")])
_mark_last(b, True)
b.script([w("unit-a1-1", "src/a.py"), verdicts(("r0-1", False)), w("unit-a2-1", "src/a.py"), verdicts(("r0-1", False))])
res = fix.run(b.ctx)
h.test_result("a critical finding still open when the review rounds ran out becomes a cap item and stops",
              res.kind == "needs_human" and status(b).get("r0-1", {}).get("source") == "cap"
              and status(b)["r0-1"]["status"] == "open" and len(gate_cards(b)) == 1, "%s %s" % (res, status(b)))

b = Box("clean-run", [finding("r0-1", "src/a.py")])
_mark_last(b, True)
b.flow.set_data("mustdo", {"items": [{"id": "r0-1", "source": "answer", "text": "Title r0-1", "severity": "high",
                                      "status": "open", "reason": "", "disposition": "", "issue": None}]})
b.script([w("unit-a1-1", "src/a.py"), verdicts(("r0-1", True))])
res = fix.run(b.ctx)
h.test_result("a clean run with every must-do item fixed ships with no stop",
              res.kind == "done" and status(b)["r0-1"]["status"] == "fixed" and gate_cards(b) == [],
              "%s %s" % (res, status(b)))

# -- #1232: typed words at the gate grant nothing; a follow-up card asks first -------------------------
def read_words(plan: str, option: str = "", **extra: Any) -> Dict[str, Any]:
    """The reader's scripted call for a typed answer."""
    return {"role": "free_text_reader", "output": dict(
        {"option_id": option, "instruction": plan, "clear": True, "heard": plan, "plan_instead": plan, "pivot": "",
         "directions": []}, **extra)}


b = parked("gate-words")
gate_id = gate_cards(b)[0]["id"]
before_open = mustdo.items(b.flow)
b.script([read_words("Rename the helper back, then try the fix once more.")])
questions.apply_reply(b.ctx, "%s: put the old helper name back first" % gate_id)
res = fix.run(b.ctx)
cards = gate_cards(b)
h.test_result("typed words at the fix gate grant nothing: no item changes and no fix round runs",
              res.kind == "needs_human" and mustdo.items(b.flow) == before_open
              and [x["role"] for x in b.launches()] == ["reply_triage", "free_text_reader"], "%s %s" % (res, b.launches()))
h.test_result("the follow-up quotes the words, says what will be done instead, and offers go_ahead plus the originals",
              [c["id"] for c in cards] == [gate_id + "-words-1"]
              and '"put the old helper name back first"' in cards[0]["why"]
              and "This is what we're going to do instead: Rename the helper back" in cards[0]["why"]
              and [o["id"] for o in cards[0]["options"]] == ["go_ahead", "retry", "do_first", "file_blocked", "file_it", "leave",
                                                            "hand"],
              str(cards))
b.script([w("unit-a1-1", "src/a.py", "y = 2\n"), w("unit-sendback", "src/a.py", "y = 3\n"),
          verdicts(("r0-1", True), ("sb1-1", True))])
questions.apply_reply(b.ctx, "%s: go_ahead" % cards[0]["id"])
res = fix.run(b.ctx)
fixer = next((x["prompt"] for x in b.launches() if x["label"] == "unit-sendback"), "")
h.test_result("go_ahead runs one more fix round whose fixer gets the exact words and the agreed plan",
              res.kind == "done" and status(b)["r0-1"]["status"] == "fixed"
              and "put the old helper name back first" in fixer and "Rename the helper back" in fixer,
              "%s %s" % (res, b.labels()))

b = parked("gate-words-file")
gate_id = gate_cards(b)[0]["id"]
b.script([read_words("File it as a follow-up.", "file_it")])
questions.apply_reply(b.ctx, "%s: just file it for later" % gate_id)
fix.run(b.ctx)
row = status(b)["r0-1"]
h.test_result("words that clearly name an option still wait: nothing is filed", row["status"] == "open", str(row))
b.script([])
questions.apply_reply(b.ctx, "%s-words-1: go_ahead" % gate_id)
res = fix.run(b.ctx)
h.test_result("go_ahead on words read as an option takes that option",
              res.kind == "done" and status(b)["r0-1"]["disposition"] == "followup", "%s %s" % (res, status(b)))

b = parked("gate-words-original")
gate_id = gate_cards(b)[0]["id"]
b.script([read_words("Something else.")])
questions.apply_reply(b.ctx, "%s: do something else" % gate_id)
fix.run(b.ctx)
b.script([])
questions.apply_reply(b.ctx, "%s-words-1: file_it" % gate_id)
res = fix.run(b.ctx)
h.test_result("an original option picked on the follow-up counts as the original card's answer",
              res.kind == "done" and status(b)["r0-1"]["disposition"] == "followup", "%s %s" % (res, status(b)))

# -- regressions after the last review round: the fix check also looks for what the fix broke ----------

REG = {"id": "x", "lens": "anyone", "file": "src/b.py", "line": 7, "severity": "high",
       "title": "Caller now passes None", "detail": "b() calls a() with None", "suggestion": "guard it"}


def verdicts_reg(regs: List[Dict[str, Any]], *pairs: Any) -> Dict[str, Any]:
    v = verdicts(*pairs)
    v["output"]["regressions"] = regs
    return v


b = Box("reg-last", [finding("r0-1", "src/a.py")])
_mark_last(b, True)
b.script([w("unit-a1-1", "src/a.py"), verdicts_reg([REG, dict(REG, title="Lost a check")], ("r0-1", True))])
res = fix.run(b.ctx)
vp = [x for x in b.launches() if x["label"] == "fix-verify-1"][0]["prompt"]
regs = b.rounds()[0].get("regressions") or []
h.test_result("after the last review round the fix check is asked for regressions and they are stored renumbered",
              res.kind == "done" and "## Regressions" in vp
              and [(g["id"], g["lens"], g["title"]) for g in regs] == [
                  ("g0-1", "Fix check", "Caller now passes None"), ("g0-2", "Fix check", "Lost a check")],
              "%s %s" % (res.kind, regs))

b = Box("reg-cap", [finding("r1-1", "src/a.py", rnd=1)])
d = b.flow.data("review")
d["rounds"] = [{"round": 0, "findings": [], "triage": {}}] + [dict(d["rounds"][0], round=1)]
b.flow.set_data("review", d)
b.script([w("unit-a1-1", "src/a.py"), verdicts_reg([REG], ("r1-1", True))])
res = fix.run(b.ctx)
vp = [x for x in b.launches() if x["label"] == "fix-verify-1"][0]["prompt"]
h.test_result("the round cap alone (no last_round mark) also asks for regressions",
              res.kind == "done" and "## Regressions" in vp
              and [g["id"] for g in b.rounds()[0].get("regressions") or []] == ["g1-1"],
              "%s %s" % (res.kind, b.rounds()))

b = Box("reg-early", [finding("r0-1", "src/a.py")])
_mark_last(b, False)
b.script([w("unit-a1-1", "src/a.py"), verdicts_reg([REG], ("r0-1", True))])
res = fix.run(b.ctx)
vp = [x for x in b.launches() if x["label"] == "fix-verify-1"][0]["prompt"]
h.test_result("an earlier round's fix check is not asked for regressions, and none are stored",
              res.kind == "done" and "## Regressions" not in vp and not b.rounds()[0].get("regressions"),
              "%s %s" % (res.kind, b.rounds()))

if __name__ == "__main__":
    heal._sleep, runner._sleep = _REAL_SLEEPS
    h.summarize_and_exit()
