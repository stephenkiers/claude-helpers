#!/usr/bin/env python3
"""
Tests for a proposal card at the spec_tests stage, end to end: the test author asks a fact nobody can
find, the driver drafts a proposal, the human accepts it or leaves the behaviour untested, and the author
resumes. No real model is called: FLOW3_CLAUDE_BIN is tests/flow3_fake_claude.py, scripted per scenario.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import re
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
from flow3_fake_claude import generate  # noqa: E402

from scripts.flow3 import context, gitops, heal, questions, runner, schemas  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]
_counter = {"n": 0}


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


BODY = "Add a doubling helper.\n"


class Box:
    """One sandbox: bare origin, clone (also the worktree), a stored plan with the ticket body, and a log."""

    def __init__(self, name: str, plan: Dict[str, Any]) -> None:
        self.ctl = TMP / (name + "-ctl")
        self.ctl.mkdir()
        origin = TMP / (name + "-origin.git")
        self.clone = TMP / name
        sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
        sh(["git", "clone", "-q", str(origin), str(self.clone)], TMP)
        sh(["git", "config", "user.name", "t"], self.clone)
        sh(["git", "config", "user.email", "t@example.invalid"], self.clone)
        (self.clone / ".claude").mkdir()
        (self.clone / ".claude" / "flow.yaml").write_text(
            "provider: local\ncheck:\n  fast: 'true'\n  tests: 'true {files}'\n  full: 'true'\n  timeout_secs: 60\n")
        (self.clone / "README.md").write_text("hi\n")
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "init"], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        sh(["git", "remote", "set-head", "origin", "main"], self.clone)
        self.flow = FlowDir.create(name, 1, "Ticket " + name, self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        self.flow.set_data("worktree", {"base_sha": gitops.head_sha(self.clone)})
        self.flow.set_data("plan", {"phase": "done", "plan": plan, "ticket_body": {"text": BODY, "read_at": "2026-12-01T00:00:00Z"}})
        self.ctx = context.build(self.flow)
        self._log = self.ctl / "log-none.jsonl"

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
        limit = HOME / "limit.json"
        if limit.exists():
            limit.unlink()

    def launches(self, role: Optional[str] = None) -> List[Dict[str, Any]]:
        if not self._log.exists():
            return []
        rows = [json.loads(x) for x in self._log.read_text().splitlines() if x.strip()]
        return [r for r in rows if role is None or r["role"] == role]


PARTS = [
    {"name": "double_limit", "value": "DOUBLE_LIMIT = 1000", "source": "invented", "where": "",
     "is_guess": True},
    {"name": "overflow_error", "value": "raise OverflowError on bigger inputs", "source": "repo_convention",
     "where": "src/ errors", "is_guess": False},
]


def _fit(schema: Dict[str, Any], value: Dict[str, Any]) -> Dict[str, Any]:
    """Shape a dict to an object schema: keep the keys the schema names, fill the required ones it lacks."""
    out: Dict[str, Any] = {}
    for key, sub in schema.get("properties", {}).items():
        if key in value:
            v = value[key]
            items = sub.get("items") if isinstance(sub, dict) else None
            if isinstance(v, list) and isinstance(items, dict) and items.get("type") == "object":
                v = [_fit(items, x) if isinstance(x, dict) else x for x in v]
            out[key] = v
        elif key in schema.get("required", []):
            out[key] = generate(sub)
    return out


def proposer_output(qid: str) -> Dict[str, Any]:
    """What a proposer returns, shaped to schemas.BY_ROLE['proposer'] so the runner's validator accepts it."""
    proposal = {"question_id": qid, "parts": PARTS, "guesses": ["double_limit: nothing says where doubling stops"]}
    schema = schemas.BY_ROLE.get("proposer")
    if not isinstance(schema, dict):
        return proposal

    def walk(s: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(s, dict) or s.get("type") != "object":
            return None
        props = s.get("properties", {})
        if "parts" in props:
            return _fit(s, proposal)
        for key, sub in props.items():
            inner = sub.get("items") if sub.get("type") == "array" else sub
            got = walk(inner)
            if got is not None:
                rest = _fit(s, {})
                rest[key] = [got] if sub.get("type") == "array" else got
                return rest
        return None

    shaped = walk(schema)
    return shaped if shaped is not None else proposal


def fact_question(qid: str) -> Dict[str, Any]:
    return {"id": qid, "question": "What is the largest input f may double?",
            "context": "Writing the spec test for f in tests/test_a.py.",
            "options": [{"id": "a", "label": "No limit", "consequence": "The test doubles any int."},
                        {"id": "b", "label": "A limit", "consequence": "The test expects an error past it."}],
            "recommended": "a", "kind": "fact", "reversible": True}


def asking_round(b: Box) -> List[Dict[str, Any]]:
    """The author asks the fact, the scout finds nothing, the proposer drafts, the author then finishes."""
    ask = {"status": "needs_answers", "summary": "a fact is missing", "questions": [fact_question("Q1")]}
    return [{"role": "test_author", "output": ask, "session_id": "author-1"},
            {"role": "fact_scout", "output": {"answers": [{"question_id": "Q1", "found": False, "option_id": "",
                                                           "answer": "", "evidence": ""}]}},
            {"role": "proposer", "output": proposer_output("Q1")},
            {"role": "test_author", "write_files": {"tests/test_a.py": TEST_BODY}, "output": DONE}]


from scripts.flow3.steps import spec_tests  # noqa: E402

h = Harness("flow3 spec tests with a proposal card")
DONE = {"status": "done", "summary": "wrote the tests"}
PLAN: Dict[str, Any] = {
    "goal": "GOALPROSE make doubling work", "non_goals": ["NONGOAL"],
    "acceptance_criteria": [{"id": "ac1", "text": "ACMARK doubles"}],
    "units": [{"id": "u1", "title": "UNITTITLE", "files": ["src/a.py"], "steps": ["STEPMARK write f"],
               "acceptance": ["ac1"]}],
    "interfaces": [{"name": "f", "signature": "def f(x: int) -> int", "file": "src/a.py"}],
    "test_spec": [{"id": "t1", "behaviour": "f doubles its input", "test_file": "tests/test_a.py"}],
    "untestable_reason": "", "existing_test_edits": [],
}
TEST_BODY = "from src.a import f\n\n\ndef test_one():\n    assert f(2) == 4\n"

# ---- T12: accept the proposal, the author resumes with its values and stays spec-blind ----------
b = Box("p-accept", PLAN)
b.script(asking_round(b))
res = spec_tests.run(b.ctx)
batch = questions.open_batch(b.flow) or {}
card = next((c for c in batch.get("cards") or [] if c.get("id") == "Q1"), {})
h.test_result("T12: the author's fact question parks the stage on a proposal card",
              res.kind == "needs_human" and card.get("from_fact") is True and isinstance(card.get("proposal"), dict)
              and len(b.launches("proposer")) == 1, repr((res, card.get("options"))))
questions.apply_reply(b.ctx, "Q1: accept")
res = spec_tests.run(b.ctx)
authors = b.launches("test_author")
resumed = authors[1]["prompt"] if len(authors) > 1 else ""
h.test_result("T12: after 'Q1: accept' the author resumes and finishes",
              res.kind == "done" and len(authors) == 2 and authors[1].get("resume") == "author-1", repr(res))
h.test_result("T12: the resumed prompt carries the proposal's values",
              all(p["name"] in resumed and p["value"] in resumed for p in PARTS), resumed[:800])
h.test_result("T12: the resumed prompt stays spec-blind: no unit title, step or goal text",
              all(m not in resumed for m in ("UNITTITLE", "STEPMARK", "GOALPROSE")), resumed[:800])

# ---- T13: leave it untested ----------------------------------------------------------------------
b = Box("p-untested", PLAN)
b.script(asking_round(b))
res = spec_tests.run(b.ctx)
h.test_result("T13: the stage parks on the proposal card", res.kind == "needs_human", repr(res))
questions.apply_reply(b.ctx, "Q1: leave_untested")
res = spec_tests.run(b.ctx)
authors = b.launches("test_author")
resumed = authors[1]["prompt"] if len(authors) > 1 else ""
h.test_result("T13: the resumed answer tells the author to leave the behaviour out",
              res.kind == "done" and re.search(r"leave\b.{0,60}\b(out|untested)|left untested|not test", resumed,
                                               re.I | re.S) is not None, resumed[:800])
records = sorted((b.flow.path / "steps").glob("*spec_tests*.md")) if (b.flow.path / "steps").is_dir() else []
text = records[0].read_text() if records else ""
section = text.split("## Left untested", 1)[1].split("\n## ", 1)[0] if "## Left untested" in text else ""
h.test_result("T13: the spec_tests step record lists Q1 under 'Left untested'", "Q1" in section, text[:800])

h.summarize_and_exit()
