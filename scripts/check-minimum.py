#!/usr/bin/env python3
"""
Minimum check selector for this repo: lint + typecheck + tests for changed files.

Maps changed file paths to test files (matching tests/ names by module/path).
Falls back to the full test suite only when the base is unresolved or shared test support under tests/ changed.
Any other unmapped path is left to the merge gate.

Selection is deliberately narrow: what a change owns, not everything that mentions it. The merge gate runs the
full suite and is the authority, so a break this selection misses is found there.
- tests/test_*.py that exists selects itself.
- scripts/<name>.py selects tests/test_<name>.py and tests/test_<name>_*.py (hyphens read as underscores).
  scripts/<pkg>/<name>.py (including workflow) selects tests/test_<pkg>_<name>.py and test_<pkg>_<name>_*.py.
  A deeper module also matches without the middle directories (scripts/flow3/steps/plan.py: test_flow3_plan*.py).
  _EXTRA_OWNERS adds explicit prefixes for modules whose suites do not follow the name (merge_queue, check_queue,
  flow-bash-guard).
- A module that owns no suite selects at most REFERENCE_LIMIT of the suites that reference it (path, file name
  or import), preferring suites whose file name contains the module stem, then smallest file first, and prints
  how many it left to the merge gate. A scripts module deleted or renamed by this change (absent here but present
  at the check base) is searched the same way; a path that never existed is not.
- Markdown, docs/, prompts/, tower-web/, mypy.ini, ruff.toml and other non-Python files select the suites that
  name them (README.md and CLAUDE.md only count when a test builds the path from the repo's own copy or reads it
  by name at the root through read("CLAUDE.md") or read_file("CLAUDE.md"); commands/ and prompts/ docs also run
  the suites that glob those directories).
- A helper, runner or fixture under tests/ can affect any suite, so it runs the full suite. So does an
  unresolved base, where the changed set is unknown.
- Any other path that selects nothing is printed as left to the merge gate; it does not run the full suite.

Selected suites run through tests/run_all.py, so they run in parallel under the same temporary HOME and
check-queue isolation as the full suite (a suite run directly would write into the real ~/.claude).

Imports the same canonical_changed_files, resolve_check_base functions as validate().
Reads CHECK_BASE and CHECK_CHANGED_FILES (exported by validate) when set. CHECK_BASE must be a hex
SHA; any other value is ignored and the base is computed. CHECK_CHANGED_FILES is the file written by
the checks.py writer (_export_check_env); its format is documented at parse_check_changed_files there:
the first line is the base SHA ('' when unresolved), and the rest is the changed-file list,
NUL-separated. _parse_changed_files below mirrors that parser (this script is standalone).

Sandboxed invariant: the selection (build_plan, reached through --dry-run) reads nothing outside
the working tree except the base and the changed-file list it is given. It does not read HOME,
the user's config, or any other environment variable beyond CHECK_BASE and CHECK_CHANGED_FILES.
"""

import argparse
import json
import re
import sys
import os
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_DIR = REPO_ROOT / "tests"

# Import by the repo-rooted name (scripts.workflow.checks), the same module name every other caller uses,
# so there is one module object for checks.py rather than a second one named workflow.checks.
sys.path.insert(0, str(REPO_ROOT))

from scripts.workflow.checks import resolve_check_base, canonical_changed_files  # noqa: E402


_SHA_RE = re.compile(r"[0-9a-fA-F]{4,64}")


def _is_acceptable_base(base: str) -> bool:
    """A base is '' (unresolved) or a hex SHA. Anything else, such as a leading '-', never reaches git."""
    return base == "" or _SHA_RE.fullmatch(base) is not None


def _parse_changed_files(content: str) -> tuple:
    """
    Parse a CHECK_CHANGED_FILES file. Mirrors parse_check_changed_files in scripts/workflow/checks.py,
    the writer (_export_check_env). Format: the first line is the base SHA ('' when unresolved); the rest
    is the changed-file list, NUL-separated, with empty entries dropped. Raises ValueError with no newline.
    """
    head, sep, rest = content.partition("\n")
    if not sep:
        raise ValueError("CHECK_CHANGED_FILES has no base line")
    return head, [entry for entry in rest.split("\0") if entry]


def _read_exported_changed_files(path: Path) -> Optional[tuple]:
    """Return (base, files) from an exported CHECK_CHANGED_FILES file, or None if it is absent or unreadable."""
    if not path.exists():
        return None
    try:
        return _parse_changed_files(path.read_text())
    except (OSError, ValueError) as exc:
        print(f"[minimum] CHECK_CHANGED_FILES is unreadable ({exc}); computing the changed set", file=sys.stderr)
        return None


def get_check_base_and_files() -> tuple:
    """
    Get base and changed files from CHECK_CHANGED_FILES or CHECK_BASE env vars, or compute them.

    Returns (base_sha, changed_files_list). The base is a hex SHA or '' (unresolved). Handles malformed
    CHECK_BASE (non-hex) and missing/unreadable CHECK_CHANGED_FILES gracefully by computing both.
    """
    worktree = Path.cwd()

    # Check for override env vars
    check_files_env = os.environ.get("CHECK_CHANGED_FILES")

    if check_files_env:
        exported = _read_exported_changed_files(Path(check_files_env))
        if exported is not None:
            if _is_acceptable_base(exported[0]):
                return exported
            print(f"[minimum] CHECK_CHANGED_FILES base {exported[0]!r} is not a hex SHA; computing the changed set",
                  file=sys.stderr)

    # An exported CHECK_BASE takes precedence over the computed merge-base
    check_base = os.environ.get("CHECK_BASE")
    if check_base and not _is_acceptable_base(check_base):
        print(f"[minimum] CHECK_BASE {check_base!r} is not a hex SHA; ignoring it", file=sys.stderr)
        check_base = None
    base = check_base or resolve_check_base(worktree)
    computed = canonical_changed_files(worktree, base)
    if computed is None:
        # The changed set is unknown: an empty base makes build_plan fall back to the full suite.
        return "", []
    return base, computed


# Plain (unparenthesised) import: whitespace, or a backslash continuation, between tokens.
_PLAIN_SEP = r"[ \t]*(?:\\[ \t]*\r?\n[ \t]*)?"
# Plain import: optionally skip earlier items on the same logical line, then stop after a comma.
# '#' is excluded so a trailing comment cannot supply the name.
_PLAIN_BODY = r"(?:(?:[^\n#\\]|\\[ \t]*\r?\n)*?," + _PLAIN_SEP + r")?"
# Parenthesised import: whitespace or whole comment lines, so a ')' inside a comment is safe.
_PAREN_SEP = r"(?:\s|#[^\n]*\n)*"
# Parenthesised import: optionally skip earlier items (ignoring comments), then stop after a comma.
_PAREN_BODY = r"\(" + _PAREN_SEP + r"(?:(?:[^)#]|#[^\n]*\n)*?," + _PAREN_SEP + r")?"


def _reference_patterns(file_path: str) -> List["re.Pattern[str]"]:
    """Patterns that mean a test references the module at `file_path` (path or module-name mentions)."""
    path = Path(file_path)
    stem = path.stem
    patterns = [re.escape(file_path)]
    if file_path.startswith("scripts/workflow/"):
        name = re.escape(stem)
        patterns.append(rf"\bworkflow\.{name}\b")
        patterns.append(rf"\bfrom\s+(?:scripts\.)?workflow\s+import\s+[^\n]*\b{name}\b")
    else:
        patterns.append(rf"(?<![\w./-]){re.escape(path.name)}")
        if stem.isidentifier():
            patterns.append(rf"^\s*(?:from|import)\s+{re.escape(stem)}\b")

    # Dotted module and package references for scripts/<pkg>/.../<name>.py (and __init__.py packages)
    parts = Path(file_path).with_suffix("").parts
    if parts and parts[0] == "scripts" and len(parts) >= 2 and all(p.isidentifier() for p in parts):
        rel = list(parts[1:])
        mod = rel[:-1] if rel[-1] == "__init__" else rel
        if mod:
            esc = [re.escape(p) for p in mod]
            dotted = r"\.".join(esc)
            last = esc[-1]
            # Mention rule: a dotted path anywhere in the text. A single name needs the 'scripts.' prefix.
            if len(mod) >= 2:
                patterns.append(r"(?<![\w.])(?:scripts\.)?" + dotted + r"\b")
            else:
                patterns.append(r"(?<![\w.])scripts\." + dotted + r"\b")
            # Single-name import rule: 'from pkg.x import y', 'import pkg'
            if len(mod) == 1:
                patterns.append(r"^\s*(?:from|import)\s+" + dotted + r"\b")
            # Parent-import rule: 'from <parent> import ... <last>', including the parenthesised form.
            # <last> must start an import item (after 'import', '(' or ','), so an alias target after 'as' never counts.
            if len(mod) >= 2:
                parent_re = r"(?:scripts\.)?" + r"\.".join(esc[:-1])
            else:
                parent_re = r"scripts"
            patterns.append(
                r"^\s*from\s+" + parent_re + r"\s+import\s+(?:" + _PAREN_BODY + "|" + _PLAIN_SEP + _PLAIN_BODY
                + r")\b" + last + r"\b"
            )
    return [re.compile(p, re.MULTILINE) for p in patterns]


# Suites that read every command or prompt doc (by directory glob, so no test names a given doc), so any
# commands/*.md or prompts/*.md change runs them. Commands also run the two command-convention suites.
_GLOB_DOC_SUITES = ("test_implement_ledger.py", "test_flow_receipt_marker_contract.py", "test_flow_driver_loop.py")
_COMMAND_DOC_SUITES = ("test_command_doc_shell_conventions.py", "test_flow_ask_sites.py")


# Paths whose only consumers besides the tests that name them are gates that always run (lint, typecheck,
# web-check), so a path no test names selects nothing rather than falling back to the full suite.
_NAMED_ONLY_PREFIXES = ("docs/", "prompts/", "tower-web/")
_NAMED_ONLY_FILES = ("mypy.ini", "ruff.toml")


def _is_named_only(file_path: str) -> bool:
    return file_path.startswith(_NAMED_ONLY_PREFIXES) or file_path in _NAMED_ONLY_FILES


_GENERIC_DOC_NAMES = ("README.md", "CLAUDE.md")


def _naming_tests(file_path: str, test_texts: Dict[str, str], by_name: bool) -> Set[str]:
    """Tests that name file_path by full path, or (when by_name) by file name as a whole token."""
    if Path(file_path).name in _GENERIC_DOC_NAMES:
        # Fixtures write their own README.md and CLAUDE.md, so only a path built from the repo's copy counts.
        # A root-level file is also read by name through a helper: read("CLAUDE.md") or read_file("CLAUDE.md").
        parent = Path(file_path).parent.name
        name = re.escape(Path(file_path).name)
        lead = r"""['"]""" + re.escape(parent) + r"""['"]""" if parent else r"\b(?:REPO|ROOT)[A-Z_]*"
        built = re.compile(lead + r"""\s*/\s*['"]""" + name + r"""['"]""")
        helper = re.compile(r"""\bread(?:_file)?\(\s*['"]""" + name + r"""['"]""")
        return {n for n, text in test_texts.items()
                if built.search(text) or (parent and file_path in text) or (not parent and helper.search(text))}
    name_re = re.compile(r"(?<![\w/.-])" + re.escape(Path(file_path).name) + r"(?![\w-])")
    return {n for n, text in test_texts.items() if file_path in text or (by_name and name_re.search(text))}


def _is_doc(file_path: str) -> bool:
    """A Markdown file whose consumers are tests that name it and the suites that glob commands/ or prompts/."""
    parts = file_path.split("/")
    return file_path.endswith(".md") and (len(parts) == 1 or parts[0] in ("docs", "commands", "prompts"))


REFERENCE_LIMIT = 3


_EXTRA_OWNERS = {
    "scripts/workflow/merge_queue.py": ("test_merge_queue",),
    "scripts/workflow/check_queue.py": ("test_check_queue",),
    "scripts/flow-bash-guard.py": (
        "test_flow_guard", "test_flow_hook_guards", "test_flow_plan_guard_blackbox",
        "test_flow_plan_publish_deny", "test_flow_ship_merge_guard", "test_610_guard_shipit_lease_push",
    ),
}


def _owned_tests(file_path: str, names: List[str]) -> Set[str]:
    """
    Suites named after the module: test_[<pkg>_]<name>.py or test_[<pkg>_]<name>_*.py, plus
    explicit test suite names from _EXTRA_OWNERS (each matching <name>.py and <name>_*.py via regex).
    """
    parts = Path(file_path).with_suffix("").parts[1:]
    # Deeper modules also match without the middle directories: flow3/steps/plan.py owns test_flow3_plan*.py.
    prefixes = {"_".join(parts), "_".join(dict.fromkeys((parts[0], parts[-1])))}
    alternatives = "|".join(re.escape(p.replace("-", "_")) for p in sorted(prefixes))
    extras = [re.escape(p) for p in _EXTRA_OWNERS.get(file_path, ())]
    owned = re.compile("(?:test_(?:" + alternatives + r")|" + "|".join(extras or ["(?!)"]) + r")(_.*)?\.py")
    return {n for n in names if owned.fullmatch(n.replace("-", "_"))}


def _existed_at_base(file_path: str, check_base: Optional[str]) -> bool:
    """True when file_path exists at check_base. Git runs only for a hex SHA base, never for '' or '-...'."""
    if not check_base or not _is_acceptable_base(check_base):
        return False
    result = subprocess.run(["git", "cat-file", "-e", f"{check_base}:{file_path}"], cwd=str(REPO_ROOT),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return result.returncode == 0


def map_files_to_tests(files: list, check_base: Optional[str] = None) -> tuple:
    """
    Map changed file paths to test files. Return (suites, paths that selected nothing).

    A changed scripts/*.py file selects the suites it owns (_owned_tests, including _EXTRA_OWNERS). A module
    that owns none selects at most REFERENCE_LIMIT suites that reference it (by path, file name or import),
    and only when the file exists here or existed at check_base (a deleted or renamed module). A changed
    tests/test_*.py file selects itself. Markdown files select the tests that name them; root-level
    README.md/CLAUDE.md select only the tests that read the repo's copy. Paths that select nothing are returned
    in the second list. build_plan runs the full suite only for shared tests/ support or an unresolved base;
    other unmapped paths are left to the merge gate.
    """
    tests_dir = TESTS_DIR
    test_files: Set[str] = set()
    unmapped: List[str] = []
    test_texts: Dict[str, str] = {}
    for tf in sorted(tests_dir.glob("test_*.py")):
        try:
            test_texts[tf.name] = tf.read_text(errors="replace")
        except OSError:
            continue

    for file_path in files:
        if file_path.startswith("scripts/") and file_path.endswith(".py"):
            matching = _owned_tests(file_path, list(test_texts))
            # Only a file that exists here or existed at the base can be referenced; a fake path is not grepped.
            if not matching and ((REPO_ROOT / file_path).is_file() or _existed_at_base(file_path, check_base)):
                patterns = _reference_patterns(file_path)
                referencing = [n for n, text in test_texts.items() if any(p.search(text) for p in patterns)]
                stem = Path(file_path).stem.replace("-", "_")
                referencing.sort(key=lambda n: (stem not in n.replace("-", "_"), len(test_texts[n]), n))
                matching = set(referencing[:REFERENCE_LIMIT])
                if len(referencing) > REFERENCE_LIMIT:
                    print(f"[minimum] {file_path}: no suite of its own; {len(referencing) - REFERENCE_LIMIT} "
                          "referencing suites left to the merge gate", file=sys.stderr)
            if matching:
                test_files.update(matching)
            else:
                unmapped.append(file_path)
        elif _is_doc(file_path):
            # Tests that name the doc by full path or by file name as a whole token (a path built from parts is
            # not detected), plus the suites that glob the doc's directory.
            test_files.update(_naming_tests(file_path, test_texts, by_name=True))
            if file_path.startswith(("commands/", "prompts/")):
                test_files.update(n for n in _GLOB_DOC_SUITES if n in test_texts)
            if file_path.startswith("commands/"):
                test_files.update(n for n in _COMMAND_DOC_SUITES if n in test_texts)
        elif file_path.startswith("tests/"):
            test_name = Path(file_path).name
            is_top_level_test = (
                "/" not in file_path[len("tests/"):] and test_name.endswith(".py") and test_name.startswith("test_")
            )
            # A deleted or renamed test file no longer exists, so it cannot be selected; it is unmapped
            if is_top_level_test and (REPO_ROOT / file_path).is_file():
                test_files.add(test_name)
            else:
                # A helper, runner or fixture under tests/ can affect any suite
                unmapped.append(file_path)
        elif _is_named_only(file_path):
            test_files.update(_naming_tests(file_path, test_texts, by_name=True))
        elif not file_path.endswith(".py") and (REPO_ROOT / file_path).is_file():
            # A shell script or other tool file: the tests that name it by full path exercise it.
            named = _naming_tests(file_path, test_texts, by_name=False)
            if named:
                test_files.update(named)
            else:
                unmapped.append(file_path)
        else:
            unmapped.append(file_path)

    return sorted(test_files), unmapped


def _is_shared_test_support(file_path: str) -> bool:
    """A non-suite file under tests/ (helper, runner, fixture). A deleted or renamed suite is not one."""
    path = Path(file_path)
    return path.parts[0] == "tests" and not (len(path.parts) == 2 and path.name.startswith("test_")
                                             and path.suffix == ".py")


def build_plan(check_base: Optional[str], changed_files: List[str]) -> Dict[str, Any]:
    """
    Pure selection: which test modules to run, or the full suite and why. Runs nothing.

    An unresolved base (None or empty) means the changed set is unknown, so the full suite runs.
    A changed helper under tests/ also runs the full suite. Any other unmappable path does not.

    Return keys: check_base, changed_files, tests (suite file names to run), full_suite (bool),
    fallback_reason (None, or why the full suite runs), and left_to_merge_gate (changed files that
    selected no suite). left_to_merge_gate does NOT list referencing suites dropped by REFERENCE_LIMIT;
    those are reported only on stderr.
    """
    if not check_base:
        return {
            "check_base": check_base or "",
            "changed_files": list(changed_files),
            "tests": [],
            "full_suite": True,
            "fallback_reason": "base unresolved",
            "left_to_merge_gate": [],
        }
    tests, unmapped = map_files_to_tests(changed_files, check_base)
    shared = [f for f in unmapped if _is_shared_test_support(f)]
    if shared:
        return {
            "check_base": check_base,
            "changed_files": list(changed_files),
            "tests": [],
            "full_suite": True,
            "fallback_reason": f"shared test support changed: {shared}",
            "left_to_merge_gate": list(unmapped),
        }
    return {
        "check_base": check_base,
        "changed_files": list(changed_files),
        "tests": tests,
        "full_suite": False,
        "fallback_reason": None,
        "left_to_merge_gate": unmapped,
    }


def _run(argv: List[str]) -> Any:
    return subprocess.run(argv, cwd=str(REPO_ROOT))


def main(argv: Optional[List[str]] = None) -> int:
    """Run minimum check. With --dry-run, print the selection as JSON and run no gates."""
    parser = argparse.ArgumentParser(description="Minimum check selector")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the selected plan as JSON and exit without running any gate")
    args = parser.parse_args(argv)
    # Line-buffer so the [minimum] lines land in order with the gates' output, not after it in a log.
    try:
        getattr(sys.stdout, "reconfigure")(line_buffering=True)
    except (AttributeError, ValueError):
        pass

    check_base, changed_files = get_check_base_and_files()
    plan = build_plan(check_base, changed_files)

    if args.dry_run:
        print(json.dumps(plan, sort_keys=True))
        return 0

    # 1. Run lint
    print("[minimum] Running: just lint")
    result = _run(["just", "lint"])
    if result.returncode != 0:
        print("[minimum] lint failed")
        return 1

    # 2. Run typecheck
    print("[minimum] Running: just typecheck")
    result = _run(["just", "typecheck"])
    if result.returncode != 0:
        print("[minimum] typecheck failed")
        return 1

    # 3. Run the selected tests
    if plan["full_suite"]:
        print(f"[minimum] {plan['fallback_reason']}, falling back to full test suite")
        print("[minimum] Running: python3 tests/run_all.py")
        result = _run(["python3", "tests/run_all.py"])
        return result.returncode

    test_modules = plan["tests"]
    if plan["left_to_merge_gate"]:
        print(f"[minimum] No suite selected for {plan['left_to_merge_gate']}; the merge gate covers them")
    if not test_modules:
        # Two cases reach here: nothing changed, or changed files that select no test module
        if not plan["changed_files"]:
            print("[minimum] No changed files, skipping tests")
        else:
            print("[minimum] Changed files select no test modules, skipping tests")
        return 0

    print(f"[minimum] Running {len(test_modules)} test modules: {', '.join(test_modules)}")
    # Through run_all.py: parallel, each suite under its own temp HOME with the check queue off.
    print("[minimum] Running: python3 tests/run_all.py " + " ".join(test_modules))
    result = _run(["python3", "tests/run_all.py", *test_modules])
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
