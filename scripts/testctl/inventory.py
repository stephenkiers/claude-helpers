"""
Test units in a tree of Python test files, read from a git revision (no checkout) or from a dict of sources.

A test unit is:
- a `def test_*` function at top level, or a method named `test*` in a class (`<path>::<Class>.<name>`);
- a top-level function reached from the suite's entry code (`main()`, the `if __name__ == "__main__"` block, or
  other module-level statements) that takes no required argument and holds checks itself;
- `<path>::main`, when the entry code itself holds checks (inline checks in `main()` or at module level).

A check is an `assert`, a `<x>.test_result(name, cond, ...)` call, a unittest `self.assert*` call, a
`pytest.raises(...)` call, or a call to a `check`/`expect`/`ok`/`eq` helper.
"""
import ast
import hashlib
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Protocol, Set, Tuple, Union

FuncNode = Union[ast.FunctionDef, ast.AsyncFunctionDef]

MAIN_NAMES = ("main", "_main")
CHECK_HELPERS = frozenset(("check", "expect", "ok", "eq", "assert_in", "assert_eq", "check_eq"))


class Source(Protocol):
    """A tree of files at one revision."""

    def read(self, path: str) -> Optional[str]:
        """The file's text, or None when it does not exist."""
        ...

    def files(self, prefix: str) -> List[str]:
        """Every file path under `prefix` (a directory such as `tests/`), sorted."""
        ...


class DictSource:
    """A tree held in memory: {path: text}. Used by tests and by callers that already hold the text."""

    def __init__(self, files: Dict[str, str]) -> None:
        self._files = dict(files)

    def read(self, path: str) -> Optional[str]:
        return self._files.get(path)

    def files(self, prefix: str) -> List[str]:
        return sorted(p for p in self._files if p.startswith(prefix))


class GitError(RuntimeError):
    """A git command failed."""


def git(repo: Path, args: List[str]) -> str:
    """Run git in `repo`; return stdout without the trailing newline. Raises GitError on failure."""
    try:
        res = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitError("git %s: %s" % (" ".join(args[:2]), exc))
    if res.returncode != 0:
        raise GitError("git %s: %s" % (" ".join(args[:2]), (res.stderr.strip() or "failed").splitlines()[-1]))
    return res.stdout.rstrip("\n")


class GitSource:
    """A tree at a git revision, read with one `git cat-file --batch` process. No checkout."""

    def __init__(self, repo: Path, rev: str) -> None:
        self.repo = Path(repo)
        self.rev = git(self.repo, ["rev-parse", "--verify", "--end-of-options", rev + "^{commit}"])
        self._cache: Dict[str, Optional[str]] = {}
        self._listing: Dict[str, List[str]] = {}
        self._proc: Optional["subprocess.Popen[bytes]"] = None

    def _batch(self) -> "subprocess.Popen[bytes]":
        if self._proc is None:
            self._proc = subprocess.Popen(["git", "cat-file", "--batch"], cwd=str(self.repo),
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return self._proc

    def read(self, path: str) -> Optional[str]:
        if path in self._cache:
            return self._cache[path]
        proc = self._batch()
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(("%s:%s\n" % (self.rev, path)).encode("utf-8"))
        proc.stdin.flush()
        header = proc.stdout.readline().decode("utf-8", "replace").split()
        text: Optional[str] = None
        if len(header) == 3 and header[1] == "blob":
            data = proc.stdout.read(int(header[2]))
            proc.stdout.read(1)  # the newline after the content
            text = data.decode("utf-8", "replace")
        elif len(header) == 3:
            proc.stdout.read(int(header[2]) + 1)  # not a blob (a tree): skip it
        self._cache[path] = text
        return text

    def files(self, prefix: str) -> List[str]:
        if prefix not in self._listing:
            out = git(self.repo, ["ls-tree", "-r", "--name-only", self.rev, "--", prefix])
            self._listing[prefix] = sorted(ln for ln in out.splitlines() if ln)
        return list(self._listing[prefix])

    def close(self) -> None:
        if self._proc is not None:
            for stream in (self._proc.stdin, self._proc.stdout):
                if stream is not None:
                    stream.close()
            self._proc.wait()
            self._proc = None

    def __enter__(self) -> "GitSource":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def is_test_file(path: str) -> bool:
    """A suite file: tests/**/test_*.py."""
    p = Path(path)
    return p.parts[:1] == ("tests",) and p.name.startswith("test_") and p.suffix == ".py"


def call_name(node: ast.Call) -> str:
    """The called name's last segment: `f` for f(), `m` for a.b.m()."""
    f = node.func
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return ""


def check_of(n: ast.AST) -> Optional[ast.AST]:
    """The condition when `n` itself is a check, else None. A helper check's condition is its arguments."""
    if isinstance(n, ast.Assert):
        return n.test
    if isinstance(n, ast.Call):
        nm = call_name(n)
        if nm == "test_result" and len(n.args) > 1:
            return n.args[1]
        if nm.startswith("assert") and isinstance(n.func, ast.Attribute) and (n.args or n.keywords):
            return ast.Tuple(elts=list(n.args) + [k.value for k in n.keywords], ctx=ast.Load())
        if nm in CHECK_HELPERS and n.args:
            return ast.Tuple(elts=list(n.args), ctx=ast.Load())
        if nm == "raises" and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) \
                and n.func.value.id == "pytest" and n.args:
            return ast.Tuple(elts=list(n.args), ctx=ast.Load())
    return None


def check_conditions(node: ast.AST) -> Iterator[Tuple[ast.AST, ast.AST]]:
    """(check node, its condition) for every check under `node`."""
    for n in ast.walk(node):
        cond = check_of(n)
        if cond is not None:
            yield n, cond


def has_checks(node: ast.AST) -> bool:
    return next(check_conditions(node), None) is not None


def _hash(nodes: Iterable[ast.AST], lines: List[str]) -> str:
    """A hash of the nodes' source text with indentation and blank lines dropped (line moves do not count)."""
    h = hashlib.sha1()
    for n in nodes:
        start = min([getattr(d, "lineno", 0) for d in getattr(n, "decorator_list", [])] + [getattr(n, "lineno", 1)])
        end = getattr(n, "end_lineno", None) or start
        for ln in lines[start - 1:end]:
            ln = ln.strip()
            if ln:
                h.update(ln.encode("utf-8"))
                h.update(b"\n")
        h.update(b"\0")
    return h.hexdigest()[:16]


def _is_main_guard(node: ast.stmt) -> bool:
    return isinstance(node, ast.If) and "__main__" in ast.unparse(node.test) and "__name__" in ast.unparse(node.test)


def _span(nodes: List[ast.AST]) -> int:
    total = 0
    for n in nodes:
        start = getattr(n, "lineno", None)
        end = getattr(n, "end_lineno", None)
        if isinstance(start, int) and isinstance(end, int):
            total += end - start + 1
    return total


@dataclass
class Unit:
    """One test unit. `nodes` are the AST nodes that make up its body (one function, or the entry code)."""
    id: str
    path: str
    name: str
    body_hash: str
    lines: int
    nodes: List[ast.AST]
    cls: Optional[str] = None


@dataclass
class FileInfo:
    """One parsed file: its top-level functions and classes, and how it imports names from other modules."""
    path: str
    text: str
    tree: ast.Module
    funcs: Dict[str, FuncNode] = field(default_factory=dict)
    classes: Dict[str, Dict[str, FuncNode]] = field(default_factory=dict)
    # local name -> (module, attribute) for `from m import a as local`
    from_imports: Dict[str, Tuple[str, str]] = field(default_factory=dict)
    # local name -> module for `import m as local`
    module_aliases: Dict[str, str] = field(default_factory=dict)
    entry: List[ast.AST] = field(default_factory=list)
    lines: List[str] = field(default_factory=list)
    # module-level `NAME = <call>`: a fixture built from a function (RepoTemplate(build)) runs that function
    # when a test uses NAME, so the size rule follows the call
    fixtures: Dict[str, ast.Call] = field(default_factory=dict)

    @property
    def methods(self) -> Dict[str, List[Tuple[str, FuncNode]]]:
        """method name -> [(class, node)] across the file's classes."""
        out: Dict[str, List[Tuple[str, FuncNode]]] = {}
        for cname, meths in self.classes.items():
            for mname, node in meths.items():
                out.setdefault(mname, []).append((cname, node))
        return out


def parse_file(path: str, text: str) -> Optional[FileInfo]:
    """Parse one file. None on a syntax error."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    info = FileInfo(path=path, text=text, tree=tree, lines=text.splitlines())
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            info.funcs[node.name] = node
            if node.name in MAIN_NAMES:
                info.entry.append(node)
        elif isinstance(node, ast.ClassDef):
            info.classes[node.name] = {n.name: n for n in node.body
                                       if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            pass
        else:
            info.entry.append(node)
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        info.fixtures[target.id] = node.value
    for stmt in _statements(tree.body):
        if isinstance(stmt, ast.Import):
            for a in stmt.names:
                if a.asname:
                    info.module_aliases[a.asname] = a.name
                else:
                    top = a.name.split(".")[0]
                    info.module_aliases.setdefault(top, top)
                    info.module_aliases.setdefault(a.name, a.name)
        elif isinstance(stmt, ast.ImportFrom) and stmt.level == 0 and stmt.module:
            for a in stmt.names:
                if a.name != "*":
                    info.from_imports[a.asname or a.name] = (stmt.module, a.name)
    return info


def _statements(body: List[ast.stmt]) -> Iterator[ast.AST]:
    """Every statement (and except/case clause), nested ones included, without walking into expressions."""
    stack: List[ast.AST] = list(reversed(body))
    while stack:
        node = stack.pop()
        yield node
        for name in ("body", "orelse", "finalbody", "handlers", "cases"):
            child = getattr(node, name, None)
            if isinstance(child, list):
                stack.extend(reversed([c for c in child if isinstance(c, (ast.stmt, ast.excepthandler,
                                                                            ast.match_case))]))


def _no_required_args(fn: FuncNode) -> bool:
    a = fn.args
    positional = a.posonlyargs + a.args
    required_pos = len(positional) - len(a.defaults)
    required_kw = sum(1 for d in a.kw_defaults if d is None)
    return required_pos <= 0 and required_kw == 0


_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _words(info: FileInfo, node: ast.AST) -> Set[str]:
    """Identifiers in the node's source text (a fast stand-in for walking it for names)."""
    start, end = getattr(node, "lineno", None), getattr(node, "end_lineno", None)
    if not isinstance(start, int) or not isinstance(end, int):
        return set()
    return set(_WORD.findall("\n".join(info.lines[start - 1:end])))


def _reached_from_entry(info: FileInfo) -> List[str]:
    """Top-level function names reachable by name from the entry code, in a stable order."""
    seen: Set[str] = set()
    order: List[str] = []
    stack: List[ast.AST] = list(reversed(info.entry))
    while stack:
        node = stack.pop()
        for name in sorted(_words(info, node) & set(info.funcs)):
            if name not in seen and name not in MAIN_NAMES:
                seen.add(name)
                order.append(name)
                stack.append(info.funcs[name])
    return order


def _entry_holds_checks(info: FileInfo) -> bool:
    """True when the entry code holds checks itself, not counting the bodies of other top-level functions."""
    return any(has_checks(n) for n in info.entry)


def units_of(info: FileInfo) -> List[Unit]:
    """Every test unit in one parsed file."""
    out: List[Unit] = []
    taken: Set[str] = set()
    src_lines = info.lines

    def add(name: str, nodes: List[ast.AST], cls: Optional[str] = None) -> None:
        out.append(Unit(id="%s::%s" % (info.path, name), path=info.path, name=name, body_hash=_hash(nodes, src_lines),
                        lines=_span(nodes), nodes=nodes, cls=cls))

    for node in info.tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            add(node.name, [node])
            taken.add(node.name)
        elif isinstance(node, ast.ClassDef):
            for m in node.body:
                if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef)) and m.name.startswith("test"):
                    add("%s.%s" % (node.name, m.name), [m], cls=node.name)
    for name in _reached_from_entry(info):
        fn = info.funcs[name]
        if name not in taken and _no_required_args(fn) and has_checks(fn):
            add(name, [fn])
            taken.add(name)
    if _entry_holds_checks(info):
        add("main", list(info.entry))
    return out


def units_at(source: Source, paths: Iterable[str]) -> Dict[str, Unit]:
    """{unit id: unit} for the given suite paths at one revision. Missing or unparsable files give nothing."""
    out: Dict[str, Unit] = {}
    for path in paths:
        text = source.read(path)
        if text is None:
            continue
        info = parse_file(path, text)
        if info is None:
            continue
        for u in units_of(info):
            out[u.id] = u
    return out
