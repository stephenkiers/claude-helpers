#!/usr/bin/env python3
"""
Tests for scripts/workflow/fsutil.atomic_write_text: the text is written as utf-8 bytes whatever the locale
(encoding test), and the file is opened with newline='' so no newline translation happens (newline test).
"""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

h = Harness("fsutil atomic_write_text encoding tests")

TEXT = "café ✓\r\nline2\n"

# Encoding check: run in a child whose locale default encoding is ASCII, so a write without an explicit utf-8
# encoding fails. The '\r\n' in the text also checks that the bytes come out unchanged.
CHILD = (
    "import sys\n"
    "from pathlib import Path\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from scripts.workflow.fsutil import atomic_write_text\n"
    "atomic_write_text(Path(sys.argv[2]), 'caf\\u00e9 \\u2713\\r\\nline2\\n')\n"
)

# Newline check: this works on every platform, including POSIX where os.linesep is '\n'. The child wraps
# os.fdopen and exits 3 unless atomic_write_text passes newline='' to it. Dropping newline='' makes the
# child fail, so this test catches the regression.
NEWLINE_CHILD = (
    "import os, sys\n"
    "from pathlib import Path\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "_real_fdopen = os.fdopen\n"
    "def _checked_fdopen(fd, *args, **kwargs):\n"
    "    if kwargs.get('newline') != '':\n"
    "        sys.exit(3)\n"
    "    return _real_fdopen(fd, *args, **kwargs)\n"
    "os.fdopen = _checked_fdopen\n"
    "from scripts.workflow.fsutil import atomic_write_text\n"
    "atomic_write_text(Path(sys.argv[2]), 'caf\\u00e9 \\u2713\\r\\nline2\\n')\n"
)

with tempfile.TemporaryDirectory(prefix="fsutil-enc-") as d:
    target = Path(d) / "out.txt"
    env = {"PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0", "LC_ALL": "C", "LANG": "C", "HOME": os.environ["HOME"]}
    proc = subprocess.run([sys.executable, "-I", "-c", CHILD, str(ROOT), str(target)], env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    got = target.read_bytes() if target.exists() else b""
    h.test_result("atomic_write_text writes utf-8 bytes under an ASCII locale",
                  proc.returncode == 0 and got == TEXT.encode("utf-8"),
                  "rc=%s bytes=%r stderr=%s" % (proc.returncode, got, proc.stderr[-300:]))

with tempfile.TemporaryDirectory(prefix="fsutil-nl-") as d:
    target = Path(d) / "out.txt"
    proc = subprocess.run([sys.executable, "-I", "-c", NEWLINE_CHILD, str(ROOT), str(target)],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    got = target.read_bytes() if target.exists() else b""
    h.test_result("atomic_write_text opens its temp file with newline='' (no newline translation)",
                  proc.returncode == 0 and got == TEXT.encode("utf-8"),
                  "rc=%s bytes=%r stderr=%s" % (proc.returncode, got, proc.stderr[-300:]))

h.summarize_and_exit()
