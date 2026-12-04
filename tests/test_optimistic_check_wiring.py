#!/usr/bin/env python3
"""
Text invariants for the optimistic-check.py wiring (#650, T13): mypy.ini, CLAUDE.md, and
commands/implement-with-haiku.md.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from _test_harness import REPO_ROOT, Harness

SCRIPT = "scripts/optimistic-check.py"
COMMAND = REPO_ROOT / "commands" / "implement-with-haiku.md"


def section(text: str, heading: str) -> str:
    """Text from the '## <heading>' line up to the next '## ' heading."""
    match = re.search(
        r"^## " + re.escape(heading) + r".*?$(.*?)(?=^## |\Z)", text, re.DOTALL | re.MULTILINE
    )
    return match.group(0) if match else ""


def typecheck_bullet(text: str) -> str:
    match = re.search(r"^- `just typecheck`.*?(?=^- `just |\Z)", text, re.DOTALL | re.MULTILINE)
    return match.group(0) if match else ""


def main() -> None:
    h = Harness("optimistic-check.py Wiring Invariants")
    mypy = (REPO_ROOT / "mypy.ini").read_text(encoding="utf-8")
    claude_md = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    text = COMMAND.read_text(encoding="utf-8")

    files_line = "\n".join(line for line in mypy.split("\n") if line.strip().startswith("files"))
    h.test_result("mypy.ini files= names scripts/optimistic-check.py", SCRIPT in files_line)

    bullet = typecheck_bullet(claude_md)
    h.test_result("CLAUDE.md typecheck bullet is found", bullet != "")
    h.test_result("CLAUDE.md typecheck list names scripts/optimistic-check.py", SCRIPT in bullet)

    start = re.search(r"optimistic-check\.py\"?\s+start\b", text)
    round4_at = text.find("## Round 4")
    h.test_result("optimistic-check.py start appears", start is not None)
    h.test_result(
        "start appears before '## Round 4'",
        start is not None and round4_at != -1 and start.start() < round4_at,
    )

    round4 = section(text, "Round 4")
    h.test_result(
        "Round 4 section names optimistic-check.py contend",
        re.search(r"optimistic-check\.py\"?\s+contend\b", round4) is not None,
    )

    final = section(text, "Final check")
    h.test_result("Final check section is found", final != "")
    h.test_result(
        "Final check names optimistic-check.py accept",
        re.search(r"optimistic-check\.py\"?\s+accept\b", final) is not None,
    )
    cancel = re.search(r"optimistic-check\.py\"?\s+cancel\b", final)
    h.test_result("Final check names optimistic-check.py cancel", cancel is not None)

    hard_stop_cancel = any(
        re.search(r"hard stop", para, re.IGNORECASE) and re.search(r"\bcancel\b", para)
        for para in re.split(r"\n\s*\n", final)
    )
    h.test_result("cancel is named on the hard-stop path", hard_stop_cancel)

    summary_at = text.find("## Final summary")
    h.test_result(
        "cancel runs before the Final summary",
        cancel is not None and summary_at != -1 and text.find(final) + cancel.start() < summary_at,
    )

    h.test_result(
        "Final check names the optimistic carve-out to the never-kill rule",
        re.search(r"never[- ]kill", final, re.IGNORECASE) is not None
        and re.search(r"optimistic", final, re.IGNORECASE) is not None,
    )

    summary = section(text, "Final summary")
    h.test_result("Final summary section is found", summary != "")
    h.test_result(
        "Final summary names the reused / ran-normally timing line",
        "reused" in summary and re.search(r"ran normally", summary) is not None,
    )

    h.summarize_and_exit()


if __name__ == "__main__":
    main()
