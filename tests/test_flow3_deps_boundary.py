#!/usr/bin/env python3
"""#1197 T7: flow3 deps.py is pure (no I/O imports) and Tower reaches it only through flow3.tickets."""

import _test_harness  # noqa: F401  (isolates direct runs)
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

h = Harness("flow3 deps boundary (#1197)")

DEPS = ROOT / "scripts" / "flow3" / "deps.py"
IO_STDLIB = {"subprocess", "os", "pathlib"}
IO_FLOW3 = {"gitops", "provider", "tickets", "repoconfig"}


def imported(tree):
    """Every dotted module name a file imports, with relative imports resolved as 'flow3-relative' names."""
    names = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = ("." * node.level) + (node.module or "")
            names.append(base)
            names += [base.rstrip(".") + "." + a.name if node.module else base + a.name for a in node.names]
    return names


def parse(path):
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def is_io(name):
    parts = [p for p in name.split(".") if p]
    if parts and parts[0] in IO_STDLIB:
        return True
    if name.startswith("."):
        return bool(parts) and parts[-1] in IO_FLOW3 or (len(parts) > 0 and parts[0] in IO_FLOW3)
    return len(parts) >= 3 and parts[:2] == ["scripts", "flow3"] and parts[2] in IO_FLOW3


h.test_result("scripts/flow3/deps.py exists", DEPS.is_file())

if DEPS.is_file():
    bad = sorted({n for n in imported(parse(DEPS)) if is_io(n)})
    h.test_result("deps.py imports no I/O modules", not bad, ", ".join(bad))

tower_hits = []
for path in sorted((ROOT / "scripts" / "tower").rglob("*.py")):
    for n in imported(parse(path)):
        parts = [p for p in n.split(".") if p]
        if parts and parts[-1] == "deps" and "flow3" in parts:
            tower_hits.append("%s: %s" % (path.name, n))
h.test_result("no scripts/tower module imports scripts.flow3.deps directly", not tower_hits, "; ".join(tower_hits))

h.summarize_and_exit()
