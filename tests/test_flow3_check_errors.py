#!/usr/bin/env python3
"""The first error lines of a red check's output, for a stop when no failed test is named (#696)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402
from scripts.flow3.check_errors import error_lines, first_errors  # noqa: E402

h = Harness("Flow v3 check error lines")

MYPY = ("scripts/a.py:12: error: Incompatible return value type (got \"int\", expected \"str\")  [return-value]\n"
        "scripts/a.py:12: note: See https://mypy.rtfd.io\n"
        "scripts/b.py:3:5: error: Name \"x\" is not defined  [name-defined]\n"
        "Found 2 errors in 2 files (checked 40 source files)\n")
RUFF = ("scripts/a.py:1:8: F401 [*] `os` imported but unused\n"
        "scripts/b.py:9:1: E722 Do not use bare `except`\n"
        "Found 2 errors.\n[*] 1 fixable with the `--fix` option.\n")
RUFF_FULL = ("F401 [*] `os` imported but unused\n --> scripts/a.py:1:8\n  |\n1 | import os\n  |        ^^\n"
             "Found 1 error.\n")
TSC = ("src/app.ts(3,7): error TS2322: Type 'number' is not assignable to type 'string'.\n"
       "src/app.ts(9,1): error TS2304: Cannot find name 'foo'.\n")
TSC_PRETTY = ("src/app.ts:3:7 - error TS2322: Type 'number' is not assignable to type 'string'.\n\n"
              "3 const a: string = 1;\n        ~\n\nFound 1 error in src/app.ts:3\n")
GCC = ("main.c: In function 'main':\n"
       "main.c:4:5: error: 'y' undeclared (first use in this function)\n"
       "main.c:5:1: warning: control reaches end of non-void function\n"
       "make: *** [Makefile:2: main] Error 1\n")
RUSTC = ("   Compiling demo v0.1.0\n"
         "error[E0425]: cannot find value `x` in this scope\n"
         " --> src/main.rs:2:20\n  |\n2 |     println!(\"{}\", x);\n  |                    ^ not found\n\n"
         "error: could not compile `demo` (bin \"demo\") due to 1 previous error\n")
TRACEBACK = ("Traceback (most recent call last):\n  File \"tests/run_all.py\", line 3, in <module>\n"
             "    import yaml\nModuleNotFoundError: No module named 'yaml'\n")
SYNTAX = ("  File \"scripts/a.py\", line 4\n    def f(:\n          ^\nSyntaxError: invalid syntax\n")
PLAIN_ERROR = "Running lint\nerror: shellcheck is not installed\nERROR: the config file is missing\n"
ANSI = "\x1b[1mscripts/a.py:12:\x1b[0m \x1b[31merror:\x1b[0m Name \"x\" is not defined\n"
LONG = "scripts/a.py:1: error: " + "x" * 300 + "\n"
DUPES = "Error: no config\nError: no config\nError: no config\nError: no token\n"
MANY = "".join("scripts/a.py:%d: error: e%d\n" % (i, i) for i in range(1, 8))
SUMMARY_ONLY = "Found 3 errors in 1 file (checked 2 source files)\nmake: *** [all] Error 2\n"
SUMMARY_THEN_ERROR = "Found 1 error.\nscripts/a.py:1: error: bad\n"
GITHUB = "##[error]Process completed with exit code 1.\n"

CASES = [
    ("mypy", MYPY, ["scripts/a.py:12: error: Incompatible return value type (got \"int\", expected \"str\")  [return-value]",
                    "scripts/b.py:3:5: error: Name \"x\" is not defined  [name-defined]"]),
    ("ruff concise", RUFF, ["scripts/a.py:1:8: F401 [*] `os` imported but unused",
                            "scripts/b.py:9:1: E722 Do not use bare `except`"]),
    ("ruff full: header joined with its --> line", RUFF_FULL, ["F401 [*] `os` imported but unused --> scripts/a.py:1:8"]),
    ("tsc", TSC, ["src/app.ts(3,7): error TS2322: Type 'number' is not assignable to type 'string'.",
                  "src/app.ts(9,1): error TS2304: Cannot find name 'foo'."]),
    ("tsc pretty", TSC_PRETTY, ["src/app.ts:3:7 - error TS2322: Type 'number' is not assignable to type 'string'."]),
    ("gcc: errors only, no warning or make summary", GCC, ["main.c:4:5: error: 'y' undeclared (first use in this function)"]),
    ("rustc: error[E..] joined with its --> line, no could-not-compile summary", RUSTC,
     ["error[E0425]: cannot find value `x` in this scope --> src/main.rs:2:20"]),
    ("python traceback: the final exception line", TRACEBACK, ["ModuleNotFoundError: No module named 'yaml'"]),
    ("python SyntaxError", SYNTAX, ["SyntaxError: invalid syntax"]),
    ("error: and ERROR: lines", PLAIN_ERROR, ["error: shellcheck is not installed", "ERROR: the config file is missing"]),
    ("ANSI colour codes are stripped first", ANSI, ["scripts/a.py:12: error: Name \"x\" is not defined"]),
    ("duplicates are dropped", DUPES, ["Error: no config", "Error: no token"]),
    ("the limit holds", MANY, ["scripts/a.py:1: error: e1", "scripts/a.py:2: error: e2", "scripts/a.py:3: error: e3"]),
    ("summary-only output falls back to its summaries", SUMMARY_ONLY,
     ["Found 3 errors in 1 file (checked 2 source files)", "make: *** [all] Error 2"]),
    ("a summary never displaces a real error", SUMMARY_THEN_ERROR, ["scripts/a.py:1: error: bad"]),
    ("the GitHub process summary is a summary", GITHUB, ["##[error]Process completed with exit code 1."]),
    ("no error lines", "boom\nall good\nwarning: something\n", []),
    ("empty output", "", []),
]

for label, output, want in CASES:
    got = error_lines(output)
    h.test_result("error_lines: %s" % label, got == want, "got %r" % got)

long_got = error_lines(LONG)
h.test_result("error_lines cuts each line to 160 characters",
              len(long_got) == 1 and len(long_got[0]) == 160 and long_got[0].startswith("scripts/a.py:1: error: x"),
              repr(long_got))
h.test_result("error_lines honours a smaller limit", error_lines(MANY, limit=1) == ["scripts/a.py:1: error: e1"])

FIRST = [
    ("two errors", RUFF, "First errors: scripts/a.py:1:8: F401 [*] `os` imported but unused; "
                         "scripts/b.py:9:1: E722 Do not use bare `except`."),
    ("three errors", MANY, "First errors: scripts/a.py:1: error: e1; scripts/a.py:2: error: e2; scripts/a.py:3: error: e3."),
    ("nothing found", "boom\n", ""),
]
for label, output, want in FIRST:
    got = first_errors(output)
    h.test_result("first_errors: %s" % label, got == want, "got %r" % got)

h.summarize_and_exit()
