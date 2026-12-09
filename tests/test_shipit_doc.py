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

    for heading in ("## 2.5. Freshen", "## 3. Run Checks", "## 5. Push & PR"):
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
        'FRESHEN_FILE="$(git rev-parse --absolute-git-dir)/shipit-freshen-result.json"',
    ):
        h.test_result(f"freshen block contains {needle}", needle in section)

    h.test_result("freshen file is no longer a mktemp temp file", 'FRESHEN_FILE="$(mktemp)"' not in text)
    h.test_result("no <FRESHEN_FILE path> placeholder is left", "<FRESHEN_FILE path>" not in text)
    # Every fence that uses $FRESHEN_FILE must set it itself: shell variables do not survive between calls.
    for i, block in enumerate(FENCE_RE.findall(text)):
        if "$FRESHEN_FILE" in block:
            h.test_result(
                f"fence {i} that uses $FRESHEN_FILE derives it first",
                'FRESHEN_FILE="$(git rev-parse --absolute-git-dir' in block.split("$FRESHEN_FILE")[0]
                or block.lstrip().startswith("FRESHEN_FILE="),
            )

    checks = _section(text, "## 3. Run Checks")
    h.test_result("self-heal does not take the first ls-remote line", "head -n 1" not in checks)
    h.test_result("self-heal asks ls-remote for the exact ref", 'ls-remote --heads origin "refs/heads/$BRANCH"' in checks)
    h.test_result("self-heal writes the lease record", sum(b.count("checks lease-record") for b in FENCE_RE.findall(checks)) == 2)
    h.test_result(
        "self-heal tells an unreachable remote apart from new remote commits",
        "could not read the remote" in checks and "has commits that HEAD does not have" in checks,
    )
    h.test_result("self-heal keeps the step 2.5 freshen lease", '"$REMOTE_SHA" = "$FRESHEN_LEASE"' in checks)

    # Run the doc's own exact-ref parsing against ls-remote output where a suffix match comes first.
    m = re.search(r'(REMOTE_SHA=""\n.*?\nEOF\n)', checks, re.DOTALL)
    h.test_result("exact-ref parsing snippet found", m is not None)
    if m:
        out_lines = (
            "1111111111111111111111111111111111111111\trefs/heads/other/feature\n"
            "2222222222222222222222222222222222222222\trefs/heads/feature"
        )
        for shell in ("bash", "zsh"):
            script = f'BRANCH=feature\nREMOTE_OUT=$(printf "{out_lines}")\n{m.group(1)}printf %s "$REMOTE_SHA"\n'
            try:
                res = subprocess.run([shell, "-c", script], capture_output=True, text=True)
            except FileNotFoundError:
                continue
            h.test_result(
                f"exact-ref parsing picks refs/heads/feature under {shell}",
                res.stdout == "2" * 40,
                res.stdout + res.stderr,
            )
        script = f'BRANCH=feature\nREMOTE_OUT=$(printf "{out_lines.splitlines()[0]}")\n{m.group(1)}printf %s "$REMOTE_SHA"\n'
        res = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        h.test_result("a suffix-only match gives no remote sha", res.stdout == "", res.stdout + res.stderr)

    h.test_result(
        "push form is pinned",
        "git push --force-with-lease=<branch>:<lease_sha> origin <HEAD-sha>:refs/heads/<branch>"
        in text,
    )
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
