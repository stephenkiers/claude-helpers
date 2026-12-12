"""
Periodic mutation run (#1097): which tests catch nothing, and which code nothing tests. Read-only: it reports; it
never edits or deletes a test.

Why not mutmut: mutmut 3 drives pytest, and this repo's suites are Harness scripts that run their checks at import
time and end in sys.exit, so pytest collects no test ids from them (and mutmut copies only the mutated paths into
its own tree, so the rest of `scripts/` is missing there). So this is a small stdlib AST mutator that runs the owner
suites (the `scripts/check-minimum.py` mapping) as plain subprocesses with a per-suite timeout.

Two passes, one plan:
- Pseudo-tested pass (every function in scope): replace the body with a default return (`None`, `""`, `0`,
  `False`, `[]`, ... from the return annotation). A function whose owner suites all still pass is pseudo-tested.
- Mutation pass (selected functions): negate a comparison, swap `and`/`or`, change an int or bool constant, drop a
  statement. The pseudo mutant doubles as the "return default" operator. Selected are the functions changed since a
  run last covered their module, topped up with the modules covered longest ago (a rotating slice).

Scope by module: the owner suites take seconds to minutes each, so one pseudo pass over every function costs about a
day of CPU. A run without --paths or --functions covers only its selected modules (both passes); the whole-repo
pseudo pass accrues across runs, and the report says how many modules have been covered.

Safety: every mutant is written into a temporary `git worktree` of the run's revision, never the checkout the
command runs from, and the original file is written back after each mutant. Children run with
PYTHONDONTWRITEBYTECODE=1 (a same-size mutant written within the same second could otherwise load a stale .pyc).

Budget and resume: a run stops cleanly before the next mutant once the CPU seconds of its children pass the budget
(at least one mutant runs per invocation, so every invocation makes progress). The run file keeps the pending list;
the next invocation continues the newest unfinished run unless `--new` is given.

Queue: each mutant (and each baseline suite) takes a turn of the repo's check queue at PRIORITY_LOW, so a real check
waits at most for one mutant's suites.

Store: one JSON file per run under `~/.claude/testctl/mutation/<owner>.<name>/<date>.json`, outside the repo.
"""
import ast
import datetime as _dt
import hashlib
import json
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

from scripts.testctl import owners

SCHEMA = 1
DEFAULT_BUDGET_MIN = 30.0
DEFAULT_MAX_PER_FUNCTION = 8
DEFAULT_SLICE = 5
DEFAULT_JOBS = 2
MIN_SUITE_TIMEOUT = 30.0

# -- functions -----------------------------------------------------------------------------------------------


@dataclass
class Func:
    module: str  # repo-relative path
    qualname: str
    lineno: int
    end_lineno: int
    body_start: int  # first body line after the docstring
    indent: str
    default: str  # the source of the default return value
    digest: str

    @property
    def id(self) -> str:
        return "%s::%s" % (self.module, self.qualname)


_FuncNode = Any  # ast.FunctionDef | ast.AsyncFunctionDef


def _is_generator(fn: _FuncNode) -> bool:
    stack: List[ast.AST] = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.Yield, ast.YieldFrom)):
            return True
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        stack.extend(ast.iter_child_nodes(node))
    return False


def _has_docstring(body: Sequence[ast.stmt]) -> bool:
    return bool(body) and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
        and isinstance(body[0].value.value, str)


def _is_stub(body: Sequence[ast.stmt]) -> bool:
    """A body that is only `pass`, `...` or `raise NotImplementedError`."""
    if len(body) != 1:
        return False
    stmt = body[0]
    if isinstance(stmt, ast.Pass):
        return True
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and stmt.value.value is Ellipsis:
        return True
    if isinstance(stmt, ast.Raise) and stmt.exc is not None:
        exc = stmt.exc.func if isinstance(stmt.exc, ast.Call) else stmt.exc
        return isinstance(exc, ast.Name) and exc.id == "NotImplementedError"
    return False


_DEFAULTS = (
    (("str",), '""'),
    (("int",), "0"),
    (("float",), "0.0"),
    (("bool",), "False"),
    (("bytes",), 'b""'),
    (("list", "List", "Sequence", "MutableSequence", "Iterable", "Collection"), "[]"),
    (("dict", "Dict", "Mapping", "MutableMapping", "OrderedDict", "DefaultDict"), "{}"),
    (("set", "Set", "FrozenSet", "frozenset", "AbstractSet", "MutableSet"), "set()"),
    (("tuple", "Tuple"), "()"),
    (("Iterator",), "iter(())"),
)


def default_return(returns: Optional[ast.expr]) -> str:
    """The default value a body is replaced with, chosen from the return annotation (None when it says nothing)."""
    if returns is None:
        return "None"
    text = ast.unparse(returns).strip("'\"")
    if "None" in text or text.startswith("Optional") or "|" in text or text.startswith("Union"):
        return "None"
    base = text.split("[", 1)[0].split(".")[-1]
    for names, value in _DEFAULTS:
        if base in names:
            return value
    return "None"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def find_functions(module: str, text: str) -> List[Tuple[Func, _FuncNode]]:
    """Top-level functions and class methods (nested classes too) that have a body worth mutating."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    lines = text.splitlines(keepends=True)
    out: List[Tuple[Func, _FuncNode]] = []

    def visit(body: Sequence[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, prefix + node.name + ".")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                func = _func_of(module, node, prefix, lines)
                if func is not None:
                    out.append((func, node))

    visit(tree.body, "")
    return out


def _func_of(module: str, node: _FuncNode, prefix: str, lines: List[str]) -> Optional[Func]:
    body = list(node.body)
    if _has_docstring(body):
        body = body[1:]
    if not body or _is_stub(body) or _is_generator(node):
        return None
    if any((isinstance(d, ast.Name) and d.id in ("overload", "abstractmethod"))
           or (isinstance(d, ast.Attribute) and d.attr in ("overload", "abstractmethod")) for d in node.decorator_list):
        return None
    first = body[0]
    if first.lineno == node.lineno or node.end_lineno is None:
        return None  # a one-line def
    if any(n.lineno == first.lineno for n in node.body if n is not first):
        return None  # the docstring and the first statement share a line
    indent = lines[first.lineno - 1][:first.col_offset]
    if indent.strip():
        return None
    source = "".join(lines[node.lineno - 1:node.end_lineno])
    return Func(module, prefix + node.name, node.lineno, node.end_lineno, first.lineno, indent,
                default_return(node.returns), _digest(source))


# -- mutants ---------------------------------------------------------------------------------------------------


@dataclass
class Mutant:
    id: str
    function: str  # Func.id
    kind: str  # "pseudo" or "mutation"
    op: str
    line: int
    text: str  # the whole mutated module

    def meta(self) -> Dict[str, Any]:
        return {"function": self.function, "kind": self.kind, "op": self.op, "line": self.line}


def pseudo_mutant(func: Func, text: str) -> Optional[Mutant]:
    """The function with its body (after the docstring) replaced by `return <default>`."""
    lines = text.splitlines(keepends=True)
    new = "".join(lines[:func.body_start - 1] + [func.indent + "return " + func.default + "\n"]
                  + lines[func.end_lineno:])
    if not _compiles(new) or new == text:
        return None
    return Mutant("%s::pseudo" % func.id, func.id, "pseudo", "return " + func.default, func.body_start, new)


def _compiles(text: str) -> bool:
    try:
        compile(text, "<mutant>", "exec", dont_inherit=True)
    except (SyntaxError, ValueError):
        return False
    return True


def _splice(text: str, node: ast.AST, replacement: str) -> str:
    """Replace node's source segment (ast columns are UTF-8 byte offsets) with replacement."""
    lines = text.encode("utf-8").splitlines(keepends=True)
    l1, c1 = node.lineno, node.col_offset  # type: ignore[attr-defined]
    l2, c2 = node.end_lineno, node.end_col_offset  # type: ignore[attr-defined]
    middle = lines[l1 - 1][:c1] + replacement.encode("utf-8") + lines[l2 - 1][c2:]
    return b"".join(lines[:l1 - 1] + [middle] + lines[l2:]).decode("utf-8")


_CMP_SWAP: Dict[type, type] = {
    ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.GtE, ast.GtE: ast.Lt, ast.Gt: ast.LtE, ast.LtE: ast.Gt,
    ast.In: ast.NotIn, ast.NotIn: ast.In, ast.Is: ast.IsNot, ast.IsNot: ast.Is,
}
_DROPPABLE = (ast.Expr, ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Raise, ast.Delete)


def _operator_sites(fn: _FuncNode) -> List[Tuple[str, ast.AST, str]]:
    """(op, node, replacement source) for each operator mutation inside fn's body, in source order."""
    sites: List[Tuple[str, ast.AST, str]] = []
    body = list(fn.body)
    if _has_docstring(body):
        body = body[1:]

    def walk(node: ast.AST) -> None:
        if isinstance(node, ast.JoinedStr):
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for stmt in node.body:
                walk(stmt)
            return
        if isinstance(node, ast.ClassDef):
            return
        if isinstance(node, ast.AnnAssign):
            if node.value is not None:
                walk(node.value)
        else:
            if isinstance(node, ast.Compare):
                swap = _CMP_SWAP.get(type(node.ops[0]))
                if swap is not None:
                    new = ast.Compare(node.left, [swap()] + list(node.ops[1:]), node.comparators)
                    sites.append(("negate-compare", node, "(" + ast.unparse(new) + ")"))
            elif isinstance(node, ast.BoolOp):
                other: ast.boolop = ast.Or() if isinstance(node.op, ast.And) else ast.And()
                sites.append(("swap-and-or", node, "(" + ast.unparse(ast.BoolOp(other, node.values)) + ")"))
            elif isinstance(node, ast.Constant) and isinstance(node.value, bool):
                sites.append(("change-constant", node, repr(not node.value)))
            elif isinstance(node, ast.Constant) and type(node.value) is int:
                sites.append(("change-constant", node, repr(node.value + 1)))
            for child in ast.iter_child_nodes(node):
                walk(child)
        if isinstance(node, _DROPPABLE) and not (isinstance(node, ast.AnnAssign) and node.value is None):
            sites.append(("drop-statement", node, "pass"))

    for stmt in body:
        walk(stmt)
    sites.sort(key=lambda s: (s[1].lineno, s[1].col_offset, s[0]))  # type: ignore[attr-defined]
    return sites


def operator_mutants(func: Func, node: _FuncNode, text: str, limit: int) -> List[Mutant]:
    """At most `limit` operator mutants of func, picked round-robin across operators so each kind is tried."""
    by_op: Dict[str, List[Mutant]] = {}
    seen: Set[str] = set()
    for op, site, replacement in _operator_sites(node):
        new = _splice(text, site, replacement)
        if new == text or new in seen or not _compiles(new):
            continue
        seen.add(new)
        line = site.lineno  # type: ignore[attr-defined]
        mid = "%s::%s@%d:%d" % (func.id, op, line, site.col_offset)  # type: ignore[attr-defined]
        by_op.setdefault(op, []).append(Mutant(mid, func.id, "mutation", op, line, new))
    picked: List[Mutant] = []
    queues = [by_op[k] for k in sorted(by_op)]
    while len(picked) < limit and any(queues):
        for q in queues:
            if q and len(picked) < limit:
                picked.append(q.pop(0))
    picked.sort(key=lambda m: (m.line, m.id))
    return picked


# -- owner suites -----------------------------------------------------------------------------------------------


def suite_texts(root: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for path in sorted((root / "tests").glob("test_*.py")):
        try:
            out[path.name] = path.read_text(errors="replace")
        except OSError:
            continue
    return out


def owner_suites(module: str, texts: Mapping[str, str]) -> List[str]:
    """
    The suites check-minimum would run for a change to `module`: the owned suites, else at most REFERENCE_LIMIT
    suites that reference it (same order as check-minimum's map_files_to_tests).
    """
    cm = owners._check_minimum()
    owned = cm._owned_tests(module, list(texts))
    if owned:
        return sorted(owned)
    patterns = cm._reference_patterns(module)
    referencing = [n for n, t in texts.items() if any(p.search(t) for p in patterns)]
    stem = Path(module).stem.replace("-", "_")
    referencing.sort(key=lambda n: (stem not in n.replace("-", "_"), len(texts[n]), n))
    return referencing[:cm.REFERENCE_LIMIT]


# -- running ---------------------------------------------------------------------------------------------------

SuiteRunner = Callable[[Path, str, float, Mapping[str, str]], Tuple[str, float]]


def child_env(extra: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """The environment for a suite child: HOME kept, PYTHONPATH and the isolation marker dropped, no bytecode."""
    env = dict(os.environ)
    for key in ("PYTHONPATH", "CLAUDE_TESTS_ISOLATED", "PYTHONSTARTUP"):
        env.pop(key, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if extra:
        env.update(extra)
    return env


def run_suite(root: Path, suite: str, timeout: float, env: Mapping[str, str]) -> Tuple[str, float]:
    """Run tests/<suite> in root; return ("pass" | "fail" | "timeout", wall seconds)."""
    started = time.monotonic()
    proc = subprocess.Popen([sys.executable, str(root / "tests" / suite)], cwd=str(root), env=dict(env),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()
        return "timeout", time.monotonic() - started
    return ("pass" if code == 0 else "fail"), time.monotonic() - started


def children_cpu() -> float:
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


@contextmanager
def low_priority_turn(repo: Path, enabled: bool) -> Iterator[Dict[str, str]]:
    """A turn of the repo's check queue at PRIORITY_LOW; yields the env additions for the children."""
    if not enabled:
        yield {}
        return
    from scripts.workflow import check_queue
    with check_queue.slot(repo, label="mutation-run", priority=check_queue.PRIORITY_LOW) as held:
        yield dict(held)


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo)] + list(args), capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args), proc.stderr.strip()))
    return proc.stdout


@contextmanager
def temp_worktree(repo: Path, rev: str) -> Iterator[Path]:
    """A detached worktree of rev in a new temp dir, removed (and pruned) on exit."""
    base = Path(tempfile.mkdtemp(prefix="testctl-mutation-"))
    wt = base / "wt"
    try:
        _git(repo, "worktree", "add", "--detach", "--quiet", str(wt), rev)
        yield wt
    finally:
        subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt)],
                       capture_output=True, timeout=120)
        shutil.rmtree(str(base), ignore_errors=True)
        subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True, timeout=120)


# -- run files ------------------------------------------------------------------------------------------------


def store_dir(repo: Path, store: Optional[Path] = None) -> Path:
    if store is not None:
        return store
    from scripts.workflow import repo_identity
    key = repo_identity.repo_key(repo) or repo.resolve().name
    return Path.home() / ".claude" / "testctl" / "mutation" / key


def run_files(store: Path) -> List[Path]:
    """Run files, oldest first (names sort by start time)."""
    return sorted(p for p in store.glob("*.json") if not p.name.startswith("."))


def load_run(path: Path) -> Dict[str, Any]:
    data: Dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def save_run(path: Path, run: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    run["updated"] = _now()
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".run.", suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(run, f, indent=1, sort_keys=True)
    os.replace(tmp, str(path))


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_run_path(store: Path) -> Path:
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
    path = store / ("%s.json" % stamp)
    n = 1
    while path.exists():
        n += 1
        path = store / ("%s-%d.json" % (stamp, n))
    return path


# -- planning -------------------------------------------------------------------------------------------------


@dataclass
class Options:
    paths: Sequence[str] = ()
    functions: Sequence[str] = ()
    max_per_function: int = DEFAULT_MAX_PER_FUNCTION
    slice_modules: int = DEFAULT_SLICE


def _in_scope(module: str, opts: Options) -> bool:
    if opts.functions:
        return any(f.split("::", 1)[0] == module for f in opts.functions)
    if opts.paths:
        return any(module == p or module.startswith(p.rstrip("/") + "/") for p in opts.paths)
    return True


def collect(root: Path, opts: Options) -> Dict[str, List[Tuple[Func, _FuncNode]]]:
    """module -> functions, for the tracked scripts/**/*.py files in scope at root."""
    tracked = [p for p in _git(root, "ls-files", "-z", "--", "scripts").split("\0") if p.endswith(".py")]
    out: Dict[str, List[Tuple[Func, _FuncNode]]] = {}
    for module in sorted(tracked):
        if not _in_scope(module, opts):
            continue
        try:
            text = (root / module).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        funcs = find_functions(module, text)
        if opts.functions:
            funcs = [f for f in funcs if f[0].id in opts.functions]
        if funcs:
            out[module] = funcs
    return out


def _history(store: Path) -> Tuple[Dict[str, str], Dict[str, str]]:
    """(newest recorded digest per function id, last time each module was in a run), over every run file."""
    digests: Dict[str, str] = {}
    covered: Dict[str, str] = {}
    for path in run_files(store):
        try:
            run = load_run(path)
        except (OSError, ValueError):
            continue
        fns = run.get("functions", {})
        if not isinstance(fns, dict):
            continue
        for fid, info in fns.items():
            if isinstance(info, dict):
                digests[fid] = str(info.get("digest", ""))
                covered[fid.split("::", 1)[0]] = str(run.get("started", ""))
    return digests, covered


def plan_run(root: Path, store: Path, opts: Options) -> Dict[str, Any]:
    """
    A new run record. Its modules get a pseudo mutant per function; its selected functions also get operator mutants.

    Selected: the named functions; else the functions changed since a run last covered their module, plus every
    function of the modules covered longest ago (never covered first), up to `slice_modules` modules in all. Without
    --paths a run covers only the selected modules, so the whole-repo pseudo pass accrues over successive runs (one
    pass over every module costs about a day of CPU on this repo; see docs/testctl-mutation.md).
    """
    modules = collect(root, opts)
    digests, covered = _history(store)
    if opts.functions:
        selected = {f.id for fs in modules.values() for f, _ in fs}
        scope = sorted(modules)
        reason = "named functions"
    else:
        changed = {f.id for m, fs in modules.items() if m in covered for f, _ in fs
                   if digests.get(f.id) != f.digest}
        changed_mods = sorted({fid.split("::", 1)[0] for fid in changed})
        rest = sorted((m for m in modules if m not in changed_mods), key=lambda m: (covered.get(m, ""), m))
        fill = rest[:max(0, opts.slice_modules - len(changed_mods))]
        selected = changed | {f.id for m in fill for f, _ in modules[m]}
        scope = sorted(modules) if opts.paths else changed_mods + fill
        parts = (["changed since the last run"] if changed else []) + (
            ["rotating slice of %d module(s)" % len(fill)] if fill else [])
        reason = " + ".join(parts) or "nothing to select"
    sel_modules = sorted({fid.split("::", 1)[0] for fid in selected})
    # selected modules first, then the rest of the scope, covered longest ago first
    order = sorted(scope, key=lambda m: (m not in sel_modules, covered.get(m, ""), m))
    texts = suite_texts(root)
    functions: Dict[str, Dict[str, Any]] = {}
    pending: List[str] = []
    for module in order:
        suites = owner_suites(module, texts)
        text = (root / module).read_text(encoding="utf-8")
        for func, node in modules[module]:
            functions[func.id] = {"digest": func.digest, "suites": suites, "line": func.lineno,
                                  "selected": func.id in selected}
            for m in _mutants_of(func, node, text, func.id in selected, opts.max_per_function):
                pending.append(m.id)
    return {"schema": SCHEMA, "status": "partial", "started": _now(), "selection": reason,
            "options": {"paths": list(opts.paths), "functions": list(opts.functions),
                        "max_per_function": opts.max_per_function, "slice_modules": opts.slice_modules},
            "coverage": {"modules_in_scope": len(modules), "modules_covered": len(set(covered) | set(order))},
            "functions": functions, "mutated_modules": sel_modules, "pending": pending, "mutants": {},
            "baseline": {}, "invocations": [], "cpu_seconds": 0.0, "wall_seconds": 0.0}


def _mutants_of(func: Func, node: _FuncNode, text: str, selected: bool, limit: int) -> List[Mutant]:
    out: List[Mutant] = []
    pseudo = pseudo_mutant(func, text)
    if pseudo is not None:
        out.append(pseudo)
    if selected:
        out.extend(operator_mutants(func, node, text, limit))
    return out


def rebuild_mutants(root: Path, run: Dict[str, Any], ids: Sequence[str]) -> Dict[str, Mutant]:
    """The pending mutants of a run, regenerated from the run's revision (ids are stable)."""
    wanted = set(ids)
    modules = sorted({i.split("::", 1)[0] for i in ids})
    out: Dict[str, Mutant] = {}
    limit = int(run.get("options", {}).get("max_per_function", DEFAULT_MAX_PER_FUNCTION))
    for module in modules:
        try:
            text = (root / module).read_text(encoding="utf-8")
        except OSError:
            continue
        for func, node in find_functions(module, text):
            info = run["functions"].get(func.id)
            if info is None:
                continue
            for m in _mutants_of(func, node, text, bool(info.get("selected")), limit):
                if m.id in wanted:
                    out[m.id] = m
    return out


# -- the run --------------------------------------------------------------------------------------------------


@dataclass
class RunResult:
    path: Path
    run: Dict[str, Any]
    stopped: str  # "done" or "budget"
    ran: int


def execute(repo: Path, *, store: Optional[Path] = None, rev: str = "HEAD", opts: Optional[Options] = None,
            budget_seconds: float = DEFAULT_BUDGET_MIN * 60, jobs: int = DEFAULT_JOBS, new: bool = False,
            queue: bool = True, runner: Optional[SuiteRunner] = None,
            log: Callable[[str], None] = lambda s: None) -> RunResult:
    """
    Continue the newest unfinished run (or plan a new one) and run mutants until done or over budget.

    The CPU budget counts the children's user+system seconds in this invocation; at least one mutant runs.
    """
    opts = opts or Options()
    runner = runner or run_suite
    repo = repo.resolve()
    store = store_dir(repo, store)
    path: Optional[Path] = None
    run: Optional[Dict[str, Any]] = None
    if not new:
        files = run_files(store)
        if files:
            try:
                latest = load_run(files[-1])
            except (OSError, ValueError):
                latest = {}
            if latest.get("status") == "partial":
                path, run = files[-1], latest
                log("resuming %s (%d pending)" % (path.name, len(latest.get("pending", []))))
    sha = _git(repo, "rev-parse", "--verify", (run or {}).get("rev") or rev + "^{commit}").strip()
    started_wall = time.monotonic()
    cpu0 = children_cpu()
    ran = 0
    stopped = "done"
    with temp_worktree(repo, sha) as wt:
        if run is None:
            run = plan_run(wt, store, opts)
            run["rev"] = sha
            path = _new_run_path(store)
            log("planned %s: %d mutants over %d functions (%s)" % (
                path.name, len(run["pending"]), len(run["functions"]), run["selection"]))
            save_run(path, run)
        assert path is not None
        mutants = rebuild_mutants(wt, run, run["pending"])
        env_base = child_env()
        try:
            while run["pending"]:
                if ran >= 1 and children_cpu() - cpu0 >= budget_seconds:
                    stopped = "budget"
                    break
                mid = run["pending"][0]
                mutant = mutants.get(mid)
                if mutant is None:
                    run["mutants"][mid] = {"status": "gone"}
                else:
                    run["mutants"][mid] = _run_mutant(repo, wt, run, mutant, env_base, jobs, queue, runner)
                    log("%-8s %s" % (run["mutants"][mid]["status"], mid))
                run["pending"].pop(0)
                ran += 1
                save_run(path, run)
        finally:
            cpu = children_cpu() - cpu0
            wall = time.monotonic() - started_wall
            run["cpu_seconds"] = float(run.get("cpu_seconds", 0.0)) + cpu
            run["wall_seconds"] = float(run.get("wall_seconds", 0.0)) + wall
            run["invocations"].append({"at": _now(), "mutants": ran, "cpu_seconds": round(cpu, 2),
                                       "wall_seconds": round(wall, 2), "stopped": stopped,
                                       "budget_seconds": budget_seconds})
            if not run["pending"]:
                run["status"] = "complete"
            save_run(path, run)
    return RunResult(path, run, stopped, ran)


def _baseline(repo: Path, wt: Path, run: Dict[str, Any], suites: Sequence[str], env_base: Mapping[str, str],
              jobs: int, queue: bool, runner: SuiteRunner) -> None:
    todo = [s for s in suites if s not in run["baseline"]]
    if not todo:
        return
    with low_priority_turn(repo, queue) as held:
        env = dict(env_base, **held)
        with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
            results = list(pool.map(lambda s: runner(wt, s, 3600.0, env), todo))
    for suite, (status, wall) in zip(todo, results):
        run["baseline"][suite] = {"status": status, "wall": round(wall, 2)}


def _run_mutant(repo: Path, wt: Path, run: Dict[str, Any], mutant: Mutant, env_base: Mapping[str, str],
                jobs: int, queue: bool, runner: SuiteRunner) -> Dict[str, Any]:
    info = run["functions"].get(mutant.function, {})
    suites = list(info.get("suites", []))
    _baseline(repo, wt, run, suites, env_base, jobs, queue, runner)
    live = [s for s in suites if run["baseline"].get(s, {}).get("status") == "pass"]
    record: Dict[str, Any] = dict(mutant.meta())
    if not live:
        record.update(status="no_suite", killed_by=[], timeouts=[])
        return record
    module = mutant.function.split("::", 1)[0]
    target = wt / module
    original = target.read_text(encoding="utf-8")
    started = time.monotonic()
    try:
        target.write_text(mutant.text, encoding="utf-8")
        with low_priority_turn(repo, queue) as held:
            env = dict(env_base, **held)

            def one(suite: str) -> Tuple[str, float]:
                limit = max(MIN_SUITE_TIMEOUT, 3 * float(run["baseline"][suite]["wall"]) + 10)
                return runner(wt, suite, limit, env)

            with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
                results = list(pool.map(one, live))
    finally:
        target.write_text(original, encoding="utf-8")
    killed = [s for s, (status, _) in zip(live, results) if status != "pass"]
    record.update(status="killed" if killed else "survived", killed_by=killed,
                  timeouts=[s for s, (status, _) in zip(live, results) if status == "timeout"],
                  wall=round(time.monotonic() - started, 2))
    return record


# -- the report -----------------------------------------------------------------------------------------------


def summarize(run: Dict[str, Any], top: int = 10) -> Dict[str, Any]:
    """Counts per function and per suite, from a run record."""
    per_fn: Dict[str, Dict[str, int]] = {}
    pseudo_tested: List[str] = []
    untested: Set[str] = set()
    suite_kills: Dict[str, int] = {}
    suite_unique: Dict[str, int] = {}
    suites_used: Set[str] = set()
    for mid, rec in sorted(run.get("mutants", {}).items()):
        fn = rec.get("function") or mid.split("::pseudo")[0]
        status = rec.get("status")
        counts = per_fn.setdefault(fn, {"mutants": 0, "killed": 0, "survived": 0})
        if status == "no_suite":
            untested.add(fn)
            continue
        if status not in ("killed", "survived"):
            continue
        counts["mutants"] += 1
        counts[status] += 1
        suites_used.update(s for s in run.get("functions", {}).get(fn, {}).get("suites", [])
                           if run.get("baseline", {}).get(s, {}).get("status") == "pass")
        if status == "survived" and rec.get("kind") == "pseudo":
            pseudo_tested.append(fn)
        for suite in rec.get("killed_by", []):
            suite_kills[suite] = suite_kills.get(suite, 0) + 1
        if len(rec.get("killed_by", [])) == 1:
            only = rec["killed_by"][0]
            suite_unique[only] = suite_unique.get(only, 0) + 1
    survivors = sorted(((fn, c["survived"], c["mutants"]) for fn, c in per_fn.items() if c["survived"]),
                       key=lambda x: (-x[1], x[0]))
    mutants = [r for r in run.get("mutants", {}).values() if r.get("status") in ("killed", "survived")]
    killed = sum(1 for r in mutants if r["status"] == "killed")
    return {
        "status": run.get("status"), "rev": run.get("rev"), "selection": run.get("selection"),
        "mutants_run": len(mutants), "killed": killed, "survived": len(mutants) - killed,
        "pending": len(run.get("pending", [])),
        "score": round(killed / len(mutants), 3) if mutants else None,
        "cpu_seconds": round(float(run.get("cpu_seconds", 0.0)), 1),
        "wall_seconds": round(float(run.get("wall_seconds", 0.0)), 1),
        "top_survivors": [{"function": f, "survived": s, "mutants": n} for f, s, n in survivors[:top]],
        "pseudo_tested": sorted(pseudo_tested),
        "untested": sorted(untested),
        "suites": {s: {"kills": suite_kills.get(s, 0), "unique": suite_unique.get(s, 0)} for s in sorted(suites_used)},
        "no_unique_kill": sorted(s for s in suites_used if suite_unique.get(s, 0) == 0),
        "broken_baseline": sorted(s for s, b in run.get("baseline", {}).items() if b.get("status") != "pass"),
        "coverage": dict(run.get("coverage", {})),
    }


def render(summary: Dict[str, Any], limit: int = 15) -> List[str]:
    lines = ["mutation run: %s at %s (%s)" % (summary["status"], (summary["rev"] or "?")[:12], summary["selection"]),
             "  %d mutants run, %d killed, %d survived, %d pending; score %s; %.0f s CPU, %.0f s wall" % (
                 summary["mutants_run"], summary["killed"], summary["survived"], summary["pending"],
                 "-" if summary["score"] is None else "%.0f%%" % (100 * summary["score"]),
                 summary["cpu_seconds"], summary["wall_seconds"])]
    cov = summary.get("coverage") or {}
    if cov:
        lines.append("  modules covered by some run so far: %d of %d in scope" % (
            cov.get("modules_covered", 0), cov.get("modules_in_scope", 0)))

    def section(title: str, items: List[str]) -> None:
        lines.append("%s (%d)" % (title, len(items)))
        lines.extend("  " + i for i in items[:limit])
        if len(items) > limit:
            lines.append("  ... %d more" % (len(items) - limit))

    section("top surviving functions", ["%s  %d/%d survived" % (t["function"], t["survived"], t["mutants"])
                                        for t in summary["top_survivors"]])
    section("pseudo-tested functions (body replaced by a default return, no owner suite noticed)",
            summary["pseudo_tested"])
    section("functions no suite tests (no owner suite, or every owner suite fails unmutated)", summary["untested"])
    section("suites that killed no unique mutant (cleanup candidates, never deletions)",
            ["%s  %d kills" % (s, summary["suites"][s]["kills"]) for s in summary["no_unique_kill"]])
    if summary["broken_baseline"]:
        section("suites failing before any mutation (left out)", summary["broken_baseline"])
    return lines


def latest_run(store: Path) -> Optional[Path]:
    files = run_files(store)
    return files[-1] if files else None
