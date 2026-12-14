#!/usr/bin/env python3
"""Tests for scripts/flow3/stakes.py: which questions the driver may settle on stakes alone (#1118)."""

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import stakes  # noqa: E402

h = Harness("flow3 stakes")

LOW = SimpleNamespace(cfg=SimpleNamespace(questions_stakes="low"))
OFF = SimpleNamespace(cfg=SimpleNamespace(questions_stakes="off"))
CHANGED = ["a.py", "./b.py"]


def item(kind="architecture", *findings):
    return {"kind": kind, "findings": list(findings)}


def f(sev="low", file="a.py", **extra):
    doc = {"severity": sev, "file": file, "lens": "Uncle Bob"}
    doc.update(extra)
    return doc


h.test_result("a low finding in a changed file is low stakes, with a reason naming both",
              stakes.low_stakes(item("architecture", f()), LOW, CHANGED)
              == "low severity, in a.py, which this ticket changes")
h.test_result("several findings: every severity and file are named once",
              stakes.low_stakes(item("detail", f("low"), f("nit", "./b.py"), f("low")), LOW, CHANGED)
              == "low/nit severity, in a.py, b.py, which this ticket changes")

NOT_LOW = [
    ("a critical finding", item("architecture", f("critical"))),
    ("a high finding", item("architecture", f("high"))),
    ("a medium finding", item("architecture", f("medium"))),
    ("a low finding beside a high one", item("architecture", f(), f("high"))),
    ("a security lens", item("architecture", f(lens="Security Sage"))),
    ("a security flag", item("architecture", f(security=True))),
    ("a security category", item("architecture", f(category="Security"))),
    ("a risk question", item("risk", f())),
    ("a purpose question", item("purpose", f())),
    ("a file this ticket does not change", item("architecture", f(file="z.py"))),
    ("a finding with no file", item("architecture", f(file=""))),
    ("no findings", item("architecture")),
    ("a finding with no severity (#1117 F39)", item("architecture", f(""))),
    ("a finding with an unknown severity (#1117 F39)", item("architecture", f("urgent"))),
]
for name, it in NOT_LOW:
    h.test_result("not low stakes: %s" % name, stakes.low_stakes(it, LOW, CHANGED) is None)
h.test_result("#1117 F39: a minor finding counts as low, as finding_route.is_low does for routing",
              stakes.low_stakes(item("detail", f("Minor ")), LOW, CHANGED)
              == "minor severity, in a.py, which this ticket changes")

# One security predicate (#1117): each signal alone makes a finding security-flagged, and so never low stakes.
for name, sig in (("lens only", {"lens": "Security Sage"}), ("flag only", {"security": True}),
                  ("category only", {"category": " Security "})):
    fnd = f(**sig)
    h.test_result("is_security: %s" % name,
                  stakes.is_security(fnd) and stakes.low_stakes(item("architecture", fnd), LOW, CHANGED) is None)
h.test_result("is_security: a plain finding is not security-flagged",
              not stakes.is_security(f(security=False, category="style")))

h.test_result("questions.stakes off: nothing is low stakes",
              stakes.low_stakes(item("architecture", f()), OFF, CHANGED) is None)
h.test_result("no changed files: nothing is low stakes",
              stakes.low_stakes(item("architecture", f()), LOW, None) is None)

h.summarize_and_exit()
