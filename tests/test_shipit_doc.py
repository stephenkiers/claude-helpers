"""Doc tests for commands/shipit.md: its bash fences must parse, and the freshen
step must come before the checks and print what the next rules branch on."""

import re
import subprocess
from pathlib import Path

import pytest

SHIPIT_MD = Path(__file__).resolve().parents[1] / "commands" / "shipit.md"
FENCE_RE = re.compile(r"```bash\n(.*?)```", re.DOTALL)


def _section(text: str, heading: str) -> str:
    """Return the text of one '## ' section, from its heading to the next '## '."""
    start = text.index(heading)
    nxt = re.search(r"\n## ", text[start + len(heading):])
    end = start + len(heading) + nxt.start() if nxt else len(text)
    return text[start:end]


@pytest.mark.parametrize("heading", ["## 2.5. Freshen", "## 5. Push & PR"])
def test_bash_fences_parse(tmp_path, heading):
    text = SHIPIT_MD.read_text()
    blocks = FENCE_RE.findall(_section(text, heading))
    assert blocks, f"no bash fences found under {heading}"
    for i, block in enumerate(blocks):
        script = tmp_path / f"block_{i}.sh"
        script.write_text(block)
        result = subprocess.run(
            ["bash", "-n", str(script)], capture_output=True, text=True
        )
        assert result.returncode == 0, (
            f"{heading} fence {i} does not parse under bash:\n{result.stderr}"
        )


def test_freshen_runs_before_checks_validate():
    text = SHIPIT_MD.read_text()
    assert text.index("checks freshen") < text.index("checks validate --mode minimum")


def test_freshen_block_prints_exit_code_and_file():
    section = _section(SHIPIT_MD.read_text(), "## 2.5. Freshen")
    assert 'echo "FRESHEN_EXIT=$FRESHEN_EXIT"' in section
    assert 'cat "$FRESHEN_FILE"' in section
    assert 'FRESHEN_FILE="$(mktemp)"' in section


def test_push_form_is_pinned():
    text = SHIPIT_MD.read_text()
    assert (
        "git push --force-with-lease=<branch>:<lease_sha> origin <HEAD-sha>:refs/heads/<branch>"
        in text
    )
