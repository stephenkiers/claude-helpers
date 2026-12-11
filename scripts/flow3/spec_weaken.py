"""
Does an edit weaken a spec test? (#1067)

A review finding against the flow's own spec tests is fixed without a human card: its fixer may edit the
named spec test files (an automatic release). This module is the guard on that release. It compares a spec
test file before and after the fixer's edit and says why the edit weakens it, if it does:

- a test function or case that was there is gone (removed, or renamed away),
- the number of assertion statements went down (`assert`, `self.assert*`, `pytest.raises`, and `expect(`
  in JavaScript and TypeScript), or
- a test is newly skipped (a skip marker, `skip(` call or `.skip` / `xit` / `xdescribe` form appears more often).

It reads text only and never runs anything. An empty list means the edit does not weaken the test.

`release_for` is the release rule itself: which of a finding's named files are released to its fixer, and
which of those releases are automatic (so `weakened` guards them).
"""

import re
from typing import Callable, List, Sequence, Set, Tuple

_JS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")

_PY_TEST = re.compile(r"^\s*(?:async\s+)?def\s+(test\w*)\s*\(", re.M)
_PY_ASSERT = re.compile(r"^\s*assert\b|\bself\.assert\w*\s*\(|\bpytest\.raises\s*\(", re.M)
_PY_SKIP = re.compile(r"@pytest\.mark\.(?:skip|skipif|xfail)\b|@unittest\.skip\w*|\bpytest\.skip\s*\(|\bself\.skipTest\s*\(")

_JS_TEST = re.compile(r"\b(?:it|test|describe)\s*\(\s*(['\"`])(.*?)\1")
_JS_ASSERT = re.compile(r"\bexpect\s*\(|\bassert(?:\.\w+)?\s*\(")
_JS_SKIP = re.compile(r"\b(?:it|test|describe)\.skip\s*\(|\b(?:xit|xtest|xdescribe)\s*\(")


def _tests(text: str, js: bool) -> Set[str]:
    if js:
        return {m.group(2) for m in _JS_TEST.finditer(text)}
    return set(_PY_TEST.findall(text))


def weakened(before: str, after: str, path: str) -> List[str]:
    """Reasons the edit from `before` to `after` of the spec test file `path` weakens it; [] when it does not."""
    js = path.lower().endswith(_JS)
    asserts, skips = (_JS_ASSERT, _JS_SKIP) if js else (_PY_ASSERT, _PY_SKIP)
    out: List[str] = []
    gone = sorted(_tests(before, js) - _tests(after, js))
    if gone:
        out.append("%s: test(s) removed or renamed: %s" % (path, ", ".join(gone)))
    a0, a1 = len(asserts.findall(before)), len(asserts.findall(after))
    if a1 < a0:
        out.append("%s: assertions went from %d to %d" % (path, a0, a1))
    s0, s1 = len(skips.findall(before)), len(skips.findall(after))
    if s1 > s0:
        out.append("%s: a test is newly skipped" % path)
    return out


def release_for(named: Sequence[str], spec: Set[str], config_protected: Callable[[str], bool],
                human_fix: bool) -> Tuple[List[str], List[str]]:
    """
    (released, automatic) for a doing-it finding that names `named` files. Every named file that is one of the
    flow's own spec tests (`spec`) is released to the finding's fixer, whether or not the finding also names
    source files, except a path the repo's flow.yaml protects (`config_protected`), which is never released.
    The release is automatic, and so checked by `weakened` afterwards, unless the human answered `fix`.
    """
    released = [x for x in named if x in spec and not config_protected(x)]
    return released, ([] if human_fix else list(released))
