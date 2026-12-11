"""
The intended shape of a repo's checks, as pure rules.

Mid-flow (`check.fast`, run at implement, fix and ship) runs static checks only (lint, types); the
ticket's own tests run through `check.tests`; the whole suite (`check.full`) runs once, at the merge
gate. `runs_test_suite` tells `doctor` when a `check.fast` breaks that shape, and `static_command`
lets `init` propose a static-only `check.fast` when the repo has separate lint or typecheck targets.
"""
import re
import shlex
from typing import Iterable, List, Optional

# Programs that run a test suite whatever their arguments.
_TEST_PROGRAMS = frozenset({"pytest", "py.test", "tox", "nox", "jest", "vitest", "mocha", "ava"})
# Python modules that run a test suite under `python -m`.
_TEST_MODULES = frozenset({"pytest", "unittest", "tox", "nox"})
# Toolchains whose `test` subcommand runs the suite.
_TEST_SUBCOMMANDS = frozenset({"go", "cargo", "swift", "dotnet", "mix", "deno"})
# Task-runner targets that conventionally run tests.
_TEST_TARGETS = frozenset({"test", "check"})
# Wrappers that run the command after them: (program, verb or "" for none).
_WRAPPERS = (("uv", "run"), ("poetry", "run"), ("pipenv", "run"), ("hatch", "run"), ("pnpm", "exec"),
             ("npx", ""), ("bunx", ""), ("env", ""))
# A script that looks like a repo's own test runner.
_RUNNER_SCRIPT = re.compile(r"(?:^|/)tests?/run[_-]?all\.py$|(?:^|/)run[_-]?tests?\.(?:py|sh)$")
# Static-check target names, in the order they are proposed.
STATIC_TARGETS = ("lint", "typecheck")
_SPLIT = re.compile(r"&&|\|\||;")
_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _words(part: str) -> List[str]:
    try:
        words = shlex.split(part)
    except ValueError:
        words = part.split()
    while words and _ENV_ASSIGN.match(words[0]):
        words = words[1:]
    unwrapped = True
    while unwrapped and words:
        unwrapped = False
        for program, verb in _WRAPPERS:
            if words[0] == program and (not verb or words[1:2] == [verb]):
                words = words[2:] if verb else words[1:]
                while words and (words[0].startswith("-") or _ENV_ASSIGN.match(words[0])):
                    words = words[1:]
                unwrapped = True
                break
    return words


def _part_runs_tests(words: List[str]) -> bool:
    if not words:
        return False
    if any(_RUNNER_SCRIPT.search(w) for w in words):
        return True
    program = words[0].rsplit("/", 1)[-1]
    args = [w for w in words[1:] if not w.startswith("-")]
    if program in _TEST_PROGRAMS:
        return True
    if re.match(r"^python(?:\d+(?:\.\d+)?)?$", program):
        at = words.index("-m") if "-m" in words else -1
        return 0 <= at < len(words) - 1 and words[at + 1] in _TEST_MODULES
    if program in _TEST_SUBCOMMANDS:
        return args[:1] == ["test"]
    if program in ("npm", "yarn", "pnpm", "bun"):
        if args[:1] in (["test"], ["t"]):
            return True
        return args[:1] == ["run"] and len(args) > 1 and args[1] in _TEST_TARGETS
    if program in ("make", "just", "gmake"):
        return any(a in _TEST_TARGETS for a in args)
    return False


def runs_test_suite(command: str) -> bool:
    """
    True when `command` names a test runner, or a task-runner target that conventionally runs the
    tests (`make test`, `just check`, `npm run check`), in any of its `&&`, `||` or `;` parts.
    Unknown targets (`just check-minimum`) and static tools (`ruff`, `tsc`, `cargo clippy`) are
    False: the rule only reports what it is sure of.
    """
    return any(_part_runs_tests(_words(part)) for part in _SPLIT.split(command or ""))


def static_command(runner: str, targets: Iterable[str]) -> Optional[str]:
    """
    The static-only check for a repo whose `runner` (`just`, `npm run` or `make`) has the given
    targets: its `lint` and `typecheck` targets joined with `&&`, or None when it has neither.
    """
    present = set(targets)
    found = [runner + " " + name for name in STATIC_TARGETS if name in present]
    return " && ".join(found) if found else None


# Modes whose runs are short by nature: the ticket's own spec tests (`tests`, and doctor's `tests-2`, ...).
_SHORT_MODES = ("tests",)


def lane_for(mode: str, command: str) -> str:
    """
    The check-queue lane a flow3 run of `command` in `mode` waits in: "short" for the ticket's own spec-test
    runs and for a `fast` check that runs no test suite (lint, types; also the per-unit fast check), "main" for
    `full`, a `fast` check that runs a suite, and every other or unknown mode. Modes that are never queued
    (install, format) are the caller's concern. Pure.
    """
    if mode in _SHORT_MODES or any(mode.startswith(m + "-") for m in _SHORT_MODES):
        return "short"
    if mode == "fast" and not runs_test_suite(command):
        return "short"
    return "main"
