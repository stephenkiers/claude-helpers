#!/usr/bin/env python3
"""spec_weaken.weakened: which spec-test edits weaken the test (#1067). Table-driven, text only."""
import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _test_harness import Harness  # noqa: E402
from scripts.flow3.spec_weaken import release_for, weakened  # noqa: E402

h = Harness("flow3 spec_weaken")

PY = "def test_a():\n    assert f() == 1\n\ndef test_b():\n    self.assertEqual(g(), 2)\n"
JS = "describe('m', () => {\n  it('adds', () => { expect(add(1, 2)).toBe(3); });\n});\n"

# (name, before, after, path, the reason fragments expected; [] means not weakened)
ROWS = [
    ("unchanged", PY, PY, "tests/t.py", []),
    ("an added assertion", PY, PY + "\n    assert f() != 0\n", "tests/t.py", []),
    ("a tightened assertion", PY, PY.replace("== 1", "== 1 and f() > 0"), "tests/t.py", []),
    ("a new test", PY, PY + "\ndef test_c():\n    assert h()\n", "tests/t.py", []),
    ("a deleted assertion", PY, PY.replace("    assert f() == 1\n", "    f()\n"), "tests/t.py",
     ["assertions went from 2 to 1"]),
    ("a removed test", PY, PY.split("\ndef test_b")[0], "tests/t.py", ["removed or renamed: test_b"]),
    ("a renamed test", PY, PY.replace("def test_b", "def helper_b"), "tests/t.py", ["test_b"]),
    ("a pytest.raises dropped", "def test_r():\n    with pytest.raises(E):\n        f()\n",
     "def test_r():\n    f()\n", "tests/t.py", ["assertions went from 1 to 0"]),
    ("a newly skipped test", PY, "@pytest.mark.skip\n" + PY, "tests/t.py", ["newly skipped"]),
    ("an async test removed", "async def test_x():\n    assert 1\n", "", "tests/t.py",
     ["test_x", "assertions went from 1 to 0"]),
    ("js: an added expect", JS, JS.replace("toBe(3); ", "toBe(3); expect(add(0, 0)).toBe(0); "), "web/a.test.ts", []),
    ("js: a dropped expect", JS, JS.replace("expect(add(1, 2)).toBe(3); ", ""), "web/a.test.ts",
     ["assertions went from 1 to 0"]),
    ("js: a renamed case", JS, JS.replace("'adds'", "'sums'"), "web/a.test.js", ["adds"]),
    ("js: it.skip", JS, JS.replace("it(", "it.skip("), "web/a.test.js", ["newly skipped"]),
]

for name, before, after, path, want in ROWS:
    got = weakened(before, after, path)
    ok = (got == []) if not want else all(any(w in r for r in got) for w in want)
    h.test_result("weakened: %s" % name, ok, "got %r, want %r" % (got, want))

SPEC = {"tests/spec.py", "docs/spec.md"}
config = lambda p: p.startswith("docs/")  # noqa: E731

# (name, named files, human answered fix, (released, automatic))
RELEASE = [
    ("only a spec file: released automatically", ["tests/spec.py"], False, (["tests/spec.py"], ["tests/spec.py"])),
    ("source and spec: the spec file is released too", ["src.py", "tests/spec.py"], False,
     (["tests/spec.py"], ["tests/spec.py"])),
    ("a human `fix` on source and spec: released, not automatic", ["src.py", "tests/spec.py"], True,
     (["tests/spec.py"], [])),
    ("a flow.yaml-protected spec path is never released", ["docs/spec.md"], True, ([], [])),
    ("source only: nothing to release", ["src.py"], False, ([], [])),
]
for name, named, human, want_release in RELEASE:
    got_release = release_for(named, SPEC, config, human)
    h.test_result("release_for: %s" % name, got_release == want_release, str(got_release))

h.summarize_and_exit()
