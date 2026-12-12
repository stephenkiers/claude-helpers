#!/usr/bin/env python3
"""
Tests for scripts/testctl: the inform-only test guard (#1077) and the mutation run (#1097). Most guard cases run
the inventory and the signals on source strings in memory; one small git fixture covers diff mode and the CLI, and
a second (a three-function package with a plain-script suite) covers the mutation run end to end.
"""
import _test_harness  # noqa: F401  (isolates direct runs)
import ast
import contextlib
import io
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _tempdirs import temp_dir  # noqa: E402
from _test_harness import Harness  # noqa: E402

from scripts.testctl import guard, mutation, owners, signals  # noqa: E402
from scripts.testctl import __main__ as cli  # noqa: E402
from scripts.testctl.inventory import DictSource, parse_file, units_of  # noqa: E402

h = Harness("testctl")


def ids(path: str, text: str) -> List[str]:
    info = parse_file(path, text)
    return [u.id for u in units_of(info)] if info else []


def classify(files: Dict[str, str], path: str, markers: List[str] = []) -> Dict[str, Dict[str, Any]]:
    """{unit name: signals} for the units of `path`, reading helpers from `files`."""
    info = parse_file(path, files[path])
    assert info is not None
    return {r["id"].split("::", 1)[1]: r for r in guard.classify(DictSource(files), units_of(info), markers)}


# -- units -------------------------------------------------------------------------------------

h.test_result("a top-level def test_* is a unit with id <path>::<name>",
              ids("tests/test_a.py", "def test_one():\n    assert 1\n") == ["tests/test_a.py::test_one"])
h.test_result("a def test_* inside a class is a unit named Class.method",
              ids("tests/test_a.py", "class T:\n    def test_m(self):\n        self.assertEqual(1, 1)\n")
              == ["tests/test_a.py::T.test_m"])
harness_main = '''
from _test_harness import Harness
h = Harness("x")


def main():
    h.test_result("one", 1 + 1 == 2)
    h.summarize_and_exit()


if __name__ == "__main__":
    main()
'''
h.test_result("a Harness main() with inline checks is the unit <file>::main",
              ids("tests/test_b.py", harness_main) == ["tests/test_b.py::main"], repr(ids("tests/test_b.py", harness_main)))
reached = '''
h = Harness("x")


def case_one():
    h.test_result("one", 1 == 1)


def unused():
    h.test_result("never run", True)


if __name__ == "__main__":
    case_one()
'''
got = ids("tests/test_c.py", reached)
h.test_result("a function reached from the entry and holding checks is a unit; one not reached is not",
              "tests/test_c.py::case_one" in got and "tests/test_c.py::unused" not in got, repr(got))
h.test_result("a helper with no checks is not a unit",
              ids("tests/test_d.py", "def helper():\n    return 1\n\n\ndef test_x():\n    assert helper()\n")
              == ["tests/test_d.py::test_x"])

# -- size: each rule, positive and negative ------------------------------------------------------

HELPER = '''
import subprocess


def make_repo(path):
    subprocess.run(["git", "init", str(path)], check=True)
'''
SIZE_CASES = [
    ("subprocess.run is large", "import subprocess\n\n\ndef test_x():\n    assert subprocess.run(['true'])\n", True),
    ("pure arithmetic is small", "def test_x():\n    assert 1 + 1 == 2\n", False),
    ("os.system is large", "import os\n\n\ndef test_x():\n    assert os.system('true') == 0\n", True),
    ("a socket is large", "import socket\n\n\ndef test_x():\n    assert socket.socket()\n", True),
    ("a git-named helper is large", "from h import run_git\n\n\ndef test_x():\n    assert run_git('status')\n", True),
    ("a local named no_git is small",
     "def test_x(tmp):\n    no_git = tmp\n    no_git.mkdir()\n    assert no_git\n", False),
    ("building a subprocess.CompletedProcess is small",
     "import subprocess\n\n\ndef test_x():\n    assert subprocess.CompletedProcess([], 0).returncode == 0\n", False),
    ("the flow3 fake model is large", "def test_x(env):\n    env['X'] = 'flow3_fake_claude'\n    assert env\n", True),
    ("a same-file helper that runs a process is large",
     "import subprocess\n\n\ndef go():\n    subprocess.run(['true'])\n\n\ndef test_x():\n    go()\n    assert 1\n", True),
    ("an imported tests/ helper that runs git is large",
     "from _helpers import make_repo\n\n\ndef test_x(tmp):\n    make_repo(tmp)\n    assert tmp\n", True),
    ("an imported tests/ helper reached by name is large",
     "import _helpers\n\n\ndef test_x(tmp):\n    _helpers.make_repo(tmp)\n    assert tmp\n", True),
    ("a module-level fixture built from a git function is large",
     "from _helpers import make_repo\nfrom _inproc import RepoTemplate\nT = RepoTemplate(make_repo)\n\n\n"
     "def test_x(tmp):\n    T.copy(tmp)\n    assert tmp\n", True),
]
for name, src, want in SIZE_CASES:
    files = {"tests/test_s.py": src, "tests/_helpers.py": HELPER, "tests/_inproc.py": "class RepoTemplate:\n    pass\n"}
    got = classify(files, "tests/test_s.py")["test_x"]
    h.test_result("size: " + name, (got["size"] == "large") == want, repr(got))

marker_src = "from fixtures import slow_world\n\n\ndef test_x():\n    assert slow_world()\n"
h.test_result("size: a configured large marker makes a unit large, and is small without it",
              classify({"tests/test_m.py": marker_src}, "tests/test_m.py", ["slow_world"])["test_x"]["size"] == "large"
              and classify({"tests/test_m.py": marker_src}, "tests/test_m.py")["test_x"]["size"] == "small")
main_only = '''
import subprocess
h = Harness("x")


def test_slow():
    assert subprocess.run(["true"])


def main():
    test_slow()
    h.test_result("inline", 1 == 1)


if __name__ == "__main__":
    main()
'''
got = classify({"tests/test_mo.py": main_only}, "tests/test_mo.py")
h.test_result("size: main is judged by its own code, not by the test_* units it runs",
              got["main"]["size"] == "small" and got["test_slow"]["size"] == "large", repr(got))
unittest_src = '''
import subprocess
import unittest


class T(unittest.TestCase):
    def setUp(self):
        subprocess.run(["true"])

    def test_x(self):
        self.assertTrue(True)
'''
h.test_result("size: a setUp that runs a process makes each test method large",
              classify({"tests/test_u.py": unittest_src}, "tests/test_u.py")["T.test_x"]["size"] == "large")

# -- doc-only checks --------------------------------------------------------------------------

DOC_CASES = [
    ("a check on a markdown file's text is doc-only",
     "from pathlib import Path\n\n\ndef test_x():\n    text = Path('docs/USING.md').read_text()\n"
     "    assert 'merge gate' in text\n", 1),
    ("a check on a function's result is not doc-only",
     "from scripts import thing\n\n\ndef test_x():\n    assert thing.run() == 2\n", 0),
    ("a check on a .py file's text is not doc-only",
     "from pathlib import Path\n\n\ndef test_x():\n    assert 'def' in Path('scripts/a.py').read_text()\n", 0),
]
for name, src, want in DOC_CASES:
    got = classify({"tests/test_doc.py": src}, "tests/test_doc.py")["test_x"]
    h.test_result("doc-only: " + name, got["doc_only"] == want, repr(got))

# -- patches ------------------------------------------------------------------------------------

patch_src = '''
from unittest import mock
from scripts import a, b, c


def test_three():
    a.run = lambda: 1
    with mock.patch("scripts.b.go"), mock.patch.object(c, "x", 1):
        assert a.run()


def test_stdlib_only():
    with mock.patch("os.getcwd"):
        assert True
'''
got = classify({"tests/test_p.py": patch_src}, "tests/test_p.py")
h.test_result("patches: three internals patched counts 3; stdlib patches count 0",
              got["test_three"]["patches"] == 3 and got["test_stdlib_only"]["patches"] == 0, repr(got))

# -- caps: each trips at cap+1, not at cap ---------------------------------------------------------


def unit(i: int, size: str = "small", doc: int = 0, patches: int = 0) -> Dict[str, Any]:
    return {"id": "tests/test_a.py::test_%d" % i, "size": size, "why": "x" if size == "large" else "",
            "doc_only": doc, "patches": patches, "lines": 3}


def caps_of(units: List[Dict[str, Any]], test_lines: int = 0, code_lines: int = 0, misplaced: int = 0,
            reasons: Optional[Dict[str, Dict[str, str]]] = None) -> Dict[str, str]:
    mis = [owners.Misplaced("tests/test_x_%d.py" % i, "why") for i in range(misplaced)]
    report = guard.evaluate(units, [], test_lines, code_lines, mis, guard.GuardConfig(), reasons or {})
    return {k: v["status"] for k, v in report["caps"].items()}


CAP_CASES = [
    ("large", lambda n: caps_of([unit(i, "large") for i in range(n)]), 2),
    ("ratio", lambda n: caps_of([], test_lines=n), 150),
    ("owner", lambda n: caps_of([], misplaced=n), 0),
    ("doc", lambda n: caps_of([unit(i, doc=1) for i in range(n)]), 3),
    ("patch", lambda n: caps_of([unit(0, patches=n)]), 2),
]
for cap_id, at, limit in CAP_CASES:
    h.test_result("cap %s: ok at %d, over at %d" % (cap_id, limit, limit + 1),
                  at(limit)[cap_id] == "ok" and at(limit + 1)[cap_id] == "over",
                  "%r %r" % (at(limit), at(limit + 1)))
h.test_result("cap ratio: the limit is 1.5 x added code lines once that passes the floor",
              caps_of([], test_lines=300, code_lines=200)["ratio"] == "ok"
              and caps_of([], test_lines=301, code_lines=200)["ratio"] == "over")

EIGHT = {"reason": "the feature spawns a real child process end to end", "by": "human"}
SEVEN = {"reason": "the feature spawns a real child process", "by": "human"}
over_all = [unit(i, "large", doc=1, patches=3) for i in range(4)]
got = caps_of(over_all, test_lines=999, misplaced=1, reasons={"large": EIGHT})
h.test_result("an 8-word reason lifts exactly its own cap",
              got["large"] == "reasoned" and all(got[c] == "over" for c in ("ratio", "owner", "doc", "patch")), repr(got))
report = guard.evaluate([unit(i, "large") for i in range(3)], [], 0, 0, [], guard.GuardConfig(), {"large": SEVEN})
h.test_result("a 7-word reason does not lift the cap, and the line says it was ignored",
              report["caps"]["large"]["status"] == "over" and "reason ignored" in guard.cap_line("large", report["caps"]["large"]),
              guard.cap_line("large", report["caps"]["large"]))
agent = dict(EIGHT, by="agent")
report = guard.evaluate([unit(i, "large") for i in range(3)], [], 0, 0, [], guard.GuardConfig(), {"large": agent})
h.test_result("an agent's reason renders with (written by the agent)",
              guard.cap_line("large", report["caps"]["large"]).endswith("(written by the agent)"),
              guard.cap_line("large", report["caps"]["large"]))
h.test_result("render stays short: one count line, one line per cap",
              len(guard.render(guard.evaluate([], [], 0, 0, [], guard.GuardConfig(), {}))) == 1 + len(guard.CAP_IDS))

# -- config -------------------------------------------------------------------------------------

cfg = guard.parse_config({"caps": {"large": 5, "ratio": {"floor": 10}}, "large_markers": ["m"]})
h.test_result("config: caps and markers parse; an omitted ratio key keeps its default",
              cfg.caps["large"] == 5 and cfg.caps["ratio"] == {"floor": 10, "factor": 1.5} and cfg.large_markers == ("m",))
for bad, needle in [({"cap": {}}, "cap"), ({"caps": {"huge": 1}}, "huge"), ({"caps": {"large": -1}}, "large"),
                    ({"large_markers": "m"}, "large_markers")]:
    try:
        guard.parse_config(bad)
        ok = False
        msg = "no error"
    except guard.ConfigError as exc:
        ok, msg = needle in str(exc), str(exc)
    h.test_result("config: %r is an error naming %s" % (bad, needle), ok, msg)

# -- owner family --------------------------------------------------------------------------------


def misplaced(new: str, owner_lines: int, seconds: float = 0.0) -> List[str]:
    files = {"scripts/foo.py": "x = 1\n", "tests/test_foo.py": "\n" * owner_lines, new: "def test_x():\n    assert 1\n"}
    return [m.path for m in owners.misplaced_files([new], DictSource(files), {"test_foo.py": seconds})]


h.test_result("owner: a new test_foo_spec.py is misplaced (named after the pass that wrote it)",
              misplaced("tests/test_foo_spec.py", 5000) == ["tests/test_foo_spec.py"])
h.test_result("owner: a new test_foo_parsing.py is misplaced while test_foo.py is small",
              misplaced("tests/test_foo_parsing.py", 100) == ["tests/test_foo_parsing.py"])
h.test_result("owner: test_foo_parsing.py is allowed once test_foo.py is over 1,500 lines",
              misplaced("tests/test_foo_parsing.py", 1501) == [])
h.test_result("owner: test_foo_parsing.py is allowed once test_foo.py takes 60 s or more",
              misplaced("tests/test_foo_parsing.py", 100, 61.0) == [])
h.test_result("owner: a new suite with no owner suite beside it is not misplaced",
              misplaced("tests/test_bar.py", 100) == [])

# -- diff mode and the CLI, on one git fixture --------------------------------------------------

TMP = Path(temp_dir(prefix="testctl-")).resolve()
REPO = TMP / "repo"
REPO.mkdir()


def git(*args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=str(REPO),
                          check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout.strip()


def write(rel: str, text: str) -> None:
    p = REPO / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


git("init", "-q", "-b", "main")
write("scripts/foo.py", "def go():\n    return 1\n")
write("tests/test_foo.py", "import subprocess\n\n\ndef test_slow():\n    assert subprocess.run(['true'])\n\n\n"
      "def test_keep():\n    assert 1 == 1\n")
write("tests/test_moved.py", "def test_m():\n    assert 2 == 2\n")
git("add", "-A")
git("commit", "-q", "-m", "base")
base = git("rev-parse", "HEAD")
write("tests/test_foo.py", "import subprocess\n\n\ndef test_slow():\n    assert subprocess.run(['true'])\n\n\n"
      "def test_keep():\n    assert 1 == 2 - 1\n\n\ndef test_new():\n    assert 3 == 3\n")
git("mv", "tests/test_moved.py", "tests/test_renamed.py")
write("scripts/foo.py", "def go():\n    return 2\n")
git("add", "-A")
git("commit", "-q", "-m", "head")
report = guard.run_guard(REPO, base, timings={})
h.test_result("diff: only the new unit is new; an unchanged large unit does not count",
              [u["id"] for u in report["new_units"]] == ["tests/test_foo.py::test_new"] and report["large"] == [],
              json.dumps(report["new_units"]))
h.test_result("diff: a changed body counts as changed, not new",
              report["changed_units"] == ["tests/test_foo.py::test_keep"], repr(report["changed_units"]))
h.test_result("diff: a renamed file with identical units adds nothing new",
              not any("renamed" in u["id"] for u in report["new_units"]))
h.test_result("diff: the report holds the merge base, head and a scan time",
              report["base"] == base and report["head"] == git("rev-parse", "HEAD") and report["scan_seconds"] >= 0)

# three large units with distinct bodies, so only the large cap is over (not dup or shape)
write("tests/test_foo.py", (REPO / "tests/test_foo.py").read_text() + "".join(
    "\n\ndef test_p%d():\n    assert %s\n" % (i, call) for i, call in enumerate(
        ("subprocess.call(['true']) == 0", "subprocess.check_call(['true']) == 0",
         "not subprocess.check_output(['true'])"))))
git("add", "-A")
git("commit", "-q", "-m", "three large")


def run_cli(*args: str) -> Any:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        rc = cli.main(["guard", "--base", base, "--repo", str(REPO), *args])
    return rc, out.getvalue()


rc, out = run_cli("--inform")
h.test_result("cli: --inform exits 0 on a breach and prints the over cap", rc == 0 and "large  OVER (3 > 2" in out, out)
rc, out = run_cli()
h.test_result("cli: without --inform an unexplained breach exits 1", rc == 1, out)
reasons = TMP / "reasons.json"
reasons.write_text(json.dumps({"large": {"reason": "three real child processes are the whole point here",
                                         "by": "agent"}}))
rc, out = run_cli("--reasons", str(reasons), "--json")
data = json.loads(out)
h.test_result("cli: a counted reason makes the run exit 0; --json carries every key",
              rc == 0 and data["caps"]["large"]["status"] == "reasoned"
              and all(k in data for k in ("caps", "new_units", "changed_units", "large", "added_test_lines",
                                          "added_code_lines", "misplaced", "doc_only", "patch_heavy", "reasons",
                                          "nocheck", "roulette", "dup", "shape"))
              and all(data["caps"][c]["status"] == "ok" for c in ("nocheck", "roulette", "dup", "shape")),
              out[:400])
rc, out = run_cli("--inform", "--head", "no-such-rev")
h.test_result("cli: a bad revision under --inform is a one-line error and exit 0", rc == 0)

# -- assertion quality (#1096) ------------------------------------------------------------------


def checks_of(path: str, text: str) -> Dict[str, Dict[str, Any]]:
    """{unit name: {checks, unlabelled, nocheck}} for the units of one file."""
    return {k: {"checks": v["checks"], "unlabelled": v["unlabelled"], "nocheck": v["nocheck"]}
            for k, v in classify({path: text}, path).items()}


got = checks_of("tests/test_a.py", "def test_empty():\n    x = 1\n\n\ndef test_full():\n    assert 1 == 1\n")
h.test_result("nocheck: a unit with no check is flagged; one with an assert is not",
              got["test_empty"]["nocheck"] and not got["test_full"]["nocheck"], repr(got))
reported = '''
from _test_harness import Harness
h = Harness("x")
t = h.test_result


def test_returns():
    return 1 + 1 == 2, "sum"


def test_helper():
    _expect_two(2)


def _expect_two(n):
    assert n == 2


def test_alias():
    t("alias", True)


if __name__ == "__main__":
    h.test_result("returns", *test_returns())
'''
got = checks_of("tests/test_a.py", reported)
h.test_result("nocheck: a result returned to a runner, a same-file helper's check and an aliased check all count",
              not any(v["nocheck"] for v in got.values()), repr(got))
got = checks_of("tests/test_a.py", harness_main)
h.test_result("checks: a Harness main() with inline checks counts its checks",
              got["main"]["checks"] == 1 and not got["main"]["nocheck"], repr(got))

nine_bare = "def test_many():\n" + "".join("    assert %d == %d\n" % (i, i) for i in range(9))
nine_said = "def test_many():\n" + "".join("    assert %d == %d, 'step %d'\n" % (i, i, i) for i in range(9))
eight_bare = "def test_many():\n" + "".join("    assert %d == %d\n" % (i, i) for i in range(8))
bare, said, eight = (checks_of("tests/test_a.py", s)["test_many"] for s in (nine_bare, nine_said, eight_bare))
h.test_result("roulette: nine unlabelled checks count 9; labelled ones count 0; eight bare count 8",
              (bare["unlabelled"], said["unlabelled"], eight["unlabelled"]) == (9, 0, 8), repr((bare, said, eight)))
h.test_result("checks: a named test_result is labelled, a bare self.assertTrue is not, pytest.raises counts",
              checks_of("tests/test_a.py", '''
import pytest
from _test_harness import Harness
h = Harness("x")


class T:
    def test_m(self):
        h.test_result("named", True)
        self.assertTrue(True)
        self.assertEqual(1, 1, "said")
        with pytest.raises(ValueError):
            int("x")
''')["T.test_m"] == {"checks": 4, "unlabelled": 2, "nocheck": False})


def flagged(rows: List[Dict[str, Any]]) -> Dict[str, str]:
    return {k: v["status"] for k, v in guard.evaluate(rows, [], 0, 0, [], guard.GuardConfig(), {})["caps"].items()}


row = dict(unit(0), checks=0, unlabelled=0, nocheck=True)
h.test_result("cap nocheck: ok with none flagged, over at one", flagged([unit(0)])["nocheck"] == "ok"
              and flagged([row])["nocheck"] == "over")
row = dict(unit(0), checks=9, unlabelled=9, nocheck=False)
h.test_result("cap roulette: ok at 8 unlabelled checks, over at 9",
              flagged([dict(row, unlabelled=8)])["roulette"] == "ok" and flagged([row])["roulette"] == "over")


def units_in(path: str, text: str) -> List[Any]:
    info = parse_file(path, text)
    assert info is not None
    return units_of(info)


body = "    data = {'a': 1}\n    assert data['a'] == 1\n"
old = units_in("tests/test_a.py", "def test_one():\n%s\n\ndef test_two():\n%s" % (body, body))
copy = units_in("tests/test_b.py", "def test_copy():\n    \"\"\"Another name, same body.\"\"\"\n%s" % body)
other = units_in("tests/test_b.py", "def test_other():\n    data = {'a': 2}\n    assert data['a'] == 2\n")
h.test_result("dup: an existing duplicate pair is not flagged when neither is new",
              signals.dup_units([], old) == [])
h.test_result("dup: a new copy of an existing body is flagged, ignoring its name and docstring",
              [d["id"] for d in signals.dup_units(copy, old)] == ["tests/test_b.py::test_copy"])
h.test_result("dup: a body that differs only in a literal is not a duplicate", signals.dup_units(other, old) == [])
h.test_result("cap dup: ok with none, over with one",
              guard.evaluate([], [], 0, 0, [], guard.GuardConfig(), {})["caps"]["dup"]["status"] == "ok"
              and guard.evaluate([], [], 0, 0, [], guard.GuardConfig(), {},
                                 dups=signals.dup_units(copy, old))["caps"]["dup"]["status"] == "over")

three = "".join("def test_v%d():\n    assert parse('%d.0') == (%d, 0)\n\n\n" % (i, i, i) for i in range(3))
shaped = units_in("tests/test_a.py", three)
groups = signals.shape_groups(shaped[2:], shaped)
h.test_result("shape: three units that differ only in literals form one group when one is new",
              len(groups) == 1 and len(groups[0]["ids"]) == 3, repr(groups))
h.test_result("shape: two such units are not a group, nor three with none new",
              signals.shape_groups(shaped[1:2], shaped[:2]) == [] and signals.shape_groups([], shaped) == [])
mixed = units_in("tests/test_a.py", three.replace("assert parse('2.0') == (2, 0)", "assert len(parse('2.0')) == 2"))
h.test_result("shape: a unit with a different call shape breaks the group",
              signals.shape_groups(mixed[2:], mixed) == [])
report = guard.evaluate([], [], 0, 0, [], guard.GuardConfig(), {"shape": EIGHT}, shapes=groups)
h.test_result("a reason lifts the shape cap and leaves the dup cap over",
              report["caps"]["shape"]["status"] == "reasoned"
              and guard.evaluate([], [], 0, 0, [], guard.GuardConfig(), {"shape": EIGHT}, shapes=groups,
                                 dups=signals.dup_units(copy, old))["caps"]["dup"]["status"] == "over",
              repr(report["caps"]["shape"]))
h.test_result("render names each flagged unit under the cap lines",
              any("same shape: 3 units in tests/test_a.py" in line for line in guard.render(
                  guard.evaluate([], [], 0, 0, [], guard.GuardConfig(), {}, shapes=groups))))

# -- mutation (#1097) ---------------------------------------------------------------------------


def ret(annotation: str) -> str:
    fn = ast.parse("def f() -> %s:\n    pass\n" % annotation).body[0]
    assert isinstance(fn, ast.FunctionDef)
    return mutation.default_return(fn.returns)


h.test_result("mutation: the default return follows the annotation",
              [ret(a) for a in ("int", "str", "bool", "List[str]", "Dict[str, int]", "Optional[int]", "Path")]
              == ["0", '""', "False", "[]", "{}", "None", "None"])
found = [f.qualname for f, _ in mutation.find_functions(
    "scripts/m.py", "def one():\n    x = 1\n    return x\n\n\ndef stub():\n    ...\n\n\n"
    "def gen():\n    x = 1\n    yield x\n\n\nclass C:\n    def m(self) -> int:\n        y = 2\n        return y\n")]
h.test_result("mutation: functions and methods are found; stubs and generators are not", found == ["one", "C.m"],
              repr(found))

MREPO = TMP / "mrepo"
MSTORE = TMP / "mstore"
MREPO.mkdir()


def mgit(*args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=str(MREPO),
                          check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True).stdout.strip()


CALC = (
    "def add(a: int, b: int) -> int:\n    total = a + b\n    return total\n\n\n"
    "def is_big(n: int) -> bool:\n    limit = 10\n    return n > limit\n\n\n"
    "def log_it(msg: str) -> None:\n    line = msg.strip()\n    print(line)\n"
)
(MREPO / "scripts").mkdir()
(MREPO / "tests").mkdir()
(MREPO / "scripts" / "calc.py").write_text(CALC)
(MREPO / "scripts" / "util.py").write_text("def double(x: int) -> int:\n    y = x * 2\n    return y\n")
# add is checked exactly; is_big only far from its limit (the limit constant survives); log_it is called, never checked
(MREPO / "tests" / "test_calc.py").write_text(
    "import sys\nfrom pathlib import Path\nsys.path.insert(0, str(Path(__file__).resolve().parent.parent))\n"
    "from scripts import calc\nassert calc.add(2, 3) == 5\nassert calc.is_big(50) is True\n"
    "assert calc.is_big(1) is False\ncalc.log_it(' x ')\n")
mgit("init", "-q", "-b", "main")
mgit("add", "-A")
mgit("commit", "-q", "-m", "calc")
head_before = mgit("rev-parse", "HEAD")

one_module = mutation.plan_run(MREPO, TMP / "unused-store", mutation.Options(slice_modules=1))
h.test_result("mutation: a run covers only its slice of modules (scope by module)",
              sorted(one_module["functions"]) == ["scripts/calc.py::add", "scripts/calc.py::is_big",
                                                  "scripts/calc.py::log_it"]
              and one_module["coverage"] == {"modules_in_scope": 2, "modules_covered": 1},
              repr((sorted(one_module["functions"]), one_module.get("coverage"))))

first = mutation.execute(MREPO, store=MSTORE, budget_seconds=0.0, queue=False)
h.test_result("mutation: a zero budget stops cleanly after one mutant and leaves the run partial",
              first.stopped == "budget" and first.ran == 1 and first.run["status"] == "partial"
              and mutation.load_run(first.path)["status"] == "partial" and len(first.run["pending"]) > 0,
              repr((first.stopped, first.ran, first.run.get("status"))))
second = mutation.execute(MREPO, store=MSTORE, queue=False)
h.test_result("mutation: the next invocation resumes the same run file and completes it",
              second.path == first.path and second.stopped == "done" and second.run["status"] == "complete"
              and second.ran == len(first.run["pending"]) and len(second.run["invocations"]) == 2,
              repr((second.path, first.path, second.stopped, second.ran)))
summary = mutation.summarize(second.run)
survivors = {t["function"]: t["survived"] for t in summary["top_survivors"]}
h.test_result("mutation: the pseudo-tested function is reported as pseudo-tested",
              summary["pseudo_tested"] == ["scripts/calc.py::log_it"], repr(summary["pseudo_tested"]))
h.test_result("mutation: the function with a surviving constant mutant is a top survivor, not pseudo-tested",
              survivors.get("scripts/calc.py::is_big", 0) >= 1, repr(survivors))
h.test_result("mutation: the well-tested function has no survivor", "scripts/calc.py::add" not in survivors,
              repr(survivors))
h.test_result("mutation: a function no suite refers to is reported as untested, not as pseudo-tested",
              summary["untested"] == ["scripts/util.py::double"], repr(summary["untested"]))
h.test_result("mutation: the owner suite killed mutants and is the only one, so it has unique kills",
              summary["suites"].get("test_calc.py", {}).get("unique", 0) > 0 and summary["no_unique_kill"] == [],
              repr(summary["suites"]))
h.test_result("mutation: nothing under the synthetic repo is modified after the run",
              mgit("status", "--porcelain") == "" and mgit("rev-parse", "HEAD") == head_before
              and (MREPO / "scripts" / "calc.py").read_text() == CALC
              and len(mgit("worktree", "list", "--porcelain").split("worktree ")) == 2,
              mgit("worktree", "list"))

(MREPO / "scripts" / "calc.py").write_text(CALC.replace("total = a + b", "total = b + a"))
mgit("commit", "-q", "-am", "touch add")
planned = mutation.plan_run(MREPO, MSTORE, mutation.Options(slice_modules=1))
h.test_result("mutation: after a run, only functions changed since it are selected for operator mutants",
              planned["selection"] == "changed since the last run"
              and [f for f, i in planned["functions"].items() if i["selected"]] == ["scripts/calc.py::add"]
              and sorted(planned["functions"]) == ["scripts/calc.py::add", "scripts/calc.py::is_big",
                                                   "scripts/calc.py::log_it"],
              repr((planned["selection"], planned["functions"])))

prio: List[int] = []


@contextlib.contextmanager
def fake_slot(cwd: Any, label: str = "", priority: int = 0, **kw: Any) -> Any:
    prio.append(priority)
    yield {"CLAUDE_CHECK_QUEUE_HELD": "1"}


from scripts.workflow import check_queue  # noqa: E402

real_slot = check_queue.slot
check_queue.slot = fake_slot  # type: ignore[assignment]
try:
    with mutation.low_priority_turn(MREPO, True) as held_env:
        pass
finally:
    check_queue.slot = real_slot  # type: ignore[assignment]
h.test_result("mutation: suites run under a low-priority turn of the repo's check queue",
              prio == [check_queue.PRIORITY_LOW] and held_env == {"CLAUDE_CHECK_QUEUE_HELD": "1"}, repr(prio))

out = io.StringIO()
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
    rc = cli.main(["mutation", "--repo", str(MREPO), "--store", str(MSTORE), "--report"])
h.test_result("cli: mutation --report prints the newest run without running anything",
              rc == 0 and "pseudo-tested functions" in out.getvalue() and "scripts/calc.py::log_it" in out.getvalue(),
              out.getvalue()[:400])
out = io.StringIO()
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
    rc = cli.main(["mutation", "--repo", str(MREPO), "--store", str(MSTORE), "--report", "--json"])
data = json.loads(out.getvalue())
h.test_result("cli: mutation --report --json carries the summary and the run file",
              rc == 0 and data["pseudo_tested"] == ["scripts/calc.py::log_it"] and data["file"].endswith(".json"),
              out.getvalue()[:400])

# -- perf ---------------------------------------------------------------------------------------

big = {"tests/test_f%03d.py" % i: "".join("def test_%d():\n    assert %d == %d\n\n\n" % (j, j, j) for j in range(10))
       for i in range(200)}
src = DictSource(big)
started = time.monotonic()
all_units = [u for p in big for u in units_of(parse_file(p, big[p]))]  # type: ignore[arg-type]
guard.classify(src, all_units)
elapsed = time.monotonic() - started
h.test_result("perf: 200 files, 2,000 units classify in under 20 s (%.2f s)" % elapsed,
              len(all_units) == 2000 and elapsed < 20.0)
h.test_result("signals module exposes the default markers", "flow3_fake_claude" in signals.DEFAULT_LARGE_MARKERS)

h.summarize_and_exit()
