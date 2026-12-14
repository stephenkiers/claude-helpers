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

`comment_only` says whether an edit changed nothing but comments and blank lines (#1118): such an edit to an
existing test is applied without the edit judge or a card. It fails closed (#1117 F1): Python is tokenized, other
files count only whole-line comments.

`release_for` is the release rule itself: which of a finding's named files are released to its fixer, and
which of those releases are automatic (so `weakened` guards them).
"""

import io
import re
import tokenize
from typing import Callable, List, Optional, Sequence, Set, Tuple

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


_HASH_COMMENT = (".sh", ".bash", ".zsh", ".rb", ".yaml", ".yml", ".toml", ".pl", ".r")
_SLASH_COMMENT = _JS + (".go", ".java", ".kt", ".rs", ".swift", ".c", ".h", ".cc", ".cpp", ".cs", ".scala")


def _py_tokens(text: str) -> Optional[List[Tuple[int, str]]]:
    """The Python source's tokens (type and text, no positions) without comments and blank-line breaks, or None
    when it does not tokenize. A `#` inside a string is part of a STRING token, so it is code."""
    try:
        return [(t.type, t.string) for t in tokenize.generate_tokens(io.StringIO(text).readline)
                if t.type not in (tokenize.COMMENT, tokenize.NL)]
    except (tokenize.TokenError, SyntaxError):
        return None


def _code_lines(text: str, marker: str) -> List[str]:
    """The non-blank lines of `text`, trailing spaces ignored, without whole-line comments (the stripped line starts
    with `marker`; no marker means none are dropped). Text after code on the same line is code."""
    return [line.rstrip() for line in text.splitlines()
            if line.strip() and not (marker and line.strip().startswith(marker))]


def comment_only(before: str, after: str, path: str) -> bool:
    """
    True when the edit from `before` to `after` of `path` changed only comments and blank lines; it fails closed
    (#1117 F1). Python is tokenized: only COMMENT and blank-line tokens may differ, and a file that does not
    tokenize is not comment-only. Other files count only whole-line comments (`//` for C-like and JavaScript
    files, `#` for shell-like ones; none for any other type), so a marker inside a string or after code is code.
    A whole-line comment marker inside a multi-line string or heredoc is still read as a comment. An edit that
    changes nothing at all is not comment-only (there is nothing to apply).
    """
    if before == after:
        return False
    lower = path.lower()
    if lower.endswith(".py"):
        b, a = _py_tokens(before), _py_tokens(after)
        return b is not None and a is not None and b == a
    marker = "//" if lower.endswith(_SLASH_COMMENT) else "#" if lower.endswith(_HASH_COMMENT) else ""
    return _code_lines(before, marker) == _code_lines(after, marker)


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
