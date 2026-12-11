"""Shared text lookups for the Take over doc-contract suites (not a suite itself)."""

import re

from _test_harness import REPO_ROOT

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
