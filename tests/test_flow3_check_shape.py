#!/usr/bin/env python3
"""The check-shape rules: which commands run a test suite, and the static-only check init proposes."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402
from scripts.flow3.check_shape import runs_test_suite, static_command  # noqa: E402

h = Harness("Flow v3 check shape")

RUNS_TEST_SUITE = [
    # test runners and targets that run tests
    ("pytest", True),
    ("pytest -q", True),
    ("python -m pytest", True),
    ("python3 -m pytest tests/", True),
    ("python3 -m unittest", True),
    ("python3 -m unittest discover -s tests", True),
    ("tox", True),
    ("nox", True),
    ("npm test", True),
    ("npm run test", True),
    ("yarn test", True),
    ("pnpm test", True),
    ("jest", True),
    ("vitest", True),
    ("npx vitest run", True),
    ("go test ./...", True),
    ("cargo test", True),
    ("swift test", True),
    ("make test", True),
    ("make check", True),
    ("just test", True),
    ("just check", True),
    ("npm run check", True),
    ("python3 tests/run_all.py", True),
    ("tests/run_all.py", True),
    ("uv run pytest", True),
    ("CI=1 npm test", True),
    # static checks
    ("ruff check .", False),
    ("eslint .", False),
    ("tsc --noEmit", False),
    ("mypy", False),
    ("just lint", False),
    ("just typecheck", False),
    ("npm run lint", False),
    ("cargo clippy", False),
    ("cargo check", False),
    ("go vet ./...", False),
    ("make lint", False),
    ("python3 -m mypy scripts", False),
    # unknown targets are not flagged
    ("just check-minimum", False),
    ("make check-fast", False),
    ("npm run test:lint-only-maybe", False),
    ("", False),
    # compound commands
    ("just lint && just typecheck", False),
    ("just lint && just test", True),
    ("ruff check . ; pytest -q", True),
    ("ruff check . || pytest", True),
    ("npm run lint && npm run typecheck", False),
    ("echo 'unbalanced", False),
]

for command, want in RUNS_TEST_SUITE:
    got = runs_test_suite(command)
    h.test_result("runs_test_suite(%r) is %s" % (command, want), got is want, "got %s" % got)

STATIC_COMMAND = [
    ("just", ["check", "lint", "typecheck"], "just lint && just typecheck"),
    ("just", ["typecheck", "lint"], "just lint && just typecheck"),
    ("just", ["check", "lint"], "just lint"),
    ("just", ["check", "typecheck"], "just typecheck"),
    ("just", ["check"], None),
    ("npm run", ["test", "lint", "typecheck"], "npm run lint && npm run typecheck"),
    ("npm run", ["test"], None),
    ("make", ["test", "lint"], "make lint"),
    ("make", [], None),
]

for runner, targets, want_cmd in STATIC_COMMAND:
    got_cmd = static_command(runner, targets)
    h.test_result("static_command(%r, %r) is %r" % (runner, targets, want_cmd), got_cmd == want_cmd,
                  "got %r" % got_cmd)

h.summarize_and_exit()
