"""
Per-unit signals: size class (`large` or `small`), doc-only checks, patched internals, and assertion quality
(no check, assertion roulette, duplicate bodies, same-shape groups).

Size class, after the Google test-size idea: a unit is `large` when its call closure reaches a subprocess,
`os.system`, git, a socket or the flow3 fake model. The closure follows calls into same-file functions and
methods and into helpers imported from `tests/`; imports from outside `tests/` are not followed (a call that
names git, such as `gitops.git(...)`, is still seen by its name). Every file is parsed at most once and every
(file, function) closure is walked at most once.
"""
import ast
import builtins
import copy
import re
import sys
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from scripts.testctl.inventory import CHECK_HELPERS, FileInfo, Source, Unit, call_name, check_conditions, check_of, parse_file

STDLIB = frozenset(sys.stdlib_module_names)

# Calls that start a process or open a socket, by (module, function). "*" matches any function of the module.
_PROCESS_CALLS = {
    "subprocess": {"*"},
    "os": {"system", "popen", "fork", "forkpty", "execv", "execve", "execvp", "execvpe", "execl", "execle",
           "execlp", "execlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe", "spawnl", "spawnle", "spawnlp",
           "spawnlpe", "posix_spawn", "posix_spawnp"},
    "pty": {"spawn", "fork"},
    "asyncio": {"create_subprocess_exec", "create_subprocess_shell"},
    "multiprocessing": {"Process", "Pool"},
    "socket": {"*"},
    "socketserver": {"*"},
    "http.server": {"*"},
    "urllib.request": {"urlopen"},
    "http.client": {"HTTPConnection", "HTTPSConnection"},
}
# Result and error types a test builds by hand: no process runs.
_NOT_PROCESSES = frozenset(("CompletedProcess", "CalledProcessError", "TimeoutExpired", "SubprocessError"))
# A call whose dotted name has a `git` segment: git(...), run_git(...), gitops.head_sha(...), _git_fixture.x().
_GIT_NAME = re.compile(r"(?:^|_)git(?:ops)?(?:_|$)", re.IGNORECASE)
# Names and string literals that mean the flow3 fake model.
DEFAULT_LARGE_MARKERS: Tuple[str, ...] = ("flow3_fake_claude", "flow3_fake_stages", "fake_claude")

DOC_PATH = re.compile(r"\.(md|ya?ml|txt|toml|json)$|^(commands|prompts|docs|reviewers|agents)$|CLAUDE|README",
                      re.IGNORECASE)
CODE_PATH = re.compile(r"\.(py|sh)$|^scripts$")


def _dotted(node: ast.AST) -> str:
    """`a.b.c` for an attribute chain on a name; '' otherwise."""
    parts: List[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def _module_file(module: str, tests_files: Set[str]) -> Optional[str]:
    """The tests/ file a module name names (`_git_fixture`, `tests._git_fixture`, `tests.sub.x`), or None."""
    mod = module[len("tests."):] if module.startswith("tests.") else module
    path = "tests/" + mod.replace(".", "/") + ".py"
    return path if path in tests_files else None


Key = Tuple[str, str]


@dataclass
class Large:
    """Why a unit is large: the first marker its closure reached, as `where: what`."""
    reason: str


class Analyzer:
    """Signals for units of one revision. Memoizes parsed files and closure results."""

    def __init__(self, source: Source, large_markers: Sequence[str] = ()) -> None:
        self.source = source
        self.markers = tuple(DEFAULT_LARGE_MARKERS) + tuple(m for m in large_markers if m)
        self._tests_files: Optional[Set[str]] = None
        self._files: Dict[str, Optional[FileInfo]] = {}
        # (file, qualified name) -> its closure's marker, or None when nothing in its closure is large
        self._memo: Dict[Key, Optional[str]] = {}
        self._fn_facts: Dict[Key, Tuple[Optional[str], List[Key]]] = {}
        self._imported: Dict[str, Dict[str, List[Key]]] = {}

    # -- files ------------------------------------------------------------------------------

    def tests_files(self) -> Set[str]:
        if self._tests_files is None:
            self._tests_files = set(self.source.files("tests/"))
        return self._tests_files

    def file(self, path: str) -> Optional[FileInfo]:
        if path not in self._files:
            text = self.source.read(path)
            self._files[path] = parse_file(path, text) if text is not None else None
        return self._files[path]

    def add_file(self, info: FileInfo) -> None:
        """Use an already parsed file (the caller parsed it to find units)."""
        self._files[info.path] = info

    # -- size class --------------------------------------------------------------------------

    def _facts(self, info: FileInfo, node: ast.AST, cls: Optional[str]) -> Tuple[Optional[str], List[Key]]:
        """One walk of `node`: its first large marker (not following calls) and the test functions it calls."""
        marker: Optional[str] = None
        callees: List[Key] = []
        for n in ast.walk(node):
            if isinstance(n, ast.Call):
                hit = self._call_marker(info, n)
                if hit:
                    marker = marker or hit
                    break
                callees.extend(self._call_targets(info, n, cls))
            elif isinstance(n, ast.Constant) and isinstance(n.value, str):
                for m in self.markers:
                    if m in n.value:
                        return "uses %s" % m, []
            elif isinstance(n, ast.Name):
                for m in self.markers:
                    if m == n.id or (n.id in info.module_aliases and m in info.module_aliases[n.id]):
                        return "uses %s" % m, []
                if isinstance(n.ctx, ast.Load) and (n.id in info.funcs or n.id in info.fixtures):
                    callees.append((info.path, n.id))  # a function passed by name, or a module-level fixture
                elif isinstance(n.ctx, ast.Load) and n.id in info.from_imports:
                    callees.extend(self._resolve_name(info, n.id))  # the same, imported from a tests/ helper
        return marker, (callees if marker is None else [])

    def _call_marker(self, info: FileInfo, call: ast.Call) -> Optional[str]:
        dotted = _dotted(call.func)
        if not dotted:
            return None
        parts = dotted.split(".")
        head, last = parts[0], parts[-1]
        module: Optional[str] = None
        func = last
        if head in info.from_imports:
            mod, attr = info.from_imports[head]
            if len(parts) == 1:
                module, func = mod, attr
            else:
                module = ".".join([mod, attr] + parts[1:-1])
        elif head in info.module_aliases:
            module = ".".join([info.module_aliases[head]] + parts[1:-1])
        if module is not None and func not in _NOT_PROCESSES:
            for mod, funcs in _PROCESS_CALLS.items():
                if (module == mod or module.startswith(mod + ".")) and ("*" in funcs or func in funcs):
                    return "calls %s.%s" % (module, func)
        # git by name: the called function itself (git, run_git, _git_fixture), or an imported module (gitops.x)
        imported = head in info.module_aliases or head in info.from_imports
        for i, seg in enumerate(parts):
            if _GIT_NAME.search(seg) and (i == len(parts) - 1 or (i == 0 and imported)):
                return "calls %s" % dotted
        for m in self.markers:
            if m in dotted or (module is not None and m in module):
                return "calls %s" % dotted
        return None

    def _imported_methods(self, info: FileInfo) -> Dict[str, List[Key]]:
        """method name -> [(file, Class.method)] for classes this file imports from tests/ helpers."""
        cached = self._imported.get(info.path)
        if cached is not None:
            return cached
        out: Dict[str, List[Key]] = {}
        tests_files = self.tests_files()
        for mod, attr in info.from_imports.values():
            target = _module_file(mod, tests_files)
            other = self.file(target) if target else None
            if target and other is not None and attr in other.classes:
                for m in other.classes[attr]:
                    out.setdefault(m, []).append((target, "%s.%s" % (attr, m)))
        self._imported[info.path] = out
        return out

    def _call_targets(self, info: FileInfo, call: ast.Call, cls: Optional[str]) -> List[Key]:
        """(file, qualified name) of the test functions a call may run."""
        f = call.func
        if isinstance(f, ast.Name):
            return self._resolve_name(info, f.id)
        if not isinstance(f, ast.Attribute):
            return []
        base = f.value
        tests_files = self.tests_files()
        if isinstance(base, ast.Name):
            if base.id in ("self", "cls") and cls is not None:
                return [(info.path, "%s.%s" % (cls, f.attr))] if f.attr in info.classes.get(cls, {}) else []
            if base.id in info.module_aliases:
                target = _module_file(info.module_aliases[base.id], tests_files)
                return [(target, f.attr)] if target else []
            if base.id in info.from_imports:
                mod, attr = info.from_imports[base.id]
                target = _module_file("%s.%s" % (mod, attr), tests_files)
                if target:
                    return [(target, f.attr)]
        out = [(info.path, "%s.%s" % (cname, f.attr)) for cname, _n in info.methods.get(f.attr, [])]
        out.extend(self._imported_methods(info).get(f.attr, []))
        return out

    def _resolve_name(self, info: FileInfo, name: str) -> List[Tuple[str, str]]:
        if name in info.funcs:
            return [(info.path, name)]
        if name in info.classes:
            return [(info.path, "%s.%s" % (name, m)) for m in ("__init__", "__post_init__", "__enter__")
                    if m in info.classes[name]]
        if name in info.from_imports:
            mod, attr = info.from_imports[name]
            target = _module_file(mod, self.tests_files())
            if target:
                other = self.file(target)
                if other is not None and attr in other.classes:
                    return [(target, "%s.%s" % (attr, m)) for m in ("__init__", "__post_init__", "__enter__")
                            if m in other.classes[attr]]
                return [(target, attr)]
        return []

    def _lookup(self, path: str, qual: str) -> Tuple[Optional[FileInfo], Optional[ast.AST], Optional[str]]:
        info = self.file(path)
        if info is None:
            return None, None, None
        if "." in qual:
            cname, mname = qual.split(".", 1)
            return info, info.classes.get(cname, {}).get(mname), cname
        return info, info.funcs.get(qual) or info.fixtures.get(qual), None

    def _function_facts(self, key: Key) -> Tuple[Optional[str], List[Key]]:
        if key not in self._fn_facts:
            path, qual = key
            info, fn, cls = self._lookup(path, qual)
            if info is None or fn is None:
                self._fn_facts[key] = (None, [])
            else:
                marker, callees = self._facts(info, fn, cls)
                self._fn_facts[key] = ("%s::%s %s" % (path, qual, marker) if marker else None, callees)
        return self._fn_facts[key]

    def _closure_marker(self, start: Sequence[Key], skip: Set[Key]) -> Optional[str]:
        """The first large marker reachable from `start`, breadth first. When none is found, every function
        visited is recorded as small all the way down, so later walks stop there."""
        seen: Set[Key] = set(skip)
        queue: List[Key] = []
        for k in start:
            if k not in seen:
                seen.add(k)
                queue.append(k)
        visited: List[Key] = []
        i = 0
        while i < len(queue):
            key = queue[i]
            i += 1
            known = self._memo.get(key, "")
            if known is None:
                continue
            if known:
                return known
            visited.append(key)
            marker, callees = self._function_facts(key)
            if marker:
                if not skip:
                    self._memo[key] = marker
                return marker
            for c in callees:
                if c not in seen:
                    seen.add(c)
                    queue.append(c)
        if not skip:
            for key in visited:
                self._memo[key] = None
        return None

    def large(self, unit: Unit, info: Optional[FileInfo] = None, others: Iterable[str] = ()) -> Optional[Large]:
        """Large(reason) when the unit's call closure reaches a large marker, else None (small).

        `others` names the file's other units' functions: the `main` unit's closure does not follow them, so a
        `main()` that runs every test and holds one inline check is judged by its own code, not by theirs.
        """
        info = info or self.file(unit.path)
        if info is None:
            return None
        nodes: List[ast.AST] = list(unit.nodes)
        if unit.cls is not None:
            # unittest fixtures run around every test method
            for m in ("setUp", "setUpClass", "tearDown", "tearDownClass", "asyncSetUp"):
                fn = info.classes.get(unit.cls, {}).get(m)
                if fn is not None:
                    nodes.append(fn)
        skip = {(info.path, name) for name in others if name != unit.name}
        callees: List[Key] = []
        hit: Optional[str] = None
        for node in nodes:
            marker, found = self._facts(info, node, unit.cls)
            if marker:
                hit = marker
                break
            callees.extend(found)
        if hit is None:
            hit = self._closure_marker(callees, skip)
        return Large(hit) if hit else None


# -- doc-only checks -------------------------------------------------------------------------

_TRANSPARENT = frozenset((
    "read_text", "read", "lower", "upper", "strip", "split", "splitlines", "find", "index", "count", "search",
    "match", "fullmatch", "findall", "finditer", "group", "groups", "startswith", "endswith", "replace", "join",
    "len", "sorted", "set", "list", "tuple", "dict", "any", "all", "str", "int", "get", "items", "keys", "values",
    "partition", "rpartition", "compile", "escape", "sub", "format", "open", "Path", "resolve", "joinpath", "sum",
    "min", "max", "bool", "enumerate", "zip", "filter", "map", "rstrip", "lstrip", "casefold", "isdigit", "loads",
    "safe_load", "load", "decode", "encode", "rsplit", "dedent", "normalize", "span", "start", "end", "glob",
    "rglob", "iterdir", "relative_to", "as_posix", "readlines", "exists", "is_file", "is_dir", "reversed",
))
_ROOT_NAMES = frozenset(("REPO_ROOT", "ROOT", "REPO", "HERE", "TESTS_DIR", "True", "False", "None", "__file__"))
_ORDER = ("code", "unknown", "doc", "constant")
_BUILTINS = frozenset(dir(builtins))


def _worst(kinds: Iterable[str]) -> str:
    ks = set(kinds)
    for k in _ORDER:
        if k in ks:
            return k
    return "constant"


Table = Dict[str, List[ast.AST]]


def _collect(node: ast.AST, table: Table) -> None:
    """Record every assignment under `node` (not inside nested functions) as name -> value expressions."""
    if isinstance(node, ast.Assign):
        for t in node.targets:
            for nm in ast.walk(t):
                if isinstance(nm, ast.Name):
                    table.setdefault(nm.id, []).append(node.value)
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and node.value is not None \
            and isinstance(node.target, ast.Name):
        table.setdefault(node.target.id, []).append(node.value)
    elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
        for nm in ast.walk(node.target):
            if isinstance(nm, ast.Name):
                table.setdefault(nm.id, []).append(node.iter)
    elif isinstance(node, (ast.With, ast.AsyncWith)):
        for item in node.items:
            if item.optional_vars is not None:
                for nm in ast.walk(item.optional_vars):
                    if isinstance(nm, ast.Name):
                        table.setdefault(nm.id, []).append(item.context_expr)
    elif isinstance(node, ast.NamedExpr) and isinstance(node.target, ast.Name):
        table.setdefault(node.target.id, []).append(node.value)
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            _collect(child, table)


class DocCheck:
    """Classifies a check's condition by what it depends on: `doc`, `constant`, `code` or `unknown`."""

    def __init__(self, info: FileInfo) -> None:
        self.info = info
        self.module_table: Table = {}
        for node in info.tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                _collect(node, self.module_table)
        self._scopes: Dict[int, Table] = {}
        self._empty: Table = {}
        # (id of the scope table, or 0 for module level, name) -> kind
        self._name_kinds: Dict[Tuple[int, str], str] = {}

    def scope(self, fn: Optional[ast.AST]) -> Table:
        if fn is None or not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return {}
        key = id(fn)
        if key not in self._scopes:
            table: Table = {}
            a = fn.args
            for arg in a.posonlyargs + a.args + a.kwonlyargs:
                table.setdefault(arg.arg, []).append(ast.Name(id="<param>", ctx=ast.Load()))
            for stmt in fn.body:
                _collect(stmt, table)
            self._scopes[key] = table
        return self._scopes[key]

    def _imported_code(self, name: str) -> bool:
        info = self.info
        if name in info.from_imports:
            mod = info.from_imports[name][0]
            return mod.split(".")[0] not in STDLIB
        if name in info.module_aliases:
            return info.module_aliases[name].split(".")[0] not in STDLIB
        return False

    def kind(self, e: ast.AST, scope: Table, depth: int = 0, seen: Optional[Set[object]] = None) -> str:
        seen = seen if seen is not None else set()
        if depth > 14:
            return "unknown"
        k = lambda x, sc=scope: self.kind(x, sc, depth + 1, seen)  # noqa: E731
        if isinstance(e, ast.Constant):
            if isinstance(e.value, str):
                v = e.value.strip("/")
                first, last = v.split("/")[0], v.split("/")[-1]
                if DOC_PATH.search(last) or DOC_PATH.search(first):
                    return "doc"
                if CODE_PATH.search(last) or CODE_PATH.search(first):
                    return "code"
            return "constant"
        if isinstance(e, ast.JoinedStr):
            return _worst([k(v) for v in e.values])
        if isinstance(e, ast.FormattedValue):
            return k(e.value)
        if isinstance(e, ast.Name):
            if e.id == "<param>":
                return "unknown"
            if e.id in _ROOT_NAMES:
                return "constant"
            vals = scope.get(e.id)
            key = (id(scope), e.id) if vals else (0, e.id)
            if not vals:
                vals = self.module_table.get(e.id)
                scope = self._empty
            if vals:
                memo = self._name_kinds.get(key)
                if memo is not None:
                    return memo
                self._name_kinds[key] = "constant"  # a cycle reads as constant
                result = _worst([self.kind(v, scope, depth + 1, seen) for v in vals])
                self._name_kinds[key] = result
                return result
            if self._imported_code(e.id):
                return "constant" if e.id.isupper() else "code"
            if e.id in self.info.funcs or e.id in self.info.from_imports or e.id in self.info.module_aliases:
                return "constant"
            return "constant" if e.id in _BUILTINS else "unknown"
        if isinstance(e, ast.Attribute):
            if isinstance(e.value, ast.Name) and self._imported_code(e.value.id):
                return "constant" if e.attr.isupper() else "code"
            return k(e.value)
        if isinstance(e, ast.Call):
            return self._call_kind(e, scope, depth, seen)
        if isinstance(e, ast.BinOp):
            return _worst([k(e.left), k(e.right)])
        if isinstance(e, ast.Compare):
            return _worst([k(x) for x in [e.left] + list(e.comparators)])
        if isinstance(e, ast.BoolOp):
            return _worst([k(x) for x in e.values])
        if isinstance(e, ast.UnaryOp):
            return k(e.operand)
        if isinstance(e, (ast.Tuple, ast.List, ast.Set)):
            return _worst([k(x) for x in e.elts] or ["constant"])
        if isinstance(e, ast.Dict):
            return _worst([k(x) for x in list(e.keys) + list(e.values) if x is not None] or ["constant"])
        if isinstance(e, ast.Subscript):
            return _worst([k(e.value), k(e.slice)])
        if isinstance(e, ast.Slice):
            return "constant"
        if isinstance(e, ast.Starred):
            return k(e.value)
        if isinstance(e, ast.IfExp):
            return _worst([k(e.test), k(e.body), k(e.orelse)])
        if isinstance(e, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return _worst([k(g.iter) for g in e.generators] + [k(e.elt)])
        if isinstance(e, ast.DictComp):
            return _worst([k(g.iter) for g in e.generators] + [k(e.key), k(e.value)])
        return "unknown"

    def _call_kind(self, e: ast.Call, scope: Table, depth: int, seen: Set[object]) -> str:
        f = e.func
        name = call_name(e)
        args: List[ast.AST] = [*e.args, *(kw.value for kw in e.keywords)]
        k = lambda x, sc=scope: self.kind(x, sc, depth + 1, seen)  # noqa: E731
        if name in ("run", "check_output", "Popen", "call", "check_call", "system") or name.startswith("run_"):
            return "code"
        if isinstance(f, ast.Name) and f.id in self.info.funcs and f.id not in _TRANSPARENT:
            key = ("fn", f.id)
            if key in seen:
                return _worst([k(a) for a in args] or ["constant"])
            seen.add(key)
            fn = self.info.funcs[f.id]
            inner = self.scope(fn)
            rets = [n.value for n in ast.walk(fn) if isinstance(n, ast.Return) and n.value is not None]
            kinds = [self.kind(r, inner, depth + 1, seen) for r in rets] or ["constant"]
            if "unknown" in kinds:
                # a parameter: resolve through this call's arguments
                kinds = [x for x in kinds if x != "unknown"] + [k(a) for a in args]
            return _worst(kinds or ["constant"])
        if isinstance(f, ast.Name) and self._imported_code(f.id):
            return "code"
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and self._imported_code(f.value.id):
            return "code"
        if name in _TRANSPARENT or (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                                    and f.value.id in STDLIB):
            parts: List[ast.AST] = ([f.value] if isinstance(f, ast.Attribute) else []) + args
            return _worst([k(p) for p in parts] or ["constant"])
        return "unknown"


def _enclosing_checks(nodes: Sequence[ast.AST]) -> List[Tuple[ast.AST, Optional[ast.AST]]]:
    """(condition, innermost enclosing function or None) for every check under the unit's nodes."""
    return [(cond, fn) for _node, cond, fn in _checks_with_scope(nodes)]


def _checks_with_scope(nodes: Sequence[ast.AST]) -> List[Tuple[ast.AST, ast.AST, Optional[ast.AST]]]:
    """(check node, condition, innermost enclosing function or None) for every check under the unit's nodes."""
    out: List[Tuple[ast.AST, ast.AST, Optional[ast.AST]]] = []
    stack: List[Tuple[ast.AST, Optional[ast.AST]]] = [(n, None) for n in reversed(nodes)]
    while stack:
        node, fn = stack.pop()
        here = node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
        cond = check_of(node)
        if cond is not None:
            out.append((node, cond, here))
        stack.extend((child, here) for child in ast.iter_child_nodes(node))
    return out


def doc_only_checks(info: FileInfo, unit: Unit, dc: Optional[DocCheck] = None) -> int:
    """How many of the unit's checks depend only on text read from non-code files (and literals)."""
    return unit_checks(info, unit, dc)[0]


def unit_checks(info: FileInfo, unit: Unit, dc: Optional[DocCheck] = None,
                plain: Optional[Set[str]] = None) -> Tuple[int, int, int]:
    """(doc-only checks, checks, checks with no message or name) in one walk of the unit. Calls to `plain`
    helpers (see plain_helpers) are not counted as checks."""
    dc = dc or DocCheck(info)
    plain = plain or set()
    doc = total = unlabelled = 0
    for node, cond, fn in _checks_with_scope(unit.nodes):
        if dc.kind(cond, dc.scope(fn)) == "doc":
            doc += 1
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in plain:
            continue
        total += 1
        if not _labelled(node):
            unlabelled += 1
    return doc, total, unlabelled


def check_kinds(info: FileInfo, unit: Unit, dc: Optional[DocCheck] = None) -> List[Tuple[ast.AST, str]]:
    """(condition, kind) for every check in the unit. For sampling and debugging."""
    dc = dc or DocCheck(info)
    return [(cond, dc.kind(cond, dc.scope(fn))) for cond, fn in _enclosing_checks(unit.nodes)]


# -- patches -------------------------------------------------------------------------------------

_PATCH_CALLS = frozenset(("patch", "object", "dict", "multiple"))


def _internal_module(info: FileInfo, name: str) -> bool:
    """True when `name` in this file names a module or object imported from outside the stdlib."""
    if name in ("self", "cls"):
        return False
    if name in info.module_aliases:
        return info.module_aliases[name].split(".")[0] not in STDLIB
    if name in info.from_imports:
        return info.from_imports[name][0].split(".")[0] not in STDLIB
    return False


def _patch_target(info: FileInfo, call: ast.Call) -> Optional[Tuple[str, str]]:
    f = call.func
    name = call_name(call)
    dotted = _dotted(f)
    if name == "setattr" and len(call.args) >= 2:
        target = call.args[0]
        if isinstance(target, ast.Name) and _internal_module(info, target.id):
            return (target.id, ast.unparse(call.args[1]))
        if isinstance(target, ast.Name) and "monkeypatch" in dotted:
            return (target.id, ast.unparse(call.args[1]))
        return None
    if name in _PATCH_CALLS and ("patch" in dotted or "mock" in dotted):
        if not call.args:
            return None
        first = call.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            mod = first.value.split(".")[0]
            return None if mod in STDLIB else (first.value, "")
        if isinstance(first, ast.Name) and name == "object":
            if not _internal_module(info, first.id):
                return None
            attr = ast.unparse(call.args[1]) if len(call.args) > 1 else ""
            return (first.id, attr)
        return None
    return None


def patch_count(info: FileInfo, unit: Unit) -> int:
    """Distinct internals the unit patches: module attribute assignment, mock.patch, setattr on a module."""
    seen: Set[Tuple[str, str]] = set()
    for node in unit.nodes:
        decorators: List[ast.AST] = list(getattr(node, "decorator_list", []))
        for n in decorators + [node]:
            for sub in ast.walk(n):
                if isinstance(sub, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                    targets = sub.targets if isinstance(sub, ast.Assign) else [sub.target]
                    for t in targets:
                        if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) \
                                and _internal_module(info, t.value.id):
                            seen.add((t.value.id, t.attr))
                elif isinstance(sub, ast.Call):
                    hit = _patch_target(info, sub)
                    if hit:
                        seen.add(hit)
    return len(seen)


# -- assertion quality (#1096) -------------------------------------------------------------------
#
# Every check here is recognised by `inventory.check_of`, the same test unit discovery uses. A Harness helper or a
# `main` is a unit only when it holds checks, so `nocheck` can only fire on `def test_*` functions and `test*`
# methods. `dup` and `shape` look at function units only; the entry code (`<path>::main`) is never compared.

ROULETTE_LIMIT = 8
# unittest asserts that take one value before the optional message; the rest take two.
_ONE_ARG_ASSERTS = frozenset(("assertTrue", "assertFalse", "assertIsNone", "assertIsNotNone", "assert_"))
_TWO_ARG_HELPERS = frozenset(("eq", "assert_eq", "check_eq", "assert_in"))
# A call to a helper with one of these prefixes is taken as a check made elsewhere (a configured assert helper).
_HELPER_PREFIXES = ("assert", "check", "expect", "verify")


def _labelled(node: ast.AST) -> bool:
    """True when a check carries a message or a name that says which check failed."""
    if isinstance(node, ast.Assert):
        return node.msg is not None
    if not isinstance(node, ast.Call):
        return False
    nm = call_name(node)
    if nm == "test_result":
        if len(node.args) > 2 or node.keywords:
            return True
        first = node.args[0] if node.args else None
        return not (isinstance(first, ast.Constant) and not str(first.value).strip())
    if any(k.arg in ("msg", "message") for k in node.keywords):
        return True
    if nm.startswith("assert") and isinstance(node.func, ast.Attribute):
        return len(node.args) > (1 if nm in _ONE_ARG_ASSERTS else 2)
    if nm == "raises":
        return False
    if nm in _TWO_ARG_HELPERS:
        return len(node.args) > 2
    if nm == "check" and node.args and isinstance(node.args[0], (ast.Constant, ast.JoinedStr)) \
            and len(node.args) > 1:
        return True  # check(name, cond)
    return len(node.args) > 1 or bool(node.keywords)  # expect(cond, msg), ok(cond, msg)


def plain_helpers(info: FileInfo) -> Set[str]:
    """Top-level functions named like a check helper (`check`, `ok`, ...) that hold no check themselves:
    `def ok(obj): return {...}` builds a fake response, it checks nothing."""
    return {name for name, fn in info.funcs.items()
            if name in CHECK_HELPERS and not any(check_of(x) is not None for x in ast.walk(fn))}


def check_counts(unit: Unit, plain: Optional[Set[str]] = None) -> Tuple[int, int]:
    """(checks, checks with no message or name) in the unit's own code. Calls to `plain` helpers are not checks."""
    plain = plain or set()
    total = unlabelled = 0
    for top in unit.nodes:
        for node, _cond in check_conditions(top):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in plain:
                continue
            total += 1
            if not _labelled(node):
                unlabelled += 1
    return total, unlabelled


def _calls(node: ast.AST) -> Iterable[ast.Call]:
    return (n for n in ast.walk(node) if isinstance(n, ast.Call))


def check_aliases(info: FileInfo) -> Set[str]:
    """Names bound to a check anywhere in the file: `t = h.test_result`, `eq = self.assertEqual`."""
    return _file_facts(info)[0]


def _file_facts(info: FileInfo) -> Tuple[Set[str], Set[str]]:
    """(check aliases, names used inside a check) in one walk of the file."""
    aliases: Set[str] = set()
    checked: Set[str] = set()
    for n in ast.walk(info.tree):
        if isinstance(n, ast.Assign) and isinstance(n.value, (ast.Attribute, ast.Name)):
            attr = n.value.attr if isinstance(n.value, ast.Attribute) else n.value.id
            if attr == "test_result" or attr in CHECK_HELPERS or attr.startswith("assert"):
                aliases.update(t.id for t in n.targets if isinstance(t, ast.Name))
        elif check_of(n) is not None:
            for sub in ast.walk(n):
                if isinstance(sub, ast.Call):
                    checked.add(call_name(sub))
                elif isinstance(sub, ast.Name):
                    checked.add(sub.id)  # ok = test_x(); check(ok)
    return aliases, checked


def checks_reached(info: FileInfo, unit: Unit, aliases: Optional[Set[str]] = None) -> bool:
    """True when the unit holds a check, calls a same-file function or method that does (transitively), or calls
    a helper named assert*/check*/expect*/verify* (imported assert helpers) or a name bound to a check."""
    for top in unit.nodes:
        if any(check_of(n) is not None for n in ast.walk(top)):
            return True
    aliases = check_aliases(info) if aliases is None else aliases
    methods = info.methods
    seen: Set[int] = set()
    stack: List[ast.AST] = list(unit.nodes)
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        for n in ast.walk(node):
            if check_of(n) is not None:
                return True
        for call in _calls(node):
            nm = call_name(call)
            if nm.lower().startswith(_HELPER_PREFIXES) or (isinstance(call.func, ast.Name) and nm in aliases):
                return True
            if isinstance(call.func, ast.Name) and nm in info.funcs:
                stack.append(info.funcs[nm])
            elif isinstance(call.func, ast.Attribute) and nm in methods:
                stack.extend(fn for _cls, fn in methods[nm])
    return False


def checked_names(info: FileInfo) -> Set[str]:
    """Names used inside a check anywhere in the file: `h.test_result("x", *test_x())` checks what test_x
    returns, so test_x is checked by its caller."""
    return _file_facts(info)[1]


def _reports_to_runner(info: FileInfo, unit: Unit, name: str) -> bool:
    """True when the unit returns a value and is named elsewhere in its file: a runner table such as
    `[(test_x, "label"), ...]` calls it and checks the (ok, message) it returns."""
    returns = any(isinstance(n, ast.Return) and n.value is not None
                  and not (isinstance(n.value, ast.Constant) and n.value.value is None)
                  for top in unit.nodes for n in ast.walk(top))
    return returns and info.text.count(name) > 1 \
        and len(re.findall(r"\b%s\b" % re.escape(name), info.text)) > 1


def no_check_units(units: Sequence[Unit], infos: Mapping[str, FileInfo]) -> List[str]:
    """Ids of the units with no check: none in their body, none in a same-file helper they call, no call to an
    assert helper, and their result is not checked by a caller in the same file."""
    facts: Dict[str, Tuple[Set[str], Set[str]]] = {}
    out = []
    for u in units:
        info = infos.get(u.path)
        if info is None:
            continue
        if u.path not in facts:
            facts[u.path] = _file_facts(info)
        aliases, checked = facts[u.path]
        name = u.name.split(".")[-1]
        if name in checked or _reports_to_runner(info, u, name) or checks_reached(info, u, aliases):
            continue
        out.append(u.id)
    return out


def roulette_units(units: Sequence[Unit], infos: Optional[Mapping[str, FileInfo]] = None,
                   limit: int = ROULETTE_LIMIT) -> List[Dict[str, Any]]:
    """Units with more than `limit` checks that carry no message or name (Assertion Roulette)."""
    out = []
    plain: Dict[str, Set[str]] = {}
    for u in units:
        info = (infos or {}).get(u.path)
        if u.path not in plain:
            plain[u.path] = plain_helpers(info) if info is not None else set()
        total, unlabelled = check_counts(u, plain[u.path])
        if unlabelled > limit:
            out.append({"id": u.id, "checks": total, "unlabelled": unlabelled})
    return out


def _function(unit: Unit) -> Optional[ast.AST]:
    if unit.name == "main" or len(unit.nodes) != 1:
        return None
    node = unit.nodes[0]
    return node if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else None


def _stripped(fn: ast.AST) -> ast.AST:
    """A shallow copy of the function with its name and docstring removed."""
    out = copy.copy(fn)
    body = list(getattr(fn, "body", []))
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
            and isinstance(body[0].value.value, str):
        body = body[1:]
    out.name = ""  # type: ignore[attr-defined]
    out.body = body  # type: ignore[attr-defined]
    return out


def normalized_body(fn: ast.AST) -> str:
    """The function's AST dump with its name, docstring and line info removed."""
    return ast.dump(_stripped(fn))


class _Placeholders(ast.NodeTransformer):
    def visit_Constant(self, node: ast.Constant) -> ast.AST:
        return ast.Constant(value="_")


def shape_key(fn: ast.AST) -> str:
    """The normalized dump with every literal replaced by one placeholder."""
    return ast.dump(_Placeholders().visit(copy.deepcopy(_stripped(fn))))


def dup_units(new: Sequence[Unit], others: Iterable[Unit]) -> List[Dict[str, str]]:
    """New units whose normalized body equals another unit's (`others` is every unit to compare against)."""
    keys: Dict[str, str] = {}
    for u in new:
        fn = _function(u)
        if fn is not None:
            keys[u.id] = normalized_body(fn)
    if not keys:
        return []
    wanted = set(keys.values())
    seen: Dict[str, List[str]] = {}
    for o in others:
        fn = _function(o)
        if fn is None:
            continue
        k = normalized_body(fn)
        if k in wanted:
            seen.setdefault(k, []).append(o.id)
    out = []
    for uid, k in keys.items():
        same = sorted(x for x in seen.get(k, []) if x != uid)
        if same:
            out.append({"id": uid, "same_as": same[0]})
    return out


def shape_groups(new: Sequence[Unit], all_units: Iterable[Unit], min_size: int = 3) -> List[Dict[str, Any]]:
    """Groups of `min_size` or more function units in one file whose ASTs match once literals are placeholders,
    holding at least one new unit (parametrize candidates)."""
    new_ids = {u.id for u in new}
    paths = {u.path for u in new}
    groups: Dict[Tuple[str, str], List[str]] = {}
    for u in all_units:
        if u.path not in paths:
            continue
        fn = _function(u)
        if fn is not None:
            groups.setdefault((u.path, shape_key(fn)), []).append(u.id)
    out = []
    for (path, _k), ids in sorted(groups.items()):
        if len(ids) >= min_size and new_ids & set(ids):
            out.append({"path": path, "ids": sorted(ids), "new": sorted(new_ids & set(ids))})
    return out


def probe_line(unit: Unit, info: FileInfo) -> Optional[str]:
    """The longest stripped source line of the unit's body (docstring left out): a cheap text filter for files
    that may hold a copy of it."""
    fn = _function(unit)
    if fn is None:
        return None
    body = _stripped(fn).body  # type: ignore[attr-defined]
    best = ""
    for stmt in body:
        start, end = getattr(stmt, "lineno", None), getattr(stmt, "end_lineno", None)
        if isinstance(start, int) and isinstance(end, int):
            for ln in info.lines[start - 1:end]:
                if len(ln.strip()) > len(best):
                    best = ln.strip()
    return best or None
