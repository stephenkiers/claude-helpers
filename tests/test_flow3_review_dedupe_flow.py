#!/usr/bin/env python3
"""
Spec-blind end-to-end tests for merging duplicate review findings (#1053): review.run with the fake claude
binary (tests/flow3_fake_claude.py), then the stance prompt, the saved round and the merge gate screen.

Test names carry the behaviour number as "T<n>".
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["FLOW3_CLAUDE_BIN"] = str(ROOT / "tests" / "flow3_fake_claude.py")
SCRIPT = TMP / "fake-script.json"
LOG = TMP / "fake-log.jsonl"
os.environ["FLOW3_FAKE_SCRIPT"] = str(SCRIPT)
os.environ["FLOW3_FAKE_LOG"] = str(LOG)

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import context, heal, mergegate, repoconfig, runner, schemas  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import review  # noqa: E402
from scripts.flow3.types import FlowStop  # noqa: E402

heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 duplicate review findings, end to end")
_COUNTER = [0]


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    """A sandbox repo (the clone is the worktree), a flow with a plan and a base sha, and its Ctx."""

    def __init__(self, stances: bool = False) -> None:
        _COUNTER[0] += 1
        n = _COUNTER[0]
        origin = TMP / ("o%d.git" % n)
        self.clone = TMP / ("c%d" % n)
        sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
        sh(["git", "clone", "-q", str(origin), str(self.clone)], TMP)
        sh(["git", "config", "user.name", "t"], self.clone)
        sh(["git", "config", "user.email", "t@example.invalid"], self.clone)
        (self.clone / ".claude").mkdir()
        (self.clone / ".claude" / "flow.yaml").write_text(
            "provider: local\ncheck: {full: 'true'}\n" + ("questions: {panel_stances: true}\n" if stances else ""))
        (self.clone / "README.md").write_text("readme\n")
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "init"], self.clone)
        sh(["git", "push", "-q", "origin", "main"], self.clone)
        self.base = sh(["git", "rev-parse", "HEAD"], self.clone)
        issues = origin / "flow3" / "issues"
        issues.mkdir(parents=True)
        (issues / ("%d.md" % n)).write_text("# Review ticket\n\nBody.\n")
        self.flow = FlowDir.create(repoconfig.repo_name(self.clone), n, "Review ticket", self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        self.flow.set_data("worktree", {"base_sha": self.base})
        self.flow.set_data("plan", {"plan": {"goal": "Add the a module.", "non_goals": ["Rewrite b"]}})
        self.ctx = context.build(self.flow)
        p = self.clone / "src" / "a.py"
        p.parent.mkdir(parents=True)
        p.write_text("x = 1\n")
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", "work"], self.clone)
        self.head = sh(["git", "rev-parse", "HEAD"], self.clone)


def script(calls: List[Dict[str, Any]]) -> None:
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls}))


def invocations(role: str) -> List[Dict[str, Any]]:
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if r["role"] == role]


def prompt_of(role: str) -> str:
    rows = invocations(role)
    return rows[0]["prompt"] if rows else ""


def scouts() -> List[Dict[str, Any]]:
    """Candidates for Uncle Bob and Rachel, so both get a full reviewer; Nick's north-star scouts are quiet."""
    out = {"lenses": [{"lens": n, "candidates": [{"file": "src/a.py", "note": "n"}]} for n in ("Uncle Bob", "Rachel")]}
    return ([{"role": "review_scout", "output": out} for _ in range(6)]
            + [{"role": "north_star_scout", "label": lens,
                "output": {"sources_read": [], "unreadable": [], "related": []}} for lens in ("adrs", "docs")])


# Two titles the text rule matches (the same words), and a third wording of the same words.
DROP_A = "the parser drops the last row"
DROP_B = "the last row the parser drops"
DROP_C = "The parser drops the last row."
# Reworded reports of one defect that the text rule leaves apart: only Carl can group them.
T8_A = "T8 points to a check.py that is not in the change"
T8_B = "T8 references a check.py that is not part of this change"


def finding(title: str, severity: str = "high", file: str = "src/a.py", line: int = 3) -> Dict[str, Any]:
    return {"id": "model-id", "lens": "Somebody Else", "file": file, "line": line, "severity": severity, "title": title,
            "detail": "detail of " + title, "suggestion": "suggest " + title}


def reviewer(name: str, *findings: Dict[str, Any]) -> Dict[str, Any]:
    # No role: the mechanical reviewers run on another role, and the label names the reviewer either way.
    return {"label": name, "output": {"findings": list(findings)}}


def carl(groups: Any, *findings: Dict[str, Any]) -> Dict[str, Any]:
    return {"role": "review_carl", "output": {"findings": list(findings), "challenges": [], "duplicates": groups}}


def verdicts(rows: Dict[str, str]) -> Dict[str, Any]:
    return {"role": "verifier", "output": {"verdicts": [
        {"finding_id": k, "verdict": v, "evidence": "looked at the code", "command": ""} for k, v in rows.items()]}}


def triage(needs_you: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Buckets nothing but `needs_you`: every other high finding goes to doing_it."""
    return {"role": "triage", "output": {"doing_it": [], "needs_you": needs_you or [], "needs_measurement": [],
                                         "deferred": [], "gut_check": ""}}


def question(fid: str) -> Dict[str, Any]:
    return {"finding_id": fid, "question": {
        "id": "q", "question": "Should %s be fixed?" % fid, "context": "Found in src/a.py by a reviewer.",
        "options": [{"id": "fix", "label": "Fix it", "consequence": "The code changes"},
                    {"id": "leave", "label": "Leave as-is", "consequence": "The defect stays"}],
        "recommended": "fix", "kind": "behaviour", "reversible": True}}


def review_run(calls: List[Dict[str, Any]], box: Optional[Box] = None) -> Box:
    b = box or Box()
    script(scouts() + calls)
    review.run(b.ctx)
    return b


def pair_round(first: str, second: str, extra: List[Dict[str, Any]], second_file: str = "src/a.py") -> Box:
    """Uncle Bob reports `first`, Rachel reports `second`: ids r0-1 and r0-2."""
    return review_run([reviewer("Uncle Bob", finding(first)),
                       reviewer("Rachel", finding(second, file=second_file))] + extra)


def round0(box: Box) -> Dict[str, Any]:
    return box.flow.data("review")["rounds"][0]


def step_text(box: Box) -> str:
    return "".join(p.read_text() for p in (box.flow.path / "steps").glob("*review*.md"))


def shape(findings: List[Dict[str, Any]]) -> List[Any]:
    return [(f["id"], list(f.get("merged") or []), f.get("merged_by")) for f in findings]


def has_number(text: str, n: int) -> bool:
    return re.search(r"(?<![\w.-])%d(?![\w-])" % n, text) is not None


def token_spots(text: str, fid: str) -> List[int]:
    return [m.start() for m in re.finditer(r"(?<![\w-])%s(?![\w-])" % re.escape(fid), text)]


def guarded(name: str, fn: Callable[[], None]) -> None:
    """An exception is a red test, not a crash of the suite."""
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        h.test_result("%s raised no exception" % name, False, "%s: %s" % (type(exc).__name__, exc))


# ---- T7 and T10: four reports, two defects ----------------------------------------------------------------


def four_reports() -> Box:
    return review_run([reviewer("Uncle Bob", finding(DROP_A)), reviewer("Rachel", finding(DROP_B)),
                       reviewer("Consistency Checker", finding(DROP_C)),
                       reviewer("Code Rot Cody", finding(DROP_A, file="src/b.py")), triage()])


def t7_t10() -> None:
    box = four_reports()
    rnd = round0(box)
    fnds = rnd["findings"]
    merged = [f for f in fnds if f.get("merged")]
    h.test_result("T7: the saved round has two findings, one of them holding two absorbed ids",
                  len(fnds) == 2 and len(merged) == 1 and len(merged[0]["merged"]) == 2, str(shape(fnds)))
    h.test_result("T7: raw_count 4, distinct_count 2, no Carl merges",
                  rnd.get("raw_count") == 4 and rnd.get("distinct_count") == 2 and rnd.get("carl_merges") == [],
                  str({k: rnd.get(k) for k in ("raw_count", "distinct_count", "carl_merges")}))
    kept = sorted(f["id"] for f in fnds)
    listed = sorted(re.findall(r'(?m)^    "id": "(r0-\d+)"', prompt_of("triage")))
    h.test_result("T7: the triage prompt lists only the kept findings as findings", len(kept) == 2 and listed == kept,
                  "listed %s, kept %s" % (listed, kept))
    section = step_text(box).split("## Round 0: findings", 1)[-1].split("\n## ", 1)[0]
    summary = "\n".join(ln for ln in section.splitlines() if not ln.startswith("- "))
    h.test_result("T7: the step record's findings section shows the raw and distinct counts",
                  has_number(summary, 4) and has_number(summary, 2), section)
    journal = (box.flow.path / "journal.md").read_text()
    lines = [re.sub(r"r\d+-\d+", "", ln) for ln in journal.splitlines() if not ln.startswith("## ")]
    h.test_result("T7: the journal shows the raw and distinct counts",
                  any(has_number(ln, 4) and has_number(ln, 2) for ln in lines), journal)

    screen = mergegate.screen(box.ctx)
    rows = screen.splitlines()
    h.test_result("T10: the gate shows the distinct count as open", "  Open (2), not fixed:" in rows, screen)
    absorbed = [i for f in merged for i in f["merged"]]
    keeper = merged[0]["id"] if merged else ""

    def only_on_kept_line(fid: str) -> bool:
        if len(token_spots(screen, fid)) != 1:
            return False
        line = next(ln for ln in rows if token_spots(ln, fid))
        return (line.startswith("  - %s (" % keeper) and "also reported as " in line
                and token_spots(line, fid)[0] > line.index("also reported as "))

    h.test_result("T10: each merged id appears once, only on the kept finding's line after 'also reported as '",
                  len(absorbed) == 2 and all(only_on_kept_line(i) for i in absorbed), screen)


guarded("T7/T10", t7_t10)

# ---- T8: Carl's groups ----------------------------------------------------------------------------------


def t8_merge() -> None:
    box = pair_round(T8_A, T8_B, [carl([{"ids": ["r0-1", "r0-2"]}]), triage()])
    rnd = round0(box)
    h.test_result("T8: Carl's group is merged and marked carl", shape(rnd["findings"]) == [("r0-1", ["r0-2"], "carl")],
                  str(shape(rnd["findings"])))
    h.test_result("T8: the round lists the Carl merge", rnd.get("carl_merges") == ["r0-1"], str(rnd.get("carl_merges")))
    h.test_result("T8: the step record says the group came from Carl", "grouped by Carl" in step_text(box),
                  step_text(box))


def t8_refused(name: str, box: Box, ids: List[str]) -> None:
    rnd = round0(box)
    h.test_result("T8: no Carl group is applied when %s" % name,
                  shape(rnd["findings"]) == [(i, [], None) for i in ids] and rnd.get("carl_merges") == []
                  and rnd.get("raw_count") == len(ids),
                  "%s %s %s" % (shape(rnd["findings"]), rnd.get("carl_merges"), rnd.get("raw_count")))


def t8_two_files() -> None:
    box = pair_round(T8_A, T8_B, [carl([{"ids": ["r0-1", "r0-2"]}]), triage()], second_file="src/b.py")
    t8_refused("it spans two files", box, ["r0-1", "r0-2"])


def t8_own_finding() -> None:
    box = pair_round(T8_A, T8_B, [carl([{"ids": ["r0-1", "r0-2", "r0-3"]}],
                                       finding("logout leaves stale entries behind in memory")), triage()])
    t8_refused("a group names one of Carl's own new findings", box, ["r0-1", "r0-2", "r0-3"])


def t8_malformed() -> None:
    for name, raw in (("a string", "r0-1, r0-2"), ("an object", {"ids": ["r0-1", "r0-2"]}),
                      ("items without ids", [{"why": "same"}])):
        entry = carl(raw, finding("logout leaves stale entries behind in memory"))
        errors = schemas.validate(entry["output"], schemas.REVIEW_CARL)
        box = pair_round(T8_A, T8_B, [entry, triage()])
        rnd = round0(box)
        h.test_result("T8: duplicates as %s passes the schema and Carl is not retried" % name,
                      errors == [] and len(invocations("review_carl")) == 1, "%s %d" % (errors, len(invocations("review_carl"))))
        h.test_result("T8: duplicates as %s merges nothing and keeps Carl's own finding" % name,
                      shape(rnd["findings"]) == [(i, [], None) for i in ("r0-1", "r0-2", "r0-3")]
                      and rnd["findings"][-1]["lens"] == review.CARL and rnd.get("carl_merges") == [],
                      "%s %s" % (shape(rnd["findings"]), rnd.get("carl_merges")))


guarded("T8 merge", t8_merge)
guarded("T8 two files", t8_two_files)
guarded("T8 own finding", t8_own_finding)
guarded("T8 malformed", t8_malformed)

# ---- T9: the verifier judges every absorbed report -------------------------------------------------------


def three_reports(rulings: Dict[str, str]) -> Box:
    return review_run([reviewer("Uncle Bob", finding(DROP_A)), reviewer("Rachel", finding(DROP_B)),
                       reviewer("Consistency Checker", finding(DROP_C)), verdicts(rulings), triage()])


def t9() -> None:
    box = three_reports({"r0-1": "refuted", "r0-2": "confirmed", "r0-3": "refuted"})
    fnds = round0(box)["findings"]
    prompt = prompt_of("verifier")
    absorbed = fnds[0].get("merged") or []
    copies = fnds[0].get("merged_from") or []
    key = prompt.find('"merged_from"')
    h.test_result("T9: the verifier prompt holds a merged_from list with each absorbed id as an entry",
                  len(absorbed) == 2 and sorted(c["id"] for c in copies) == sorted(absorbed) and key >= 0
                  and all(prompt.find('"id": "%s"' % a, key) > key for a in absorbed),
                  "%s %s" % (shape(fnds), prompt[-2000:]))
    h.test_result("T9: the kept id refuted and an absorbed id confirmed leaves the finding confirmed",
                  len(fnds) == 1 and fnds[0]["status"] == "confirmed", str(fnds))

    box = three_reports({"r0-1": "refuted", "r0-2": "refuted", "r0-3": "refuted"})
    fnds = round0(box)["findings"]
    h.test_result("T9: every id refuted leaves the finding refuted",
                  len(fnds) == 1 and len(fnds[0].get("merged") or []) == 2 and fnds[0]["status"] == "refuted", str(fnds))


guarded("T9", t9)

# ---- T11: resume ------------------------------------------------------------------------------------------


def t11_resume() -> None:
    box = Box()
    script(scouts() + [reviewer("Uncle Bob", finding(T8_A)), reviewer("Rachel", finding(T8_B)),
                       carl([{"ids": ["r0-1", "r0-2"]}]), {"role": "verifier", "mode": "limit", "resets_at": 4102444800}])
    os.environ["FLOW3_LIMIT_CEILING_SECS"] = "0"
    stopped = False
    try:
        review.run(box.ctx)
    except FlowStop:
        stopped = True
    finally:
        os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)
        runner._limit_path().unlink(missing_ok=True)  # the back-off must not hold up later calls
    before = shape(box.flow.data("review")["current"]["findings"])
    script([verdicts({"r0-1": "confirmed", "r0-2": "confirmed"}), triage()])
    review.run(box.ctx)
    rnd = round0(box)
    want = [("r0-1", ["r0-2"], "carl")]
    h.test_result("T11: a run stopped at the verifier and resumed keeps merged, merged_by and raw_count",
                  stopped and before == want and shape(rnd["findings"]) == want and rnd.get("raw_count") == 2
                  and rnd.get("carl_merges") == ["r0-1"],
                  "%s %s %s %s" % (stopped, before, shape(rnd["findings"]), rnd.get("raw_count")))


def t11_verified() -> None:
    box = Box()
    saved = [dict(finding(DROP_A), id="r0-%d" % i, lens=lens, status="confirmed", evidence="e")
             for i, lens in ((1, "Uncle Bob"), (2, "Rachel"))]
    box.flow.set_data("review", {"rounds": [], "phase": "verified", "current": {
        "round": 0, "from": box.base, "to": box.head, "sweep": {}, "findings": saved,
        "promoted": ["Uncle Bob", "Rachel"], "verified": True}})
    script([triage()])
    review.run(box.ctx)
    got = shape(round0(box)["findings"])
    h.test_result("T11: a saved round already verified, with no raw_count, is not collapsed",
                  got == [("r0-1", [], None), ("r0-2", [], None)], str(got))


guarded("T11 resume", t11_resume)
guarded("T11 verified", t11_verified)

# ---- T12: the stance prompt of an absorbed reviewer ---------------------------------------------------------


def t12() -> None:
    box = Box(stances=True)
    review_run([reviewer("Uncle Bob", finding(DROP_A, "medium")), reviewer("Rachel", finding(DROP_B, "medium")),
                triage(needs_you=[question("r0-1")])], box)
    saved = box.flow.data("review")["current"]["findings"]
    prompts = {r["label"]: r["prompt"] for r in invocations("review_stances")}
    h.test_result("T12: the two reports were merged", shape(saved) == [("r0-1", ["r0-2"], "rule")], str(shape(saved)))
    for name in ("Uncle Bob", "Rachel"):
        own = prompts.get("stances:%s" % name, "").split("## Your own advice", 1)[-1].split("## The open questions", 1)[0]
        h.test_result("T12: %s's own advice lists the kept finding" % name,
                      '"id": "r0-1"' in own and "(you reported no findings this round)" not in own, own[:800])


guarded("T12", t12)

# ---- T13: the gate's measurement line ------------------------------------------------------------------------


def t13() -> None:
    box = Box()
    kept = dict(finding(DROP_A), id="r0-1", lens="Uncle Bob", status="needs_measurement", evidence="e",
                bucket="needs_measurement", merged=["r0-2", "r0-12"], merged_by="rule",
                merged_lenses=["Rachel"],
                merged_from=[dict(finding(DROP_B), id=i, lens="Rachel") for i in ("r0-2", "r0-12")])
    command = "python3 -m pytest"
    box.flow.set_data("review", {"phase": "done", "rounds": [{
        "round": 0, "from": box.base, "to": box.head, "gut_check": "", "answers": {}, "findings": [kept],
        "raw_count": 3, "distinct_count": 1, "carl_merges": [],
        "triage": {"doing_it": [], "needs_you": [], "deferred": [], "gut_check": "",
                   "needs_measurement": [{"finding_id": "r0-1", "command": command, "read_only": True,
                                          "confirms_if": "red"}]},
        "measurements": [{"finding_id": "r0-1", "command": command, "exit_code": None, "output": "", "ran": False,
                          "confirms_if": "red"}]}]})
    screen = mergegate.screen(box.ctx)
    rows = screen.splitlines()
    line = next((ln for ln in rows if ln.startswith("  - r0-1: `%s`" % command)), "")
    tail = line.split("; also reported as ", 1)[-1] if "; also reported as " in line else ""
    h.test_result("T13: the measurement line ends with the merged ids",
                  re.findall(r"r\d+-\d+", tail) == ["r0-2", "r0-12"] and line.endswith("r0-12"), screen)
    h.test_result("T13: each merged id appears once on the screen, after 'also reported as '",
                  all(len(token_spots(screen, i)) == 1 and token_spots(line, i)
                      and token_spots(line, i)[0] > line.find("also reported as ") >= 0 for i in ("r0-2", "r0-12")),
                  screen)
    h.test_result("T13: no merged id is listed under Open", bool(tail) and "  Open: none" in rows, screen)


guarded("T13", t13)

# ---- T14: the gate's Fixed and Deferred lines with merged findings ---------------------------------------------


def t14() -> None:
    box = Box()
    fixed_kept = dict(finding(DROP_A), id="r0-1", lens="Uncle Bob", status="confirmed", evidence="e",
                      bucket="doing_it", merged=["r0-2"], merged_by="rule", merged_lenses=["Rachel"],
                      merged_from=[dict(finding(DROP_B), id="r0-2", lens="Rachel")])
    deferred_kept = dict(finding("a different defect"), id="r0-3", lens="Uncle Bob", status="confirmed",
                         evidence="e", bucket="deferred", merged=["r0-4"], merged_by="rule", merged_lenses=["Rachel"],
                         merged_from=[dict(finding("a different defect"), id="r0-4", lens="Rachel")])
    box.flow.set_data("review", {"phase": "done", "rounds": [{
        "round": 0, "from": box.base, "to": box.head, "gut_check": "", "answers": {},
        "findings": [fixed_kept, deferred_kept], "raw_count": 4, "distinct_count": 2, "carl_merges": [],
        "triage": {"doing_it": [], "needs_you": [], "needs_measurement": [], "gut_check": "",
                   "deferred": [{"finding_id": "r0-3", "reason": "later"}]},
        "measurements": []}]})
    # The fix round fixed both reports of the first defect; the absorbed id must not appear as its own item.
    box.flow.set_data("fix", {"rounds": [{"fixed": ["r0-1", "r0-2"], "open": []}]})
    screen = mergegate.screen(box.ctx)
    rows = screen.splitlines()
    fixed = [ln for ln in rows if ln.startswith("  Fixed: ")]
    deferred = [ln for ln in rows if ln.startswith("  - r0-3 (")]
    h.test_result("T14: Fixed names the kept finding once, with its absorbed id after 'also reported as '",
                  len(fixed) == 1 and fixed[0].startswith("  Fixed: r0-1 (") and "also reported as r0-2" in fixed[0]
                  and token_spots(fixed[0], "r0-2")[0] > fixed[0].index("also reported as "), screen)
    h.test_result("T14: an absorbed id that was fixed is not listed as its own item",
                  len(token_spots(screen, "r0-2")) == 1, screen)
    h.test_result("T14: Deferred names the kept finding with its absorbed id and the reason",
                  len(deferred) == 1 and "also reported as r0-4" in deferred[0] and deferred[0].endswith(": later")
                  and len(token_spots(screen, "r0-4")) == 1, screen)


guarded("T14", t14)

h.summarize_and_exit()
