#!/usr/bin/env python3
"""#1237: plan file entries written as prose or combined are resolved by the implement stage. Fake claude only."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import subprocess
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
from scripts.flow3 import context, gitops  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import implement  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

h = Harness("flow3 implement file entry tests")
DONE = {"status": "done", "summary": "did it"}
PROSE = "docs/adr (ADR file holding the amendment)"
NO_PATH = "whichever notes describe the amendment"


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    """One sandbox repo with a check that replays `results` (default pass)."""

    def __init__(self, name: str) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        (self.ctl / "check.py").write_text(
            "import sys\np = sys.argv[1]\ntry:\n    q = open(p).read().split()\nexcept OSError:\n    q = []\n"
            "cur = q.pop(0) if q else 'pass'\nopen(p, 'w').write(' '.join(q))\nsys.exit(cur != 'pass')\n")
        check = "python3 %s/check.py %s/results" % (self.ctl, self.ctl)
        files = {".claude/flow.yaml": "provider: local\ncheck:\n  fast: \"%s\"\n  full: \"%s\"\n"
                                      "  tests: 'true {files}'\n  confirm_red: true\nprotected_paths: [secrets/]\n" % (check, check),
                 "docs/adr/0001-a.md": "one\n", "secrets/key.txt": "k\n", "src/a.py": "x = 0\n",
                 "tests/test_b.py": "def test_b():\n    assert True\n",
                 "tests/test_c.py": "def test_c():\n    assert True\n"}
        origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
        sh(["git", "clone", "-q", str(origin), str(self.clone)], TMP)
        sh(["git", "config", "user.name", "t"], self.clone)
        sh(["git", "config", "user.email", "t@example.invalid"], self.clone)
        for rel, text in files.items():
            (self.clone / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.clone / rel).write_text(text)
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "init"], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        sh(["git", "remote", "set-head", "origin", "main"], self.clone)
        self.flow = FlowDir.create(name, 1, "Ticket " + name, self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        self.flow.set_data("worktree", {"base_sha": gitops.head_sha(self.clone)})
        self.ctx = context.build(self.flow)
        self.runs = 0

    def run(self, units: List[List[str]], calls: List[Dict[str, Any]], edits: str = "",
            state: Any = None) -> str:
        """Store the plan (unit n lists units[n-1]) and the stage state, script the workers, run the stage."""
        rows = [{"id": "u%d" % n, "title": "unit %d" % n, "files": list(f), "steps": ["do it"],
                 "acceptance": ["ac1"]} for n, f in enumerate(units, 1)]
        plan = {"goal": "g", "non_goals": [], "acceptance_criteria": [{"id": "ac1", "text": "it works"}],
                "units": rows, "interfaces": [], "test_spec": [], "untestable_reason": "none",
                "existing_test_edits": [{"file": edits, "why": "note it"}] if edits else []}
        self.flow.set_data("plan", {"phase": "done", "plan": plan})
        self.flow.set_data("implement", dict(state or {}))
        self.runs += 1
        script = self.ctl / ("script%d.json" % self.runs)
        script.write_text(json.dumps({"calls": calls, "default": {"output": DONE}}))
        os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
        self.log = self.ctl / ("log%d.jsonl" % self.runs)
        os.environ["FLOW3_FAKE_LOG"] = str(self.log)
        try:
            return implement.run(self.ctx).kind
        except FlowStop as stop:
            return "stop: %s %s" % (stop.reason, stop.evidence or "")

    def labels(self) -> List[str]:
        if not self.log.exists():
            return []
        return [str(json.loads(x).get("label")) for x in self.log.read_text().splitlines()]

    def protected_heals(self) -> List[Dict[str, Any]]:
        return [e for e in self.flow.events() if e.get("kind") == "heal" and e.get("cls") == "protected"]

    def in_head(self, rel: str) -> str:
        return sh(["git", "ls-tree", "-r", "--name-only", "HEAD", "--", rel], self.clone)


def w(label: str, *files: str, role: str = "implementer", text: str = "x = 1\n") -> Dict[str, Any]:
    return {"role": role, "label": label, "write_files": {f: text for f in files}, "output": DONE}


def scenario_stored_plan() -> None:
    b = Box("fe-plan")
    # T6: an entry with no path stops before any worker call
    out = b.run([[NO_PATH]], [])
    h.test_result("an entry naming no path stops before any worker, naming unit, entry and recovery",
                  out.startswith("stop:") and "u1" in out and NO_PATH in out and "abandon" in out.lower()
                  and b.labels() == [], "%s %s" % (out, b.labels()))

    # T5 and T7
    edit = w("test-edits", "tests/test_b.py", "tests/test_c.py")
    edit["write_files"] = {"tests/test_%s.py" % n: "# note\ndef test_%s():\n    assert True\n" % n for n in "bc"}
    out = b.run([[PROSE], ["src/a.py, secrets/key.txt (test mod)"]],
                [edit, w("unit-u1", "docs/adr/0002-x.md"), w("unit-u2", "src/a.py")],
                edits="tests/test_b.py, tests/test_c.py (test mod)")
    journal = (b.flow.path / "journal.md").read_text().splitlines()
    h.test_result("a prose directory entry finishes with no retry and the file in HEAD",
                  out == "done" and b.labels() == ["test-edits", "unit-u1", "unit-u2"]
                  and b.in_head("docs/adr/0002-x.md") != "" and b.protected_heals() == [],
                  "%s %s %s" % (out, b.labels(), b.protected_heals()))
    h.test_result("the journal reads the prose entry as docs/adr/",
                  any(PROSE in line and "docs/adr/" in line for line in journal), str(journal))
    owed = b.flow.data("implement").get("owed_edits") or []
    h.test_result("a protected path in a combined entry is journalled and owed, the normal file stays allowed",
                  any("secrets/key.txt" in line and "protected" in line for line in journal)
                  and any("secrets/key.txt" in o for o in owed)
                  and (b.clone / "src/a.py").read_text() == "x = 1\n", "%s %s" % (owed, journal))

    # T5: outside the resolved entry is still reverted
    out = b.run([[PROSE]], [w("unit-u1", "docs/adr/0003-y.md", "src/stray.py")])
    reverted = [p for e in b.protected_heals() for p in e.get("paths") or []]
    h.test_result("a file written outside the resolved entry is still reverted",
                  out == "done" and reverted == ["src/stray.py"] and b.in_head("docs/adr/0003-y.md") != ""
                  and b.in_head("src/stray.py") == "" and not (b.clone / "src/stray.py").exists(),
                  "%s %s" % (out, reverted))


def scenario_resume() -> None:
    b = Box("fe-resume")
    state = {"phase": "units", "done_units": ["u1"], "start_head": gitops.head_sha(b.clone)}
    # T8: the final check is red (and confirmed red), so one fixer runs over every unit's files
    (b.ctl / "results").write_text("fail fail pass")
    out = b.run([[PROSE], ["src/a.py"]],
                [w("unit-u2", "src/a.py"), w("fix-r1", "docs/adr/0002-x.md", role="fixer")], state=state)
    h.test_result("the check fixer's edit under a done unit's prose entry is kept",
                  out == "done" and b.labels() == ["unit-u2", "fix-r1"] and b.protected_heals() == []
                  and b.in_head("docs/adr/0002-x.md") != "", "%s %s %s" % (out, b.labels(), b.protected_heals()))
    try:
        files: Any = implement._Stage(b.ctx).plan["units"][0]["files"]
    except FlowStop as stop:
        files = stop.reason
    h.test_result("a done unit's files read back as resolved paths", files == ["docs/adr/"], str(files))

    # T6: resumes that must not stop
    out = b.run([[NO_PATH], ["src/a.py"]], [w("unit-u2", "src/a.py", text="x = 2\n")], state=state)
    h.test_result("a done unit holding an entry with no path does not stop a resume",
                  out == "done" and b.labels() == ["unit-u2"], "%s %s" % (out, b.labels()))
    out = b.run([["src/a.py"]], [w("unit-u1", "src/a.py", text="x = 3\n")],
                edits="tests/test_gone.py, tests/test_b.py", state={"edits_done": True})
    h.test_result("with edits done, a test entry naming a missing path does not stop a resume",
                  out == "done" and b.labels() == ["unit-u1"], "%s %s" % (out, b.labels()))


scenario_stored_plan()
scenario_resume()

if __name__ == "__main__":
    h.summarize_and_exit()
