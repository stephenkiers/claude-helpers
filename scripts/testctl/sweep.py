"""
`python3 -m scripts.testctl sweep`: one test-cleanup command for any repo, at a chosen depth (#1099).

Levels:
- `scan`: inventory and signals per repo (units, test:code lines, large units, exact duplicates, same-shape groups,
  pass- or issue-named files, doc-only checks, CPU per suite, an estimated saving). Reads only; writes nothing.
- `mechanical`: in a new worktree on `chore/test-tidy-<date>` from the default branch, three batches, one commit
  each with a `Testctl-Sweep: <id> batch <n>` trailer:
  1. delete exact duplicate units in one file, keeping the first as the named survivor;
  2. move pass- or issue-named suite files (`test_x_spec.py`) into their home suite (`test_x.py`);
  3. fold groups of 3+ same-shape units into one table-driven test, only when the break-it check passes.
  Then one full check through the repo's check queue at low priority. When it is red, the touched suites run at
  each batch commit and the first batch that turned one red is reverted, then the check runs again.
- `full`: not built yet (judgment deletes and merges; a follow-up ticket).

Python suites only (`tests/**/test_*.py`). A vitest repo is reported by `scan` with file and line counts; the
vitest adapter is a follow-up.

Break-it check (folds): for every unit folded away, a break must exist (a code mutant from mutation.py, in a module
the suite imports) that makes the old unit fail, and the folded test must fail on that same break. A unit no break
can fail is reported and its group is not folded.

The sweep never pushes, opens a PR or merges: every command it runs goes through `run()`, and the tests assert no
`push` appears. It ends by printing the branch, the before/after report and the commands a human runs to push.

State: `$TESTCTL_SWEEP_HOME` (default `~/.claude/testctl/sweeps`)/<id>/state.json with a lock file. A killed run
resumes at the batch it was in; when the worktree HEAD is not the last commit the sweep recorded, it stops for a
human. A second run on a finished sweep re-plans on the same worktree, so a clean tree is a no-op.
"""
import ast
import copy
import datetime as _dt
import fcntl
import json
import os
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

from scripts.testctl import guard, mutation, owners, signals
from scripts.testctl.inventory import FileInfo, GitSource, Unit, has_checks, is_test_file, parse_file, units_of

SCHEMA = 1
LEVELS = ("scan", "mechanical", "full")
BRANCH_PREFIX = "chore/test-tidy-"
TRAILER = "Testctl-Sweep"
BATCH_KINDS = ("dups", "moves", "folds")
VITEST_FILE = re.compile(r"\.(test|spec)\.[cm]?[jt]sx?$")
PY_TEST_NAME = re.compile(r"(^|/)(test_[^/]*|[^/]*_test)\.py$")
MAX_BREAKS = 24
UNIT_TIMEOUT = 60.0
SUITE_TIMEOUT = 600.0
DEFAULT_CHECK_TIMEOUT = 900


class SweepError(RuntimeError):
    """The sweep cannot go on for this repo; the message says why."""


class StopForHuman(SweepError):
    """The sweep found state only a human should resolve (the worktree HEAD moved)."""


# -- running commands ------------------------------------------------------------------------------------------

def _default_run(argv: Sequence[str], cwd: Path, env: Optional[Mapping[str, str]] = None,
                 timeout: float = 300.0) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(list(argv), cwd=str(cwd), capture_output=True, text=True,
                          env=dict(env) if env is not None else None, timeout=timeout)


# Every command the sweep runs goes through RUN (tests wrap it to record argv and assert no push).
RUN: Callable[..., "subprocess.CompletedProcess[str]"] = _default_run


def run(argv: Sequence[str], cwd: Path, env: Optional[Mapping[str, str]] = None,
        timeout: float = 300.0) -> "subprocess.CompletedProcess[str]":
    if argv and Path(argv[0]).name == "git" and "push" in argv:
        raise SweepError("refusing to run git push: the sweep never pushes")
    return RUN(argv, cwd, env, timeout)


def git(cwd: Path, *args: str, check: bool = True) -> str:
    try:
        res = run(["git", *args], cwd)
    except (OSError, subprocess.SubprocessError) as exc:
        raise SweepError("git %s: %s" % (" ".join(args[:2]), exc))
    if check and res.returncode != 0:
        raise SweepError("git %s: %s" % (" ".join(args[:3]), (res.stderr.strip() or "failed").splitlines()[-1]))
    return res.stdout.rstrip("\n")


# -- discovery -------------------------------------------------------------------------------------------------

@dataclass
class Repo:
    name: str
    path: Path  # the default worktree
    branch: str
    lang: str = "none"  # python | vitest | none
    status: str = "ready"  # ready | skipped
    reason: str = ""
    check: Optional[str] = None
    check_timeout: int = DEFAULT_CHECK_TIMEOUT
    tracked: List[str] = field(default_factory=list)


def repos_root() -> Path:
    env = os.environ.get("CLAUDE_REPOS_ROOT", "").strip()
    return Path(env).expanduser() if env else Path.home() / "Repositories"


def _default_branch_of(wt: Path) -> Optional[str]:
    res = run(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], wt)
    if res.returncode == 0 and res.stdout.strip():
        return res.stdout.strip().split("/", 1)[-1]
    return None


def _default_worktree(wts: Path) -> Optional[Tuple[Path, str]]:
    """The `<repo>/worktrees/<default branch>` checkout, or None."""
    try:
        dirs = sorted(d for d in wts.iterdir() if d.is_dir() and (d / ".git").exists())
    except OSError:
        return None
    for d in dirs:
        branch = _default_branch_of(d)
        if branch and (wts / branch).is_dir() and (wts / branch / ".git").exists():
            return wts / branch, branch
        break
    for name in ("main", "master"):
        if (wts / name / ".git").exists():
            return wts / name, name
    return None


def discover(root: Path) -> List[Repo]:
    """Repos under `root` in the `<repo>/worktrees/<default branch>` layout, classified."""
    out: List[Repo] = []
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return out
    for d in entries:
        wts = d / "worktrees"
        try:
            if not wts.is_dir():
                continue
        except OSError:
            continue
        found = _default_worktree(wts)
        if found is None:
            out.append(Repo(d.name, wts, "?", status="skipped", reason="no default-branch worktree"))
            continue
        out.append(classify_repo(Repo(d.name, found[0], found[1])))
    return out


def resolve_repo(path: Path) -> Repo:
    """The repo holding `path`: its default worktree when one is checked out, else the checkout itself."""
    top = Path(git(path, "rev-parse", "--show-toplevel"))
    branch = _default_branch_of(top) or "main"
    default = top
    listing = git(top, "worktree", "list", "--porcelain")
    current: Optional[Path] = None
    for line in listing.splitlines():
        if line.startswith("worktree "):
            current = Path(line[len("worktree "):])
        elif line == "branch refs/heads/%s" % branch and current is not None:
            default = current
            break
    name = default.parent.parent.name if default.parent.name == "worktrees" else default.name
    return classify_repo(Repo(name, default, branch))


def classify_repo(repo: Repo) -> Repo:
    """Fill lang, tracked files, the check command, and skip with a reason when the repo is not sweepable."""
    try:
        repo.tracked = [p for p in git(repo.path, "ls-files").splitlines() if p]
    except SweepError as exc:
        return _skip(repo, "not a git checkout (%s)" % exc)
    py = [p for p in repo.tracked if is_test_file(p)]
    js = [p for p in repo.tracked if VITEST_FILE.search(p)]
    repo.lang = "python" if py else "vitest" if js else "none"
    if repo.lang == "none":
        if any(PY_TEST_NAME.search(p) for p in repo.tracked):
            repo.lang = "python"
            return _skip(repo, "python tests outside a top-level tests/ (that layout is not supported yet)")
        return _skip(repo, "no tests")
    dirty = run(["git", "--no-optional-locks", "status", "--porcelain", "--untracked-files=no"], repo.path)
    if dirty.returncode != 0 or dirty.stdout.strip():
        return _skip(repo, "dirty default worktree")
    from scripts.workflow import checks
    try:
        res = checks.resolve_check_detail(repo.path, repo.path)
    except Exception as exc:  # resolution reads config files; any fault means "no check"
        return _skip(repo, "no resolvable check command (%s)" % exc)
    if not res.command:
        first = (res.failure_reason or "none").strip().splitlines()[0]
        return _skip(repo, "no resolvable check command (%s)" % first.rstrip("."))
    repo.check = res.command
    try:
        kind: Any = "project.yaml" if res.source == "project.yaml" else "repo-cache"
        repo.check_timeout, _src = checks.resolve_check_timeout(repo.path, repo.path, res.source_file, kind,
                                                                 res.source_scope)
    except Exception:
        repo.check_timeout = DEFAULT_CHECK_TIMEOUT
    return repo


def _skip(repo: Repo, reason: str) -> Repo:
    repo.status = "skipped"
    repo.reason = reason
    return repo


# -- scan ------------------------------------------------------------------------------------------------------

def _line_count(path: Path) -> int:
    try:
        with open(path, "rb") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0


def _function(unit: Unit) -> Optional[ast.AST]:
    if unit.name == "main" or len(unit.nodes) != 1:
        return None
    node = unit.nodes[0]
    return node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else None


def dup_groups(units: Sequence[Unit]) -> List[List[Unit]]:
    """Groups of 2+ function units whose bodies match once name, docstring and line info are left out."""
    groups: Dict[str, List[Unit]] = {}
    for u in units:
        fn = _function(u)
        if fn is not None:
            groups.setdefault(signals.normalized_body(fn), []).append(u)
    return [g for g in groups.values() if len(g) > 1]


def same_shape_groups(units: Sequence[Unit], min_size: int = 3) -> List[List[Unit]]:
    """Groups of `min_size`+ function units in one file whose ASTs match once literals are placeholders, and
    which are not all one exact duplicate."""
    groups: Dict[Tuple[str, str], List[Unit]] = {}
    for u in units:
        fn = _function(u)
        if fn is not None:
            groups.setdefault((u.path, signals.shape_key(fn)), []).append(u)
    out = []
    for g in groups.values():
        bodies = {signals.normalized_body(_function(u)) for u in g}  # type: ignore[arg-type]
        if len(g) >= min_size and len(bodies) > 1:
            out.append(g)
    return out


def scan_repo(repo: Repo) -> Dict[str, Any]:
    """One row of the scan table. Reads the default worktree's HEAD and tracked files only."""
    row: Dict[str, Any] = {"repo": repo.name, "path": str(repo.path), "lang": repo.lang, "status": repo.status,
                           "reason": repo.reason}
    if repo.status != "ready":
        return row
    tracked = repo.tracked
    if repo.lang == "vitest":
        tests = [p for p in tracked if VITEST_FILE.search(p)]
        code = [p for p in tracked if Path(p).suffix in guard.CODE_SUFFIXES and p not in set(tests)]
        row.update(_line_stats(repo.path, tests, code))
        row["note"] = "vitest adapter not yet: counts only"
        return row
    tests = [p for p in tracked if is_test_file(p)]
    test_set = set(tests)
    code = [p for p in tracked if Path(p).suffix in guard.CODE_SUFFIXES and p not in test_set
            and not p.startswith("tests/")]
    row.update(_line_stats(repo.path, tests, code))
    with GitSource(repo.path, "HEAD") as src:
        parsed: Dict[str, FileInfo] = {}
        units: List[Unit] = []
        for p in tests:
            text = src.read(p)
            info = parse_file(p, text) if text is not None else None
            if info is not None:
                parsed[p] = info
                units.extend(units_of(info))
        classified = guard.classify(src, units, (), parsed)
    dups = dup_groups(units)
    shapes = same_shape_groups(units)
    misplaced = [p for p in tests if owners.PASS_NAME.search(Path(p).stem)]
    timings = owners.load_timings(repo.path)
    cpu = {Path(p).name: timings[Path(p).name] for p in tests if Path(p).name in timings}
    dup_lines = sum(u.lines for g in dups for u in g[1:])
    shape_lines = sum(sum(u.lines for u in g) - max(u.lines for u in g) for g in shapes)
    row.update({
        "units": len(units),
        "large": sum(1 for c in classified if c["size"] == "large"),
        "doc_only": sum(c["doc_only"] for c in classified),
        "dup_units": sum(len(g) - 1 for g in dups),
        "dup_same_file": sum(len(g) - 1 for g in dups if len({u.path for u in g}) == 1),
        "shape_groups": len(shapes),
        "misplaced": len(misplaced),
        "misplaced_files": misplaced,
        "cpu_total": round(sum(cpu.values()), 1),
        "cpu_top": sorted(cpu.items(), key=lambda kv: -kv[1])[:3],
        "est_lines_saved": dup_lines + shape_lines,
    })
    return row


def _line_stats(root: Path, tests: Sequence[str], code: Sequence[str]) -> Dict[str, Any]:
    t = sum(_line_count(root / p) for p in tests)
    c = sum(_line_count(root / p) for p in code)
    return {"test_files": len(tests), "test_lines": t, "code_lines": c,
            "ratio": round(t / c, 2) if c else None}


SCAN_COLUMNS = (("repo", "repo"), ("lang", "lang"), ("files", "test_files"), ("units", "units"),
                ("test lines", "test_lines"), ("code lines", "code_lines"), ("test:code", "ratio"),
                ("large", "large"), ("dups", "dup_units"), ("shapes", "shape_groups"), ("misplaced", "misplaced"),
                ("doc-only", "doc_only"), ("cpu s", "cpu_total"), ("est. lines saved", "est_lines_saved"))


def render_scan(rows: Sequence[Mapping[str, Any]]) -> List[str]:
    """A plain-text table, one line per repo; skipped repos show their reason."""
    head = [c[0] for c in SCAN_COLUMNS]
    body: List[List[str]] = []
    notes: List[str] = []
    for r in rows:
        if r.get("status") != "ready":
            body.append([str(r.get("repo", "?")), str(r.get("lang", ""))] + ["-"] * (len(head) - 2))
            notes.append("%s: skipped, %s" % (r.get("repo"), r.get("reason")))
            continue
        body.append(["-" if r.get(k) is None else str(r.get(k)) for _h, k in SCAN_COLUMNS])
        if r.get("note"):
            notes.append("%s: %s" % (r.get("repo"), r["note"]))
    widths = [max(len(x) for x in col) for col in zip(head, *body)] if body else [len(x) for x in head]
    lines = ["  ".join(x.ljust(w) for x, w in zip(head, widths)).rstrip()]
    lines += ["  ".join(x.ljust(w) for x, w in zip(row, widths)).rstrip() for row in body]
    return lines + notes


# -- text edits ------------------------------------------------------------------------------------------------

def _is_main_guard(node: ast.stmt) -> bool:
    return isinstance(node, ast.If) and "__main__" in ast.unparse(node.test)


def plain_style(info: FileInfo) -> bool:
    """A pytest-style file: no `__main__` block, no main(), and no checks in module-level code."""
    if any(_is_main_guard(n) for n in info.tree.body):
        return False
    if any(name in info.funcs for name in ("main", "_main")):
        return False
    return not any(has_checks(n) for n in info.entry)


def _span_of(node: ast.AST) -> Tuple[int, int]:
    start = min([d.lineno for d in getattr(node, "decorator_list", [])] + [node.lineno])  # type: ignore[attr-defined]
    return start, node.end_lineno or start  # type: ignore[attr-defined]


_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _bare_calls(info: FileInfo, name: str) -> Optional[List[Tuple[int, int]]]:
    """Line spans of `name()` expression statements, when those (and the def) are the only references to `name`;
    None when it is referenced any other way."""
    spans: List[Tuple[int, int]] = []
    call_nodes: Set[int] = set()
    for node in ast.walk(info.tree):
        body = getattr(node, "body", None)
        for stmt in body if isinstance(body, list) else []:
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) \
                    and isinstance(stmt.value.func, ast.Name) and stmt.value.func.id == name \
                    and not stmt.value.args and not stmt.value.keywords:
                spans.append((stmt.lineno, stmt.end_lineno or stmt.lineno))
                call_nodes.add(id(stmt.value.func))
    for node in ast.walk(info.tree):
        if isinstance(node, ast.Name) and node.id == name and id(node) not in call_nodes:
            return None
        if isinstance(node, ast.Attribute) and node.attr == name:
            return None
    # a string reference (a registry of names, getattr) also counts
    text_refs = sum(1 for m in _WORD.finditer(info.text) if m.group(0) == name)
    if text_refs != 1 + len(spans):
        return None
    return spans


def _drop_lines(text: str, spans: Sequence[Tuple[int, int]]) -> str:
    """Remove the 1-based inclusive line spans, then collapse runs of 3+ blank lines to 2."""
    lines = text.splitlines(keepends=True)
    drop: Set[int] = set()
    for a, b in spans:
        drop.update(range(a - 1, b))
    kept = [ln for i, ln in enumerate(lines) if i not in drop]
    return _collapse_blank("".join(kept))


def _collapse_blank(text: str) -> str:
    out: List[str] = []
    blank = 0
    for ln in text.splitlines(keepends=True):
        if ln.strip():
            blank = 0
        else:
            blank += 1
            if blank > 2:
                continue
        out.append(ln)
    result = "".join(out)
    # an indented block that lost every statement would not parse; callers check
    return result.rstrip("\n") + "\n" if result.strip() else ""


def _top_funcs(info: FileInfo) -> Dict[str, ast.AST]:
    return {n.name: n for n in info.tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _defined_twice(info: FileInfo) -> Set[str]:
    seen: Set[str] = set()
    twice: Set[str] = set()
    for n in info.tree.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            (twice if n.name in seen else seen).add(n.name)
    return twice


def _referenced_elsewhere(name: str, path: str, others: Mapping[str, str]) -> bool:
    stem = Path(path).stem
    return any(stem in t and re.search(r"\b%s\b" % re.escape(name), t) for p, t in others.items() if p != path)


@dataclass
class Action:
    kind: str  # delete | move | fold
    path: str
    detail: Dict[str, Any]


def plan_dups(path: str, text: str, others: Mapping[str, str], limit: int) -> Tuple[str, List[Action], List[str]]:
    """Delete exact duplicate top-level units in one file, keeping the first of each group as its survivor.
    Returns (new text, actions, skipped notes)."""
    info = parse_file(path, text)
    if info is None:
        return text, [], []
    top = _top_funcs(info)
    twice = _defined_twice(info)
    units = [u for u in units_of(info) if u.cls is None and u.name in top and u.name not in twice]
    spans: List[Tuple[int, int]] = []
    actions: List[Action] = []
    skipped: List[str] = []
    for group in sorted(dup_groups(units), key=lambda g: min(u.nodes[0].lineno for u in g)):  # type: ignore
        group.sort(key=lambda u: u.nodes[0].lineno)  # type: ignore[attr-defined]
        survivor = group[0]
        for u in group[1:]:
            if len(actions) >= limit:
                break
            calls = _bare_calls(info, u.name)
            if calls is None:
                skipped.append("%s: referenced other than by a bare call; kept" % u.id)
                continue
            if _referenced_elsewhere(u.name, path, others):
                skipped.append("%s: another suite refers to it; kept" % u.id)
                continue
            spans.append(_span_of(u.nodes[0]))
            spans.extend(calls)
            actions.append(Action("delete", path, {"id": u.id, "survivor": survivor.id, "lines": u.lines}))
    if not actions:
        return text, [], skipped
    new = _drop_lines(text, spans)
    if parse_file(path, new) is None:
        return text, [], skipped + ["%s: deleting the duplicates would not parse; kept" % path]
    return new, actions, skipped


_MOVABLE = (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _is_docstring(stmt: ast.stmt) -> bool:
    return isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)


def plan_move(src_path: str, src_text: str, owner_path: str, owner_text: str) -> Tuple[Optional[str], str]:
    """The owner's text with the source suite's tests appended, or (None, why not)."""
    src = parse_file(src_path, src_text)
    own = parse_file(owner_path, owner_text)
    if src is None or own is None:
        return None, "does not parse"
    if not plain_style(src) or not plain_style(own):
        return None, "script-style suite (a main block or module-level checks): move it by hand"
    body = list(src.tree.body)
    if body and _is_docstring(body[0]):
        body = body[1:]
    if any(not isinstance(s, _MOVABLE) for s in body):
        return None, "module-level statements other than imports and definitions: move it by hand"
    own_names = {n.name for n in own.tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef,
                                                                   ast.ClassDef))}
    own_imports = {ast.unparse(n) for n in own.tree.body if isinstance(n, (ast.Import, ast.ImportFrom))}
    own_bound = set(own_names)
    for n in own.tree.body:
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            own_bound.update((a.asname or a.name).split(".")[0] for a in n.names)
        elif isinstance(n, ast.Assign):
            own_bound.update(t.id for t in n.targets if isinstance(t, ast.Name))
    new_imports: List[str] = []
    defs: List[str] = []
    lines = src_text.splitlines()
    for s in body:
        if isinstance(s, (ast.Import, ast.ImportFrom)):
            if isinstance(s, ast.ImportFrom) and s.module == "__future__" and ast.unparse(s) not in own_imports:
                return None, "needs a __future__ import the owner lacks"
            if ast.unparse(s) in own_imports:
                continue
            for a in s.names:
                bound = (a.asname or a.name).split(".")[0]
                if bound in own_names:
                    return None, "import %s clashes with a definition in the owner" % bound
            new_imports.append(ast.unparse(s))
        else:
            name = s.name  # type: ignore[attr-defined]
            if name in own_bound:
                return None, "%s is already defined in the owner" % name
            first, last = _span_of(s)
            defs.append("\n".join(lines[first - 1:last]))
    out_lines = owner_text.rstrip("\n").splitlines()
    if new_imports:
        last_import = max((n.end_lineno or n.lineno for n in own.tree.body
                           if isinstance(n, (ast.Import, ast.ImportFrom))), default=0)
        if last_import == 0 and own.tree.body and _is_docstring(own.tree.body[0]):
            last_import = own.tree.body[0].end_lineno or 1
        out_lines[last_import:last_import] = new_imports
    text = "\n".join(out_lines).rstrip("\n") + "\n\n\n" + "\n\n\n".join(defs) + "\n"
    if parse_file(owner_path, text) is None:
        return None, "the merged owner would not parse"
    return text, ""


@dataclass
class Fold:
    path: str
    name: str
    ids: List[str]
    text: str  # the whole new file
    old_names: List[str]


def _constants(fn: ast.AST) -> List[ast.Constant]:
    return [n for n in ast.walk(fn) if isinstance(n, ast.Constant)]


def _in_fstring(fn: ast.AST) -> Set[int]:
    ids: Set[int] = set()
    for n in ast.walk(fn):
        if isinstance(n, ast.JoinedStr):
            ids.update(id(c) for c in ast.walk(n) if isinstance(c, ast.Constant))
    return ids


class _Params(ast.NodeTransformer):
    """Replace the chosen literal nodes (by identity) with parameter names."""

    def __init__(self, swap: Mapping[int, str]) -> None:
        self.swap = swap

    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        name = self.swap.get(id(node))
        return ast.copy_location(ast.Name(id=name, ctx=ast.Load()), node) if name else node


_NO_FOLD = (ast.Return, ast.Yield, ast.YieldFrom, ast.Global, ast.Nonlocal, ast.Await)


def _fold_name(names: Sequence[str], taken: Set[str]) -> str:
    prefix = os.path.commonprefix(list(names))
    prefix = prefix[:prefix.rfind("_")] if "_" in prefix and not prefix.endswith("_") else prefix.rstrip("_")
    cand = prefix if prefix not in ("", "test") else names[0] + "_table"
    if cand in taken:
        cand = names[0] + "_table"
    n = 2
    base = cand
    while cand in taken:
        cand = "%s_%d" % (base, n)
        n += 1
    return cand


def plan_fold(info: FileInfo, group: Sequence[Unit]) -> Tuple[Optional[Fold], str]:
    """One table-driven test that runs each unit's body with its literals, or (None, why not)."""
    if not plain_style(info):
        return None, "script-style suite"
    fns = []
    top = _top_funcs(info)
    for u in sorted(group, key=lambda x: x.nodes[0].lineno):  # type: ignore[attr-defined]
        fn = _function(u)
        if not isinstance(fn, ast.FunctionDef) or u.cls is not None or top.get(u.name) is not fn:
            return None, "%s is not a plain top-level function" % u.id
        if fn.decorator_list or fn.args.args or fn.args.posonlyargs or fn.args.kwonlyargs or fn.args.vararg \
                or fn.args.kwarg:
            return None, "%s takes arguments or decorators (fixtures, parametrize)" % u.id
        if any(isinstance(n, _NO_FOLD) for n in ast.walk(fn)):
            return None, "%s returns, yields or binds globals" % u.id
        if _bare_calls(info, u.name) != []:
            return None, "%s is referenced elsewhere in the file" % u.id
        fns.append((u, fn))
    stripped = [signals._stripped(fn) for _u, fn in fns]
    consts = [_constants(s) for s in stripped]
    if len({len(c) for c in consts}) != 1:
        return None, "literal positions differ"
    differing = [i for i in range(len(consts[0])) if len({repr(c[i].value) for c in consts}) > 1]
    if not differing:
        return None, "no literal differs (an exact duplicate)"
    fstr = _in_fstring(stripped[0])
    if any(id(consts[0][i]) in fstr for i in differing):
        return None, "a differing literal sits inside an f-string"
    words = set(_WORD.findall(ast.unparse(stripped[0])))
    params = ["_p%d" % k for k in range(len(differing))]
    if words & (set(params) | {"_case", "_failed", "_exc"}):
        return None, "the body already uses a name the table needs"
    body_fn = copy.deepcopy(stripped[0])
    body_consts = _constants(body_fn)
    swap = {id(body_consts[i]): params[k] for k, i in enumerate(differing)}
    body_fn = ast.fix_missing_locations(_Params(swap).visit(body_fn))
    body_src = "\n".join(ast.unparse(s) for s in body_fn.body)  # type: ignore[attr-defined]
    names = [u.name for u, _fn in fns]
    taken = set(info.funcs) | {n.name for n in info.tree.body if isinstance(n, ast.ClassDef)} | set(_WORD.findall(
        info.text))
    new_name = _fold_name(names, taken)
    table = "_%s_CASES" % new_name.upper()
    rows = []
    for (u, _fn), c in zip(fns, consts):
        vals = [ast.unparse(ast.Constant(c[i].value)) for i in differing]
        rows.append("    (%s),\n" % ", ".join([repr(u.name)] + vals))
    indent_body = "\n".join(("            " + ln) if ln.strip() else "" for ln in body_src.splitlines())
    gen = (
        "%s = [\n%s]\n\n\n"
        "def %s():\n"
        "    \"\"\"%d cases folded by testctl sweep from %s.\"\"\"\n"
        "    _failed = []\n"
        "    for _case, %s in %s:\n"
        "        try:\n"
        "%s\n"
        "        except Exception as _exc:\n"
        "            _failed.append(\"%%s: %%r\" %% (_case, _exc))\n"
        "    assert not _failed, _failed\n"
    ) % (table, "".join(rows), new_name, len(names), ", ".join(names), ", ".join(params), table, indent_body)
    lines = info.text.splitlines(keepends=True)
    first_a, first_b = _span_of(fns[0][1])
    out: List[str] = []
    drop: Set[int] = set()
    for _u, fn in fns[1:]:
        a, b = _span_of(fn)
        drop.update(range(a - 1, b))
    for i, ln in enumerate(lines):
        if i == first_a - 1:
            out.append(gen)
        elif first_a - 1 < i <= first_b - 1 or i in drop:
            continue
        else:
            out.append(ln)
    new_text = _collapse_blank("".join(out))
    if parse_file(info.path, new_text) is None:
        return None, "the folded file would not parse"
    return Fold(info.path, new_name, [u.id for u, _ in fns], new_text, names), ""


# -- running units and suites ----------------------------------------------------------------------------------

_DRIVER = (
    "import runpy, sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "g = runpy.run_path(sys.argv[2], run_name='testctl_sweep')\n"
    "names = sys.argv[3:] or sorted(n for n, f in g.items() if n.startswith('test') and callable(f)\n"
    "                               and getattr(f, '__module__', None) == 'testctl_sweep')\n"
    "for n in names:\n"
    "    g[n]()\n"
)


def run_unit(wt: Path, path: str, names: Sequence[str] = (), timeout: float = UNIT_TIMEOUT,
             env: Optional[Mapping[str, str]] = None) -> bool:
    """True when the named top-level functions (default: every test* function) of a plain suite pass."""
    f = wt / path
    try:
        res = run([sys.executable, "-c", _DRIVER, str(f.parent), str(f), *names], wt,
                  env=mutation.child_env(env), timeout=timeout)
    except subprocess.TimeoutExpired:
        return False
    return res.returncode == 0


def run_suite_file(wt: Path, path: str, env: Optional[Mapping[str, str]] = None) -> bool:
    """Run one suite: a script-style file as `python3 <file>`, a plain one through the driver."""
    f = wt / path
    try:
        text = f.read_text(encoding="utf-8")
    except OSError:
        return True  # gone at this commit: nothing to fail
    info = parse_file(path, text)
    if info is not None and plain_style(info):
        return run_unit(wt, path, (), SUITE_TIMEOUT, env)
    try:
        res = run([sys.executable, str(f)], wt, env=mutation.child_env(env), timeout=SUITE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False
    return res.returncode == 0


# -- break-it check --------------------------------------------------------------------------------------------

def _imported_modules(wt: Path, info: FileInfo) -> List[str]:
    """Repo-relative code files (not under tests/) the suite imports."""
    names: List[str] = []
    for n in ast.walk(info.tree):
        if isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
            names.append(n.module)
            names.extend("%s.%s" % (n.module, a.name) for a in n.names)
        elif isinstance(n, ast.Import):
            names.extend(a.name for a in n.names)
    out: List[str] = []
    for m in names:
        base = m.replace(".", "/")
        for cand in (base + ".py", base + "/__init__.py"):
            if (wt / cand).is_file() and not cand.startswith("tests/") and cand not in out:
                out.append(cand)
    return out


def _breaks(wt: Path, info: FileInfo, words: Set[str]) -> List[Tuple[str, mutation.Mutant]]:
    """(module, mutant) candidates, functions the group names first, at most MAX_BREAKS."""
    ranked: List[Tuple[int, str, mutation.Mutant]] = []
    for module in _imported_modules(wt, info):
        try:
            text = (wt / module).read_text(encoding="utf-8")
        except OSError:
            continue
        for func, node in mutation.find_functions(module, text):
            short = func.qualname.split(".")[-1]
            rank = 0 if short in words else 1
            pseudo = mutation.pseudo_mutant(func, text)
            if pseudo is not None:
                ranked.append((rank, module, pseudo))
            for m in mutation.operator_mutants(func, node, text, 3):
                ranked.append((rank, module, m))
    ranked.sort(key=lambda t: (t[0], t[2].id))
    return [(mod, m) for _r, mod, m in ranked[:MAX_BREAKS]]


@contextmanager
def _swapped(path: Path, text: str) -> Iterator[None]:
    old = path.read_text(encoding="utf-8")
    path.write_text(text, encoding="utf-8")
    try:
        yield
    finally:
        path.write_text(old, encoding="utf-8")


def break_it(wt: Path, info: FileInfo, fold: Fold, env: Optional[Mapping[str, str]] = None) -> Tuple[bool, str]:
    """True when every old unit has a break that fails it and the folded test fails on that break too."""
    suite = wt / fold.path
    if not all(run_unit(wt, fold.path, [n], env=env) for n in fold.old_names):
        return False, "an old unit fails before any break"
    with _swapped(suite, fold.text):
        if not run_unit(wt, fold.path, [fold.name], env=env):
            return False, "the folded test fails before any break"
    words: Set[str] = set()
    for n in fold.old_names:
        words.update(_WORD.findall(ast.unparse(_top_funcs(info)[n])))
    unbroken = set(fold.old_names)
    for module, mutant in _breaks(wt, info, words):
        if not unbroken:
            break
        with _swapped(wt / module, mutant.text):
            failed = [n for n in sorted(unbroken) if not run_unit(wt, fold.path, [n], env=env)]
            if not failed:
                continue
            with _swapped(suite, fold.text):
                if run_unit(wt, fold.path, [fold.name], env=env):
                    return False, "the folded test passes on a break (%s) that fails %s" % (mutant.id, failed[0])
        unbroken.difference_update(failed)
    if unbroken:
        return False, "no break found for %s" % ", ".join(sorted(unbroken))
    return True, ""


# -- state -----------------------------------------------------------------------------------------------------

def sweeps_home() -> Path:
    env = os.environ.get("TESTCTL_SWEEP_HOME", "").strip()
    return Path(env).expanduser() if env else Path.home() / ".claude" / "testctl" / "sweeps"


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _today() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")


def save_state(state_dir: Path, state: Dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    state["updated"] = _now()
    fd, tmp = tempfile.mkstemp(dir=str(state_dir), prefix=".state.", suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(state, f, indent=1, sort_keys=True)
    os.replace(tmp, str(state_dir / "state.json"))


def load_state(state_dir: Path) -> Dict[str, Any]:
    data: Dict[str, Any] = json.loads((state_dir / "state.json").read_text(encoding="utf-8"))
    return data


def find_sweep(repo: Repo) -> Optional[Path]:
    """The newest sweep of this repo whose worktree still exists."""
    home = sweeps_home()
    best: Optional[Tuple[str, Path]] = None
    for p in sorted(home.glob("*/state.json")) if home.is_dir() else []:
        try:
            st = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if st.get("repo") == str(repo.path) and Path(st.get("worktree", "")).is_dir():
            key = st.get("created", "")
            if best is None or key >= best[0]:
                best = (key, p.parent)
    return best[1] if best else None


@contextmanager
def locked(state_dir: Path) -> Iterator[None]:
    state_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(state_dir / "lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SweepError("another sweep holds %s" % (state_dir / "lock"))
        yield
    finally:
        os.close(fd)


# A test hook: called as HOOK(stage, batch number) at "edited" (files written, before the commit).
HOOK: Optional[Callable[[str, int], None]] = None


# -- mechanical ------------------------------------------------------------------------------------------------

@dataclass
class Options:
    max_actions: int = 10 ** 6
    run_check: bool = True
    worktree_dir: Optional[Path] = None
    queue: bool = True
    deps: bool = True


def _new_id(repo: Repo) -> str:
    base = "%s-%s" % (re.sub(r"[^A-Za-z0-9._-]", "-", repo.name), _today().replace("-", ""))
    cand, n = base, 2
    while (sweeps_home() / cand).exists():
        cand = "%s-%d" % (base, n)
        n += 1
    return cand


def _branch_free(repo: Repo, branch: str) -> bool:
    return run(["git", "rev-parse", "--verify", "--quiet", "refs/heads/" + branch], repo.path).returncode != 0


def _create(repo: Repo, opts: Options) -> Tuple[Path, Dict[str, Any]]:
    sweep_id = _new_id(repo)
    branch = BRANCH_PREFIX + _today()
    n = 2
    while not _branch_free(repo, branch):
        branch = "%s%s-%d" % (BRANCH_PREFIX, _today(), n)
        n += 1
    parent = opts.worktree_dir or (repo.path.parent if repo.path.parent.name == "worktrees"
                                   else repo.path.parent)
    wt = parent / branch.replace("chore/", "").replace("/", "-")
    if parent == repo.path.parent and repo.path.parent.name != "worktrees":
        wt = parent / ("%s-%s" % (repo.path.name, wt.name))
    k = 2
    base_wt = wt
    while wt.exists():
        wt = Path("%s-%d" % (base_wt, k))
        k += 1
    base_sha = git(repo.path, "rev-parse", "--verify", repo.branch + "^{commit}")
    git(repo.path, "worktree", "add", "-q", "-b", branch, str(wt), base_sha)
    state = {"schema": SCHEMA, "id": sweep_id, "repo": str(repo.path), "repo_name": repo.name,
             "worktree": str(wt), "branch": branch, "base": base_sha, "head": base_sha, "created": _now(),
             "status": "running", "batches": [], "check": None, "reverted": [], "deps": None}
    state_dir = sweeps_home() / sweep_id
    save_state(state_dir, state)
    return state_dir, state


def _head(wt: Path) -> str:
    return git(wt, "rev-parse", "HEAD")


def _reconcile(wt: Path, state: Dict[str, Any]) -> None:
    """Make the worktree match the state before going on, or stop for a human."""
    head = _head(wt)
    running = [b for b in state["batches"] if b["status"] == "running"]
    if running:
        b = running[0]
        if head == b["head_before"]:
            git(wt, "reset", "-q", "--hard", b["head_before"])
            git(wt, "clean", "-q", "-fd")
            b["status"] = "pending"
            b["actions"], b["skipped"] = [], []
            return
        msg = git(wt, "log", "-1", "--format=%B", head)
        parent = git(wt, "rev-parse", head + "^", check=False)
        if "%s: %s batch %d" % (TRAILER, state["id"], b["n"]) in msg and parent == b["head_before"]:
            b["status"] = "committed"
            b["commit"] = head
            state["head"] = head
            return
        raise StopForHuman("batch %d was running from %s but the worktree HEAD is %s: a human must look"
                           % (b["n"], b["head_before"][:12], head[:12]))
    if head != state["head"]:
        raise StopForHuman("the worktree HEAD moved (expected %s, found %s): a human must look"
                           % (state["head"][:12], head[:12]))
    if git(wt, "status", "--porcelain", "--untracked-files=no"):
        raise StopForHuman("the sweep worktree %s has uncommitted changes: a human must look" % wt)


def _suite_texts(wt: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for p in git(wt, "ls-files", "tests").splitlines():
        if is_test_file(p):
            try:
                out[p] = (wt / p).read_text(encoding="utf-8")
            except OSError:
                continue
    return out


def _batch_dups(wt: Path, opts: Options) -> Tuple[List[Action], List[str]]:
    texts = _suite_texts(wt)
    actions: List[Action] = []
    skipped: List[str] = []
    for path in sorted(texts):
        left = opts.max_actions - len(actions)
        if left <= 0:
            break
        new, acts, skip = plan_dups(path, texts[path], texts, left)
        skipped.extend(skip)
        if acts:
            (wt / path).write_text(new, encoding="utf-8")
            actions.extend(acts)
    cross = _cross_file_dups(texts)
    if cross:
        skipped.append("%d duplicate unit(s) across files: not handled at this level (pick a survivor by hand; "
                       "--level full is a follow-up)" % cross)
    return actions, skipped


def _cross_file_dups(texts: Mapping[str, str]) -> int:
    """Units that duplicate a unit in another file (the scan counts these; mechanical deletes same-file ones only)."""
    units: List[Unit] = []
    for path, text in texts.items():
        info = parse_file(path, text)
        if info is not None:
            units.extend(units_of(info))
    return sum(len(g) - 1 for g in dup_groups(units) if len({u.path for u in g}) > 1)


def _batch_moves(wt: Path, opts: Options) -> Tuple[List[Action], List[str]]:
    texts = _suite_texts(wt)
    actions: List[Action] = []
    skipped: List[str] = []
    for path in sorted(texts):
        if len(actions) >= opts.max_actions:
            break
        if not owners.PASS_NAME.search(Path(path).stem):
            continue
        home = owners.home_suite(path, list(texts))
        if home is None:
            skipped.append("%s: no home suite beside it; kept" % path)
            continue
        if home not in texts:
            continue
        new, why = plan_move(path, texts[path], home, texts[home])
        if new is None:
            skipped.append("%s -> %s: %s" % (path, home, why))
            continue
        (wt / home).write_text(new, encoding="utf-8")
        git(wt, "rm", "-q", "--", path)
        texts[home] = new
        del texts[path]
        actions.append(Action("move", path, {"to": home}))
    return actions, skipped


def _batch_folds(wt: Path, opts: Options, env: Optional[Mapping[str, str]]) -> Tuple[List[Action], List[str]]:
    texts = _suite_texts(wt)
    actions: List[Action] = []
    skipped: List[str] = []
    seen: Set[Tuple[str, ...]] = set()
    for path in sorted(texts):
        if len(actions) >= opts.max_actions:
            break
        while len(actions) < opts.max_actions:
            info = parse_file(path, texts[path])
            if info is None:
                break
            progressed = False
            for g in same_shape_groups(units_of(info)):
                key = tuple(sorted(u.id for u in g))
                if key in seen:
                    continue
                seen.add(key)
                fold, why = plan_fold(info, g)
                if fold is not None:
                    ok, why = break_it(wt, info, fold, env)
                    if not ok:
                        fold = None
                if fold is None:
                    skipped.append("fold %s: %s" % (", ".join(key), why))
                    continue
                (wt / path).write_text(fold.text, encoding="utf-8")
                texts[path] = fold.text
                actions.append(Action("fold", path, {"ids": fold.ids, "into": "%s::%s" % (path, fold.name)}))
                progressed = True
                break
            if not progressed:
                break
    return actions, skipped


_TITLES = {"dups": "delete %d exact duplicate test(s)", "moves": "move %d pass-named suite(s) home",
           "folds": "fold %d same-shape group(s) into tables"}


def _message(state: Dict[str, Any], batch: Dict[str, Any]) -> str:
    lines = ["test-tidy: " + _TITLES[batch["kind"]] % len(batch["actions"]), ""]
    for a in batch["actions"]:
        d = a["detail"]
        if a["kind"] == "delete":
            lines.append("- delete %s (survivor: %s)" % (d["id"], d["survivor"]))
        elif a["kind"] == "move":
            lines.append("- move %s into %s" % (a["path"], d["to"]))
        else:
            lines.append("- fold %s into %s" % (", ".join(d["ids"]), d["into"]))
    lines += ["", "%s: %s batch %d" % (TRAILER, state["id"], batch["n"])]
    return "\n".join(lines) + "\n"


def _run_batch(wt: Path, state_dir: Path, state: Dict[str, Any], batch: Dict[str, Any], opts: Options) -> None:
    batch["status"] = "running"
    batch["head_before"] = _head(wt)
    save_state(state_dir, state)
    if batch["kind"] == "dups":
        actions, skipped = _batch_dups(wt, opts)
    elif batch["kind"] == "moves":
        actions, skipped = _batch_moves(wt, opts)
    else:
        with mutation.low_priority_turn(wt, opts.queue) as held:
            actions, skipped = _batch_folds(wt, opts, held)
    batch["actions"] = [{"kind": a.kind, "path": a.path, "detail": a.detail} for a in actions]
    batch["skipped"] = skipped
    if HOOK is not None:
        HOOK("edited", batch["n"])
    if not actions:
        batch["status"] = "empty"
        save_state(state_dir, state)
        return
    git(wt, "add", "-A", "--", "tests")
    fd, msg_file = tempfile.mkstemp(prefix="testctl-sweep-msg-", suffix=".txt")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(_message(state, batch))
        git(wt, "commit", "-q", "--no-verify", "-F", msg_file)
    finally:
        os.unlink(msg_file)
    batch["commit"] = _head(wt)
    batch["status"] = "committed"
    state["head"] = batch["commit"]
    save_state(state_dir, state)


def _measure(wt: Path) -> Dict[str, Any]:
    tests = [p for p in git(wt, "ls-files", "tests").splitlines() if is_test_file(p)]
    units = 0
    for p in tests:
        try:
            info = parse_file(p, (wt / p).read_text(encoding="utf-8"))
        except OSError:
            continue
        if info is not None:
            units += len(units_of(info))
    return {"files": len(tests), "units": units, "lines": sum(_line_count(wt / p) for p in tests)}


def _touched(wt: Path, state: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    for b in state["batches"]:
        for a in b.get("actions", []):
            for p in (a["path"], a["detail"].get("to")):
                if p and p not in out:
                    out.append(p)
    return out


def _full_check(repo: Repo, wt: Path, state_dir: Path, state: Dict[str, Any]) -> bool:
    from scripts.workflow import check_queue, checks
    if not repo.check:
        state["check"] = {"result": "skipped", "why": "no check command"}
        return True
    res = checks.execute_check(repo.check, wt, timeout=repo.check_timeout, priority=check_queue.PRIORITY_LOW)
    tail = ((res.stdout or "") + (res.stderr or "") + (res.error or "")).strip().splitlines()[-15:]
    state["check"] = {"result": "pass" if res.success else "fail", "command": repo.check, "at": _head(wt),
                      "tail": tail}
    save_state(state_dir, state)
    return res.success


def _bisect_and_revert(wt: Path, state_dir: Path, state: Dict[str, Any], queue: bool) -> Optional[int]:
    """Run the touched suites at each batch commit; revert the first batch that turned one red. Its number, or
    None when no batch is to blame."""
    commits = [(b["n"], b["commit"]) for b in state["batches"] if b["status"] == "committed"
               and b.get("commit") and b["n"] not in state["reverted"]]
    suites = _touched(wt, state)
    if not commits or not suites:
        return None
    base = git(wt, "rev-parse", commits[0][1] + "^")
    green: Set[str] = set()
    with mutation.low_priority_turn(wt, queue) as held, mutation.temp_worktree(wt, base) as tmp:
        green = {s for s in suites if run_suite_file(tmp, s, held)}
    for n, sha in commits:
        with mutation.low_priority_turn(wt, queue) as held, mutation.temp_worktree(wt, sha) as tmp:
            red = [s for s in sorted(green) if not run_suite_file(tmp, s, held)]
        if red:
            if run(["git", "revert", "--no-edit", sha], wt).returncode != 0:
                run(["git", "revert", "--abort"], wt)
                raise StopForHuman("batch %d turned %s red but its revert conflicts: a human must look"
                                   % (n, ", ".join(red)))
            state["reverted"].append(n)
            state["head"] = _head(wt)
            for b in state["batches"]:
                if b["n"] == n:
                    b["reverted_for"] = red
            save_state(state_dir, state)
            return n
    return None


def mechanical(repo: Repo, opts: Options, log: Callable[[str], None] = lambda s: None) -> Dict[str, Any]:
    """Run (or resume) the mechanical sweep of one ready Python repo. Returns its state."""
    if repo.status != "ready":
        raise SweepError("skipped: %s" % repo.reason)
    if repo.lang != "python":
        raise SweepError("skipped: the %s adapter is not built yet (Python only)" % repo.lang)
    state_dir = find_sweep(repo)
    if state_dir is None:
        state_dir, state = _create(repo, opts)
        log("new sweep %s on %s at %s" % (state["id"], state["branch"], state["worktree"]))
    with locked(state_dir):
        state = load_state(state_dir)
        wt = Path(state["worktree"])
        _reconcile(wt, state)
        if opts.deps and state.get("deps") in (None, "failed"):
            from scripts.workflow import deps
            res = deps.ensure_deps(wt, repo.path)
            state["deps"] = res.status
            save_state(state_dir, state)
            if res.status not in ("current", "installed", "skipped"):
                state["status"] = "stopped"
                save_state(state_dir, state)
                raise SweepError("dependency install: %s" % " ".join(res.output_lines()))
        if "before" not in state:
            state["before"] = _measure(wt)
            state["cpu_before"] = {k: v for k, v in owners.load_timings(repo.path).items()}
        if not any(b["status"] in ("pending", "running") for b in state["batches"]):
            start = len(state["batches"]) + 1
            state["batches"].extend({"n": start + i, "kind": k, "status": "pending", "actions": [], "skipped": []}
                                    for i, k in enumerate(BATCH_KINDS))
            state["status"] = "running"
            save_state(state_dir, state)
        for batch in state["batches"]:
            if batch["status"] == "pending":
                log("batch %d (%s)" % (batch["n"], batch["kind"]))
                _run_batch(wt, state_dir, state, batch, opts)
        new_commits = [b for b in state["batches"] if b["status"] == "committed" and not b.get("checked")]
        if opts.run_check and new_commits:
            log("full check: %s" % repo.check)
            ok = _full_check(repo, wt, state_dir, state)
            if not ok:
                n = _bisect_and_revert(wt, state_dir, state, opts.queue)
                state["check"]["reverted"] = n
                if n is not None:
                    log("reverted batch %d; checking again" % n)
                    _full_check(repo, wt, state_dir, state)
                    state["check"]["reverted"] = n
        elif not opts.run_check and new_commits:
            state["check"] = {"result": "not run (--no-check)"}
        for b in new_commits:
            b["checked"] = True
        state["after"] = _measure(wt)
        state["status"] = "done"
        save_state(state_dir, state)
        (state_dir / "report.md").write_text("\n".join(render_report(state)) + "\n", encoding="utf-8")
        return state


def render_report(state: Mapping[str, Any]) -> List[str]:
    before = state.get("before") or {}
    after = state.get("after") or {}
    out = ["sweep %s (%s)" % (state["id"], state.get("repo_name", "")),
           "  branch:   %s" % state["branch"], "  worktree: %s" % state["worktree"],
           "  before:   %s files, %s units, %s test lines" % (before.get("files"), before.get("units"),
                                                               before.get("lines")),
           "  after:    %s files, %s units, %s test lines" % (after.get("files"), after.get("units"),
                                                              after.get("lines"))]
    cpu = state.get("cpu_before") or {}
    touched = [Path(p).name for b in state.get("batches", []) for a in b.get("actions", [])
               for p in (a["path"], a["detail"].get("to")) if p]
    shown = sorted({t for t in touched if t in cpu})
    if shown:
        out.append("  CPU per touched suite before (s): " + ", ".join("%s %.1f" % (t, cpu[t]) for t in shown))
    for b in state.get("batches", []):
        tag = "reverted" if b["n"] in state.get("reverted", []) else b["status"]
        out.append("  batch %d %s: %s, %d action(s)%s" % (b["n"], b["kind"], tag, len(b.get("actions", [])),
                                                          (" " + b["commit"][:12]) if b.get("commit") else ""))
        for a in b.get("actions", []):
            d = a["detail"]
            if a["kind"] == "delete":
                out.append("    delete %s (survivor %s)" % (d["id"], d["survivor"]))
            elif a["kind"] == "move":
                out.append("    move %s -> %s" % (a["path"], d["to"]))
            else:
                out.append("    fold %s -> %s" % (", ".join(d["ids"]), d["into"]))
        for s in b.get("skipped", [])[:20]:
            out.append("    skipped: %s" % s)
        if len(b.get("skipped", [])) > 20:
            out.append("    skipped: ... %d more" % (len(b["skipped"]) - 20))
    check = state.get("check") or {}
    out.append("  full check: %s" % (check.get("result") or "not run (no new commits)"))
    if check.get("reverted"):
        out.append("  reverted batch %s after a red check" % check["reverted"])
    batches = state.get("batches", [])
    committed = [b for b in batches if b.get("commit")]
    last_round = batches[-len(BATCH_KINDS):]
    if committed and last_round and all(b["status"] == "empty" for b in last_round):
        out.append("  this run changed nothing: the branch already holds every mechanical tidy")
    if committed:
        out += ["  to push (a human runs these; the sweep never pushes):",
                "    git -C %s log --oneline %s..HEAD" % (state["worktree"], state["base"][:12]),
                "    git -C %s push -u origin %s" % (state["worktree"], state["branch"]),
                "    gh pr create --head %s --title 'test-tidy: mechanical sweep %s'" % (state["branch"],
                                                                                        state["id"])]
    else:
        out.append("  nothing to push: no batch changed anything")
    return out


# -- entry -----------------------------------------------------------------------------------------------------

def main(level: str, repo_path: Optional[str], all_repos: bool, max_actions: Optional[int], run_check: bool = True,
         worktree_dir: Optional[str] = None, as_json: bool = False, queue: bool = True, deps: bool = True) -> int:
    if level == "full":
        print("sweep: --level full is not built yet (judgment deletes and merges are a follow-up); "
              "use scan or mechanical", file=sys.stderr)
        return 2
    if all_repos == bool(repo_path):
        print("sweep: give exactly one of --repo <path> or --all", file=sys.stderr)
        return 2
    try:
        repos = discover(repos_root()) if all_repos else [resolve_repo(Path(repo_path or "."))]
    except SweepError as exc:
        print("sweep: %s" % exc, file=sys.stderr)
        return 2
    if level == "scan":
        rows = []
        for r in repos:
            try:
                rows.append(scan_repo(r))
            except Exception as exc:  # one repo's fault must not hide the others
                rows.append({"repo": r.name, "lang": r.lang, "status": "skipped", "reason": "scan failed: %s" % exc})
        if as_json:
            print(json.dumps(rows, indent=1, sort_keys=True, default=str))
        else:
            print("\n".join(render_scan(rows)))
        return 0
    opts = Options(max_actions=max_actions if max_actions else 10 ** 6, run_check=run_check,
                   worktree_dir=Path(worktree_dir) if worktree_dir else None, queue=queue, deps=deps)
    rc = 0
    for r in repos:
        if r.status != "ready" or r.lang != "python":
            print("sweep: %s skipped: %s" % (r.name, r.reason or "the %s adapter is not built yet" % r.lang))
            continue
        try:
            state = mechanical(r, opts, log=lambda s: print("sweep: " + s, file=sys.stderr, flush=True))
        except StopForHuman as exc:
            print("sweep: %s stopped for a human: %s" % (r.name, exc), file=sys.stderr)
            rc = 1
            continue
        except SweepError as exc:
            print("sweep: %s: %s" % (r.name, exc), file=sys.stderr)
            rc = 1
            continue
        print("\n".join(render_report(state)))
        if (state.get("check") or {}).get("result") == "fail":
            rc = 1
    return rc
