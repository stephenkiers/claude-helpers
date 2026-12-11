#!/usr/bin/env python3
"""Tests for scripts/flow3/codepin.py: pinning a driving process to the code it started with (#984 item 4)."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _tempdirs import temp_dir  # noqa: E402
_TMP = Path(temp_dir(prefix="flow3-codepin-"))
os.environ["FLOW3_HOME"] = str(_TMP / "home")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import codepin, prompts  # noqa: E402
from scripts.flow3.steps import common  # noqa: E402

h = Harness("flow3 codepin")

# 1. updated_during_run: true only when both commits are known and differ.
for start, now, want in (("", "", False), ("abc", "", False), ("", "abc", False),
                         ("abc", "abc", False), ("abc", "def", True)):
    h.test_result("updated_during_run(%r, %r) is %s" % (start, now, want),
                  codepin.updated_during_run(start, now) is want)

# 2. stop_note: empty unless updated; names both commits (short) and the resume.
for start, now, want_note in (("", "", False), ("a" * 40, "", False), ("", "b" * 40, False),
                              ("a" * 40, "a" * 40, False), ("a" * 40, "b" * 40, True)):
    note = codepin.stop_note(start, now)
    if want_note:
        ok = ("updated during the run" in note and "a" * 12 in note and "b" * 12 in note
              and "a" * 13 not in note and "resume" in note)
    else:
        ok = note == ""
    h.test_result("stop_note(%r..., %r...) %s" % (start[:4], now[:4], "says so" if want_note else "is empty"),
                  ok, note)

# 3. checkout_head never raises, and is a commit or "".
head = codepin.checkout_head()
h.test_result("checkout_head is a hex commit or empty",
              head == "" or (len(head) >= 40 and all(c in "0123456789abcdef" for c in head)), head)

# 4. Templates: without a preload the file is read as today; after one, a change on disk is not seen.
tmpl_dir = _TMP / "prompts"
tmpl_dir.mkdir()
(tmpl_dir / "greet.md").write_text("Hello {{who}}, v1.\n", encoding="utf-8")
real_prompt_dir, real_pinned = prompts.PROMPT_DIR, codepin.PINNED_DIRS
prompts.PROMPT_DIR = tmpl_dir
try:
    codepin.clear()
    first = prompts.render("greet", who="Ann")
    (tmpl_dir / "greet.md").write_text("Hello {{who}}, v2.\n", encoding="utf-8")
    h.test_result("without a preload, render reads the file at call time",
                  first == "Hello Ann, v1.\n" and prompts.render("greet", who="Ann") == "Hello Ann, v2.\n")
    codepin.PINNED_DIRS = ((tmpl_dir, (".md",)),)
    failed = codepin.preload()
    h.test_result("preload imports every scripts.flow3 module (none failed)", failed == [], str(failed))
    h.test_result("preload imported the steps package and the workflow modules used lazily",
                  all(m in sys.modules for m in ("scripts.flow3.steps.plan", "scripts.flow3.engine",
                                                 "scripts.workflow.merge_queue", "scripts.workflow.gate_reuse")))
    h.test_result("preload never runs the command-line entry point", "scripts.flow3.__main__" not in sys.modules)
    (tmpl_dir / "greet.md").write_text("Hello {{who}}, v3.\n", encoding="utf-8")
    h.test_result("after a preload, a template changed on disk still renders the old text",
                  prompts.render("greet", who="Ann") == "Hello Ann, v2.\n")
    (tmpl_dir / "greet.md").unlink()
    h.test_result("after a preload, a template removed from disk still renders",
                  prompts.render("greet", who="Ann") == "Hello Ann, v2.\n")
    (tmpl_dir / "late.md").write_text("Late {{x}}\n", encoding="utf-8")
    h.test_result("a template not preloaded falls back to the file", prompts.render("late", x="1") == "Late 1\n")
    try:
        prompts.render("absent")
        missing_ok = False
    except FileNotFoundError:
        missing_ok = True
    h.test_result("a template neither preloaded nor on disk is still an error", missing_ok)
finally:
    prompts.PROMPT_DIR, codepin.PINNED_DIRS = real_prompt_dir, real_pinned
    codepin.clear()

# 5. Reviewer files: served from memory after a preload.
rev_dir = _TMP / "reviewers"
rev_dir.mkdir()
(rev_dir / "index.yaml").write_text("reviewers:\n  - file: pat.yaml\n    contexts: {review: {}}\n", encoding="utf-8")
(rev_dir / "pat.yaml").write_text("persona: v1\n", encoding="utf-8")
real_rev = common.REVIEWERS_DIR
common.REVIEWERS_DIR = rev_dir
codepin.PINNED_DIRS = ((rev_dir, (".yaml", ".md")),)
try:
    codepin.preload()
    (rev_dir / "pat.yaml").write_text("persona: v2\n", encoding="utf-8")
    (rev_dir / "index.yaml").write_text("reviewers: []\n", encoding="utf-8")
    entries = common.reviewers("review")
    h.test_result("after a preload, the reviewer index and persona files are the ones read at start",
                  len(entries) == 1 and common.persona_text(entries[0]) == "persona: v1\n", str(entries))
finally:
    common.REVIEWERS_DIR, codepin.PINNED_DIRS = real_rev, real_pinned
    codepin.clear()

h.summarize_and_exit()
