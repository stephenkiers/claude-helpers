#!/usr/bin/env python3
"""
Doc contract for hand-finished coverage: commands/expert-flow.md and docs/adr/0023-expert-flow.md.

Run with: python3 tests/test_expert_flow_hand_finished_coverage_docs.py
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import Harness, REPO_ROOT

DOC = (REPO_ROOT / "commands" / "expert-flow.md").read_text(encoding="utf-8")
ADR = (REPO_ROOT / "docs" / "adr" / "0023-expert-flow.md").read_text(encoding="utf-8")
SECTION = "Hand-finished coverage"
OLD = "A step that was taken over or hand-finished with no readable coverage contributes"


def section_text() -> str:
    """Text from a heading/bold title containing 'Hand-finished coverage' to the next heading."""
    lines = DOC.splitlines()
    for i, line in enumerate(lines):
        if SECTION in line and (line.startswith("#") or line.startswith("**")):
            out = [line]
            for nxt in lines[i + 1:]:
                if nxt.startswith("#"):
                    break
                out.append(nxt)
            return "\n".join(out)
    return ""


def block_from(marker: str) -> str:
    """The bullet/paragraph starting at the line containing marker, up to the next bullet or blank line."""
    lines = DOC.splitlines()
    for i, line in enumerate(lines):
        if marker in line:
            out = [line]
            for nxt in lines[i + 1:]:
                if not nxt.strip() or re.match(r"\s*- \*\*", nxt):
                    break
                out.append(nxt)
            return "\n".join(out)
    return ""


def t7_section():
    sec = section_text()
    cmds = [line for line in sec.splitlines() if "--coverage --hand-finished" in line or "--coverage" in line and "--hand-finished" in line]
    has_impl = any("implement" in line for line in cmds)
    fix = [line for line in sec.splitlines() if "fix" in line and "--hand-finished" in line]
    fix_ok = any("--coverage-out" in line and "--evidence-out" in line for line in fix) or (
        "--evidence-out" in sec and "--coverage-out" in sec and bool(fix))
    return bool(sec) and has_impl and fix_ok, f"section found={bool(sec)} impl={has_impl} fix={fix_ok}"


def t7_only_when_stub():
    sec = section_text()
    ok = "STUB:" in sec and re.search(r"missing|absent", sec, re.I) is not None and "only" in sec.lower()
    return bool(sec) and ok, "section must say it runs only when the coverage file is missing or starts with STUB:"


def t7_refs():
    parts = {
        "taken-over resume": block_from("Newest line is `taken-over`"),
        "accepted resume": block_from("Newest line is `accepted`"),
        "Accept and continue procedure": block_from("**Accept and continue (human-only).**"),
    }
    # The procedure is a numbered list under its title line; include the whole procedure
    lines = DOC.splitlines()
    for i, line in enumerate(lines):
        if "**Accept and continue (human-only).**" in line:
            body = [line]
            for nxt in lines[i + 1:]:
                if not nxt.strip():
                    break
                body.append(nxt)
            parts["Accept and continue procedure"] = "\n".join(body)
            break
    missing = [k for k, v in parts.items() if not v or SECTION not in v]
    return not missing, f"missing reference in: {missing}"


def t8_heading():
    heads = [line for line in ADR.splitlines() if line.startswith("#") and "amendment" in line.lower()
             and "hand-finished coverage" in line.lower()]
    return bool(heads), "no amendment heading mentioning hand-finished coverage"


def t8_struck():
    occurrences = [m.start() for m in re.finditer(re.escape(OLD), ADR)]
    struck = [m for m in re.finditer(r"~~[^~]*" + re.escape(OLD) + r"[^~]*~~", ADR)]
    ok = len(struck) >= 1 and len(occurrences) == len(struck)
    return ok, f"occurrences={len(occurrences)} struck={len(struck)}"


def t8_replacement():
    idx = ADR.lower().find("hand-finished coverage")
    tail = ADR[idx:] if idx >= 0 else ""
    ok = re.search(r"coverage-unavailable[^\n]*verifier's reason|verifier's reason[^\n]*coverage-unavailable", tail) is not None
    return ok, "replacement must say coverage-unavailable carries the verifier's reason"


CASES = [
    ("T7 Hand-finished coverage section has implement and fix commands", t7_section),
    ("T7 section runs only when coverage is missing or STUB", t7_only_when_stub),
    ("T7 resume branches and Accept procedure reference the section", t7_refs),
    ("T8 ADR has a hand-finished coverage amendment heading", t8_heading),
    ("T8 old sentence appears only struck through", t8_struck),
    ("T8 replacement says coverage-unavailable carries the verifier's reason", t8_replacement),
]


def main() -> None:
    h = Harness("Hand-finished coverage docs")
    for name, fn in CASES:
        try:
            passed, detail = fn()
        except Exception as e:
            passed, detail = False, f"raised {type(e).__name__}: {e}"
        h.test_result(name, passed, detail)
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
