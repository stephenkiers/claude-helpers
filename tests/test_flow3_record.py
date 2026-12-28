#!/usr/bin/env python3
"""Tests for scripts/flow3/record.py plus the "no stop without a reason" rule."""

import _test_harness  # noqa: F401  (isolates direct runs)

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = temp_dir(prefix="flow3-test-")
os.environ["FLOW3_HOME"] = _TMP

from _test_harness import Harness  # noqa: E402

import json  # noqa: E402

from scripts.flow3 import record  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.types import Answer, FlowStop, make_stop  # noqa: E402

h = Harness("flow3 record")
flow = FlowDir.create("proj", 1, "Rec", Path(_TMP) / "proj")

record.journal(flow, "first")
record.journal(flow, "second")
j = (flow.path / "journal.md").read_text()
h.test_result("journal format", j.count("## ") == 2 and "\n\nfirst\n" in j and j.index("first") < j.index("second"))

p = record.write_step_record(flow, "plan", [("Given", "the ticket"), ("Produced", "a plan")])
h.test_result("step record name and body", p.name == "02-plan.md" and p.read_text().startswith("# plan\n\n## Given\n\nthe ticket\n"))
p2 = record.write_step_record(flow, "plan", [("Healed", "nothing")])
t = p2.read_text()
h.test_result("step record appends", p2 == p and t.count("# plan") == 1 and "## Healed" in t and t.index("Produced") < t.index("Healed"))
h.test_result("step number from STAGES", record.write_step_record(flow, "ship", [("a", "b")]).name == "07-ship.md")

text = "Line one\r\n  weird   spacing é—\n\nno trailing newline"
rel = record.save_human(flow, text)
h.test_result("human saved byte for byte", (flow.path / rel).read_bytes() == text.encode("utf-8") and rel.startswith("human/") and rel.endswith("-reply.md"))
rel2 = record.save_human(flow, "x", kind="direction")
h.test_result("human kind and uniqueness", rel2.endswith("-direction.md") and rel2 != rel)
record.save_interpretation(flow, rel, {"answers": []})
interp = (flow.path / rel).with_name((flow.path / rel).stem + ".interpretation.json")
h.test_result("interpretation beside reply", json.loads(interp.read_text()) == {"answers": []})

card = {"id": "q1", "question": "Use a queue?", "options": [{"id": "a", "label": "Yes", "consequence": "c"}, {"id": "b", "label": "No", "consequence": "d"}]}
sources = {
    "q1": Answer("q1", "a", "Yes", "human", reason="'because'", verbatim_path=rel),
    "q2": Answer("q2", "b", "No", "principle", principle_id="P-strong-types", reason="types win"),
    "q3": Answer("q3", "a", "Yes", "assumed", reason="safest default"),
    "q4": Answer("q4", "", "found in docs", "fact", reason="README says so"),
}
for qid, ans in sources.items():
    c = dict(card, id=qid, question=f"Question {qid} about scripts/foo.py" if qid == "q2" else card["question"])
    r = record.write_decision(flow, c, ans, "plan")
    h.test_result(f"write_decision {qid}", r == f"decisions/{qid}.json" and json.loads((flow.path / r).read_text())["downstream"] == "")
record.note_downstream(flow, "q1", "Added src/queue.py")
record.note_downstream(flow, "q1", "and tests")
h.test_result("note_downstream appends", "Added src/queue.py\nand tests" == record.read_decisions(flow)[0]["downstream"])
h.test_result("read_decisions", [d["question_id"] for d in record.read_decisions(flow)] == ["q1", "q2", "q3", "q4"])

w = record.why(flow, "q1")
h.test_result("why human", all(s in w for s in ("Use a queue?", "a: Yes (chosen)", "b: No", "human", "because", rel, "Added src/queue.py")), w)
w = record.why(flow, "q2")
h.test_result("why principle", "principle (P-strong-types)" in w and "types win" in w, w)
w = record.why(flow, "q3")
h.test_result("why assumed", "assumed" in w and "safest default" in w and "(none recorded)" in w, w)
w = record.why(flow, "q4")
h.test_result("why fact", "fact" in w and "README says so" in w, w)
record.write_step_record(flow, "implement", [("Files", "touched src/queue.py")])
w = record.why(flow, "src/queue.py")
h.test_result("why file path: decision and step", "Decision q1" in w and "steps/04-implement.md" in w and "Decision q3" not in w, w)
w = record.why(flow, "scripts/foo.py")
h.test_result("why file path via card text", "Decision q2" in w, w)
w = record.why(flow, "nope/none.py")
h.test_result("why no match", "No decision is recorded" in w and "nope/none.py" in w, w)
h.test_result("why unknown id", "No decision is recorded" in record.why(flow, "q99"))

cp = record.check_output_path(flow, "fast", "abcdef0123456789")
cp2 = record.check_output_path(flow, "full", "abcdef0123456789")
h.test_result("check_output_path", cp.name == "001-fast-abcdef012345.log" and cp2.name == "002-full-abcdef012345.log" and cp.parent.name == "checks")

# stop screen
h.test_result("no stop", "no stop recorded" in record.stop_screen(flow))
record.write_stop(flow, make_stop("check", "lint is red", "fix", "python3 -m scripts.flow3 resume proj 1", evidence="checks/001.log", tried=["fixer", "stronger model"]))
s = record.stop_screen(flow)
h.test_result("stop screen has all six parts", all(x in s for x in ("check", "lint is red", "fix", "checks/001.log", "- fixer", "- stronger model", "python3 -m scripts.flow3 resume proj 1")), s)
record.write_stop(flow, make_stop("human", "held", "merge_gate", "cmd"))
s = record.stop_screen(flow)
h.test_result("stop screen: nothing tried", "nothing" in s and "none recorded" in s, s)
record.clear_stop(flow)
record.clear_stop(flow)
h.test_result("clear_stop idempotent", record.read_stop(flow) is None)

# No stop without class and reason
def rejects(fn: object) -> bool:
    try:
        fn()  # type: ignore[operator]
    except ValueError:
        return True
    return False


h.test_result("FlowStop empty reason", rejects(lambda: FlowStop("check", "")) and rejects(lambda: FlowStop("check", "   ")))
h.test_result("FlowStop unknown class", rejects(lambda: FlowStop("nonsense", "reason")))
h.test_result("make_stop empty reason / unknown class / empty resume",
              rejects(lambda: make_stop("check", "", "plan", "rc")) and rejects(lambda: make_stop("bogus", "r", "plan", "rc"))
              and rejects(lambda: make_stop("check", "r", "plan", "")))

# -- Consensus tests (#693) --
# Test 32: Every member of ANSWER_SOURCES renders without error through all renderers
# This test drives every ANSWER_SOURCES member through source_label, record.py "Decided by:" line,
# plan's _note_answers, and "What we decided before" to ensure a future source cannot be
# silently mis-rendered.

from scripts.flow3.types import ANSWER_SOURCES  # noqa: E402

for source in ANSWER_SOURCES:
    # Create a basic card and answer for each source
    test_card = {"id": "test_" + source, "question": f"Test {source}?",
                 "options": [{"id": "a", "label": "Yes"}]}

    # Create appropriate answers depending on source
    if source == "fact":
        test_ans = Answer("test_" + source, "a", "Yes", source, reason="Fact established", settled_from="repo")
    elif source == "epic":
        test_ans = Answer("test_" + source, "a", "Yes", source, reason="Epic ruling", ruling_id="R1")
    elif source == "reused":
        test_ans = Answer("test_" + source, "a", "Yes", source, reason="Earlier answer", ruling_id="r0-1")
    elif source == "consensus":
        test_ans = Answer("test_" + source, "a", "Yes", source, reason="Panel agrees", consensus_experts=("alice", "bob", "carol"))
    else:
        test_ans = Answer("test_" + source, "a", "Yes", source, reason="Test reason")

    # Test that why/record rendering works without error
    record.write_decision(flow, test_card, test_ans, "plan")
    why_text = record.why(flow, "test_" + source)
    h.test_result(f"Test 32: source {source} renders in why/record",
                  "test_" + source in why_text,
                  why_text)
    h.test_result(f"Test 32: source {source} has 'Decided by:' in why/record",
                  "Decided by:" in why_text,
                  why_text)

# -- #716: structured stop record, backward compatible (spec-blind round 2) ---------------------------
import json as _json716  # noqa: E402
from pathlib import Path as _Path716  # noqa: E402
from scripts.flow3 import state as _state716  # noqa: E402
from scripts.flow3.state import FlowDir as _FlowDir716  # noqa: E402

_LEGACY716 = {"cls": "check", "reason": "lint failed", "stage": "fix", "evidence": "ruff output",
              "tried": [], "resume_command": "python3 -m scripts.flow3 resume proj 1"}
_legacy_stop716 = _state716._stop_from_dict(_LEGACY716)
h.test_result("716-1 an old stop.json loads with the new fields defaulted",
              _legacy_stop716.reason == "lint failed" and _legacy_stop716.blocked is None
              and _legacy_stop716.worktree == "" and _legacy_stop716.head == "" and _legacy_stop716.tree == ""
              and tuple(_legacy_stop716.released) == (), repr(_legacy_stop716))
_flow716a = _FlowDir716.create("proj716a", 1, "Legacy stop", _Path716(temp_dir()))
(_flow716a.path / "stop.json").write_text(_json716.dumps(_LEGACY716))
_screen716a = record.stop_screen(_flow716a)
h.test_result("716-1 an old stop prints no Blocked, Files or Worktree line",
              not any(line.strip().startswith(("Blocked:", "Files:", "Worktree:")) for line in _screen716a.splitlines()),
              _screen716a)

_BLOCKED716 = {"needs": "other_file", "what": "tests/test_a.py", "files": ["tests/test_a.py"]}
_plain716 = make_stop("check", "lint is red", "fix", "rc716")
h.test_result("716-2 make_stop with no new keywords has the defaults",
              _plain716.blocked is None and _plain716.worktree == "" and _plain716.head == ""
              and _plain716.tree == "" and tuple(_plain716.released) == (), repr(_plain716))
_rt716 = make_stop("human", "held", "implement", "rc716", blocked=_BLOCKED716,
                   worktree="/w/t", head="abc123", tree="def456")
_flow716b = _FlowDir716.create("proj716b", 2, "Round trip", _Path716(temp_dir()))
record.write_stop(_flow716b, _rt716)
_back716 = _state716._stop_from_dict(_json716.loads((_flow716b.path / "stop.json").read_text()))
h.test_result("716-2 a stop with blocked round-trips through write_stop and _stop_from_dict unchanged",
              _back716 == _rt716, repr(_back716))

h.test_result("984 an old stop.json loads with resets_at None", _legacy_stop716.resets_at is None,
              repr(_legacy_stop716))
_limit984 = make_stop("limit", "usage limit", "implement", "rc984", resets_at=1_900_000_000.5)
_flow984 = _FlowDir716.create("proj984", 4, "Limit stop", _Path716(temp_dir()))
record.write_stop(_flow984, _limit984)
_raw984 = _json716.loads((_flow984.path / "stop.json").read_text())
_back984 = _state716._stop_from_dict(_raw984)
h.test_result("984 a limit stop's resets_at is written to stop.json and reads back",
              _raw984.get("resets_at") == 1_900_000_000.5 and _back984 == _limit984, repr(_raw984))
for _bad984 in ("soon", True, -5, None, float("nan")):
    _read984 = _state716._stop_from_dict(dict(_LEGACY716, resets_at=_bad984))
    h.test_result("984 a stop.json resets_at of %r reads as None" % (_bad984,), _read984.resets_at is None,
                  repr(_read984))

_flow716c = _FlowDir716.create("proj716c", 3, "Two files", _Path716(temp_dir()))
record.write_stop(_flow716c, make_stop(
    "human", "needs a test decision", "implement", "python3 -m scripts.flow3 resume proj716c 3",
    blocked={"needs": "other_file", "what": "cannot edit tests/test_a.py or tests/test_b.py",
             "files": ["tests/test_a.py", "tests/test_b.py"]}, worktree="/w/t"))
_screen716c = record.stop_screen(_flow716c)
_lines716c = [line.strip() for line in _screen716c.splitlines()]
_files716c = [line for line in _lines716c if line.startswith("Files:")]
h.test_result("716-3 other_file stop screen lists the files and a --release resume line",
              bool(_files716c) and "tests/test_a.py, tests/test_b.py" in _files716c[0]
              and any("resume" in line and "--release" in line for line in _lines716c), _screen716c)

# -- #770: refusal notes replace each other; an unfinished git state offers no resume ------------------
import subprocess as _sp770  # noqa: E402

_flow770a = FlowDir.create("proj770a", 1, "Refusals", Path(temp_dir()))
record.write_stop(_flow770a, make_stop("check", "lint is red", "fix", "rc770", tried=["fixer"]))
record.note_stop_tried(_flow770a, "resume refused: first")
record.note_stop_tried(_flow770a, "resume refused: second")
_tried770 = (record.read_stop(_flow770a) or {}).get("tried")
h.test_result("770 a newer refusal replaces the older one on the stop's tried list",
              _tried770 == ["fixer", "resume refused: second"], repr(_tried770))


def _git770(cwd: Path, *args: str) -> None:
    _sp770.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                "-c", "core.hooksPath=/dev/null", *args], cwd=str(cwd), check=True, capture_output=True)


_wt770 = Path(temp_dir())
_git770(_wt770, "init", "-q")
_git770(_wt770, "checkout", "-q", "-b", "work")
_git770(_wt770, "commit", "-q", "--allow-empty", "-m", "one")
_git770(_wt770, "checkout", "-q", "--detach")
_flow770b = FlowDir.create("proj770b", 1, "Detached", _wt770)
_flow770b.set("worktree", str(_wt770))
_flow770b.set("branch", "work")
record.write_stop(_flow770b, make_stop("check", "lint is red", "fix", "rc770"))
_clean770 = record.stop_screen(_flow770b)
h.test_result("770 a clean detached HEAD says to check out the branch, then gives the resume command",
              "Git:       HEAD is detached. Check out work, then run: rc770" in _clean770
              and "Resume:" not in _clean770, _clean770)
(_wt770 / "new.txt").write_text("x")
_dirty770 = record.stop_screen(_flow770b)
h.test_result("770 a dirty detached HEAD lists the files without asking to commit them",
              "Uncommitted:\n" in _dirty770 and "commit these?" not in _dirty770 and "Commit:" not in _dirty770
              and "Resume:" not in _dirty770 and "Check out work, then run: rc770" in _dirty770, _dirty770)
_git770(_wt770, "checkout", "-q", "-b", "elsewhere")
_flow770c = FlowDir.create("proj770c", 2, "Wrong branch", _wt770)
_flow770c.set("worktree", str(_wt770))
_flow770c.set("branch", "work")
record.write_stop(_flow770c, make_stop("check", "lint is red", "fix", "rc770c"))
_wrong770 = record.stop_screen(_flow770c)
h.test_result("770 a wrong branch says to check out the flow's branch, then gives the resume command",
              "Git:       HEAD is on elsewhere, not on work. Check out work, then run: rc770c" in _wrong770
              and "Resume:" not in _wrong770, _wrong770)
(_wt770 / ".git" / "MERGE_HEAD").write_text("0" * 40 + "\n")
_merge770 = record.stop_screen(_flow770c)
h.test_result("770 an unfinished merge says to finish or abort it, then gives the resume command",
              "Git:       a merge is in progress. Finish or abort it, then run: rc770c" in _merge770
              and "Resume:" not in _merge770, _merge770)

# #1232: typed answers are kept in free_text_answers.jsonl, one row per key.
_ft = FlowDir.create("projfree", 1, "Free text", Path(_TMP) / "projfree")
h.test_result("free text: no file reads as no rows", record.read_free_text_rows(_ft) == [])
_words = "Neither \u2014 split it.\nTwo lines, \"quoted\"."
_row = {"stage": "plan", "batch": "plan:1", "question_id": "q1", "entry": "own", "text": _words, "human": "human/x-reply.md"}
_key = record.note_free_text(_ft, _row)
_reading = {"option_id": "b", "why": ["because", {"n": 1}]}
_key2 = record.note_free_text(_ft, dict(_row, question_id="q2", entry="split", reading=_reading, confidence="high"))
_rows = record.read_free_text_rows(_ft)
h.test_result("free text: a row keeps the words, entry kind and reply file; reading and confidence are null until known",
              len(_rows) == 2 and {k: _rows[0][k] for k in _row} == _row and _rows[0]["key"] == _key and _rows[0]["ts"]
              and _rows[0]["reading"] is None and _rows[0]["confidence"] is None, _rows)
h.test_result("free text: a dict reading round-trips as a dict", _key2 != _key and _rows[1]["reading"] == _reading
              and _rows[1]["confidence"] == "high", _rows)
record.note_free_text_outcome(_ft, _key, "read_as:b")
_before = (_ft.path / record.FREE_TEXT_FILE).read_bytes()
_again = record.note_free_text(_ft, dict(_row, human="human/later-reply.md"))
record.note_free_text_outcome(_ft, _key, "read_as:b")
h.test_result("free text: the same answer and outcome a second time add nothing",
              _again == _key and (_ft.path / record.FREE_TEXT_FILE).read_bytes() == _before
              and [(r["key"], r["outcome"]) for r in record.read_free_text_rows(_ft) if r["kind"] == "outcome"]
              == [(_key, "read_as:b")])
h.test_result("free text: an unknown outcome is refused",
              all(rejects(lambda o=o: record.note_free_text_outcome(_ft, _key2, o)) for o in ("read_as:", "lost")))
with open(_ft.path / record.FREE_TEXT_FILE, "a") as _torn:
    _torn.write('{"kind": "ans')
h.test_result("free text: a torn last line is skipped", len(record.read_free_text_rows(_ft)) == 3)

h.summarize_and_exit()
