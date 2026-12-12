"""
Where a new test file belongs: the owner suite family from `scripts/check-minimum.py`, and the misplaced-file rule.

A new suite file is misplaced when
- its name says which pass, issue or ticket wrote it (`_spec`, `_spec_blind`, `_review_fixes`, `_followups`,
  `_round2`, `test_<digits>_...`): tests belong to the behaviour they test, not to the work that wrote them; or
- it is `test_<owner>_<topic>.py` while the owner suite `test_<owner>.py` is still small (under 1,500 lines and
  under 60 s in the shared timings file): the tests go into the owner suite until it is too big.

The owner family is the one check-minimum uses to pick which suites a changed module runs (`_owned_tests`); it is
loaded from that file, not copied.
"""
import importlib.util
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Callable, Dict, List, Optional, Sequence, Set

from scripts.testctl.inventory import Source

PASS_NAME = re.compile(
    r"_(spec|spec_blind|spec_\d+|review_fixes|review_fix|followups?|hardening|blackbox|extra|regressions?|fixes"
    r"|round\d+|phase_?\d+|more|v\d+|\d{3,4})$|^test_\d{3,4}_")
OWNER_MAX_LINES = 1500
OWNER_MAX_SECONDS = 60.0
TIMINGS_FILE_NAME = "claude-helpers-test-timings.json"

_CHECK_MINIMUM: Optional[ModuleType] = None


def _check_minimum() -> ModuleType:
    """scripts/check-minimum.py, loaded once by path (its name has a hyphen, so it cannot be imported)."""
    global _CHECK_MINIMUM
    if _CHECK_MINIMUM is None:
        path = Path(__file__).resolve().parent.parent / "check-minimum.py"
        spec = importlib.util.spec_from_file_location("testctl_check_minimum", path)
        if spec is None or spec.loader is None:
            raise RuntimeError("cannot load %s" % path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _CHECK_MINIMUM = mod
    return _CHECK_MINIMUM


def owned_tests() -> Callable[[str, List[str]], Set[str]]:
    """check-minimum's `_owned_tests(module path, suite names) -> owned names`."""
    fn = getattr(_check_minimum(), "_owned_tests")
    return fn  # type: ignore[no-any-return]


def load_timings(repo: Path, path: Optional[Path] = None) -> Dict[str, float]:
    """Suite name -> seconds from the shared timings file (the run_all one). {} when absent or unreadable."""
    if path is None:
        try:
            out = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=str(repo),
                                 capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return {}
        if out.returncode != 0:
            return {}
        path = Path(out.stdout.strip()) / TIMINGS_FILE_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}


@dataclass
class Misplaced:
    path: str
    why: str


def _owners_for(name: str, modules: Sequence[str], suite_names: Sequence[str]) -> List[str]:
    """Existing suites in the same owner family as `name`, the family's base suite first."""
    owned = owned_tests()
    found: Set[str] = set()
    for module in modules:
        hit = owned(module, [name] + list(suite_names))
        if name in hit:
            found.update(n for n in hit if n != name)
    # the family's base suite is the shortest name; a longer one is another topic file
    return sorted(found, key=lambda n: (len(n), n))


def misplaced_files(new_files: Sequence[str], head: Source, timings: Dict[str, float],
                    max_lines: int = OWNER_MAX_LINES, max_seconds: float = OWNER_MAX_SECONDS) -> List[Misplaced]:
    """The new suite files (paths under tests/) that should not exist as separate files."""
    out: List[Misplaced] = []
    if not new_files:
        return out
    modules = [p for p in head.files("scripts/") if p.endswith(".py")]
    suites = [Path(p).name for p in head.files("tests/") if Path(p).name.startswith("test_") and p.endswith(".py")]
    new_names = {Path(p).name for p in new_files}
    for path in new_files:
        name = Path(path).name
        stem = Path(path).stem
        if PASS_NAME.search(stem):
            out.append(Misplaced(path, "named after the pass or ticket that wrote it"))
            continue
        existing = [s for s in suites if s not in new_names]
        # only a topic file of an existing suite counts: test_<owner>_<topic>.py beside test_<owner>.py
        owners = [o for o in _owners_for(name, modules, existing) if stem.startswith(Path(o).stem + "_")]
        if not owners:
            continue
        owner = owners[0]
        text = head.read("tests/" + owner) or ""
        lines = text.count("\n")
        seconds = timings.get(owner, 0.0)
        if lines < max_lines and seconds < max_seconds:
            out.append(Misplaced(path, "owner %s is %d lines, %.0f s: add the tests there" % (owner, lines, seconds)))
    return out


def home_suite(path: str, suites: Sequence[str]) -> Optional[str]:
    """The suite a pass- or issue-named file belongs in: the same name with the pass suffix (`_spec`, `_round2`,
    ...) or issue prefix (`test_1234_`) taken off, in the same directory, when that suite is in `suites`."""
    p = Path(path)
    stem = p.stem
    home = re.sub(r"^test_\d{3,4}_", "test_", stem)
    while True:
        m = PASS_NAME.search(home)
        if m is None or m.start() == 0 or not m.group(0).startswith("_"):
            break
        home = home[:m.start()]
    if home == stem or home in ("", "test"):
        return None
    cand = str(p.with_name(home + p.suffix))
    return cand if cand in suites else None
