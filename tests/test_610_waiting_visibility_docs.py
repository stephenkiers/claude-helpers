#!/usr/bin/env python3
"""
Doc contract for waiting visibility during Phase 3 (#610).

commands/queued-merge.md and commands/merge-and-cleanup.md must tell the agent to read the merge
line position and the check queue status while a merge is outstanding:
- after `wait-files.py mark` and the background launch, before the first `wait`;
- again after each `wait` exit 3;
- repeating the printed lines in its reply text;
- as its own `( ... ) || true` command, never chained to wait-files.py.

Run with: python3 tests/test_610_waiting_visibility_docs.py
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import Harness, REPO_ROOT

QUEUED_MERGE = REPO_ROOT / "commands" / "queued-merge.md"
MERGE_AND_CLEANUP = REPO_ROOT / "commands" / "merge-and-cleanup.md"

STATUS_READ = re.compile(
    r"\(\s*cd\s+(?P<worktree>[^\n]*?)\s*&&"
    r"(?:(?!wait-files\.py).)*?\bposition\s+--pr\b"
    r"(?:(?!wait-files\.py).)*?"
    r'python3\s+"\$HOME/\.claude/scripts/check-queue\.py"\s+status\s*\)'
    r"\s*\|\|\s*true",
    re.DOTALL,
)
LAUNCH = "launch the Phase 3 block with run_in_background"
MARK = re.compile(r'wait-files\.py"\s+mark\b')
WAIT = re.compile(r'wait-files\.py"\s+wait\b')


def phase3(path):
    """Return the Phase 3 section of a command doc, or '' if not found."""
    text = path.read_text()
    match = re.search(r"^### Phase 3 .*?(?=^### |\Z)", text, re.MULTILINE | re.DOTALL)
    return match.group(0) if match else ""


def code_blocks(section):
    """Return the bodies of the fenced bash blocks in a section."""
    return re.findall(r"^```bash\n(.*?)^```", section, re.MULTILINE | re.DOTALL)


def logical_lines(block):
    """Join lines continued by a backslash, && or ; style operator."""
    return re.sub(r"(\\|&&|\|\||;)[ \t]*\n", r"\1 ", block).splitlines()


def sentences(section):
    """Split the prose (code fences removed) into sentences and list items."""
    prose = re.sub(r"^```.*?^```", "", section, flags=re.MULTILINE | re.DOTALL)
    return [s for s in re.split(r"(?<=\.)\s+|\n+", prose) if s.strip()]


def check_doc(test_result, path):
    name = path.name
    section = phase3(path)
    test_result(f"{name} has a Phase 3 section", section != "", f"path={path}")

    read = STATUS_READ.search(section)
    in_code = any(STATUS_READ.search(block) for block in code_blocks(section))
    test_result(
        f"{name} Phase 3 has the status read command in a bash block, ending '|| true'",
        in_code,
        "missing '( cd <wt> && <merge-queue> position --pr N; python3 ... check-queue.py status ) || true'",
    )

    mark = MARK.search(section)
    wait = WAIT.search(section)
    launch = section.find(LAUNCH)
    test_result(
        f"{name} status read comes after mark and launch, before the first wait",
        bool(read and mark and wait)
        and launch != -1
        and mark.start() < read.start()
        and launch < read.start()
        and read.end() < wait.start(),
        f"mark={mark and mark.start()} launch={launch} read={read and read.start()} "
        f"wait={wait and wait.start()}",
    )

    test_result(
        f"{name} says to repeat the status read after each exit 3",
        any(
            re.search(r"exit(s)? 3", s)
            and re.search(r"status (read|command)|queue status|position", s, re.IGNORECASE)
            for s in sentences(section)
        ),
        "no Phase 3 sentence ties the status read to exit 3",
    )
    test_result(
        f"{name} says to repeat the status lines in reply text",
        any(
            re.search(r"\breply\b", s, re.IGNORECASE) and re.search(r"\blines?\b", s)
            for s in sentences(section)
        ),
        "no Phase 3 sentence tells the agent to repeat the lines in its reply",
    )

    chained = [
        line
        for block in code_blocks(section)
        for line in logical_lines(block)
        if "wait-files.py" in line and ("check-queue.py" in line or "position --pr" in line)
    ]
    test_result(
        f"{name} never chains the status read to wait-files.py",
        in_code and not chained,
        f"status read present={in_code}, chained lines={chained}",
    )
    return read


if __name__ == "__main__":
    h = Harness("WAITING VISIBILITY DOC TEST SUITE (#610)")
    test_result = h.test_result

    print("[T7] commands/queued-merge.md Phase 3 status read")
    check_doc(test_result, QUEUED_MERGE)

    print()
    print("[T8] commands/merge-and-cleanup.md Phase 3 status read")
    read = check_doc(test_result, MERGE_AND_CLEANUP)
    test_result(
        "merge-and-cleanup.md status read runs in the PR worktree ($WT)",
        bool(read) and "WT" in read.group("worktree"),
        f"cd target={read.group('worktree') if read else None}",
    )

    print()
    h.summarize_and_exit()
