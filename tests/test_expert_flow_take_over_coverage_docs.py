#!/usr/bin/env python3
"""
Doc contract for Take over (coverage stubs, write order, and resume behaviour) and the placement of
the Hand-finished coverage section in commands/expert-flow.md.

Run with: python3 tests/test_expert_flow_take_over_coverage_docs.py
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import Harness, REPO_ROOT

DOC = (REPO_ROOT / "commands" / "expert-flow.md").read_text(encoding="utf-8")
SECTION_TITLE = "### Hand-finished coverage"
AUDIT_TITLE = "### Fidelity audit"
PRECHECK_TITLE = "### Re-entry pre-checks"
AUDIT_STUB = "printf 'STUB: superseded before audit"
SCOUT_SPAWN = 'Spawn one `Task`, `subagent_type: "expert-scout"`'
TAKE_OVER_MARKER = "**Take over** — leave everything as is."
COV_STUB = "STUB: superseded by take over"
EVIDENCE_STUB = "superseded by take over\"}"
LOG_MARKER = "log `taken-over` for `<STEP>`"
PAUSE_LEAD = "Then, for every step, set `status: paused`"
FIX_ONLY_LEAD = "For `fix`, also overwrite the evidence file before logging"
RESET_MARKER = "merge`, reset `gate_passed: false`"


def heading_index(title: str) -> int:
    for i, line in enumerate(DOC.splitlines()):
        if line.startswith(title):
            return i
    return -1


def take_over_bullet() -> str:
    """The Take over bullet: from its marker line up to the next bullet item."""
    lines = DOC.splitlines()
    for i, line in enumerate(lines):
        if TAKE_OVER_MARKER in line:
            out = [line]
            for nxt in lines[i + 1:]:
                if not nxt.strip() or re.match(r"\s*- \*\*", nxt):
                    break
                out.append(nxt)
            return "\n".join(out)
    return ""


def hand_finished_section() -> str:
    """The 'Hand-finished coverage' section up to the next heading."""
    lines = DOC.splitlines()
    for i, line in enumerate(lines):
        if "Hand-finished coverage" in line and line.startswith("#"):
            out = [line]
            for nxt in lines[i + 1:]:
                if nxt.startswith("#"):
                    break
                out.append(nxt)
            return "\n".join(out)
    return ""


def t_section_after_audit_before_precheck():
    audit = heading_index(AUDIT_TITLE)
    sec = heading_index(SECTION_TITLE)
    pre = heading_index(PRECHECK_TITLE)
    ok = -1 < audit < sec < pre
    return ok, f"audit={audit} section={sec} precheck={pre}"


def t_no_hand_finished_between_audit_stub_and_scout_spawn():
    stub_at = DOC.find(AUDIT_STUB)
    spawn_at = DOC.find(SCOUT_SPAWN)
    if stub_at < 0 or spawn_at < 0 or spawn_at < stub_at:
        return False, f"stub={stub_at} spawn={spawn_at}"
    between = DOC[stub_at:spawn_at]
    ok = "Hand-finished coverage" not in between and "### " not in between
    return ok, "audit stub and expert-scout spawn must be adjacent (no Hand-finished coverage block between them)"


def t_scout_spawn_stays_in_audit_section():
    audit = heading_index(AUDIT_TITLE)
    pre = heading_index(PRECHECK_TITLE)
    spawn_at = DOC.find(SCOUT_SPAWN)
    lines_before = DOC[:spawn_at].count("\n")
    ok = audit < lines_before < pre
    return ok, f"scout spawn line={lines_before} audit={audit} precheck={pre}"


def t_take_over_stubs_coverage_for_implement_and_fix():
    bullet = take_over_bullet()
    ok = (
        bullet != ""
        and "STUB: superseded by take over" in bullet
        and "coverage.txt" in bullet
        and "implement" in bullet
        and "fix" in bullet
    )
    return ok, "Take over bullet must stub the coverage file for implement and fix"


def t_take_over_stubs_fix_evidence():
    bullet = take_over_bullet()
    ok = "fix.evidence.json" in bullet and '"available":false' in bullet
    return ok, "Take over bullet must write the available:false evidence stub for fix"


def t_coverage_before_log():
    bullet = take_over_bullet()
    cov = bullet.find(COV_STUB)
    log = bullet.find(LOG_MARKER)
    ok = cov >= 0 and log >= 0 and cov < log
    return ok, f"coverage stub index={cov} taken-over log index={log}"


def t_evidence_before_log():
    bullet = take_over_bullet()
    ev = bullet.find(EVIDENCE_STUB)
    log = bullet.find(LOG_MARKER)
    ok = ev >= 0 and log >= 0 and ev < log
    return ok, f"evidence stub index={ev} taken-over log index={log}"


def t_log_is_last_write():
    bullet = take_over_bullet()
    log = bullet.find(LOG_MARKER)
    ok = log >= 0 and "printf" not in bullet[log:bullet.find(PAUSE_LEAD)]
    return ok, "no printf may come after the taken-over log before the pause lead-in"


def t_pause_lead_then_status_then_reset():
    bullet = take_over_bullet()
    lead = bullet.find(PAUSE_LEAD)
    if lead < 0:
        return False, "full pause lead-in 'Then, for every step, set `status: paused`' missing from Take over bullet"
    status_end = lead + len(PAUSE_LEAD)
    reset = bullet.find(RESET_MARKER)
    ok = reset > status_end and FIX_ONLY_LEAD not in bullet[:status_end]
    return ok, f"lead-in index={lead} reset index={reset}; reset must follow the unconditional lead-in"


def t_taken_over_reruns_every_resume():
    sec = hand_finished_section()
    ok = "every resume" in sec and "no guard" in sec and "taken-over path" in sec
    return ok, "taken-over path must say the verifier runs on every resume with no guard"


def t_guard_only_on_accepted_path():
    sec = hand_finished_section()
    guard = sec.find("missing or its first line starts with `STUB:`")
    accepted = sec.find("Accepted path")
    taken = sec.find("Taken-over path")
    ok = guard >= 0 and accepted >= 0 and taken >= 0 and accepted < guard and taken < accepted
    return ok, f"taken={taken} accepted={accepted} guard={guard}"


CASES = [
    ("Hand-finished coverage is its own section between Fidelity audit and Re-entry pre-checks",
     t_section_after_audit_before_precheck),
    ("No Hand-finished coverage block between the audit STUB and the expert-scout spawn",
     t_no_hand_finished_between_audit_stub_and_scout_spawn),
    ("Expert-scout spawn stays inside the Fidelity audit section",
     t_scout_spawn_stays_in_audit_section),
    ("Take over stubs the coverage file for implement and fix",
     t_take_over_stubs_coverage_for_implement_and_fix),
    ("Take over stubs the fix evidence file",
     t_take_over_stubs_fix_evidence),
    ("TO Take over writes the coverage stub before the taken-over log", t_coverage_before_log),
    ("TO Take over writes the fix evidence stub before the taken-over log", t_evidence_before_log),
    ("TO taken-over log is the last write before the pause lead-in", t_log_is_last_write),
    ("TO pause lead-in is unconditional and the merge reset follows it", t_pause_lead_then_status_then_reset),
    ("TO taken-over path reruns the verifier on every resume", t_taken_over_reruns_every_resume),
    ("TO STUB-or-missing guard applies only to the accepted path", t_guard_only_on_accepted_path),
]


def main() -> None:
    h = Harness("Take over coverage docs")
    for name, fn in CASES:
        try:
            passed, detail = fn()
        except Exception as e:
            passed, detail = False, f"raised {type(e).__name__}: {e}"
        h.test_result(name, passed, detail)
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
