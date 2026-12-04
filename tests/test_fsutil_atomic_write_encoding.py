#!/usr/bin/env python3
"""
Tests for scripts/workflow/fsutil.atomic_write_text: the text is written as utf-8 bytes, whatever the locale,
and with no newline translation.
"""
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

h = Harness("fsutil atomic_write_text encoding tests")

TEXT = "café ✓\r\nline2\n"

# Run in a child whose locale default encoding is ASCII, so a write without an explicit utf-8 encoding fails.
# (`newline=''` only changes the output on platforms whose os.linesep is not '\n'; on this platform the
# '\r\n' check cannot tell it apart, but it still pins that nothing rewrites the line endings.)
CHILD = (
    "import sys\n"
    "from pathlib import Path\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from scripts.workflow.fsutil import atomic_write_text\n"
    "atomic_write_text(Path(sys.argv[2]), 'caf\\u00e9 \\u2713\\r\\nline2\\n')\n"
)

with tempfile.TemporaryDirectory(prefix="fsutil-enc-") as d:
    target = Path(d) / "out.txt"
    env = {"PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0", "LC_ALL": "C", "LANG": "C"}
    proc = subprocess.run([sys.executable, "-I", "-c", CHILD, str(ROOT), str(target)], env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    got = target.read_bytes() if target.exists() else b""
    h.test_result("atomic_write_text writes utf-8 bytes with no newline translation under an ASCII locale",
                  proc.returncode == 0 and got == TEXT.encode("utf-8"),
                  "rc=%s bytes=%r stderr=%s" % (proc.returncode, got, proc.stderr[-300:]))

h.summarize_and_exit()
