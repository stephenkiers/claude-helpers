#!/usr/bin/env python3
"""No test may start a child with an environment that drops HOME (#794).

A child without HOME falls back to the real home from the pwd database, so it escapes the temporary
HOME that isolates a suite. The check reads every ``env=`` argument in tests/*.py. A dict literal,
written inline or bound to a name, must set HOME or spread ``**os.environ``. ``dict(KEY=...)`` with
only keyword arguments counts as a dict literal. A name is resolved through the enclosing functions
before the module. Put ``# keeps-home`` on the call or on the binding when a dict is safe for a reason
the check cannot see. Not checked: an env returned by a helper call (``env=git_env()``) or any
env built by code other than those forms.
"""
import ast
import json
import os
import pwd
import subprocess
import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR))

from _test_harness import Harness  # noqa: E402

MARKER = "# keeps-home"
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def scope_nodes(scope):
    """Every node of a scope, not descending into nested functions."""
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, SCOPES):
            pending.extend(ast.iter_child_nodes(node))


def is_os_environ(node):
    return (isinstance(node, ast.Attribute) and node.attr == "environ"
            and isinstance(node.value, ast.Name) and node.value.id == "os")


def drops_home(node):
    """Whether node is a dict literal, or dict(KEY=...), with neither a HOME key nor a **os.environ spread."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
        if node.args:
            return False
        keys = {k.arg for k in node.keywords if k.arg is not None}
        spread = any(k.arg is None and is_os_environ(k.value) for k in node.keywords)
        return not spread and "HOME" not in keys
    if not isinstance(node, ast.Dict):
        return False
    return not any(is_os_environ(value) if key is None
                   else isinstance(key, ast.Constant) and key.value == "HOME"
                   for key, value in zip(node.keys, node.values))


def params_of(scope):
    if not isinstance(scope, SCOPES):
        return set()
    args = scope.args
    return {a.arg for a in args.posonlyargs + args.args + args.kwonlyargs}


def adds_home(name, nodes):
    """Whether the scope later does ``name["HOME"] = ...``."""
    for node in nodes:
        if (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store)
                and isinstance(node.value, ast.Name) and node.value.id == name):
            key = node.slice
            if type(key).__name__ == "Index":  # Python 3.8
                key = key.value
            if isinstance(key, ast.Constant) and key.value == "HOME":
                return True
    return False


def bindings(name, nodes):
    for node in nodes:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            yield node


def violations(source):
    """Line numbers of calls whose ``env=`` argument drops HOME."""
    tree = ast.parse(source)
    lines = source.splitlines()

    def marked(node):
        return any(MARKER in line for line in lines[node.lineno - 1:node.end_lineno])

    found = set()
    module_nodes = list(scope_nodes(tree))
    scopes = [tree] + [n for n in ast.walk(tree) if isinstance(n, SCOPES)]
    parent_of = {}
    for scope in scopes:
        for child in scope_nodes(scope):
            if isinstance(child, SCOPES):
                parent_of[child] = scope

    def owner_nodes(scope, name):
        """Nodes of the nearest enclosing scope that binds name, else the module's."""
        while scope is not None:
            nodes = list(scope_nodes(scope))
            if name in params_of(scope) or list(bindings(name, nodes)):
                return nodes
            scope = parent_of.get(scope)
        return module_nodes

    for scope in scopes:
        nodes = list(scope_nodes(scope))
        for call in nodes:
            if not isinstance(call, ast.Call) or marked(call):
                continue
            for keyword in call.keywords:
                if keyword.arg != "env":
                    continue
                value = keyword.value
                if drops_home(value):
                    found.add(call.lineno)
                elif isinstance(value, ast.Name):
                    where = owner_nodes(scope, value.id)
                    if not adds_home(value.id, where) and any(
                            drops_home(b.value) and not marked(b) for b in bindings(value.id, where)):
                        found.add(call.lineno)
    return sorted(found)


h = Harness("Child environments keep HOME")

# ---- T11: the check itself ---------------------------------------------------------------------------
FAILING = {
    "env={}": "run(cmd, env={})\n",
    'env={"PATH": p}': 'run(cmd, env={"PATH": p})\n',
    "a name bound to {}": "def f():\n    empty = {}\n    run(cmd, env=empty)\n",
    "a name bound in an enclosing function": ("def outer():\n    env = {}\n    def inner():\n"
                                              "        run(cmd, env=env)\n    inner()\n"),
    "dict(PATH=p)": "run(cmd, env=dict(PATH=p))\n",
}
PASSING = {
    "a dict with HOME": 'run(cmd, env={"PATH": p, "HOME": d})\n',
    "a **os.environ spread": 'run(cmd, env={**os.environ, "PATH": p})\n',
    "a name bound to a dict with HOME": 'env = {"HOME": d}\nrun(cmd, env=env)\n',
    "# keeps-home": "run(cmd, env={})  # keeps-home\n",
}
for label, snippet in FAILING.items():
    h.test_result(f"T11: {label} is flagged", bool(violations(snippet)))
for label, snippet in PASSING.items():
    h.test_result(f"T11: {label} passes", not violations(snippet), str(violations(snippet)))

offenders = [f"{path.name}:{line}" for path in sorted(TESTS_DIR.glob("*.py"))
             for line in violations(path.read_text(encoding="utf-8"))]
h.test_result("T11: no test in the repo passes an env that drops HOME", not offenders,
              ", ".join(offenders))

# ---- T12: the child of test_session_id_env_fallback --------------------------------------------------
import test_usage_gate_cli_contract as contract  # noqa: E402

captured = []
real_run = subprocess.run


def recording_run(cmd, *args, **kwargs):
    captured.append(kwargs.get("env"))
    return subprocess.CompletedProcess(cmd, 0, "USAGE-GATE: stub\n", "")


previous_sid = os.environ.get("CLAUDE_CODE_SESSION_ID")
os.environ["CLAUDE_CODE_SESSION_ID"] = "00000000-0000-4000-8000-000000000794"
subprocess.run = recording_run
try:
    contract.test_session_id_env_fallback()
finally:
    subprocess.run = real_run

h.test_result("T12: the fallback test starts one child", len(captured) == 1, str(len(captured)))
if captured:
    PROBE = ("import json, os; print(json.dumps({'home': os.environ.get('HOME'), "
             "'sid': os.environ.get('CLAUDE_CODE_SESSION_ID')}))")
    child_env = captured[0]
    probe = subprocess.run([sys.executable, "-c", PROBE], env=child_env, capture_output=True, text=True)
    seen = json.loads(probe.stdout) if probe.returncode == 0 else {}
    real_home = pwd.getpwuid(os.getuid()).pw_dir
    isolated = (os.environ.get("CLAUDE_TESTS_ISOLATED") == "1"
                and seen.get("home") == os.environ.get("HOME") and seen.get("home") != real_home)
    h.test_result("T12: the child's HOME is the isolated temp HOME", isolated,
                  f"child HOME {seen.get('home')}: {probe.stderr}")
    h.test_result("T12: the child has no CLAUDE_CODE_SESSION_ID",
                  probe.returncode == 0 and seen.get("sid") is None, str(seen.get("sid")))

if previous_sid is None:
    os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
else:
    os.environ["CLAUDE_CODE_SESSION_ID"] = previous_sid

h.summarize_and_exit()
