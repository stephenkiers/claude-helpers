#!/usr/bin/env python3
"""
Doc contract for the Take over write order and the taken-over coverage rerun: commands/expert-flow.md.

Kept in its own file because tests/test_expert_flow_hand_finished_coverage_docs.py is a protected path.

Run with: python3 tests/test_expert_flow_take_over_order_docs.py
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import Harness, REPO_ROOT

DOC = (REPO_ROOT / "commands" / "expert-flow.md").read_text(encoding="utf-8")
TAKE_OVER_MARKER = "**Take over** — leave everything as is."
LOG_MARKER = "log `taken-over` for `<STEP>`"
COV_STUB = "STUB: superseded by take over"
EVIDENCE_STUB = "superseded by take over\"}"
PAUSE_LEAD = "Then, for every step, set `status: paused`"
FIX_ONLY_LEAD = "For `fix`, also overwrite the evidence file before logging"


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


def t_pause_unconditional():
    bullet = take_over_bullet()
    idx = bullet.find("`status: paused`")
    if idx < 0:
        return False, "status: paused missing from Take over bullet"
    # The text directly before status: paused must be the unconditional lead-in, not the fix-only sentence.
    preceding = bullet[:idx].rstrip()
    ok = preceding.endswith(PAUSE_LEAD.rsplit("set", 1)[0] + "set") and FIX_ONLY_LEAD not in preceding[-200:]
    return ok, "status: paused must follow the unconditional 'Then, for every step, set' lead-in"


def t_pause_lead_before_status():
    bullet = take_over_bullet()
    lead = bullet.find(PAUSE_LEAD)
    status = bullet.find("`status: paused`")
    ok = lead >= 0 and status > lead and bullet.find("merge`, reset `gate_passed: false`") > status
    return ok, f"lead-in index={lead} status index={status}"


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
    ("TO Take over writes the coverage stub before the taken-over log", t_coverage_before_log),
    ("TO Take over writes the fix evidence stub before the taken-over log", t_evidence_before_log),
    ("TO taken-over log is the last write before the pause lead-in", t_log_is_last_write),
    ("TO status: paused follows an unconditional lead-in, not the fix-only sentence", t_pause_unconditional),
    ("TO pause lead-in precedes status: paused and the merge reset follows it", t_pause_lead_before_status),
    ("TO taken-over path reruns the verifier on every resume", t_taken_over_reruns_every_resume),
    ("TO STUB-or-missing guard applies only to the accepted path", t_guard_only_on_accepted_path),
]


def main() -> None:
    h = Harness("Take over order docs")
    for name, fn in CASES:
        try:
            passed, detail = fn()
        except Exception as e:
            passed, detail = False, f"raised {type(e).__name__}: {e}"
        h.test_result(name, passed, detail)
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
