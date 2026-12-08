#!/usr/bin/env python3
"""Doc tests for commands/shipit.md: its bash fences must parse, and the freshen
step must come before the checks and print what the next rules branch on.

Run with: python3 tests/test_shipit_doc.py
"""

import re
import subprocess

from _test_harness import REPO_ROOT, Harness

SHIPIT_MD = REPO_ROOT / "commands" / "shipit.md"
FENCE_RE = re.compile(r"```bash\n(.*?)```", re.DOTALL)


def _section(text: str, heading: str) -> str:
    """Return one '## ' section, from its heading to the next '## ', or '' if absent."""
    start = text.find(heading)
    if start < 0:
        return ""
    nxt = re.search(r"\n## ", text[start + len(heading):])
    end = start + len(heading) + nxt.start() if nxt else len(text)
    return text[start:end]


def main():
    h = Harness("shipit doc")
    text = SHIPIT_MD.read_text()

    for heading in ("## 2.5. Freshen", "## 5. Push & PR"):
        blocks = FENCE_RE.findall(_section(text, heading))
        h.test_result(f"bash fences found under {heading}", bool(blocks))
        for i, block in enumerate(blocks):
            result = subprocess.run(
                ["bash", "-n"], input=block, capture_output=True, text=True
            )
            h.test_result(
                f"{heading} fence {i} parses under bash",
                result.returncode == 0,
                result.stderr,
            )

    freshen_at = text.find("checks freshen")
    validate_at = text.find("checks validate --mode minimum")
    h.test_result("freshen runs before checks validate", 0 <= freshen_at < validate_at)

    section = _section(text, "## 2.5. Freshen")
    for needle in (
        'echo "FRESHEN_EXIT=$FRESHEN_EXIT"',
        'cat "$FRESHEN_FILE"',
        'FRESHEN_FILE="$(mktemp)"',
    ):
        h.test_result(f"freshen block contains {needle}", needle in section)

    h.test_result(
        "push form is pinned",
        "git push --force-with-lease=<branch>:<lease_sha> origin <HEAD-sha>:refs/heads/<branch>"
        in text,
    )
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
