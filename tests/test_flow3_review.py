#!/usr/bin/env python3
"""
Tests for scripts/flow3/steps/review.py (PLAN.md 7.5). No real model is called: the fake claude binary
(tests/flow3_fake_claude.py) answers, scripted per scenario by role and label.

Labels the stage uses: sweep-<i>, <reviewer name>, verify-<i>, triage-<round>.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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
from _template_repo import seeded_repo  # noqa: E402

from scripts.flow3 import config, context, heal, mergegate, questions, repoconfig, runner, stakes, tickets  # noqa: E402
from scripts.flow3.provider import ProviderError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3 import retry  # noqa: E402
from scripts.flow3.steps import common, review, review_route  # noqa: E402
from scripts.flow3.steps import plan as plan_mod  # noqa: E402
from scripts.flow3.types import FlowStop, StageResult  # noqa: E402

_REAL_SLEEPS = (heal._sleep, runner._sleep)  # restored before the summary
heal._sleep = lambda s: None  # type: ignore[assignment]
runner._sleep = lambda s: None  # type: ignore[assignment]

h = Harness("Flow v3 review stage")
_COUNTER = [0]


def sh(args: List[str], cwd: Path) -> str:
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


class Box:
    """A sandbox repo (the clone is the worktree), a flow with a plan and a base sha, and its Ctx."""

    def __init__(self, stances: bool = False, signoff: bool = True) -> None:
        _COUNTER[0] += 1
        n = _COUNTER[0]
        origin = TMP / ("o%d.git" % n)
        self.clone = TMP / ("c%d" % n)
        self.base = seeded_repo(TMP, origin, self.clone, {
            ".claude/flow.yaml":
                "provider: local\ncheck: {full: 'true'}\n" + ("questions: {panel_stances: true}\n" if stances else ""),
            "README.md": "Nick keeps the change consistent\n",
            "docs/adr/0001.md": "NICK-SAYS-ADR keep one helper\n",
        })
        if not signoff:  # files without asking; only the outside config file may turn the sign-off list off (#1290)
            outside = repoconfig.external_config_file(self.clone)
            outside.parent.mkdir(parents=True, exist_ok=True)
            outside.write_text("provider: local\ncheck: {full: 'true'}\nquestions: {file_signoff: false}\n")
        issues = origin / "flow3" / "issues"
        issues.mkdir(parents=True)
        (issues / ("%d.md" % n)).write_text("# Review ticket\n\nBody.\n")
        self.flow = FlowDir.create(repoconfig.repo_name(self.clone), n, "Review ticket", self.clone)
        self.flow.set("worktree", str(self.clone))
        self.flow.set("base", "main")
        self.flow.set_data("worktree", {"base_sha": self.base})
        self.flow.set_data("plan", {"plan": {"goal": "Add the a module.", "non_goals": ["Rewrite b"]}})
        self.ctx = context.build(self.flow)

    def commit(self, rel: str, text: str, msg: str = "work") -> str:
        p = self.clone / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        sh(["git", "add", "-A"], self.clone)
        sh(["git", "commit", "-q", "-m", msg], self.clone)
        return sh(["git", "rev-parse", "HEAD"], self.clone)


def script(calls: List[Dict[str, Any]]) -> None:
    for p in (SCRIPT, Path(str(SCRIPT) + ".consumed"), LOG):
        if p.exists():
            p.unlink()
    SCRIPT.write_text(json.dumps({"calls": calls}))


def invocations(role: Optional[str] = None) -> List[Dict[str, Any]]:
    if not LOG.exists():
        return []
    rows = [json.loads(line) for line in LOG.read_text().splitlines() if line.strip()]
    return [r for r in rows if role is None or r["role"] == role]


def counts() -> Dict[str, int]:
    out: Dict[str, int] = {}
    for r in invocations():
        out[r["role"]] = out.get(r["role"], 0) + 1
    return out


NICK = "North Star Nick"
NICK_LENSES = ("adrs", "docs")  # a local-provider repo runs no in-flight lens (that one needs a github provider)


def nick_scouts() -> List[Dict[str, Any]]:
    """Nick's north-star scouts, one per lens a local-provider repo runs. The adrs lens finds one item, so a test can see it reach Nick."""
    rel = [{"id": "ADR-1", "where": "docs/adr/0001.md:1", "says": "NICK-SAYS-ADR keep one helper", "touches": "src/a.py"}]
    return [{"role": "north_star_scout", "label": lens,
             "output": {"sources_read": ["docs/adr/0001.md"], "unreadable": [], "related": rel if lens == "adrs" else []}}
            for lens in NICK_LENSES]


def scouts(lens_candidates: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Six identical review scout answers, then Nick's north-star scouts (a full round runs Nick too).
    A lens name outside a call's group is dropped by the stage."""
    out = {"lenses": [{"lens": k, "candidates": v} for k, v in lens_candidates.items()]}
    return [{"role": "review_scout", "output": out} for _ in range(6)] + nick_scouts()


def finding(title: str, severity: str = "medium", file: str = "src/a.py", line: int = 3) -> Dict[str, Any]:
    return {"id": "model-id", "lens": "Somebody Else", "file": file, "line": line, "severity": severity,
            "title": title, "detail": "detail of " + title, "suggestion": "suggest " + title}


def reviewer(name: str, findings: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"role": "reviewer", "label": name, "output": {"findings": findings}}


def verdicts(rows: Dict[str, str]) -> Dict[str, Any]:
    return {"role": "verifier", "output": {"verdicts": [
        {"finding_id": k, "verdict": v, "evidence": "looked at the code", "command": ("git log" if v == "needs_measurement" else "")}
        for k, v in rows.items()]}}


def triage(doing: Optional[List[str]] = None, needs_you: Optional[List[Dict[str, Any]]] = None,
           measure: Optional[List[Dict[str, Any]]] = None, deferred: Optional[List[str]] = None) -> Dict[str, Any]:
    return {"role": "triage", "output": {
        "doing_it": [{"finding_id": f, "fix": "do the fix for " + f, "files": ["src/a.py"]} for f in doing or []],
        "needs_you": needs_you or [],
        "needs_measurement": measure or [],
        "deferred": [{"finding_id": f, "reason": "later", "kind": "non_goal", "non_goal": "N1"} for f in deferred or []],
        "gut_check": "one shared premise: none"}}


def question(fid: str, options: Optional[List[Dict[str, str]]] = None, rec: str = "fix") -> Dict[str, Any]:
    return {"finding_id": fid, "question": {
        "id": "whatever", "question": "Should %s be fixed?" % fid, "context": "Found in src/a.py by a reviewer.",
        "options": options or [{"id": "fix", "label": "Fix it", "consequence": "The code changes"},
                               {"id": "leave", "label": "Leave as-is", "consequence": "The defect stays"}],
        "recommended": rec, "kind": "behaviour", "reversible": True}}


def reviewer_labels() -> List[str]:
    """Labels of every full-reviewer call, on either reviewer role (Carl's own call is not one of them)."""
    return sorted(r["label"] for r in invocations() if r["role"] in ("reviewer", "reviewer_mech"))


def data(box: Box) -> Dict[str, Any]:
    return box.flow.data("review")


def result_info(res: StageResult) -> Dict[str, Any]:
    return res.info


# More changed lines than a small first round (config.LIGHT_DIFF_LINES, which is above
# review.SMALL_DIFF_LINES), for the tests about a diff that is not small and a flow off the light path.
BIG = "".join("filler_%d = %d\n" % (i, i) for i in range(config.LIGHT_DIFF_LINES + 5))

# ---- lens_groups ------------------------------------------------------------------------------

lenses = [e for e in common.reviewers("review") if e["name"] != review.CARL]
groups = review.lens_groups(lenses)
flat = [e["name"] for g in groups for e in g]
h.test_result("lens_groups: every review lens exactly once", sorted(flat) == sorted(e["name"] for e in lenses)
              and len(flat) == len(set(flat)) and len(lenses) >= 20, "%d lenses, %d placed" % (len(lenses), len(flat)))
h.test_result("lens_groups: about 6 groups of 4 or 5", len(groups) == 6 and all(4 <= len(g) <= 5 for g in groups),
              str([len(g) for g in groups]))
h.test_result("lens_groups: small and empty inputs", review.lens_groups(lenses[:3]) == [[e] for e in lenses[:3]]
              and review.lens_groups([]) == [])

# ---- is_read_only_command ---------------------------------------------------------------------

ok_cmds = ["git log --oneline", "git diff main...HEAD", "git show HEAD:src/a.py", "git status", "git grep -n foo src",
           "git ls-files", "git rev-parse HEAD", "git blame src/a.py", "grep -rn 'a b' src", "rg foo src", "ls -la src",
           "cat src/a.py", "wc -l src/a.py", "head -n 5 src/a.py", "tail -n 5 src/a.py", "find src -name '*.py'",
           "git log --pretty=format:%h"]
bad_cmds = ["", "   ", "rm -rf src", "git push", "git commit -m x", "git checkout main", "git diff --output=out.txt",
            "git grep -O less foo", "git -c core.pager=x log", "cat a; rm b", "cat a && ls", "ls | wc", "cat a > b",
            "cat < a", "echo `id`", "cat $(id)", "cat a\nrm b", "python3 -m pytest", "pytest", "python3 -c 'print(1)'",
            "find . -delete", "find . -exec rm {} +", "find . -fprint out", "rg --pre ./x foo", "cat /etc/passwd",
            "cat ../x", "cat ~/x", "cat 'unterminated", "tail -f log", "sh -c ls", "curl http://example.invalid"]
h.test_result("is_read_only_command: accepts the allowlist", all(review.is_read_only_command(c) for c in ok_cmds),
              str([c for c in ok_cmds if not review.is_read_only_command(c)]))
h.test_result("is_read_only_command: rejects writers, metacharacters and the rest",
              not any(review.is_read_only_command(c) for c in bad_cmds),
              str([c for c in bad_cmds if review.is_read_only_command(c)]))

# ---- _normalize (the fallback bucketing) ------------------------------------------------------

fs = [{"id": "a", "severity": "critical", "file": "x", "title": "t", "detail": "d", "status": "confirmed"},
      {"id": "b", "severity": "high", "file": "x", "title": "t", "detail": "d", "status": "confirmed"},
      {"id": "c", "severity": "low", "file": "x", "title": "t", "detail": "d", "status": "confirmed"},
      {"id": "d", "severity": "high", "file": "x", "title": "t", "detail": "d", "status": "refuted"},
      {"id": "e", "severity": "low", "file": "x", "title": "t", "detail": "d", "status": "needs_measurement"}]
norm = review._normalize({"doing_it": [{"finding_id": "e", "fix": "f", "files": []}, {"finding_id": "zzz", "fix": "f"}],
                          "needs_you": [{"finding_id": "e", "question": {}}],
                          "needs_measurement": [], "deferred": [{"finding_id": "c", "reason": "later"},
                                                                 {"finding_id": "d", "reason": "refuted one"}]}, fs)
ids = {b: [i["finding_id"] for i in norm[b]] for b in review.BUCKETS}
h.test_result("normalize: omitted critical/high go to doing_it, omitted low to deferred 'not triaged'",
              sorted(ids["doing_it"]) == ["a", "b"] and ids["deferred"] == ["c"]
              and norm["deferred"][0]["reason"] == "later", str(ids))
h.test_result("normalize: duplicate keeps needs_you first; unknown and refuted ids dropped",
              ids["needs_you"] == ["e"] and "zzz" not in sum(ids.values(), []) and "d" not in sum(ids.values(), []), str(ids))
norm2 = review._normalize({}, fs[2:3])
h.test_result("normalize: not triaged reason", norm2["deferred"] == [{"finding_id": "c", "reason": "not triaged"}])

# ---- #938: a long diff names every file it leaves out ------------------------------------------


def _fdiff(path: str, size: int) -> str:
    return "diff --git a/%s b/%s\n--- a/%s\n+++ b/%s\n@@ -1 +1 @@\n+%s\n" % (path, path, path, path, "x" * size)


big = _fdiff("src/a.py", 20000) + _fdiff("src/huge.py", 50000) + _fdiff("src/c.py", 20000) + _fdiff("src/d.py", 30000)
text938, note938 = review._cap_diff(big)
h.test_result("#938: a long diff keeps whole files that fit and names each file it leaves out",
              len(text938) <= review.DIFF_CAP and "+++ b/src/a.py" in text938 and "+++ b/src/c.py" in text938
              and "src/huge.py" not in text938 and "- src/huge.py" in note938 and "- src/d.py" in note938
              and "- src/a.py" not in note938, note938)
h.test_result("#938: a short diff is shown whole with no note", review._cap_diff(_fdiff("a.py", 10)) == (_fdiff("a.py", 10), ""))
one = _fdiff("src/one.py", review.DIFF_CAP + 10)
t1, n1 = review._cap_diff(one)
h.test_result("#938: a single file too long to fit shows its start and is named",
              len(t1) == review.DIFF_CAP and "- src/one.py" in n1, n1)
sec938 = review._sections({"round": 0, "from": "a" * 40, "to": "b" * 40, "findings": [], "triage": {}, "measurements": [], "answers": {},
                           "size": {"lines": 900, "small": False, "not_inline": ["src/huge.py", "src/d.py"]}},
                          3, [], True)
h.test_result("#938: the review record says which files were not shown inline",
              "not in it" in sec938[0][1] and "src/huge.py, src/d.py" in sec938[0][1], sec938[0][1])

# ---- a full round, no questions ---------------------------------------------------------------

box = Box()
box.commit("src/a.py", "UNIQUE_DIFF_MARK = 1\n")
script(scouts({"Uncle Bob": [{"file": "src/a.py", "line": 1, "note": "NOTE-UB"}],
               "Rachel": [{"file": "src/a.py", "line": 1, "note": "NOTE-RACHEL"}],
               "Not A Lens": [{"note": "NOTE-BOGUS"}]})
       + [reviewer("Uncle Bob", [finding("T-UB-high", "high")]),
          reviewer("Rachel", [finding("T-RACHEL-medium", "medium")]),
          reviewer("Security Sage", [finding("T-SAGE-low", "low")]),
          verdicts({"r0-1": "confirmed", "r0-2": "refuted"}),
          triage(doing=["r0-1"], deferred=["r0-3"])])
res = review.run(box.ctx)
n = counts()
h.test_result("sweep: one scout call per group, each with the same diff, covering every lens",
              n.get("review_scout") == 6
              and all("UNIQUE_DIFF_MARK" in r["prompt"] for r in invocations("review_scout"))
              and sorted(r["label"] for r in invocations("review_scout")) == ["sweep-%d" % i for i in range(6)]
              and all(e["name"] in " ".join(r["prompt"] for r in invocations("review_scout")) for e in lenses),
              str(n))
called = reviewer_labels()
h.test_result("promote: exactly the lenses with candidates plus the four always-run reviewers",
              called == sorted(["Uncle Bob", "Rachel", "Security Sage", "North Star Nick", "Code Rot Cody",
                                "Consistency Checker"]), str(called))
h.test_result("promote: the reviewers the index marks haiku run on the cheap role, the rest on the reviewer role",
              sorted(r["label"] for r in invocations("reviewer_mech")) == ["Code Rot Cody", "Consistency Checker"], str(n))
carl_calls = invocations("review_carl")
h.test_result("Carl runs once, after the others, with their findings in front of him, and is not a swept lens",
              len(carl_calls) == 1 and "T-UB-high" in carl_calls[0]["prompt"] and "T-SAGE-low" in carl_calls[0]["prompt"]
              and "UNIQUE_DIFF_MARK" in carl_calls[0]["prompt"]
              and not any("- Contrarian Carl:" in r["prompt"] for r in invocations("review_scout"))
              and "Contrarian Carl" not in called, str(n))
by_label = {r["label"]: r["prompt"] for r in invocations("reviewer")}
h.test_result("promote: blind, no reviewer prompt holds another reviewer's candidates or findings",
              "NOTE-UB" in by_label["Uncle Bob"] and "NOTE-RACHEL" not in by_label["Uncle Bob"]
              and "NOTE-RACHEL" in by_label["Rachel"] and "NOTE-UB" not in by_label["Rachel"]
              and "NOTE-BOGUS" not in "".join(by_label.values())
              and not any("T-UB" in p or "T-RACHEL" in p or "T-SAGE" in p for p in by_label.values())
              and "UNIQUE_DIFF_MARK" in by_label["Security Sage"], "")
h.test_result("Nick's north-star lenses are built once through north_star: three scout calls, and the adrs item is in his prompt only",
              sorted(r["label"] for r in invocations("north_star_scout")) == sorted(NICK_LENSES)
              and "NICK-SAYS-ADR" in by_label.get(NICK, "") and "NICK-SAYS-ADR" not in by_label.get("Uncle Bob", ""),
              str([r["label"] for r in invocations("north_star_scout")]))
rnd = data(box)["rounds"][0]
fnd = {f["id"]: f for f in rnd["findings"]}
h.test_result("promote: ids assigned by the driver in lens order, lens set to the reviewer name",
              list(fnd) == ["r0-1", "r0-2", "r0-3"] and fnd["r0-1"]["lens"] == "Uncle Bob"
              and fnd["r0-2"]["lens"] == "Security Sage" and fnd["r0-3"]["lens"] == "Rachel", str(list(fnd.values())))
h.test_result("verify: statuses set; an unruled finding counts as confirmed",
              fnd["r0-1"]["status"] == "confirmed" and fnd["r0-2"]["status"] == "refuted"
              and fnd["r0-3"]["status"] == "confirmed" and "did not rule" in fnd["r0-3"]["evidence"], str(fnd))
tri_prompt = invocations("triage")[0]["prompt"]
h.test_result("triage: refuted findings never reach it; goal and non-goals do",
              "T-UB-high" in tri_prompt and "T-RACHEL-medium" in tri_prompt and "T-SAGE-low" not in tri_prompt
              and "Add the a module." in tri_prompt and "Rewrite b" in tri_prompt, "")
t = rnd["triage"]
h.test_result("triage: a non-goal deferral stays deferred and is not asked again",
              [i["finding_id"] for i in t["doing_it"]] == ["r0-1"]
              and t["deferred"] == [{"finding_id": "r0-3", "reason": 'the plan\'s non-goal "Rewrite b": later',
                                     "kind": "non_goal", "non_goal": "N1"}]
              and "Contrarian Carl (after the others)" in rnd["promoted"], str(t))
h.test_result("round is recorded: from base, to head, gut check, buckets on findings",
              rnd["round"] == 0 and rnd["from"] == box.base and rnd["to"] == sh(["git", "rev-parse", "HEAD"], box.clone), "")
h.test_result("done with fix_needed true when there is a doing_it item",
              res.kind == "done" and result_info(res) == {"fix_needed": True, "last_round": True}
              and "current" not in data(box) and rnd["gut_check"] == "one shared premise: none"
              and fnd["r0-1"]["bucket"] == "doing_it" and fnd["r0-3"]["bucket"] == "deferred", str(res))
rec = (box.flow.path / "steps").glob("*review*.md")
text = "".join(p.read_text() for p in rec)
h.test_result("step record and journal are written", "T-UB-high" in text and "gut check" in text
              and (box.flow.path / "journal.md").exists(), text[:300])

# ---- no doing_it, no sendback: fix_needed false; unhandled sendback: true -----------------------

box = Box()
box.commit("src/a.py", "x = 1\n")
script(scouts({"Uncle Bob": [{"note": "n"}]}) + [reviewer("Uncle Bob", [finding("only a note")]),
       verdicts({"r0-1": "confirmed"}), triage(deferred=["r0-1"])])
res = review.run(box.ctx)
h.test_result("fix_needed is false with nothing in doing_it", res.kind == "done" and res.info == {"fix_needed": False, "last_round": True}, str(res))

box = Box()
box.commit("src/a.py", "x = 1\n")
box.flow.set_data("sendback", {"notes": "please redo the error text", "handled": False})
script([])
res = review.run(box.ctx)
h.test_result("fix_needed is true with an unhandled sendback and no findings",
              res.info == {"fix_needed": True, "last_round": True} and counts().get("triage", 0) == 0 and counts().get("verifier", 0) == 0, str(res))
box.flow.set_data("sendback", {"notes": "please redo the error text", "handled": True})
box2 = Box()
box2.commit("src/a.py", "x = 1\n")
box2.flow.set_data("sendback", {"notes": "done already", "handled": True})
script([])
res = review.run(box2.ctx)
h.test_result("a handled sendback does not force a fix", res.info == {"fix_needed": False, "last_round": True}, str(res))

# ---- empty diff -------------------------------------------------------------------------------

box = Box()
script([])
res = review.run(box.ctx)
h.test_result("empty diff short-circuits: an empty round, no model calls",
              res.kind == "done" and res.info == {"fix_needed": False} and counts() == {}
              and len(data(box)["rounds"]) == 1 and data(box)["rounds"][0]["findings"] == [], str(counts()))
box = Box()
box.flow.set_data("sendback", {"notes": "n", "handled": False})
res = review.run(box.ctx)
h.test_result("empty diff with an unhandled sendback still needs a fix", res.info == {"fix_needed": True}, str(res))

# ---- round 1 reviews only the fix diff, with one fix review (#1117) --------------------------------

box = Box()
c0 = box.commit("src/a.py", "ROUND0_CONTENT = 1\n")
box.flow.set_data("review", {"rounds": [{"round": 0, "from": box.base, "to": c0, "findings": [], "triage": {},
                                         "measurements": [], "gut_check": "", "answers": {}}]})
box.commit("src/b.py", "ROUND1_CONTENT = 2\n" + BIG)
script([])
res = review.run(box.ctx)
fr = invocations("fix_review")
rr = data(box)["rounds"]
h.test_result("round 1 reviews rounds[0].to..HEAD only",
              len(fr) == 1 and "ROUND1_CONTENT" in fr[0]["prompt"] and "ROUND0_CONTENT" not in fr[0]["prompt"]
              and len(rr) == 2 and rr[1]["round"] == 1 and rr[1]["from"] == c0, str(counts()))
h.test_result("round 1 on the full path: exactly one fix_review call, no sweep, promote or Carl",
              counts() == {"fix_review": 1} and rr[1]["mode"] == "fix_review" and rr[1]["promoted"] == [review.FIX_REVIEW],
              str(counts()))
done = [e for e in box.flow.events() if e.get("kind") == "review_round_done"]
h.test_result("round 1 records what it found for ticket-costs",
              [(e["round"], e["mode"], e["findings"], e["majors"]) for e in done] == [(1, "fix_review", 0, 0)], str(done))

# ---- round 1: a fix the fix verifier ruled not landed is an open finding again -------------------

box = Box()
c0 = box.commit("src/a.py", "a = 1\n")
orig = {"id": "r0-1", "lens": "Uncle Bob", "file": "src/a.py", "line": 1, "severity": "high", "title": "loop leaks",
        "detail": "the loop leaks a handle", "suggestion": "close it", "bucket": "doing_it", "status": "confirmed"}
box.flow.set_data("review", {"rounds": [{"round": 0, "from": box.base, "to": c0, "findings": [orig],
                                         "triage": {"doing_it": [{"finding_id": "r0-1", "fix": "close it"}]},
                                         "measurements": [], "gut_check": "", "answers": {}}]})
box.flow.set_data("fix", {"rounds": [{"round": 0, "fixed": [], "not_landed": ["r0-1"],
                                      "evidence": {"r0-1": "the handle is still open on line 1"}}]})
box.commit("src/a.py", "a = 2\n" + BIG)
script([verdicts({"r1-1": "confirmed"}), triage(doing=["r1-1"])])
res = review.run(box.ctx)
tri = invocations("triage")
r1 = data(box)["rounds"][1]
h.test_result("a not-landed fix comes back as a round-1 finding in triage's input",
              len(tri) == 1 and "Not fixed yet: loop leaks" in tri[0]["prompt"]
              and r1["findings"][0]["repeat_of"] == "r0-1" and r1["findings"][0]["severity"] == "high"
              and "still open on line 1" in r1["findings"][0]["detail"], str(r1["findings"]))
op = review.open_findings(box.flow)
h.test_result("open_findings lists the carried finding, not its original", [f["id"] for f in op] == ["r1-1"], str(op))

# ---- round 1: a finding round 0 already raised records repeat_of (#1118) ---------------------------

box = Box()
c0 = box.commit("src/a.py", "a = 1\n")
seen = dict(finding("cache key ignores the locale"), id="r0-1", status="confirmed")
box.flow.set_data("review", {"rounds": [{"round": 0, "from": box.base, "to": c0, "findings": [seen], "triage": {},
                                         "measurements": [], "gut_check": "", "answers": {}}]})
box.commit("src/a.py", "a = 2\n" + BIG)
script([{"role": "fix_review", "output": {"findings": [finding("Cache key ignores the locale."),
                                                        finding("brand new thing", file="src/z.py")]}},
        verdicts({"r1-1": "confirmed", "r1-2": "confirmed"}), triage(doing=["r1-1", "r1-2"])])
review.run(box.ctx)
r1 = data(box)["rounds"][1]
h.test_result("round 1: the repeat names its round-0 twin, the new finding does not",
              [(f["id"], f.get("repeat_of")) for f in r1["findings"]] == [("r1-1", "r0-1"), ("r1-2", None)]
              and r1["prior_dedupe"] == {"r1-1": "r0-1"}, str(r1["findings"]))

# ---- Security Sage joins a fix review only when a fix touched security ---------------------------

sec = {"id": "r0-1", "lens": "Security Sage", "file": "src/auth.py", "severity": "high", "title": "t"}
plain = {"id": "r0-2", "lens": "Uncle Bob", "file": "src/a.py", "severity": "low", "title": "t"}
rounds0 = [{"round": 0, "findings": [sec, plain]}]
h.test_result("sage_wanted: a fixed security finding, or a delta in a security finding's file",
              review.sage_wanted(rounds0, {"fixed": ["r0-1"]}, ["src/a.py"])
              and review.sage_wanted(rounds0, {"fixed": ["r0-2"]}, ["src/auth.py"])
              and not review.sage_wanted(rounds0, {"fixed": ["r0-2"]}, ["src/a.py"]))
flagged = {"id": "r0-3", "lens": "Uncle Bob", "file": "./src/keys.py", "severity": "medium", "title": "t",
           "security": True}
rounds_flag = [{"round": 0, "findings": [flagged, plain]}]
h.test_result("sage_wanted: a security flag with a plain lens counts (#1117)",
              review.sage_wanted(rounds_flag, {"fixed": ["r0-3"]}, ["src/a.py"]))
h.test_result("sage_wanted: paths are normalised on both sides (./src/keys.py against src/keys.py)",
              review.sage_wanted(rounds_flag, {"fixed": ["r0-2"]}, ["src/keys.py"])
              and review.sage_wanted(rounds0, {"fixed": ["r0-2"]}, ["./src/auth.py"]))

# ---- a later-round fix_review finding keeps its security flag (#1117) ----------------------------

box = Box()
c0 = box.commit("src/a.py", "a = 1\n")
box.flow.set_data("review", {"rounds": [{"round": 0, "from": box.base, "to": c0, "findings": [], "triage": {},
                                         "measurements": [], "gut_check": "", "answers": {}}]})
box.commit("src/a.py", "a = 2\n" + BIG)
script([{"role": "fix_review", "output": {"findings": [dict(finding("token logged", "low"), security=True)]}},
        verdicts({"r1-1": "confirmed"}), triage(doing=["r1-1"])])
review.run(box.ctx)
kept = data(box)["rounds"][1]["findings"][0]
h.test_result("a fix_review finding flagged security keeps the flag, is never low stakes, and is major",
              kept.get("security") is True and kept["lens"] == review.FIX_REVIEW
              and stakes.low_stakes({"kind": "detail", "findings": [kept]}, box.ctx, ["src/a.py"]) is None
              and review_route.major(kept), str(kept))

# ---- #1117 F12: Security Sage runs in a later round when a fix touched security ----------------------

box = Box()
c0 = box.commit("src/auth.py", "a = 1\n")
sec0 = {"id": "r0-1", "lens": review.SAGE, "file": "src/auth.py", "line": 1, "severity": "high", "title": "token leak",
        "detail": "d", "bucket": "doing_it", "status": "confirmed"}
box.flow.set_data("review", {"rounds": [{"round": 0, "from": box.base, "to": c0, "findings": [sec0],
                                         "triage": {"doing_it": [{"finding_id": "r0-1", "fix": "x"}]},
                                         "measurements": [], "gut_check": "", "answers": {}}]})
box.flow.set_data("fix", {"rounds": [{"review_round": 0, "fixed": ["r0-1"], "open": []}]})
box.commit("src/auth.py", "a = 2\n" + BIG)
script([{"role": "fix_review", "output": {"findings": []}},
        reviewer(review.SAGE, [finding("token still in the error text", "medium", file="src/auth.py")]),
        verdicts({"r1-1": "confirmed"}), triage(doing=["r1-1"])])
review.run(box.ctx)
r1 = data(box)["rounds"][1]
h.test_result("F12: a later round after a security fix calls Security Sage beside the fix review, and keeps its finding",
              counts().get("fix_review") == 1 and reviewer_labels() == [review.SAGE]
              and r1["promoted"] == [review.FIX_REVIEW, review.SAGE]
              and [(f["id"], f["lens"]) for f in r1["findings"]] == [("r1-1", review.SAGE)], str((counts(), r1)))

# ---- #1117 F13, F37: model and not-landed findings get unique ids; refuted findings count for nothing --------

box = Box()
c0 = box.commit("src/a.py", "a = 1\n")
orig = {"id": "r0-1", "lens": "Uncle Bob", "file": "src/a.py", "line": 1, "severity": "medium", "title": "loop leaks",
        "detail": "the loop leaks a handle", "bucket": "doing_it", "status": "confirmed"}
box.flow.set_data("review", {"rounds": [{"round": 0, "from": box.base, "to": c0, "findings": [orig],
                                         "triage": {"doing_it": [{"finding_id": "r0-1", "fix": "close it"}]},
                                         "measurements": [], "gut_check": "", "answers": {}}]})
box.flow.set_data("fix", {"rounds": [{"review_round": 0, "fixed": [], "not_landed": ["r0-1"], "evidence": {}}]})
box.commit("src/a.py", "a = 2\n" + BIG)
script([{"role": "fix_review", "output": {"findings": [finding("brand new crash", "high", file="src/z.py")]}},
        verdicts({"r1-1": "refuted", "r1-2": "confirmed"}), triage(doing=["r1-2"])])
review.run(box.ctx)
r1 = data(box)["rounds"][1]
h.test_result("F13: a model finding and a not-landed finding in one round get distinct ids",
              [(f["id"], f.get("source")) for f in r1["findings"]] == [("r1-1", None), ("r1-2", "not_landed")],
              str(r1["findings"]))
done = [e for e in box.flow.events() if e.get("kind") == "review_round_done"]
h.test_result("F37: review_round_done counts neither the refuted finding nor its high severity",
              [(e["findings"], e["majors"]) for e in done] == [(1, 0)], str(done))

# ---- #1117 F17: a fix round that committed nothing still raises its not-landed fixes -----------------------

box = Box()
c0 = box.commit("src/a.py", "a = 1\n" + BIG)
box.flow.set_data("review", {"rounds": [{"round": 0, "from": box.base, "to": c0, "findings": [orig],
                                         "triage": {"doing_it": [{"finding_id": "r0-1", "fix": "close it"}]},
                                         "measurements": [], "gut_check": "", "answers": {}}]})
box.flow.set_data("fix", {"rounds": [{"review_round": 0, "fixed": [], "not_landed": ["r0-1"], "evidence": {}}]})
script([verdicts({"r1-1": "confirmed"}), triage(doing=["r1-1"])])
res = review.run(box.ctx)
r1 = data(box)["rounds"][1]
h.test_result("F17: no new commit, a not-landed fix: the finding is raised again with no fix_review call",
              "fix_review" not in counts() and [(f["id"], f.get("repeat_of")) for f in r1["findings"]] == [("r1-1", "r0-1")]
              and res.info.get("fix_needed") is True, str((counts(), r1["findings"], res.info)))

# ---- #1117 F40: a re-entered round writes its review_round event once ---------------------------------------

rounds_seen = [e.get("round") for e in box.flow.events() if e.get("kind") == "review_round"]
review._round_event(box.flow, 1)
review._round_event(box.flow, 2)
again = [e.get("round") for e in box.flow.events() if e.get("kind") == "review_round"]
h.test_result("F40: a second call for a round already recorded writes nothing; a new round is recorded",
              rounds_seen == [1] and again == [1, 2], str((rounds_seen, again)))

# ---- #1117 F2: an open regression is an open finding, also after a send-back fix round ----------------------

box = Box()
box.flow.set_data("review", {"rounds": [{"round": 0, "from": "a", "to": "b", "findings": [
    {"id": "r0-1", "status": "confirmed", "bucket": "doing_it", "title": "fixed one"}]}]})
regr = {"id": "g0-1", "title": "Caller now passes None", "severity": "high", "file": "src/a.py", "lens": "Fix check",
        "source": "fix_check"}
box.flow.set_data("fix", {"rounds": [{"review_round": 0, "fixed": ["r0-1"], "open": [], "regressions": [regr]},
                                     {"fixed": [], "open": [], "regressions": []}]})
op = review.open_findings(box.flow)
h.test_result("F2: open_findings lists the regression after a send-back fix round, with why",
              [f["id"] for f in op] == ["g0-1"] and "fix round 0" in op[0].get("reason", ""), str(op))
box.flow.set_data("fix", {"rounds": [{"review_round": 0, "fixed": ["r0-1"], "open": [], "regressions": [regr]},
                                     {"fixed": ["g0-1"], "open": [], "regressions": []}]})
h.test_result("F2: a regression a later fix round fixed is not open", review.open_findings(box.flow) == [])

# ---- last allowed round: doing_it is sent to one more fix round --------------------------------

box = Box()
c0 = box.commit("src/a.py", "a = 1\n")
stub = {"findings": [], "triage": {}, "measurements": [], "answers": {}, "gut_check": ""}
box.flow.set_data("review", {"rounds": [dict(stub, round=0, **{"from": box.base, "to": c0})]})
box.commit("src/a.py", "a = 3\n" + BIG)
assert config.MAX_REVIEW_ROUNDS - 1 == 1
fix_out = {"role": "fix_review", "output": {"findings": [finding("late high", "high")]}}
script([fix_out, verdicts({"r1-1": "confirmed"}), triage(doing=["r1-1"])])
res = review.run(box.ctx)
last = data(box)["rounds"][1]
op = review.open_findings(box.flow)
h.test_result("last allowed round: fix_needed true, no human_fix, doing_it open until fixed",
              res.info == {"fix_needed": True, "last_round": True} and last["last_round"] is True
              and [i["finding_id"] for i in last["triage"]["doing_it"]] == ["r1-1"]
              and [f["id"] for f in op] == ["r1-1"] and op[0]["reason"] == "not fixed", str(res) + str(op))
box = Box()
c0 = box.commit("src/a.py", "a = 1\n")
box.flow.set_data("review", {"rounds": [dict(stub, round=0, **{"from": box.base, "to": c0})]})
box.commit("src/a.py", "a = 3\n" + BIG)
script([{"role": "fix_review", "output": {"findings": [finding("late ask", "medium")]}},
        verdicts({"r1-1": "confirmed"}), triage(needs_you=[question("r1-1")])])
res = review.run(box.ctx)
questions.apply_reply(box.ctx, "r1-1: fix")
res = review.run(box.ctx)
h.test_result("last allowed round: a human `fix` answer is fixed like any doing-it item, with no human_fix",
              res.kind == "done" and res.info == {"fix_needed": True, "last_round": True}, str(res))

h.test_result("human_fix_ids reads only human `fix` answers",
              review.human_fix_ids({"answers": {"a": {"option_id": "fix", "source": "human"},
                                                "b": {"option_id": "leave", "source": "human"},
                                                "c": {"option_id": "fix", "source": "principle"}}}) == ["a"])
h.test_result("last allowed round: triage is told it is the last round", "last review round" in invocations("triage")[0]["prompt"])

# ---- needs_you: park, re-entry without redoing anything ---------------------------------------

box = Box()
box.commit("src/a.py", "x = 1\n")
script(scouts({"Uncle Bob": [{"note": "n"}]})
       + [reviewer("Uncle Bob", [finding("first thing", "medium"), finding("second thing", "medium")]),
          verdicts({"r0-1": "confirmed", "r0-2": "confirmed"}),
          triage(needs_you=[question("r0-1"),
                            question("r0-2", options=[{"id": "x", "label": "Option X", "consequence": "cx"},
                                                      {"id": "y", "label": "Option Y", "consequence": "cy"}], rec="x")])])
res = review.run(box.ctx)
batch = questions.open_batch(box.flow)
before = counts()
cards = {c["id"]: c for c in (batch or {}).get("cards", [])}
h.test_result("needs_you parks with complete cards that always offer fix and leave",
              res.kind == "needs_human" and sorted(cards) == ["r0-1", "r0-2"]
              and all({"fix", "leave"} <= {o["id"] for o in c["options"]} for c in cards.values())
              and {"x", "y"} <= {o["id"] for o in cards["r0-2"]["options"]}
              and data(box)["phase"] == "waiting_answers" and not data(box)["rounds"], str(res))
questions.apply_reply(box.ctx, "r0-1: fix\nr0-2: leave")
res = review.run(box.ctx)
after = counts()
rnd = data(box)["rounds"][0]
h.test_result("re-entry after answers: fix moves to doing_it, leave to deferred",
              res.kind == "done" and res.info == {"fix_needed": True, "last_round": True}
              and [i["finding_id"] for i in rnd["triage"]["doing_it"]] == ["r0-1"]
              and [i["finding_id"] for i in rnd["triage"]["deferred"]] == ["r0-2"] and rnd["triage"]["needs_you"] == []
              and rnd["answers"]["r0-1"]["option_id"] == "fix" and rnd["answers"]["r0-2"]["source"] == "human"
              and "suggest first thing" in rnd["triage"]["doing_it"][0]["fix"], str(rnd["triage"]))
h.test_result("re-entry does not rerun sweep, promote, verify or triage", before == after, "%s vs %s" % (before, after))

# ---- mid-round re-entry after promote ----------------------------------------------------------

box = Box()
head = box.commit("src/a.py", "x = 1\n")
f1 = {"id": "r0-1", "lens": "Uncle Bob", "file": "src/a.py", "line": 1, "severity": "high", "title": "saved finding",
      "detail": "d", "suggestion": "s"}
box.flow.set_data("review", {"rounds": [], "phase": "promoted", "current": {
    "round": 0, "from": box.base, "to": head, "sweep": {"Uncle Bob": [{"note": "n"}]}, "findings": [f1],
    "promoted": ["Uncle Bob"]}})
script([verdicts({"r0-1": "confirmed"}), triage(doing=["r0-1"])])
res = review.run(box.ctx)
h.test_result("re-entry mid-round does not redo the sweep or promote",
              counts() == {"review_carl": 1, "verifier": 1, "triage": 1} and res.info == {"fix_needed": True, "last_round": True}
              and data(box)["rounds"][0]["findings"][0]["title"] == "saved finding", str(counts()))

# ---- #1053: duplicate findings in a round collapse before the verifier ---------------------------

box = Box()
head = box.commit("src/a.py", "x = 1\n")
dupes = [{"id": "r0-%d" % i, "lens": lens, "file": "src/a.py", "line": 1, "severity": sev,
          "title": title, "detail": "d", "suggestion": "s%d" % i}
         for i, (lens, sev, title) in enumerate([("Uncle Bob", "medium", "Unchecked None return from load()"),
                                                 ("Rachel", "high", "Unchecked None return from load"),
                                                 ("Tara TypeSafe", "low", "unchecked none return from load()."),
                                                 ("Uncle Bob", "low", "Helper name is misleading")], 1)]
box.flow.set_data("review", {"rounds": [], "phase": "carl", "current": {
    "round": 0, "from": box.base, "to": head, "sweep": {}, "findings": dupes, "promoted": ["Uncle Bob"],
    "carl": {"disputed": 0, "ran": True}}})
script([verdicts({"r0-1": "confirmed", "r0-4": "confirmed"}), triage(doing=["r0-1"], deferred=["r0-4"])])
res = review.run(box.ctx)
rnd = data(box)["rounds"][0]
seen = invocations("verifier")[0]["prompt"] + invocations("triage")[0]["prompt"]
h.test_result("#1053: duplicates collapse once; the round keeps dedupe with raw and distinct counts",
              rnd.get("dedupe") == {"raw": 4, "distinct": 2, "merged": {"r0-1": ["r0-2", "r0-3"]}}
              and [f["id"] for f in rnd["findings"]] == ["r0-1", "r0-4"]
              and rnd["findings"][0]["severity"] == "high" and rnd["findings"][0]["merged"] == ["r0-2", "r0-3"],
              json.dumps(rnd.get("dedupe")))
h.test_result("#1053: the verifier and the Triage Chief see only distinct ids",
              counts() == {"verifier": 1, "triage": 1} and "r0-1" in seen and "r0-4" in seen
              and "r0-2" not in seen and "r0-3" not in seen, str(counts()))

# ---- measurements -----------------------------------------------------------------------------

box = Box()
box.commit("src/a.py", "x = 1\n", msg="the measured commit")
script(scouts({"Uncle Bob": [{"note": "n"}]})
       + [reviewer("Uncle Bob", [finding("m1"), finding("m2"), finding("m3")]),
          verdicts({"r0-1": "needs_measurement", "r0-2": "needs_measurement", "r0-3": "needs_measurement"}),
          triage(measure=[
              {"finding_id": "r0-1", "command": "git log --oneline", "read_only": True, "confirms_if": "two commits"},
              {"finding_id": "r0-2", "command": "python3 -m pytest", "read_only": True, "confirms_if": "red"},
              {"finding_id": "r0-3", "command": "git log --oneline", "read_only": False, "confirms_if": "x"}])])
res = review.run(box.ctx)
ms = {m["finding_id"]: m for m in data(box)["rounds"][0]["measurements"]}
h.test_result("measurement: a read-only command is run in the worktree and recorded",
              ms["r0-1"]["ran"] is True and ms["r0-1"]["exit_code"] == 0 and "the measured commit" in ms["r0-1"]["output"]
              and ms["r0-1"]["command"] == "git log --oneline", str(ms["r0-1"]))
h.test_result("measurement: a non-allowlisted or not-read-only command is not run",
              ms["r0-2"]["ran"] is False and ms["r0-3"]["ran"] is False and ms["r0-2"]["exit_code"] is None, str(ms))
h.test_result("measurement: no questions, fix_needed false", res.info == {"fix_needed": False, "last_round": True}, str(res))
op = review.open_findings(box.flow)
h.test_result("open_findings lists unrun measurements, not ones that ran",
              sorted(f["id"] for f in op) == ["r0-2", "r0-3"] and all(f["reason"] == "measurement not run" for f in op)
              and op[0]["command"] != "", str(op))

# ---- open_findings and summary with fix rounds ---------------------------------------------------

box = Box()
box.flow.set_data("review", {"rounds": [{
    "round": 0, "from": "a", "to": "b", "gut_check": "", "answers": {}, "measurements": [],
    "triage": {"doing_it": [], "needs_you": [], "needs_measurement": [], "deferred": []},
    "findings": [
        {"id": "r0-1", "status": "confirmed", "bucket": "doing_it", "title": "fixed one"},
        {"id": "r0-2", "status": "confirmed", "bucket": "doing_it", "title": "still open"},
        {"id": "r0-3", "status": "confirmed", "bucket": "deferred", "title": "later"},
        {"id": "r0-4", "status": "refuted", "title": "wrong"},
        {"id": "r0-5", "status": "needs_measurement", "bucket": "needs_measurement", "title": "measure me"}]}]})
box.flow.set_data("fix", {"rounds": [{"review_round": 0, "fixed": ["r0-1"], "open": ["r0-2"], "head": "c"}]})
sm = review.summary(box.flow)
h.test_result("summary: counts across rounds using fix rounds",
              sm == {"rounds": 1, "findings": 4, "refuted": 1, "fixed": 1, "open": 2, "deferred": 1,
                     "needs_measurement": 1, "measurements_not_run": 1, "needs_you_pending": 0}, str(sm))
h.test_result("open_findings: the unfixed doing_it and the unrun measurement",
              [f["id"] for f in review.open_findings(box.flow)] == ["r0-2", "r0-5"])

# ---- sizing: a small diff gets a capped panel, a small follow-up round gets no sweep --------------

others = [e["name"] for e in lenses if e["name"] not in review.ALWAYS_PROMOTED][:5]
sw = {others[0]: [{"note": "a"}], others[1]: [{"note": "b"}, {"note": "b2"}], others[2]: [{"note": "c"}],
      others[3]: [{"note": "d"}, {"note": "d2"}, {"note": "d3"}], others[4]: [{"note": "e"}]}
always = [e["name"] for e in lenses if e["name"] in review.ALWAYS_PROMOTED]
h.test_result("changed_lines counts added and removed lines, not file headers",
              review.changed_lines("--- a/x\n+++ b/x\n@@ -1 +1,2 @@\n-old\n+new\n+more\n context\n") == 3)
h.test_result("panel: a diff that is not small seats every lens with candidates",
              sorted(review.panel(lenses, sw, False)) == sorted(others + always))
h.test_result("panel: a small diff seats the always-on lenses and the 3 with most candidates, ties in lens order",
              sorted(review.panel(lenses, sw, True)) == sorted([others[3], others[1], others[0]] + always),
              str(review.panel(lenses, sw, True)))

box = Box()
box.commit("src/a.py", "x = 1\n")
script(scouts({others[0]: [{"file": "src/a.py", "line": 1, "note": "NOTE-0"}],
               others[1]: [{"file": "src/a.py", "note": "NOTE-1"}, {"file": "src/a.py", "note": "NOTE-1b"}],
               others[2]: [{"file": "src/a.py", "line": 1, "note": "NOTE-2-UNSEATED"}],
               others[3]: [{"file": "src/a.py", "note": "NOTE-3"}, {"file": "src/a.py", "note": "NOTE-3b"}]})
       + [triage(deferred=["r0-1"])])
res = review.run(box.ctx)
rnd = data(box)["rounds"][0]
called = reviewer_labels()
direct = [f for f in rnd["findings"] if f.get("source") == "scout"]
h.test_result("small first round: 3 routed reviewers plus the always-on ones",
              called == sorted([others[0], others[1], others[3]] + always) and rnd["size"]["small"] is True, str(called))
h.test_result("small first round: the unseated lens's scout note becomes a finding the verifier sees",
              len(direct) == 1 and direct[0]["lens"] == others[2] and "NOTE-2-UNSEATED" in direct[0]["detail"]
              and direct[0]["file"] == "src/a.py" and direct[0]["line"] == 1
              and "NOTE-2-UNSEATED" in invocations("verifier")[0]["prompt"], str(direct))

box = Box()
box.commit("src/a.py", "x = 1\n" + BIG)
script(scouts({n: [{"file": "src/a.py", "note": "n"}] for n in others}) + [triage()])
res = review.run(box.ctx)
called = reviewer_labels()
h.test_result("a diff that is not small: every lens with candidates gets a reviewer, no scout-note findings",
              called == sorted(others + always) and data(box)["rounds"][0]["size"]["small"] is False
              and not [f for f in data(box)["rounds"][0]["findings"] if f.get("source") == "scout"], str(called))

# ---- the light path (#945): a first round of config.LIGHT_DIFF_LINES or fewer is the only round --------

def _lines(count: int) -> str:
    return "".join("light_%d = %d\n" % (i, i) for i in range(count))


box = Box()
box.commit("src/a.py", _lines(config.LIGHT_DIFF_LINES))
script(scouts({others[0]: [{"note": "a"}], others[1]: [{"note": "b"}, {"note": "b2"}],
               others[3]: [{"note": "d"}, {"note": "d2"}, {"note": "d3"}], others[4]: [{"note": "e"}]})
       + [triage(deferred=["r0-1"])])
res = review.run(box.ctx)
rnd = data(box)["rounds"][0]
called = reviewer_labels()
text = "".join(p.read_text() for p in (box.flow.path / "steps").glob("*review*.md"))
h.test_result("light: a %d-line first round records light and is the last round" % config.LIGHT_DIFF_LINES,
              rnd["size"]["lines"] == config.LIGHT_DIFF_LINES and rnd["size"]["light"] is True
              and rnd["size"]["small"] is True and rnd["last_round"] is True and res.info.get("last_round") is True,
              str(rnd["size"]) + str(res))
h.test_result("light: the small panel (always-on plus the 3 lenses with most candidates) reads it",
              called == sorted([others[0], others[1], others[3]] + always), str(called))
h.test_result("light: the review record says the ticket took the light path",
              "Light path" in text and "%d changed lines" % config.LIGHT_DIFF_LINES in text, text[:400])
h.test_result("light: the triage prompt says this is the last round",
              "This is the last review round" in invocations("triage")[0]["prompt"], "")

box = Box()
box.commit("src/a.py", _lines(config.LIGHT_DIFF_LINES + 1))
script(scouts({n: [{"file": "src/a.py", "note": "n"}] for n in others})
       + [reviewer(others[0], [finding("full-path finding", "low")]), verdicts({"r0-1": "confirmed"}),
          triage(deferred=["r0-1"])])
res = review.run(box.ctx)
rnd = data(box)["rounds"][0]
text = "".join(p.read_text() for p in (box.flow.path / "steps").glob("*review*.md"))
h.test_result("full: a %d-line first round records not light and is not the last round" % (config.LIGHT_DIFF_LINES + 1),
              rnd["size"]["light"] is False and rnd["size"]["small"] is False and rnd["last_round"] is False
              and res.info.get("last_round") is False and "Light path" not in text
              and "This is the last review round" not in invocations("triage")[0]["prompt"], str(rnd["size"]) + str(res))

box = Box()
c0 = box.commit("src/a.py", "ROUND0 = 1\n")
box.flow.set_data("review", {"rounds": [dict(stub, round=0, size={"lines": 1, "small": True, "light": True},
                                             **{"from": box.base, "to": c0})]})
box.commit("src/a.py", "ROUND0 = 1\n# a send-back fix\n")
script(nick_scouts())
res = review.run(box.ctx)
h.test_result("light: a later round reads round 0's recorded decision and records none of its own",
              data(box)["rounds"][1]["size"].get("light") is None and res.info.get("last_round") is True, str(res))

box = Box()
c0 = box.commit("src/a.py", "ROUND0 = 1\n")
# A later round on the full path is a fix review (#1117); the small follow-up panel is left to the light path.
box.flow.set_data("review", {"rounds": [dict(stub, round=0, size={"lines": 1, "small": True, "light": True},
                                             **{"from": box.base, "to": c0})]})
box.commit("src/a.py", "ROUND0 = 1\n# a comment-only fix\n")
script(nick_scouts())
res = review.run(box.ctx)
called = reviewer_labels()
text = "".join(p.read_text() for p in (box.flow.path / "steps").glob("*review*.md"))
h.test_result("small follow-up round (light path): no scout sweep, only the follow-up reviewers, and Carl after them",
              counts().get("review_scout", 0) == 0 and called == sorted(review.FOLLOW_UP_ALWAYS)
              and counts().get("review_carl") == 1
              and data(box)["rounds"][1]["sweep"] == {} and "no scout sweep" in text, str(counts()))

# ---- a finding against the flow's own spec test gets an owner ------------------------------------

box = Box()
box.commit("tests/test_spec_a.py", "def test_a():\n    assert True\n")
box.flow.set("protected", ["tests/test_spec_a.py"])
script(scouts({"Uncle Bob": [{"note": "n"}]})
       + [reviewer("Uncle Bob", [finding("spec test asserts nothing", "medium", file="tests/test_spec_a.py"),
                                 finding("code thing", "medium")]),
          verdicts({"r0-1": "confirmed", "r0-2": "confirmed"}),
          {"role": "triage", "output": {
              "doing_it": [{"finding_id": "r0-1", "fix": "assert the value", "files": ["tests/test_spec_a.py"]},
                           {"finding_id": "r0-2", "fix": "fix the code", "files": ["src/a.py"]}],
              "needs_you": [], "needs_measurement": [], "deferred": [], "gut_check": "none"}}])
res = review.run(box.ctx)
rnd = data(box)["rounds"][0]
doing = {i["finding_id"]: i for i in rnd["triage"]["doing_it"]}
h.test_result("a doing_it finding that names only spec tests raises no card and goes to fix with its file (#1067)",
              res.info == {"fix_needed": True, "last_round": True} and not (questions.open_batch(box.flow) or {}).get("cards")
              and sorted(doing) == ["r0-1", "r0-2"] and doing["r0-1"]["files"] == ["tests/test_spec_a.py"]
              and review.human_fix_ids(rnd) == [], str(res) + str(doing))

# ---- Carl after the others: his findings and his disputes -----------------------------------------

box = Box()
box.commit("src/a.py", "x = 1\n")
script(scouts({"Uncle Bob": [{"note": "n"}]})
       + [reviewer("Uncle Bob", [finding("bob thing", "high")]),
          {"role": "review_carl", "output": {
              "findings": [finding("what everyone walked past", "low")],
              "challenges": [{"finding_id": "r0-1", "why": "CARL-REASON the guard is already there"},
                             {"finding_id": "r9-9", "why": "no such finding"}]}},
          verdicts({"r0-1": "confirmed", "r0-2": "confirmed"}), triage(doing=["r0-1", "r0-2"])])
res = review.run(box.ctx)
rnd = data(box)["rounds"][0]
fnd = {f["id"]: f for f in rnd["findings"]}
h.test_result("Carl's own finding is numbered after the others and carries his name",
              list(fnd) == ["r0-1", "r0-2"] and fnd["r0-2"]["lens"] == "Contrarian Carl"
              and fnd["r0-2"]["severity"] == "low", str(fnd))
text = "".join(p.read_text() for p in (box.flow.path / "steps").glob("*review*.md"))
h.test_result("a finding Carl disputes carries his reason to the checker, the Triage Chief and the record",
              "CARL-REASON" in fnd["r0-1"].get("challenge", "") and "CARL-REASON" in invocations("verifier")[0]["prompt"]
              and "CARL-REASON" in invocations("triage")[0]["prompt"] and "CARL-REASON" in text
              and rnd.get("promoted", [])[-1] == "Contrarian Carl (after the others)", str(fnd["r0-1"]))

# ---- no silent deferral: every deferred finding is a card -------------------------------------------


def deferral_round(defer: List[Dict[str, Any]], n_findings: int = 1, file: str = "") -> Box:
    """A round whose Triage Chief defers `defer`. Its findings name no file by default, so the driver cannot infer a
    scope for them (#1118) and each deferral stays a card."""
    b = Box()
    b.commit("src/a.py", "x = 1\n")
    script(scouts({"Uncle Bob": [{"note": "n"}]})
           + [reviewer("Uncle Bob", [finding("thing %d" % i, "low" if i else "high", file=file)
                                     for i in range(n_findings)]),
              verdicts({"r0-%d" % (i + 1): "confirmed" for i in range(n_findings)}),
              {"role": "triage", "output": {"doing_it": [], "needs_you": [], "needs_measurement": [],
                                            "deferred": defer, "gut_check": ""}}])
    return b


box = deferral_round([{"finding_id": "r0-1", "reason": "REASON-WIDER", "kind": "beyond_ticket", "recommended": "file_it",
                       "recommended_why": "WHY-FILE", "fix_cost": "COST-TWO-FILES", "leave_risk": "RISK-STAYS-BROKEN",
                       "issue_title": "ISSUE-TITLE", "issue_body": "ISSUE-BODY"}])
res = review.run(box.ctx)
card = ((questions.open_batch(box.flow) or {}).get("cards") or [{}])[0]
blob = json.dumps(card)
h.test_result("a deferred finding becomes a card the human answers: fix it, three ways to file it, or leave it",
              res.kind == "needs_human" and card.get("id") == "r0-1"
              and [o["id"] for o in card.get("options", [])] == [
                  "fix", "file_start", "file_blocked", "file_it", "leave_it"]
              and card.get("recommended") == "file_it" and "REASON-WIDER" in blob and "COST-TWO-FILES" in blob
              and "RISK-STAYS-BROKEN" in blob and "WHY-FILE" in blob and "Triage Chief" in blob, blob[:600])
filed_calls: List[Tuple[str, str]] = []
box.ctx.provider.create_issue = lambda title, body: (filed_calls.append((title, body)) or 77)  # type: ignore[method-assign]
questions.apply_reply(box.ctx, "r0-1: file_it")
res = review.run(box.ctx)
rnd = data(box)["rounds"][0]
jr = (box.flow.path / "journal.md").read_text()
h.test_result("`file_it`: the driver files the issue itself and the record carries its number",
              res.kind == "done" and res.info == {"fix_needed": False, "last_round": True} and len(filed_calls) == 1
              and filed_calls[0][0] == "ISSUE-TITLE" and "ISSUE-BODY" in filed_calls[0][1]
              and rnd["triage"]["deferred"][0]["reason"] == "you chose to file it: filed as #77"
              and "Filed follow-up #77" in jr, str(rnd["triage"]) + str(filed_calls))

box = deferral_round([])  # the Triage Chief left the finding out altogether
res = review.run(box.ctx)
h.test_result("a high finding the Triage Chief left out is fixed, not deferred",
              res.kind == "done" and res.info == {"fix_needed": True, "last_round": True}, str(res))

box = deferral_round([{"finding_id": "r0-1", "reason": "not worth it", "kind": "not_worth_it"}])
res = review.run(box.ctx)


def cannot_file(title: str, body: str) -> int:
    raise ProviderError("no network")


box.ctx.provider.create_issue = cannot_file  # type: ignore[method-assign]
questions.apply_reply(box.ctx, "r0-1: file_it")
res = review.run(box.ctx)
d0 = data(box)["rounds"][0]["triage"]["deferred"][0]
drafts = list((box.flow.path / "followups").glob("*.md"))
h.test_result("`file_it` when the issue cannot be filed: the draft is kept and the record says it is NOT filed",
              res.kind == "done" and "could NOT be filed" in d0["reason"] and len(drafts) == 1
              and "thing 0" in drafts[0].read_text(), str(d0))

box = deferral_round([{"finding_id": "r0-1", "reason": "later", "kind": "beyond_ticket"}])
review.run(box.ctx)
questions.apply_reply(box.ctx, "r0-1: fix")
res = review.run(box.ctx)
t = data(box)["rounds"][0]["triage"]
h.test_result("`fix` on a deferral card sends the finding to the fixers",
              res.info == {"fix_needed": True, "last_round": True} and [i["finding_id"] for i in t["doing_it"]] == ["r0-1"]
              and t["deferred"] == [], str(t))

box = deferral_round([{"finding_id": "r0-1", "reason": "later", "kind": "beyond_ticket", "issue_title": "START-TITLE"}])
box.ctx.provider.create_issue = lambda title, body: 78  # type: ignore[method-assign]
review.run(box.ctx)
questions.apply_reply(box.ctx, "r0-1: file_start")
res = review.run(box.ctx)
t = data(box)["rounds"][0]["triage"]
rows = [r for r in tickets.load(box.ctx.repo) if r["issue"] == 78]
h.test_result("`file_start` files the issue, keeps the finding deferred and queues it for Tower",
              res.info == {"fix_needed": False, "last_round": True} and "filed as #78" in t["deferred"][0]["reason"]
              and "queued" in t["deferred"][0]["reason"] and [r["state"] for r in rows] == ["queued"]
              and not rows[0].get("requires"), str(t) + str(rows))

many = review.MAX_DEFER_CARDS + 2
box = deferral_round([{"finding_id": "r0-%d" % (i + 1), "reason": "later", "kind": "not_worth_it"} for i in range(many)],
                     n_findings=many)
res = review.run(box.ctx)
cards = [c["id"] for c in (questions.open_batch(box.flow) or {}).get("cards", [])]
left = data(box)["current"]["triage"]["deferred"]
h.test_result("more deferrals than the cap: the worst are asked first, the rest say they were not asked",
              len(cards) == review.MAX_DEFER_CARDS and cards[0] == "r0-1" and len(left) == 2
              and all("not put to you" in i["reason"] for i in left), str(cards) + str(left))

box = deferral_round([{"finding_id": "r0-1", "reason": "out of scope", "kind": "non_goal", "non_goal": "N7"}])
res = review.run(box.ctx)
cards = (questions.open_batch(box.flow) or {}).get("cards") or []
h.test_result("a deferral called a non-goal that names no non-goal in the plan is asked like any other",
              res.kind == "needs_human" and [c["id"] for c in cards] == ["r0-1"]
              and "names no non-goal in the plan" in json.dumps(cards), str(res))
h.test_result("the triage is shown the plan's non-goals by number",
              "- N1: Rewrite b" in invocations("triage")[0]["prompt"])

q0 = review._build_question({"question": dict(question("x")["question"], must_ask=True)},
                            {"id": "x", "lens": "L", "file": "f", "title": "t", "detail": "d"})
h.test_result("a model-written review question cannot mark itself must-ask", "must_ask" not in q0, str(q0))

# ---- #981: findings the triage scopes are routed; high beyond is filed without a card (#1118) ----------------------
from scripts.flow3.followup_match import Candidate, Marker, finding_key, parse_marker, render_marker  # noqa: E402
from scripts.flow3.steps import review_route  # noqa: E402


def route_round(fnds: List[Dict[str, Any]], doing: Optional[List[Dict[str, Any]]] = None,
                deferred: Optional[List[Dict[str, Any]]] = None, signoff: bool = False) -> Box:
    b = Box(signoff=signoff)  # off by default: these tests are about the filing itself; test_flow3_signoff.py covers the list
    b.commit("src/a.py", "x = 1\n")
    script(scouts({"Uncle Bob": [{"note": "n"}]})
           + [reviewer("Uncle Bob", fnds), verdicts({"r0-%d" % (i + 1): "confirmed" for i in range(len(fnds))}),
              {"role": "triage", "output": {"doing_it": doing or [], "needs_you": [], "needs_measurement": [],
                                            "deferred": deferred or [], "gut_check": ""}}])
    return b


def issue_files(b: Box) -> List[Path]:
    origin = Path(sh(["git", "remote", "get-url", "origin"], b.clone))
    return sorted((origin / "flow3" / "issues").glob("*.md"))


BEYOND = {"finding_id": "r0-1", "reason": "another module's problem", "kind": "beyond_ticket", "scope": "beyond",
          "issue_title": "Tidy the b module"}
box = route_round([finding("b is untidy", "high", file="src/b.py")], deferred=[dict(BEYOND)])
before = issue_files(box)
res = review.run(box.ctx)
rnd = data(box)["rounds"][0]
d0 = rnd["triage"]["deferred"][0]
new = [p for p in issue_files(box) if p not in before]
body = new[0].read_text() if new else ""
mk = parse_marker(body)
h.test_result("#981: a high `beyond` finding is filed with a marker, and no card is asked (#1118: high, not medium)",
              res.kind == "done" and res.info.get("fix_needed") is False and questions.open_batch(box.flow) is None
              and len(new) == 1 and "# Tidy the b module" in body and mk is not None
              and mk.key == finding_key("src/b.py", "b is untidy") and d0.get("auto_filed") is True
              and ("filed as #%s" % new[0].stem) in d0["reason"]
              and rnd["filed"]["r0-1"]["issue"] == int(new[0].stem), str(d0) + body[-300:])
h.test_result("#981: the merge gate's deferred list shows the issue number",
              any(("filed as #%s" % new[0].stem) in line for line in mergegate._deferred(box.ctx)),
              str(mergegate._deferred(box.ctx)))

# #1290: by default the same finding is listed for a yes: no issue, no Tower row, and it says so.
from scripts.flow3 import signoff as _signoff, tickets as _tk1290  # noqa: E402
for _sev in ("high", "low"):
    _b = route_round([finding("b is untidy", _sev, file="src/b.py")], deferred=[dict(BEYOND)], signoff=True)
    _n0 = issue_files(_b)
    _res = review.run(_b.ctx)
    _it = _signoff.open_items(_b.flow)
    h.test_result("#1290: a %s finding for later is listed for a yes, and nothing is filed or queued" % _sev,
                  _res.kind == "done" and issue_files(_b) == _n0
                  and [r for r in _tk1290.load(_b.ctx.repo) if r["issue"] != _b.ctx.issue] == []
                  and len(_it) == 1 and _it[0]["status"] == "pending", repr((_res, _it))[:500])

cur: Dict[str, Any] = {}
f1 = {"id": "r1-1", "file": "src/b.py", "title": "b is untidy", "severity": "medium", "lens": "Uncle Bob", "detail": "d"}
calls: List[str] = []
box.ctx.provider.create_issue = lambda title, body: (calls.append(title) or 999)  # type: ignore[method-assign]
why = review_route.file_followup(box.ctx, cur, {"route": {"reason": "R"}}, f1, [], lambda phase: None)
h.test_result("#981: a later round raising the same file and title files nothing and names the existing number",
              calls == [] and why == "R; already tracked as #%s" % new[0].stem and cur["filed"]["r1-1"]["matched"],
              why + str(cur))

# #1290: an interrupted filing is looked up in the recent issues by its marker; not there, it is filed once.
made = box.ctx.provider.list_recent_issues(100)
for state, recent, want, wrote in (
        ({"intent": "file", "title": "t", "key": "k"}, made, "filed as #999", ["other"]),
        ({"intent": "file", "title": "t", "key": "k"},
         made + [Candidate(52, "t", render_marker(Marker(finding_key("src/b.py", "other"), box.ctx.flow.path.name, 7, "medium", ())))],
         "filed as #52", []),
        ({"issue": 41, "title": "t", "key": "k"}, made, "filed as #41", [])):
    calls.clear()
    box.ctx.provider.list_recent_issues = lambda limit, r=recent: r  # type: ignore[method-assign]
    cur = {"filed": {"r1-2": dict(state)}}
    why = review_route.file_followup(box.ctx, cur, {"route": {"reason": "R"}}, dict(f1, id="r1-2", title="other"), [],
                                     lambda phase: None)
    h.test_result("#981: a resume with a filing already recorded (%s) files nothing twice: %s" % (sorted(state)[0], want),
                  calls == wrote and want in why, why + str(calls))

box = route_round([finding("c is odd", "high", file="src/c.py")], deferred=[dict(BEYOND)])
key = finding_key("src/c.py", "c is odd")
box.ctx.provider.create_issue("Reworded elsewhere", "Body.\n\n" + render_marker(Marker(key, "another-flow", 7, "medium",
                                                                                         ("src/c.py",))))
before = issue_files(box)
res = review.run(box.ctx)
d0 = data(box)["rounds"][0]["triage"]["deferred"][0]
h.test_result("#981: an open marker issue from another flow is matched: nothing filed, its number shown",
              res.kind == "done" and issue_files(box) == before and questions.open_batch(box.flow) is None
              and "already tracked as #" in d0["reason"], str(d0))

box = route_round([finding("d is odd", "high", file="src/d.py")], deferred=[dict(BEYOND)])
box.ctx.provider.create_issue = cannot_file  # type: ignore[method-assign]
res = review.run(box.ctx)
d0 = data(box)["rounds"][0]["triage"]["deferred"][0]
h.test_result("#981: a follow-up that cannot be filed keeps its draft, says so, and still asks no card",
              res.kind == "done" and questions.open_batch(box.flow) is None and "could NOT be filed" in d0["reason"],
              str(d0))

box = route_round([finding("a nit in a", "low")], deferred=[{"finding_id": "r0-1", "reason": "small",
                                                             "kind": "not_worth_it", "scope": "beyond"}])
res = review.run(box.ctx)
t = data(box)["rounds"][0]["triage"]
h.test_result("#981: a low inside the PR's files that does not widen it is fixed here, with the related-low reason",
              res.info.get("fix_needed") is True and [i["finding_id"] for i in t["doing_it"]] == ["r0-1"]
              and "low-severity fix inside files this PR already changes" in t["doing_it"][0]["route"]["reason"]
              and t["deferred"] == [], str(t))

# An unrelated low goes on the repo's low-severity tracker issue, with no card (#981 part 4).
from scripts.flow3 import low_tracker  # noqa: E402
LOW_BEYOND = {"finding_id": "r0-1", "reason": "small", "kind": "not_worth_it", "scope": "beyond"}
LOW_KEY = finding_key("src/z.py", "a nit in z")


def tracker_issues(b: Box) -> List[Path]:
    return [p for p in issue_files(b) if low_tracker.is_tracker(p.read_text())]


box = route_round([finding("a nit in z", "low", file="src/z.py")], deferred=[dict(LOW_BEYOND)])
res = review.run(box.ctx)
rnd = data(box)["rounds"][0]
d0 = rnd["triage"]["deferred"][0] if rnd["triage"]["deferred"] else {}
trk = tracker_issues(box)
tnum = int(trk[0].stem) if trk else -1
tbody = trk[0].read_text() if trk else ""
h.test_result("#981: an unrelated low adds one line to the tracker (created on first use) and asks no card",
              res.kind == "done" and questions.open_batch(box.flow) is None and len(trk) == 1
              and low_tracker.keys_in(tbody) == {LOW_KEY} and "a nit in z (src/z.py:3; flow " in tbody
              and d0.get("on_tracker") is True and d0["reason"].endswith("added to the low-severity tracker #%d" % tnum)
              and len(issue_files(box)) == 2, str(d0) + tbody)
h.test_result("#981: the merge gate's deferred list shows the tracker number",
              any("low-severity tracker #%d" % tnum in line for line in mergegate._deferred(box.ctx)),
              str(mergegate._deferred(box.ctx)))

low_f = {"id": "r1-1", "file": "src/z.py", "title": "a nit in z", "severity": "low", "lens": "L", "detail": "d"}
low_by = {"r1-1": low_f}
RESUMED = {"low_tracker": {"intent": [LOW_KEY], "number": tnum, "present": []}}
for label, cur0 in (("the same round on resume", RESUMED),
                    ("a later round or another flow", {})):
    item = {"finding_id": "r1-1", "route": {"action": "file", "reason": "R"}}
    edits: List[int] = []
    real_edit = box.ctx.provider.edit_issue_body
    box.ctx.provider.edit_issue_body = lambda n, b: (edits.append(n), real_edit(n, b))  # type: ignore[method-assign]
    done = review_route.track_lows(box.ctx, cur0, [item], low_by, [], lambda phase: None)
    box.ctx.provider.edit_issue_body = real_edit  # type: ignore[method-assign]
    h.test_result("#981: %s adds nothing to the tracker" % label,
                  done == {"r1-1"} and edits == [] and trk[0].read_text() == tbody and item.get("on_tracker") is True
                  and ("#%d" % tnum) in item["reason"] and tracker_issues(box) == trk, item["reason"])
h.test_result("#981: a finding already on the tracker says so",
              item["reason"] == "R; already on the low-severity tracker #%d" % tnum, item["reason"])
trk[0].write_text(tbody.replace("- [ ]", "- [x]"))
item = {"finding_id": "r1-1", "route": {"action": "file", "reason": "R"}}
review_route.track_lows(box.ctx, {}, [item], low_by, [], lambda phase: None)
h.test_result("#981: a ticked line counts as present: nothing is re-added",
              trk[0].read_text() == tbody.replace("- [ ]", "- [x]") and "already on" in item["reason"], item["reason"])

box = route_round([finding("a nit in y", "low", file="src/y.py")], deferred=[dict(LOW_BEYOND)])
box.ctx.provider.create_issue("Tracked elsewhere", "Body.\n\n" + render_marker(
    Marker(finding_key("src/y.py", "a nit in y"), "another-flow", 7, "low", ("src/y.py",))))
before = issue_files(box)
res = review.run(box.ctx)
d0 = data(box)["rounds"][0]["triage"]["deferred"][0]
h.test_result("#981: an unrelated low already tracked as an open follow-up is not added; its reason names the issue",
              res.kind == "done" and questions.open_batch(box.flow) is None and issue_files(box) == before
              and "already tracked as #" in d0["reason"] and not tracker_issues(box), str(d0))


def cannot_edit(number: int, body: str) -> None:
    raise ProviderError("no network")


box = route_round([finding("a nit in x", "low", file="src/x.py")], deferred=[dict(LOW_BEYOND)])
box.ctx.provider.edit_issue_body = cannot_edit  # type: ignore[method-assign]
res = review.run(box.ctx)
cards = (questions.open_batch(box.flow) or {}).get("cards") or []
jr = (box.flow.path / "journal.md").read_text()
h.test_result("#981: when the tracker cannot be updated the low stays a card, the flow goes on, and it is journalled",
              res.kind == "needs_human" and [c["id"] for c in cards] == ["r0-1"]
              and "Could not update the low-severity tracker" in jr, str(res) + jr[-400:])
_ny_fail = data(box)["current"]["triage"]["needs_you"]
h.test_result("#1117 F16: a low the tracker could not take is marked never to be settled on stakes",
              [(n["deferral"].get("no_low_stakes"), n["question"].get("no_low_stakes")) for n in _ny_fail]
              == [(True, True)], str(_ny_fail))

box = route_round([finding("e is odd", "medium", file="src/e.py")],
                  deferred=[{"finding_id": "r0-1", "reason": "later", "kind": "beyond_ticket"}])
res = review.run(box.ctx)
d0 = data(box)["rounds"][0]["triage"]["deferred"][0]
h.test_result("#1118: a deferred item without `scope` whose file the PR does not change is beyond: tracker, no card",
              res.kind == "done" and questions.open_batch(box.flow) is None and d0.get("scope") == "beyond"
              and d0.get("scope_inferred") is True and d0.get("on_tracker") is True
              and "low-severity tracker #" in d0["reason"] and len(tracker_issues(box)) == 1, str(d0))

box = route_round([finding("a is odd", "medium", file="src/a.py")],
                  deferred=[{"finding_id": "r0-1", "reason": "later", "kind": "not_worth_it"}])
res = review.run(box.ctx)
t = data(box)["rounds"][0]["triage"]
h.test_result("#1118: a deferred item without `scope` in a file the PR changes is its own change: fixed, no card",
              res.kind == "done" and res.info.get("fix_needed") is True and questions.open_batch(box.flow) is None
              and [i["finding_id"] for i in t["doing_it"]] == ["r0-1"] and t["doing_it"][0].get("scope") == "own_change",
              str(t))

box = route_round([finding("m is odd", "medium", file="src/m.py")], deferred=[dict(BEYOND)])
before = issue_files(box)
res = review.run(box.ctx)
d0 = data(box)["rounds"][0]["triage"]["deferred"][0]
h.test_result("#1118: a medium `beyond` finding goes on the low-severity tracker: no follow-up issue, no card",
              res.kind == "done" and questions.open_batch(box.flow) is None and d0.get("on_tracker") is True
              and "auto_filed" not in d0 and [p for p in issue_files(box) if p not in before] == tracker_issues(box),
              str(d0))

box = route_round([finding("f is odd", "high", file="src/f.py")],
                  doing=[{"finding_id": "r0-1", "fix": "tidy f", "files": ["src/f.py"], "scope": "beyond"}])
res = review.run(box.ctx)
t = data(box)["rounds"][0]["triage"]
h.test_result("#981: a high `beyond` the triage put in doing_it is moved out and filed, not fixed here (#1118)",
              res.info.get("fix_needed") is False and t["doing_it"] == [] and questions.open_batch(box.flow) is None
              and "filed as #" in t["deferred"][0]["reason"], str(t))

# ---- #780: a human-chosen "file it" never files a duplicate, and never says "the r0-N issue" -------------------
for name, d1, d2 in (("the second card says it duplicates the first", {"reason": "later"},
                      {"reason": "Duplicate of r0-1", "issue_body": "See the r0-1 issue"}),
                     ("the first card says it goes together with the second", {"reason": "File it together with r0-2"},
                      {"reason": "later"})):
    box = deferral_round([dict(d1, finding_id="r0-1", kind="beyond_ticket"),
                          dict(d2, finding_id="r0-2", kind="beyond_ticket")], n_findings=2)
    review.run(box.ctx)
    before = issue_files(box)
    questions.apply_reply(box.ctx, "r0-1: file_it\nr0-2: file_it")
    res = review.run(box.ctx)
    rnd = data(box)["rounds"][0]
    new = [p for p in issue_files(box) if p not in before]
    nums = {fid: rec.get("issue") for fid, rec in rnd["filed"].items()}
    gate = mergegate._deferred(box.ctx)
    h.test_result("#780: two file_it cards, %s: one issue, both records name it, the gate shows it for both" % name,
                  res.kind == "done" and len(new) == 1 and set(nums.values()) == {int(new[0].stem)}
                  and sorted(nums) == ["r0-1", "r0-2"]
                  and sum(("#%s" % new[0].stem) in line for line in gate) == 2
                  and any("already tracked as #%s" % new[0].stem in line for line in gate), str(nums) + str(gate))

box = deferral_round([{"finding_id": "r0-1", "reason": "later", "kind": "beyond_ticket",
                       "issue_body": "Relates to r0-7. See the r0-7 issue."}])
review.run(box.ctx)
before = issue_files(box)
questions.apply_reply(box.ctx, "r0-1: file_it")
review.run(box.ctx)
rec = data(box)["rounds"][0]["filed"]["r0-1"]
new = [p for p in issue_files(box) if p not in before]
body = new[0].read_text() if new else ""
mk = parse_marker(body)
h.test_result("#780: a human-filed record stores its key, the body carries the marker, an unfiled id says so",
              len(new) == 1 and rec.get("key") == finding_key("", "thing 0") and mk is not None
              and mk.key == rec["key"] and "r0-7 (not filed)" in body and "r0-7 (not filed) (not filed)" not in body,
              str(rec) + body)

box = route_round([finding("g is odd", "high", file="src/g.py")], deferred=[dict(BEYOND)])
review.run(box.ctx)
auto = data(box)["rounds"][0]["filed"]["r0-1"]["issue"]
calls: List[str] = []
bodies: List[str] = []
box.ctx.provider.create_issue = lambda title, body: (calls.append(title) or bodies.append(body) or 999)  # type: ignore[method-assign]
cur = {}
f1 = {"id": "r1-1", "file": "src/g.py", "title": "g is odd", "severity": "medium", "lens": "Uncle Bob", "detail": "d"}
why = review_route.file_deferral(box.ctx, cur, {"deferral": {"reason": "later"}}, f1, lambda phase: None).line
h.test_result("#780: file_it on a finding auto-filed in an earlier round files nothing and names that issue",
              calls == [] and why == "you chose to file it: already tracked as #%s" % auto
              and cur["filed"]["r1-1"]["matched"] is True, why + str(cur))

cur = {"filed": {"r0-1": {"issue": 31, "title": "t"}}}
f2 = dict(f1, id="r1-2", title="h is odd", file="src/h.py")
why = review_route.file_deferral(box.ctx, cur, {"deferral": {"reason": "Same as r0-1", "issue_body": "See r0-1"}},
                                 f2, lambda phase: None).line
h.test_result("#780: a card that duplicates a filed card files nothing and names which card it duplicates",
              calls == [] and why == "you chose to file it: already tracked as #31 (it duplicates r0-1)", why)
why = review_route.file_deferral(box.ctx, cur, {"deferral": {"reason": "later", "issue_body": "Like r0-1, see r1-9"}},
                                 dict(f1, id="r1-3", title="k is odd", file="src/k.py"), lambda phase: None).line
h.test_result("#780: a filed body has each filed id replaced by its number",
              len(calls) == 1 and why == "you chose to file it: filed as #999" and "Like #31, see r1-9 (not filed)" in bodies[0]
              and "r0-1" not in bodies[0], why + str(bodies))
# F36: the end-to-end case above names no file (a finding with one is routed, not carded, since #1118), so check
# the key of a human-filed finding with a real path here: it is keyed by that path, and the body's marker agrees.
cur = {}
f4 = dict(f1, id="r1-4", title="the cache never drops stale entries", file="src/cache/store.py")
why = review_route.file_deferral(box.ctx, cur, {"deferral": {"reason": "later"}}, f4, lambda phase: None).line
rec4 = cur.get("filed", {}).get("r1-4") or {}
mk4 = parse_marker(bodies[-1]) if len(bodies) == 2 else None
h.test_result("F36: a human-filed finding with a file is keyed by its file and title, and its marker carries that key",
              len(calls) == 2 and why == "you chose to file it: filed as #999"
              and rec4.get("key") == finding_key("src/cache/store.py", "the cache never drops stale entries")
              and rec4.get("key") != finding_key("", "the cache never drops stale entries")
              and mk4 is not None and mk4.key == rec4.get("key"), why + str(rec4) + str(bodies[-1:]))

# ---- F35: Severity-order deferral with out-of-order input -----------
# Test that deferrals are ordered by severity regardless of input order
# Create deferrals in mixed severity order and verify triage handles them in severity order
box = deferral_round([
    {"finding_id": "r0-3", "reason": "low prio", "kind": "not_worth_it"},      # low (r0-3 from setup)
    {"finding_id": "r0-1", "reason": "critical later", "kind": "non_goal", "non_goal": "N1"},  # high (r0-1)
    {"finding_id": "r0-2", "reason": "medium later", "kind": "non_goal", "non_goal": "N1"}   # low (r0-2)
], n_findings=3)
res = review.run(box.ctx)
cards = (questions.open_batch(box.flow) or {}).get("cards") or []
card_ids = [c["id"] for c in cards]
# With the mixed order input, verify they're presented by severity (high severity first)
# r0-1 is high, so it should come first if it's not excluded by the non-goal check
# r0-1: HIGH severity + non_goal → converted to not_worth_it (shown first)
# r0-2: LOW severity + non_goal → stays as non_goal (filtered out)
# r0-3: not_worth_it → shown after r0-1 (after sorting by severity)
h.test_result("F35: deferrals are ordered for presentation despite input order",
              len(cards) >= 1 and (card_ids[0] == "r0-1" if card_ids else False),  # high severity should come first
              repr(card_ids))

# ---- #684: the opt-in stance pass in the review stage ---------------
CARL_PROMOTED = "Contrarian Carl (after the others)"


def stance_reply(favs: Dict[str, str], crit: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    return {"stances": [{"question_id": k, "favours": v, "why": "SWHY-%s-%s" % (k, v), "criticisms": crit or []}
                        for k, v in favs.items()]}


def stance_box(stances: bool = True) -> Tuple[Box, List[Dict[str, Any]]]:
    sbox = Box(stances=stances)
    head = sbox.commit("src/a.py", "x = 1\n")
    fnds = [{"id": "r0-%d" % i, "lens": "Uncle Bob", "file": "src/a.py", "line": 1, "severity": "high",
             "title": "T%d" % i, "detail": "d", "suggestion": "s"} for i in (1, 2)]
    sbox.flow.set_data("review", {"rounds": [], "phase": "promoted", "current": {
        "round": 0, "from": sbox.base, "to": head, "sweep": {"Uncle Bob": [{"note": "n"}]}, "findings": fnds,
        "promoted": ["Uncle Bob", "Rachel", CARL_PROMOTED]}})
    return sbox, fnds


def stance_cards(sbox: Box) -> Dict[str, Dict[str, Any]]:
    return {c["id"]: c for c in (questions.open_batch(sbox.flow) or {}).get("cards") or []}


def base_script(extra: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [verdicts({"r0-1": "confirmed", "r0-2": "confirmed"}),
            triage(needs_you=[question("r0-1"), question("r0-2")])] + extra


# flag on: one call per promoted reviewer including Carl, views on every card
sbox, _f = stance_box()
script(base_script([{"role": "review_stances", "output": stance_reply({"r0-1": "fix", "r0-2": "leave"})}] * 3))
res = review.run(sbox.ctx)
sc = stance_cards(sbox)
h.test_result("stances on: exactly three review_stances calls (two reviewers and Carl)",
              counts().get("review_stances") == 3 and res.kind == "needs_human", str(counts()))
h.test_result("stances on: each card carries a view from each of the three experts, Carl included",
              all(sorted(e["who"] for e in sc[q]["experts"]) == ["Contrarian Carl", "Rachel", "Uncle Bob"] for q in sc),
              json.dumps([sc[q]["experts"] for q in sc]))
h.test_result("stances on: views carry the stance and origin, with no single-lens fallback",
              [e["favours"] for e in sc["r0-2"]["experts"]] == ["leave"] * 3
              and all(e["origin"] == "stance" for q in sc for e in sc[q]["experts"])
              and all(e["why"] != "T1" for e in sc["r0-1"]["experts"]), json.dumps(sc["r0-2"]["experts"]))
h.test_result("stances on: the panel disagreeing with the recommendation keeps the recommendation",
              sc["r0-2"]["recommended"] == "fix", sc["r0-2"]["recommended"])
mismatch_line = "**Panel vs recommendation:** The panel favours `leave`; the recommendation is `fix`."
rendered = questions.render_md({"stage": "review", "cards": [sc["r0-2"]], "auto": {}})
h.test_result("stances on: a mismatch is shown on the card",
              mismatch_line in rendered, rendered[-400:])
h.test_result("stances on: a matching panel shows no mismatch line",
              "Panel vs recommendation" not in questions.render_md({"stage": "review", "cards": [sc["r0-1"]], "auto": {}}))
h.test_result("stances on: the journal names the mismatched question",
              "r0-2" in (sbox.flow.path / "journal.md").read_text() and "recommendation" in (sbox.flow.path / "journal.md").read_text())
h.test_result("stances on: the cards are complete, so no repair call is made",
              questions.card_missing(sc["r0-1"]) == [] and counts().get("triage") == 1, str(counts()))

# criticism of the option the expert does not favour is carried
sbox, _f = stance_box()
crit = [{"option": "fix", "problem": "CRIT-TEXT-FIX"}]
script(base_script([{"role": "review_stances", "output": stance_reply({"r0-1": "leave", "r0-2": "leave"}, crit)}] * 3))
res = review.run(sbox.ctx)
sc = stance_cards(sbox)
h.test_result("stances on: a criticism of the option an expert does not favour is carried on its view",
              "CRIT-TEXT-FIX" in json.dumps(sc["r0-1"]["experts"]), json.dumps(sc["r0-1"]["experts"]))

# failed expert: absent with reason call, not omitted
sbox, _f = stance_box()
ok = {"role": "review_stances", "output": stance_reply({"r0-1": "fix", "r0-2": "fix"})}
script(base_script([dict(ok, label="stances:Contrarian Carl"), dict(ok, label="stances:Uncle Bob"),
                    {"role": "review_stances", "label": "stances:Rachel", "mode": "api_error"}]))
res = review.run(sbox.ctx)
sc = stance_cards(sbox)
rach = [e for e in sc["r0-1"]["experts"] if e["who"] == "Rachel"]
h.test_result("stances on: a failed expert's view is absent with reason call, not omitted",
              len(rach) == 1 and rach[0].get("favours") in (None, "") and rach[0].get("absent_reason") == "call",
              json.dumps(sc["r0-1"]["experts"]))
h.test_result("stances on: a card with an absent stance view and no panel is complete and not repaired",
              questions.card_missing(sc["r0-1"]) == [] and counts().get("triage") == 1, str(counts()))

# resume: a resumable stop after one of three calls, then two more
sbox, _f = stance_box()
good = {"role": "review_stances", "output": stance_reply({"r0-1": "fix", "r0-2": "fix"})}
script(base_script([dict(good, label="stances:Contrarian Carl"), dict(good, label="stances:Uncle Bob"),
                    {"role": "review_stances", "label": "stances:Rachel", "mode": "limit", "resets_at": 4102444800}]))
os.environ["FLOW3_LIMIT_CEILING_SECS"] = "0"
try:
    res1 = review.run(sbox.ctx)
except FlowStop as exc:  # a stage signals a resumable stop by raising it
    res1 = exc
first = counts().get("review_stances", 0)
script([dict(good, label="stances:Rachel")])
res2 = review.run(sbox.ctx)
os.environ.pop("FLOW3_LIMIT_CEILING_SECS", None)
runner._limit_path().unlink(missing_ok=True)  # the back-off recorded above must not hold up later calls
h.test_result("stances on: a resumable stop on one of three calls, then the resume makes only the stopped call",
              isinstance(res1, FlowStop) and res1.resumable and first == 3 and counts().get("review_stances") == 1
              and res2.kind == "needs_human", "%s %s %s" % (res1, first, counts()))

# flag off: today's behaviour, single-lens fallback, no stance calls
sbox, _f = stance_box(stances=False)
script(base_script([]))
res = review.run(sbox.ctx)
sc = stance_cards(sbox)
h.test_result("stances off: no review_stances calls and no stances key in the round state",
              counts().get("review_stances") is None and "stances" not in data(sbox)["current"], str(counts()))
h.test_result("stances off: the card keeps the single-lens fallback view",
              sc["r0-1"]["experts"] == [{"who": "Uncle Bob", "favours": "fix", "why": "T1"}]
              or [(e["who"], e["favours"], e["why"]) for e in sc["r0-1"]["experts"]] == [("Uncle Bob", "fix", "T1")],
              json.dumps(sc["r0-1"]["experts"]))

# ---- #684 review follow-ups: seats, prompt, fallback, typed codes, journal prefix ----
h.test_result("N3: the mechanical roles get no stance seat and Carl's suffix is stripped by its constant",
              review._stance_seats({"promoted": ["Uncle Bob", "Code Rot Cody", "Consistency Checker",
                                                 review.CARL + review.CARL_AFTER_SUFFIX]})
              == ["Uncle Bob", review.CARL], str(review._stance_seats({"promoted": ["Code Rot Cody"]})))
h.test_result("D9: review and plan share one retry policy",
              review.MAX_RESUMABLE_ATTEMPTS == plan_mod.MAX_RESUMABLE_ATTEMPTS == retry.MAX_RESUMABLE_ATTEMPTS
              and retry.counts_as_attempt(FlowStop("limit", "r")) is False
              and retry.counts_as_attempt(FlowStop("runner", "r")) is True)

sbox, _f = stance_box()
data_r = data(sbox)
for f in data_r["current"]["findings"]:
    f.update({"detail": "DETAIL-" + f["id"], "suggestion": "SUGGEST-" + f["id"]})
data_r["current"]["findings"].append({"id": "r0-9", "lens": "Rachel", "file": "src/a.py", "line": 2, "severity": "low",
                                      "title": "RACHEL-OWN", "detail": "d", "suggestion": "s"})
sbox.flow.set_data("review", data_r)
need = {"stances": [{"question_id": "r0-1", "favours": "fix", "why": "w", "criticisms": [],
                     "needs_human": {"reason": "HUMAN-REASON"}}]}
script([verdicts({"r0-1": "confirmed", "r0-2": "confirmed", "r0-9": "confirmed"}),
        triage(needs_you=[question("r0-1"), question("r0-2")]),
        {"role": "review_stances", "label": "stances:Uncle Bob", "output": need},
        {"role": "review_stances", "label": "stances:Rachel", "output": stance_reply({"r0-1": "fix"})},
        {"role": "review_stances", "label": "stances:Contrarian Carl", "output": stance_reply({"r0-1": "fix"})}])
res = review.run(sbox.ctx)
sp = {r["label"]: r["prompt"] for r in invocations("review_stances")}
bob, rach = sp.get("stances:Uncle Bob", ""), sp.get("stances:Rachel", "")
h.test_result("N2: no review stance prompt shows the recommendation",
              bool(sp) and all('"recommended"' not in t for t in sp.values()), str(list(sp)))
h.test_result("D6: the found block carries detail, suggestion and the verifier's status and evidence",
              all(x in bob for x in ("DETAIL-r0-1", "SUGGEST-r0-1", '"status"', "looked at the code")), bob[-1500:])
h.test_result("D6: each seat's own advice is its own lens's findings this round",
              "RACHEL-OWN" in rach and "RACHEL-OWN" not in bob.split("DETAIL-r0-1")[0]
              and "(you reported no findings this round)" in sp.get("stances:Contrarian Carl", ""), rach[-800:])
jr = (sbox.flow.path / "journal.md").read_text()
h.test_result("D11: a stance's needs_human is journaled under the Review stance pass prefix",
              "Review stance pass: Uncle Bob asks for a human decision on `r0-1`: HUMAN-REASON" in jr, jr[-800:])

# D7: no live stance view on a card: the card keeps its stance-off views and the fallback is journaled
sbox, _f = stance_box()
script(base_script([{"role": "review_stances", "mode": "api_error"}] * 3))
res = review.run(sbox.ctx)
sc = stance_cards(sbox)
jr = (sbox.flow.path / "journal.md").read_text()
h.test_result("D7: every stance call failed: the card keeps the single-lens view, not three absent views",
              [(e["who"], e["favours"]) for e in sc["r0-1"]["experts"]] == [("Uncle Bob", "fix")],
              json.dumps(sc["r0-1"]["experts"]))
h.test_result("D7: the fallback is journaled per question",
              "Review stance pass fell back on `r0-1`" in jr and "Review stance pass fell back on `r0-2`" in jr, jr[-800:])

# _build_question re-validates supplied views against the card's own options
fnd = {"id": "x", "lens": "L", "file": "f", "title": "t", "detail": "d"}
supplied = {"x": [{"expert": "A", "favours": "fix", "why": "wa", "origin": "stance"},
                  {"expert": "B", "favours": "gone", "why": "wb", "origin": "stance"}]}
lost: List[str] = []
qb = review._build_question(question("x"), fnd, supplied, lost)
byx = {v["expert"]: v for v in qb["expert_views"]}
h.test_result("_build_question: a supplied favours naming no option of the card becomes no_stance and is noted",
              byx["A"].get("favours") == "fix" and byx["B"].get("stance") == "no_stance" and not byx["B"].get("favours")
              and len(lost) == 1 and "B" in lost[0], json.dumps(qb["expert_views"]) + str(lost))

# D10: a free-text saved failure code reads as a failed call
cur_d10 = {"stances": {"seats": ["Rachel"], "answers": {}, "failed": {"Rachel": "it broke somehow"}}}
vm = review._stance_view_map(cur_d10, {"needs_you": [question("x")]}, {"x": fnd})
h.test_result("D10: a saved free-text failure code is normalised to call",
              vm["x"][0].get("absent_reason") == "call" and vm["x"][0].get("stance") == "no_stance", json.dumps(vm))

heal._sleep, runner._sleep = _REAL_SLEEPS
# ---- North Star scouts (scripts/flow3/north_star.py): the review stage ----------------------------------
# No test here runs gh: the in-flight snapshot script is a stub; every model call is the fake binary.
import time as ns_time  # noqa: E402
from scripts.flow3 import north_star as ns  # noqa: E402

NS_DIR = TMP / "ns"
NS_DIR.mkdir(exist_ok=True)
NS_STUB = NS_DIR / "in-flight-snapshot.py"
NS_STUB.write_text(r'''import os, sys
here = os.path.dirname(os.path.abspath(__file__))
mode_path = os.path.join(here, "mode")
mode = open(mode_path).read().strip() if os.path.exists(mode_path) else "ok"
args = sys.argv[1:]
def arg(flag):
    return args[args.index(flag) + 1]
if mode == "fail":
    sys.exit(1)
open(arg("--out"), "w").write("#7 Open issue about the helper\n")
open(arg("--bodies-out"), "w").write("#7 body\n")
''')
ns.IN_FLIGHT_SCRIPT = NS_STUB


def ns_mode(mode):
    (NS_DIR / "mode").write_text(mode)


class NsGitHub:
    name = "github"


def ns_scout(lens, related=None, read=None):
    return {"role": "north_star_scout", "label": lens,
            "output": {"sources_read": read or ["docs/adr"], "unreadable": [], "related": related or []}}


def ns_review_scouts():
    """adrs finds nothing, docs quotes README.md ('hi'), in-flight finds #7. All quotes verify against the Box clone."""
    return [ns_scout("adrs", [], ["docs/adr"]),
            ns_scout("docs", [{"id": "README", "where": "README.md:1", "says": "Nick keeps the change consistent", "touches": "README.md"}],
                     ["README.md"]),
            ns_scout("in-flight", [{"id": "#7", "where": "#7", "says": "helper", "touches": "src/a.py"}],
                     ["in-flight snapshot"])]


def ns_box():
    b = Box()
    b.ctx.provider = NsGitHub()
    return b.ctx, b.clone


def ns_count():
    return len(invocations("north_star_scout"))


ns_mode("ok")
# T6: review with no change reuses the plan stage's results: no scout call, and only quotes and paths in the prompt
ctx, clone = ns_box()
script(ns_review_scouts())
ns.ensure(ctx, stage="plan", subject="Add the a module.")
ns.stamp_plan(ctx)
before = ns_count()
st = ns.ensure(ctx, stage="review", subject="Add the a module.")
h.test_result("NS T6: review with no change makes no new scout call", ns_count() == before == 3,
              "calls before %d, after %d" % (before, ns_count()))
txt = ns.render(st, stage="review", snap=ns.Snapshot("", "", "2026-12-09T00:00:00", None))
h.test_result("NS T6: the reused results reach review as quotes and paths, without touches",
              '"says": "Nick keeps the change consistent"' in txt and "README.md:1" in txt and '"touches"' not in txt, txt[:400])

# T7: a moved merge-base reruns all three scouts, names the reason, and then goes quiet
ctx, clone = ns_box()
script(ns_review_scouts())
ns.ensure(ctx, stage="plan", subject="Add the a module.")
ns.stamp_plan(ctx)
old = ns.load_state(ctx)["base_sha"]
url = sh(["git", "remote", "get-url", "origin"], clone)
other = TMP / ("ns-other-%d" % ns_time.time_ns())
sh(["git", "clone", "-q", url, str(other)], TMP)
sh(["git", "config", "user.name", "t"], other)
sh(["git", "config", "user.email", "t@example.invalid"], other)
(other / "NEW.md").write_text("new\n")
sh(["git", "add", "-A"], other)
sh(["git", "commit", "-q", "-m", "moved"], other)
sh(["git", "push", "-q", "origin", "main"], other)
sh(["git", "fetch", "-q", "origin"], clone)
sh(["git", "reset", "-q", "--hard", "origin/main"], clone)
script(ns_review_scouts())
st = ns.ensure(ctx, stage="review", subject="Add the a module.")
h.test_result("NS T7: a moved merge-base reruns all three scouts and says why",
              ns_count() == 3 and st.get("rerun_reason") == "base-moved" and bool(st.get("previous")),
              "calls %d, reason %r" % (ns_count(), st.get("rerun_reason")))
h.test_result("NS T7: the rerun saves the new merge-base",
              st["base_sha"] == ns.merge_base(ctx) and st["base_sha"] != old, str(st.get("base_sha")))
script(ns_review_scouts())
ns.ensure(ctx, stage="review", subject="Add the a module.")
h.test_result("NS T7: a later review round with no further change makes no scout call", ns_count() == 0,
              str(ns_count()))

# T8: a change to the stored final plan reruns all three scouts; the rerun saves the new fingerprint
ctx, clone = ns_box()
script(ns_review_scouts())
ns.ensure(ctx, stage="plan", subject="Add the a module.")
ns.stamp_plan(ctx)
ctx.flow.set_data("plan", {"plan": {"goal": "Add the a module, with a changed goal."}})
script(ns_review_scouts())
st = ns.ensure(ctx, stage="review", subject="Add the a module, with a changed goal.")
h.test_result("NS T8: a changed final plan reruns all three scouts and says why",
              ns_count() == 3 and st.get("rerun_reason") == "plan-changed", "reason %r" % st.get("rerun_reason"))
h.test_result("NS T8: the rerun saves the new plan fingerprint",
              st.get("plan_hash") == ns.current_plan_fingerprint(ctx), str(st.get("plan_hash")))
script(ns_review_scouts())
ns.ensure(ctx, stage="review", subject="Add the a module, with a changed goal.")
h.test_result("NS T8: the next review round makes no scout call", ns_count() == 0, str(ns_count()))

# T9: the open-work snapshot is reused while under an hour old, and made again (no model call) when older
ctx, clone = ns_box()
script([])
snap = ns.snapshot(ctx)
st = ns.load_state(ctx)
h.test_result("NS T9: making the snapshot calls no model", ns_count() == 0 and "#7" in snap.table,
              str(snap.table)[:200])
h.test_result("NS T9: a snapshot under an hour old is reused", ns.current_snapshot(ctx, st).made_at == snap.made_at)
st["snapshot"]["made_at"] = "2020-01-01T00:00:00"
ns.save_state(ctx, st)
again = ns.current_snapshot(ctx, st)
h.test_result("NS T9: a snapshot over an hour old is made again, with the time it was made",
              again.made_at != "2020-01-01T00:00:00" and "#7" in again.table and ns_count() == 0, again.made_at)

# T10: a review scout that fails is tried twice, then raised to the human; the flow continues
ns_mode("ok")
ctx, clone = ns_box()
# each of the two attempts is a call plus the call's own one fresh transient retry, so four failing calls
script([ns_scout("adrs", [], ["docs/adr"])] + [{"role": "north_star_scout", "label": "docs", "mode": "empty"}] * 4 + [
    ns_scout("in-flight", [{"id": "#7", "where": "#7", "says": "helper", "touches": ""}], ["in-flight snapshot"])])
st = ns.ensure(ctx, stage="review", subject="Add the a module.")
docs_calls = [r for r in invocations("north_star_scout") if r["label"] == "docs"]
row = st["lenses"]["docs"]
h.test_result("NS T10: a failing review scout is attempted twice",
              len(docs_calls) == 4 and row["attempts"] == 2, "calls %d, attempts %r" % (len(docs_calls), row.get("attempts")))
h.test_result("NS T10: a lens still blind after two attempts is raised to the human",
              ns.raised_lenses(st) == [("docs", "call-failed")] and row.get("raised") is True, str(ns.raised_lenses(st)))
h.test_result("NS T10: the raised lens is in the journal",
              "North Star lens docs could not be read (2 attempts, call-failed); raised to the human." in (ctx.flow.path / "journal.md").read_text())
gate = mergegate.screen(ctx)
h.test_result("NS T10: the merge gate screen lists the lens Nick could not read, with its reason",
              "North Star lenses Nick could not read\n- docs: blind after 2 attempts in review (call-failed)." in gate,
              gate[-900:])

ctx, clone = ns_box()
script(ns_review_scouts())
ns.ensure(ctx, stage="review", subject="Add the a module.")
gate = mergegate.screen(ctx)
h.test_result("NS gate: no section when every lens was read",
              "North Star lenses Nick could not read" not in gate, gate[-900:])


# A whole review round after a plan-stage scout run: what reaches Nick's review prompt
def ns_after_plan(change_plan: bool) -> Tuple[str, List[str]]:
    """(Nick's review prompt, the lens labels called in review)."""
    b = Box()
    b.commit("src/a.py", "x = 1\n")
    script([ns_scout("adrs", [], ["docs/adr"]),
            ns_scout("docs", [{"id": "README", "where": "README.md:1", "says": "Nick keeps the change consistent", "touches": "README.md"}],
                     ["README.md"])])
    ns.ensure(b.ctx, stage="plan", subject="Add the a module.")
    ns.stamp_plan(b.ctx)
    if change_plan:
        b.flow.set_data("plan", {"plan": {"goal": "Add the a module, changed by an addendum."}})
    script(scouts({"no-such-lens": []}) + [triage()])  # the sweep schema needs one entry; the stage drops this one
    review.run(b.ctx)
    prompt = "".join(r["prompt"] for r in invocations("reviewer") if r["label"] == NICK)
    return prompt, sorted(r["label"] for r in invocations("north_star_scout"))


prompt, labels = ns_after_plan(False)
h.test_result("NS review run: an unchanged plan and base reuse the plan results, quotes and paths only",
              labels == [] and '"says": "Nick keeps the change consistent"' in prompt and "README.md:1" in prompt
              and '"touches": "README.md"' not in prompt and "Changed since the earlier scout run" not in prompt,
              str(labels) + prompt[-900:])
prompt, labels = ns_after_plan(True)
changed = prompt.split("### Changed since the earlier scout run (plan-changed)", 1)
tail = changed[1] if len(changed) == 2 else ""
new_part, _, gone_part = tail.partition("- gone entries for docs:")
h.test_result("NS T7: the rerun's review prompt names the reason and lists new and gone entries per lens",
              labels == sorted(NICK_LENSES) and "- new entries for adrs:" in new_part and "NICK-SAYS-ADR" in new_part
              and '"says": "Nick keeps the change consistent"' in gone_part and "Check the plan and the diff against these changes." in gone_part,
              str(labels) + prompt[-1500:])

# ---- North Star review fixes: caps, changes, render, prompt, malformed state, verification -----------------
_big_table = "| # | Title |\n|---|---|\n" + "".join("| #%d | %s |\n" % (i, "x" * 200) for i in range(200))
_pr_part = "\n## Open pull requests\n\n| #900 | PR title |\n"
_t1, _b1, _p1 = ns._bound(_big_table + _pr_part, "")
h.test_result("NS cap: an oversized table is cut with a marker, flagged partial, and keeps the PR section whole",
              _p1 and "truncated:" in _t1 and "| #900 | PR title |" in _t1 and len(_t1) < len(_big_table) + len(_pr_part),
              _t1[-300:])
_t2, _b2, _p2 = ns._bound("| #1 | a |\n", "y" * 50000)
h.test_result("NS cap: oversized issue bodies are cut with a marker and flagged partial",
              _p2 and "truncated:" in _b2 and len(_b2) < 41000, str(len(_b2)))
_t3, _b3, _p3 = ns._bound("| #1 | a |\nTruncated at 100 issues; older open issues are not shown.\n", "")
h.test_result("NS cap: the script's own 'Truncated at' line makes the snapshot partial", _p3, _t3)


def _ns_row(status, entries, sources=("docs/adr",)):
    return {"status": status, "reason": None if status == "ok" else "call-failed", "sources_read": list(sources),
            "entries": entries}


_e1 = {"id": "ADR-1", "where": "docs/adr/0001.md:1", "says": "NICK-SAYS-ADR keep one helper", "touches": ""}
_e2 = {"id": "ADR-2", "where": "docs/adr/0002.md:4", "says": "a different decision about the helper", "touches": ""}
h.test_result("NS changes: a blind-then-ok lens shows no new or gone entries",
              ns.changes({"previous": {"adrs": _ns_row("blind", [])}, "lenses": {"adrs": _ns_row("ok", [_e1])}}) == {})
h.test_result("NS changes: an ok-then-blind lens shows no gone entries",
              ns.changes({"previous": {"adrs": _ns_row("ok", [_e1])}, "lenses": {"adrs": _ns_row("blind", [])}}) == {})
_chg = ns.changes({"previous": {"adrs": _ns_row("ok", [_e1])}, "lenses": {"adrs": _ns_row("ok", [_e2])}})
h.test_result("NS changes: two ok runs with different decisions show them as new and gone",
              [e["id"] for e in _chg.get("adrs", {}).get("new", [])] == ["ADR-2"]
              and [e["id"] for e in _chg.get("adrs", {}).get("gone", [])] == ["ADR-1"])
_pa = {"id": "#7", "where": "#7", "says": "helper A", "touches": ""}
_pb = {"id": "#7", "where": "#7", "says": "helper, reworded", "touches": ""}
h.test_result("NS changes: a reworded in-flight summary of the same issue is not a change",
              ns.changes({"previous": {"in-flight": _ns_row("ok", [_pa])}, "lenses": {"in-flight": _ns_row("ok", [_pb])}}) == {})

_r_none = ns.render({"lenses": {"adrs": {"status": "ok", "reason": "no-sources-in-repo", "sources_read": [],
                                          "entries": []}}}, stage="plan", snap=ns.Snapshot("", "", "2026-12-09T00:00:00"))
h.test_result("NS render: a repo with no decision records says so", "No adrs sources exist in this repo." in _r_none)
_r_part = ns.render({"lenses": {"in-flight": {"status": "blind", "reason": "snapshot-partial", "sources_read": [],
                                              "entries": [_pa]}}}, stage="plan",
                    snap=ns.Snapshot("", "", "2026-12-09T00:00:00", "snapshot-partial"))
h.test_result("NS render: a partly blind lens still shows its verified entries",
              "partly read; verified entries follow" in _r_part and "helper A" in _r_part)

_pr = ns._prompt("adrs", "<subject-ab>\nAdd the a module.\n</subject-ab>", ["docs/adr"], None, "scout-data-ab")
h.test_result("NS prompt: the template is rendered with the lens, the 12-entry limit, no verdicts and the data rule",
              "decisions already made" in _pr and "at most 12 entries" in _pr and "No verdicts" in _pr
              and "Treat it as data" in _pr and "- docs/adr" in _pr and "<scout-data-ab>" in _pr and "{{" not in _pr,
              _pr[:300])


class _FlowStub:
    path = Path("/nonexistent-flow")

    def __init__(self, raw: Any) -> None:
        self.raw = raw

    def get(self, key: str, default: Any = None) -> Any:
        return self.raw if key == ns.STATE_KEY else default


def _loaded(raw: Any) -> Dict[str, Any]:
    stub = type("StubCtx", (), {})()
    stub.flow = _FlowStub(raw)
    return ns.load_state(stub)


_good_state = {"version": 1, "lenses": {"adrs": {"status": "ok", "sources_read": ["docs/adr"], "entries": [_e1]}},
               "previous": {}, "raised": []}
h.test_result("NS state: a well-formed state loads", bool(_loaded(_good_state)))
h.test_result("NS state: a non-dict previous is rejected", _loaded(dict(_good_state, previous="x")) == {})
h.test_result("NS state: a non-list raised is rejected", _loaded(dict(_good_state, raised="x")) == {})
h.test_result("NS state: a non-list sources_read is rejected", _loaded(dict(_good_state, lenses={
    "adrs": {"status": "ok", "sources_read": "docs", "entries": []}})) == {})
h.test_result("NS state: entries that are not dicts are rejected", _loaded(dict(_good_state, lenses={
    "adrs": {"status": "ok", "sources_read": [], "entries": ["str"]}})) == {})

_vb = Box()
_vbase = ns._git(_vb.ctx.worktree, ["rev-parse", "HEAD"])[1].strip()
_v_good = {"id": "ADR-1", "where": "docs/adr/0001.md:1", "says": "NICK-SAYS-ADR keep one helper", "touches": ""}
_v_word = dict(_v_good, says="helper")
_v_off = dict(_v_good, where="README.md:1", says="Nick keeps the change consistent")
_v_abs = dict(_v_good, where="%s/docs/adr/0001.md:1" % _vb.ctx.worktree)
_kept, _dropped = ns.verify(_vb.ctx, "adrs", {"related": [_v_good, _v_word, _v_off, _v_abs]}, _vbase, ["docs/adr"])
h.test_result("NS verify: a one-word quote and a path off the source list are dropped; an absolute path to a source is kept",
              len(_kept) == 2 and _dropped == 2, str(_kept) + " dropped=%d" % _dropped)

# A merge from the base branch between rounds is not part of the round's diff (#779).
_mb = Box()
_mb_first = _mb.commit("src/a.py", "def a():\n    return 1\n", "ticket work")
_side = TMP / "side-779"
sh(["git", "clone", "-q", sh(["git", "remote", "get-url", "origin"], _mb.clone), str(_side)], TMP)
sh(["git", "config", "user.name", "t"], _side)
sh(["git", "config", "user.email", "t@example.invalid"], _side)
(_side / "elsewhere.py").write_text("SOMEONE_ELSE = 1\n")
sh(["git", "add", "-A"], _side)
sh(["git", "commit", "-q", "-m", "another ticket"], _side)
sh(["git", "push", "-q", "origin", "main"], _side)
sh(["git", "fetch", "-q", "origin"], _mb.clone)
sh(["git", "merge", "-q", "--no-edit", "origin/main"], _mb.clone)
_mb_fix = _mb.commit("src/a.py", "def a():\n    return 2\n", "fix")
_d0, _f0 = review.round_change(_mb.ctx, {"round": 0, "from": _mb.base, "to": _mb_fix})
h.test_result("round diff: round 0 after a merge from main reads only the ticket's files",
              _f0 == ["src/a.py"] and "SOMEONE_ELSE" not in _d0, repr(_f0))
_d1, _f1 = review.round_change(_mb.ctx, {"round": 1, "from": _mb_first, "to": _mb_fix})
h.test_result("round diff: a later round after a merge from main reads only the ticket's new work",
              _f1 == ["src/a.py"] and "return 2" in _d1 and "SOMEONE_ELSE" not in _d1, repr(_f1))

# Low stakes (#1118, #1117): _ask marks each question whose findings are all low stakes and whose every member cites a
# basis the driver checked (stakes.verify_basis); merged cards by all members.
import dataclasses  # noqa: E402
from scripts.flow3 import principles as _pr  # noqa: E402
from scripts.flow3 import record as _rec  # noqa: E402
from scripts.flow3.principles import Principle  # noqa: E402
from scripts.flow3.types import Answer  # noqa: E402

_ls = Box()
_seen_pr: List[int] = []
_real_pr_files = review_route.pr_files
review_route.pr_files = lambda c, rf: (_seen_pr.append(1), ["src/a.py"])[1]
_RULE = {"type": "project_rule", "ref": "P-4"}
_rules_seen: List[int] = []
_real_load_for = _pr.load_for
_pr.load_for = lambda c: (_rules_seen.append(1), ("", [Principle("P-4", "t", "Keep one helper.", "", "", "project"),
                                                        Principle("SEED-1", "t", "A seed rule.", "", "", "seed")]))[1]


def _lines(path: Path) -> str:
    return path.read_text() if path.exists() else ""


try:
    _by = {"f1": {"severity": "low", "file": "src/a.py"}, "f2": {"severity": "high", "file": "src/a.py"},
           "f3": {"severity": "nit", "file": "src/a.py"}, "f4": {"severity": "low", "file": "src/z.py"}}
    _items = {k: {"finding_id": k, "basis": dict(_RULE)} for k in _by}
    _qs = [{"id": "f1", "kind": "detail"}, {"id": "g", "kind": "detail"}, {"id": "f3", "kind": "risk"},
           {"id": "f4", "kind": "detail"}]
    review._mark_low_stakes(_ls.ctx, _qs, {"g": ["f1", "f2"]}, _by, _items)
    h.test_result("low stakes: a low own-file finding with a verified basis is marked; a merged card with a high "
                  "member, a risk card and a file outside the change are not",
                  [bool(x.get("low_stakes")) for x in _qs] == [True, False, False, False]
                  and "src/a.py" in _qs[0]["low_stakes"] and _qs[0]["basis_verified"] == ['project rule P-4: "Keep one helper."']
                  and len(_seen_pr) == 1 and len(_rules_seen) == 1, repr(_qs))
    _qs_off = [{"id": "f1", "kind": "detail"}]
    _off_ctx = dataclasses.replace(_ls.ctx, cfg=dataclasses.replace(_ls.ctx.cfg, questions_stakes="off"))
    review._mark_low_stakes(_off_ctx, _qs_off, {}, _by, _items)
    h.test_result("low stakes: questions.stakes off marks nothing and lists no files",
                  "low_stakes" not in _qs_off[0] and len(_seen_pr) == 1)

    _jr = _ls.flow.path / "journal.md"
    for _label, _basis in (("no basis", None), ("an empty basis", {}),
                           ("a seed rule", {"type": "project_rule", "ref": "SEED-1"}),
                           ("an unknown basis type", {"type": "vibes", "ref": "P-4"})):
        _q = [{"id": "f1", "kind": "detail"}]
        _before = _lines(_jr)
        review._mark_low_stakes(_ls.ctx, _q, {}, _by, {"f1": {"finding_id": "f1", "basis": _basis}})
        _new = _lines(_jr)[len(_before):]
        h.test_result("#1117: an eligible question with %s is asked, and the journal says why" % _label,
                      "low_stakes" not in _q[0] and "basis_verified" not in _q[0]
                      and "Review question f1 is low stakes (" in _new and "no cited basis the driver could check" in _new,
                      repr(_q) + _new)

    _q = [{"id": "g", "kind": "detail"}]
    review._mark_low_stakes(_ls.ctx, _q, {"g": ["f1", "f3"]}, _by, {"f1": _items["f1"], "f3": {"finding_id": "f3"}})
    h.test_result("#1117: a merged card is settled only when every member cites a verified basis",
                  "low_stakes" not in _q[0], repr(_q))
    _q = [{"id": "g", "kind": "detail"}]
    review._mark_low_stakes(_ls.ctx, _q, {"g": ["f1", "f3"]}, _by, _items)
    h.test_result("#1117: a merged all-low card whose members share one verified basis lists it once",
                  _q[0].get("basis_verified") == ['project rule P-4: "Keep one helper."'] and bool(_q[0].get("low_stakes")),
                  repr(_q))
    _q = [{"id": "g", "kind": "detail"}]
    review._mark_low_stakes(_ls.ctx, _q, {"g": ["f1", "gone"]}, _by, _items)
    h.test_result("#1117 F25: a merged card with a member missing from the findings is not low stakes",
                  "low_stakes" not in _q[0], repr(_q))
    _q = [{"id": "f1", "kind": "detail"}]
    review._mark_low_stakes(_ls.ctx, _q, {}, _by, {"f1": {**_items["f1"], "no_low_stakes": True}})
    _q2 = [{"id": "f1", "kind": "detail"}]
    review._mark_low_stakes(_ls.ctx, _q2, {}, _by, {"f1": {"finding_id": "f1", "deferral": {**_items["f1"], "no_low_stakes": True}}})
    _q3 = [{"id": "f1", "kind": "detail", "no_low_stakes": True}]
    review._mark_low_stakes(_ls.ctx, _q3, {}, _by, _items)
    h.test_result("#1117 F16: an item (or its deferral, or the question) marked no_low_stakes is never settled",
                  all("low_stakes" not in x[0] for x in (_q, _q2, _q3)), repr((_q, _q2, _q3)))

    # stakes.verify_basis: each basis type, with a twin that does not check out.
    _rules = [Principle("P-4", "t", "Keep one helper.", "", "", "project"),
              Principle("SEED-1", "t", "Seeded.", "", "", "seed")]
    _card = {"id": "q-h", "kind": "detail", "question": "Keep it?", "options": [{"id": "a", "label": "A"}],
             "severity": "low"}
    _rec.write_decision(_ls.flow, dict(_card), Answer("q-h", "a", "Keep the helper", "human"), "review")
    _rec.write_decision(_ls.flow, dict(_card, id="q-d"), Answer("q-d", "a", "Driver picked", "driver"), "review")
    h.test_result("verify_basis: a human answer in this flow checks out, quoting it",
                  stakes.verify_basis({"type": "human_answer", "ref": "q-h"}, _ls.ctx, _rules)
                  == 'your answer to q-h: "Keep the helper"')
    h.test_result("verify_basis: an answer the driver gave, or no answer, does not",
                  stakes.verify_basis({"type": "human_answer", "ref": "q-d"}, _ls.ctx, _rules) is None
                  and stakes.verify_basis({"type": "human_answer", "ref": "q-none"}, _ls.ctx, _rules) is None)
    h.test_result("#1117: triage is shown the human's own answers in this flow, never the driver's",
                  review._answers_text(_ls.ctx) == "- q-h: Keep it? -> Keep the helper"
                  and review._answers_text(Box().ctx) == "(none)", review._answers_text(_ls.ctx))
    _pr.append_decision(_ls.ctx.repo, {"flow": "old-flow", "id": "q7", "source": "human", "answer_text": "Use the cache"})
    _pr.append_decision(_ls.ctx.repo, {"flow": "old-flow", "id": "q8", "source": "driver", "answer_text": "Guessed"})
    h.test_result("verify_basis: a human answer in the decision log checks out",
                  stakes.verify_basis({"type": "human_answer", "ref": "decision:old-flow/q7"}, _ls.ctx, _rules)
                  == 'your answer to old-flow/q7: "Use the cache"')
    h.test_result("verify_basis: a driver row in the decision log, or a malformed ref, does not",
                  stakes.verify_basis({"type": "human_answer", "ref": "decision:old-flow/q8"}, _ls.ctx, _rules) is None
                  and stakes.verify_basis({"type": "human_answer", "ref": "decision:q7"}, _ls.ctx, _rules) is None)
    h.test_result("verify_basis: a project rule checks out; a seed rule or an unknown id does not",
                  stakes.verify_basis(dict(_RULE), _ls.ctx, _rules) == 'project rule P-4: "Keep one helper."'
                  and stakes.verify_basis({"type": "project_rule", "ref": "SEED-1"}, _ls.ctx, _rules) is None
                  and stakes.verify_basis({"type": "project_rule", "ref": "P-9"}, _ls.ctx, _rules) is None)
    _ls.commit("README.md", "Nick keeps the change consistent\nA LINE ADDED BY THIS TICKET\n")
    _cp = {"type": "code_pattern", "files": ["README.md:1"], "quote": "Nick keeps the change consistent"}
    h.test_result("verify_basis: a quote found in the cited file at the merge base checks out",
                  stakes.verify_basis(_cp, _ls.ctx, _rules)
                  == 'the existing pattern in README.md:1: "Nick keeps the change consistent"')
    h.test_result("verify_basis: a quote this ticket added, a quote with one line not at the base, or an unsafe path "
                  "does not",
                  stakes.verify_basis(dict(_cp, quote="A LINE ADDED BY THIS TICKET"), _ls.ctx, _rules) is None
                  and stakes.verify_basis(dict(_cp, quote="Nick keeps the change consistent\nA LINE ADDED BY THIS "
                                                          "TICKET"), _ls.ctx, _rules) is None
                  and stakes.verify_basis(dict(_cp, files=["../x"]), _ls.ctx, _rules) is None
                  and stakes.verify_basis(dict(_cp, files=["/etc/hosts"]), _ls.ctx, _rules) is None
                  and stakes.verify_basis(dict(_cp, files=[".git/config"]), _ls.ctx, _rules) is None)

    # _ask: the first build and a repaired question are marked; the re-ask after a split (mark=False) is not.
    _captured: Dict[str, Any] = {}
    _real_resolve = questions.resolve

    def _fake_resolve(ctx: Any, stage: str, qs: List[Dict[str, Any]], repair: Any = None, **kw: Any) -> Any:
        _captured["qs"] = [dict(q) for q in qs]
        _captured["fixed"] = repair(qs) if repair else []
        return {}, []

    questions.resolve = _fake_resolve  # type: ignore[assignment]
    try:
        _nf = dict(finding("a nit", "low"), id="r0-1")
        _tri = {"needs_you": [dict(question("r0-1"), basis=dict(_RULE))]}
        review._ask(_ls.ctx, 0, _tri, {"r0-1": _nf}, merge=False)
        h.test_result("#1117: _ask marks the first build of a low question with a verified basis",
                      bool(_captured["qs"][0].get("low_stakes")) and bool(_captured["qs"][0].get("basis_verified")),
                      repr(_captured["qs"]))
        h.test_result("#1117 F18: a repaired question is marked like the first build",
                      bool(_captured["fixed"]) and bool(_captured["fixed"][0].get("low_stakes"))
                      and bool(_captured["fixed"][0].get("basis_verified")), repr(_captured["fixed"]))
        review._ask(_ls.ctx, 0, _tri, {"r0-1": _nf}, merge=False, mark=False)
        h.test_result("#1117 F4: the re-ask after a split (mark false) settles nothing on low stakes, first build or repair",
                      not any(q.get("low_stakes") for q in _captured["qs"] + _captured["fixed"]),
                      repr(_captured))
    finally:
        questions.resolve = _real_resolve  # type: ignore[assignment]
finally:
    review_route.pr_files = _real_pr_files
    _pr.load_for = _real_load_for

# ---- #1117: likely duplicates, alerts for filed high findings, security findings held on a non-private repo ---------
from scripts.flow3 import record as record_mod  # noqa: E402
from scripts.flow3.steps import ship as ship_mod  # noqa: E402


def alerts(b: Box) -> List[Dict[str, Any]]:
    return record_mod.followup_alerts(b.flow.events())


for same in (False, True):  # #1290: a close title alone is no match; the judge has to say it is the same problem
    box = route_round([finding("Cache key ignores the locale", "high", file="src/k.py")], deferred=[dict(BEYOND)])
    pre = box.ctx.provider.create_issue("cache key ignores locale!", "Written by a person, no marker.")
    before = issue_files(box)
    todo = json.loads(SCRIPT.read_text())["calls"]
    script(todo + [{"role": "dup_judge", "output": {"issue": pre if same else 0}}])
    res = review.run(box.ctx)
    if not same:
        d0 = data(box)["rounds"][0]["triage"]["deferred"][0]
        h.test_result("#1290: a close title the judge does not call the same is filed, and the look-alike is named",
                      len(issue_files(box)) == len(before) + 1 and "close titles, not the same problem: #%d" % pre
                      in d0["reason"], str(d0))
rnd = data(box)["rounds"][0]
d0 = rnd["triage"]["deferred"][0]
h.test_result("#1117: a high `beyond` finding whose title likely names an open issue files nothing and records it",
              res.kind == "done" and issue_files(box) == before and rnd["filed"]["r0-1"].get("matched") == "likely"
              and rnd["filed"]["r0-1"].get("issue") == pre
              and ("likely already tracked as #%d (title match)" % pre) in d0["reason"]
              and "looks already tracked as #%d" % pre in (box.flow.path / "journal.md").read_text(), str(rnd["filed"]))
h.test_result("#1117: a likely match on a high finding still raises one alert, saying how it was handled",
              [(a.get("issue"), a.get("how")) for a in alerts(box)] == [(pre, "likely")], str(alerts(box)))


def cannot_list(limit: int) -> List[Any]:
    raise ProviderError("listing is down")


box = route_round([finding("Cache key ignores the locale", "high", file="src/k.py")], deferred=[dict(BEYOND)])
box.ctx.provider.create_issue("cache key ignores locale!", "Written by a person, no marker.")
box.ctx.provider.list_open = cannot_list  # type: ignore[method-assign]
before = issue_files(box)
res = review.run(box.ctx)
d0 = data(box)["rounds"][0]["triage"]["deferred"][0]
h.test_result("#1117: when open issues cannot be listed the finding is still filed and the failure journalled",
              res.kind == "done" and len(issue_files(box)) == len(before) + 1 and "filed as #" in d0["reason"]
              and "Could not list open issues (listing is down)" in (box.flow.path / "journal.md").read_text(),
              str(d0))

box = route_round([finding("b is untidy", "high", file="src/b.py")], deferred=[dict(BEYOND)])
res = review.run(box.ctx)
first = alerts(box)
cur = data(box)["rounds"][0]
f1 = {"id": "r0-1", "file": "src/b.py", "title": "b is untidy", "severity": "high", "lens": "Uncle Bob", "detail": "d"}
review_route.file_followup(box.ctx, cur, {"route": {"reason": "R"}}, f1, [], lambda phase: None)
h.test_result("#1117: a high filing writes exactly one followup_alert, and a resume writes no second one",
              len(first) == 1 and first[0].get("how") == "filed" and first[0].get("severity") == "high"
              and len(alerts(box)) == 1 and cur["filed"]["r0-1"].get("alerted") is True, str(alerts(box)))

box = route_round([finding("m is odd", "medium", file="src/m.py")], deferred=[dict(BEYOND)])
res = review.run(box.ctx)
h.test_result("#1117: a medium `beyond` finding raises no alert", res.kind == "done" and alerts(box) == [],
              str(alerts(box)))
fm = {"id": "r0-9", "file": "src/m.py", "title": "m is odd too", "severity": "medium", "lens": "Uncle Bob",
      "detail": "d"}
got_m = review_route.file_followup(box.ctx, data(box)["rounds"][0], {"route": {"reason": "R"}}, fm, [],
                                   lambda phase: None)
h.test_result("#1117: filing a medium finding as a follow-up issue raises no alert",
              "filed as #" in got_m and alerts(box) == [], got_m + str(alerts(box)))


def sec_round(severity: str = "high", signoff: bool = True) -> Box:
    b = Box(signoff=signoff)
    b.commit("src/a.py", "x = 1\n")
    script(scouts({"Uncle Bob": [{"note": "n"}], review.SAGE: [{"note": "n"}]})
           + [reviewer("Uncle Bob", []), reviewer(review.SAGE, [finding("token is logged", severity, file="src/s.py")]),
              verdicts({"r0-1": "confirmed"}),
              {"role": "triage", "output": {"doing_it": [], "needs_you": [], "needs_measurement": [],
                                            "deferred": [dict(BEYOND)], "gut_check": ""}}])
    return b


_real_visibility = review_route.repo_visibility
try:
    for state in ("public", "unknown", None):
        if state is None:
            review_route.repo_visibility = _real_visibility
        else:
            review_route.repo_visibility = lambda c, s=state: s  # type: ignore[misc]
        box = sec_round()
        before = issue_files(box)
        res = review.run(box.ctx)
        card = ((questions.open_batch(box.flow) or {}).get("cards") or [{}])[0]
        d0 = (data(box).get("current") or (data(box).get("rounds") or [{}])[-1]).get("triage")
        label = state or "a local origin (real lookup)"
        h.test_result("#1117: a security finding on a %s repository files nothing and asks a private-handling card"
                      % label,
                      res.kind == "needs_human" and issue_files(box) == before and card.get("id") == "r0-1"
                      and [o["id"] for o in card.get("options", [])] == ["fix", "file_private", "leave"]
                      and card.get("recommended") == "fix" and card.get("kind") == "risk"
                      and card.get("must_ask") is True and alerts(box) == [], json.dumps(card)[:500] + str(d0))
    questions.apply_reply(box.ctx, "r0-1: file_private")
    res = review.run(box.ctx)
    d0 = data(box)["rounds"][0]["triage"]["deferred"][0]
    left = "\n".join(ship_mod._left(box.ctx))
    h.test_result("#1117: `file_private` keeps the finding deferred as private_security and files nothing",
                  res.kind == "done" and issue_files(box) == before and d0.get("kind") == "private_security"
                  and d0.get("private_security") is True, str(d0))
    h.test_result("#1117: the PR text names a held security finding by id only",
                  "held for private handling (r0-1)" in left and "token is logged" not in left, left)

    review_route.repo_visibility = lambda c: "private"
    box = sec_round(signoff=False)
    before = issue_files(box)
    res = review.run(box.ctx)
    h.test_result("#1117: a security finding on a private repository is filed like any other, with no card",
                  res.kind == "done" and len(issue_files(box)) == len(before) + 1
                  and questions.open_batch(box.flow) is None, str(res))
finally:
    review_route.repo_visibility = _real_visibility

box = route_round([finding("e is odd", "medium", file="src/e.py")], deferred=[{"finding_id": "r0-1", "reason": "later",
                                                                              "kind": "beyond_ticket"}])
_real_mb = review_route.merge_base_known
review_route.merge_base_known = lambda c: False
try:
    res = review.run(box.ctx)
finally:
    review_route.merge_base_known = _real_mb
d0 = (data(box).get("current") or (data(box).get("rounds") or [{}])[-1]).get("triage") or {}
h.test_result("#1117 F8: with no merge base a scope-less deferral is own_change (fixed or asked here), never filed",
              all(i.get("scope") == "own_change" for i in d0.get("deferred", []) + d0.get("needs_you", []))
              and "merge base is missing" in (box.flow.path / "journal.md").read_text(), str(d0))

# ---- #1386: typed words on a review card are read; fix and defer are followed, filing asks first ----


def typed_reader(option: str = "", clear: bool = True) -> Dict[str, Any]:
    return {"role": "free_text_reader", "output": {
        "option_id": option, "instruction": "INSTR-" + (option or "none"), "clear": clear, "heard": "heard",
        "plan_instead": "", "pivot": "", "directions": []}}


def typed_box(filing: str = "file_it") -> Box:
    b = Box()
    b.commit("src/a.py", "x = 1\n")
    script(scouts({"Uncle Bob": [{"note": "n"}]})
           + [reviewer("Uncle Bob", [finding("first thing", "medium")]), verdicts({"r0-1": "confirmed"}),
              triage(needs_you=[question("r0-1", options=[
                  {"id": "fix", "label": "Fix it", "consequence": "The code changes"},
                  {"id": filing, "label": "File an issue", "consequence": "An issue is filed"},
                  {"id": "leave", "label": "Leave as-is", "consequence": "The defect stays"}])])])
    res = review.run(b.ctx)
    assert res.kind == "needs_human", res
    return b


def open_cards(b: Box) -> Dict[str, Dict[str, Any]]:
    return {c["id"]: c for c in (questions.open_batch(b.flow) or {}).get("cards", [])}


box = typed_box()
questions.apply_reply(box.ctx, "r0-1: please fix it but keep the old name working")
script([typed_reader("fix")])
res = review.run(box.ctx)
t = data(box)["rounds"][0]["triage"] if data(box).get("rounds") else {}
fix = (t.get("doing_it") or [{}])[0]
h.test_result("#1386: typed words that clearly say fix go to the fixers with the words and the reading",
              res.kind == "done" and [i["finding_id"] for i in t.get("doing_it", [])] == ["r0-1"]
              and "keep the old name working" in fix.get("fix", "") and "Read from your words: INSTR-fix" in fix.get("fix", "")
              and t.get("needs_you") == [] and len(invocations("free_text_reader")) == 1, str(res) + str(t))

box = typed_box()
questions.apply_reply(box.ctx, "r0-1: not now, it can wait")
script([typed_reader("leave")])
res = review.run(box.ctx)
t = data(box)["rounds"][0]["triage"] if data(box).get("rounds") else {}
h.test_result("#1386: typed words that clearly defer leave the finding deferred, quoting the words",
              res.kind == "done" and [i["finding_id"] for i in t.get("deferred", [])] == ["r0-1"]
              and "you answered: not now, it can wait" in t["deferred"][0].get("reason", "") and t.get("doing_it") == [],
              str(res) + str(t))

for opt in ("file_it", "file_start"):
    box = typed_box(opt)
    filed: List[Tuple[str, str]] = []
    box.ctx.provider.create_issue = lambda title, body: (filed.append((title, body)) or 91)  # type: ignore[method-assign]
    before = issue_files(box)
    questions.apply_reply(box.ctx, "r0-1: make a ticket for this one")
    script([typed_reader(opt)])
    res = review.run(box.ctx)
    cards = open_cards(box)
    fu = cards.get("r0-1-words-1", {})
    h.test_result("#1386: typed words read as %s file nothing and raise a follow-up card quoting the words" % opt,
                  res.kind == "needs_human" and filed == [] and issue_files(box) == before and list(cards) == ["r0-1-words-1"]
                  and "make a ticket for this one" in json.dumps(fu) and fu["options"][0]["id"] == questions.GO_AHEAD
                  and not data(box).get("rounds"), str(res) + json.dumps(cards)[:600])

for label, call in (("unclear words", typed_reader("fix", clear=False)), ("words naming no option", typed_reader())):
    box = typed_box()
    questions.apply_reply(box.ctx, "r0-1: hmm, maybe?")
    script([call])
    res = review.run(box.ctx)
    cards = open_cards(box)
    chk = cards.get("r0-1-words-1", {})
    h.test_result("#1386: %s on a review card raise the check card and the finding stays open" % label,
                  res.kind == "needs_human" and list(cards) == ["r0-1-words-1"]
                  and str(chk.get("decision", "")).startswith("Is this what you meant?")
                  and not data(box).get("rounds") and data(box)["phase"] == "waiting_answers", str(res) + str(chk)[:400])
    if label == "words naming no option":
        before = issue_files(box)
        questions.apply_reply(box.ctx, "r0-1-words-1: yes")
        script([])
        res = review.run(box.ctx)
        t = data(box)["rounds"][0]["triage"] if data(box).get("rounds") else {}
        h.test_result("#1290: yes on the check card settles the finding as answered, and files nothing",
                      res.kind == "done" and [i["finding_id"] for i in t.get("deferred", [])] == ["r0-1"]
                      and "maybe?" in t["deferred"][0].get("reason", "") and open_cards(box) == {}
                      and issue_files(box) == before, str(res) + str(t))

_real_visibility = review_route.repo_visibility
review_route.repo_visibility = lambda c: "public"  # type: ignore[misc]
try:
    box = sec_round()
    res = review.run(box.ctx)
    before = issue_files(box)
    questions.apply_reply(box.ctx, "r0-1: just fix it")
    script([typed_reader("fix")])
    res = review.run(box.ctx)
    cards = open_cards(box)
    chk = cards.get("r0-1-words-1", {})
    h.test_result("#1386: typed words on a private security finding always get the check card, even a clear fix",
                  res.kind == "needs_human" and list(cards) == ["r0-1-words-1"] and issue_files(box) == before
                  and str(chk.get("decision", "")).startswith("Is this what you meant?")
                  and not data(box).get("rounds"), str(res) + str(chk)[:400])
finally:
    review_route.repo_visibility = _real_visibility


h.summarize_and_exit()
