#!/usr/bin/env python3
"""Table-driven tests for scripts/flow3/light_path.py: the light review path for small tickets (#945)."""

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _test_harness import Harness  # noqa: E402

from scripts.flow3 import config, light_path  # noqa: E402

h = Harness("flow3 light path")
FULL = config.MAX_REVIEW_ROUNDS

h.test_result("the limit is 300 lines", config.LIGHT_DIFF_LINES == 300, str(config.LIGHT_DIFF_LINES))

for lines, want in ((0, True), (299, True), (300, True), (301, False), (-1, False)):
    got = light_path.is_light(lines)
    h.test_result("is_light(%d) is %s" % (lines, want), got is want, str(got))

for light, want in ((True, 1), (False, FULL)):
    got = light_path.round_cap(light)
    h.test_result("round_cap(%s) is %d" % (light, want), got == want, str(got))

for n, light, want in ((0, True, True), (1, True, True), (2, True, True), (3, True, True),
                       (0, False, False), (1, False, False), (2, False, True), (3, False, True)):
    got = light_path.is_last_round(n, light)
    h.test_result("is_last_round(%d, light=%s) is %s" % (n, light, want), got is want, str(got))

for lines, n, want in ((60, 0, True), (300, 0, True), (301, 0, False),
                       (60, 1, True), (61, 1, False), (300, 1, False), (60, 2, True), (61, 2, False)):
    got = light_path.small_panel(lines, n, 60)
    h.test_result("small_panel(%d lines, round %d) is %s" % (lines, n, want), got is want, str(got))

r0_light = {"round": 0, "size": {"lines": 40, "light": True}}
r0_full = {"round": 0, "size": {"lines": 900, "light": False}}
r0_old = {"round": 0, "size": {"lines": 40, "small": True}}
for name, rounds, cur, want in (
        ("no rounds and no current round", [], None, False),
        ("round 0 in progress, light", [], r0_light, True),
        ("round 0 in progress, full", [], r0_full, False),
        ("round 0 in progress, size not yet recorded", [], {"round": 0}, False),
        ("round 0 recorded light, round 1 in progress", [r0_light], {"round": 1, "size": {"lines": 5}}, True),
        ("round 0 recorded full, round 1 says light", [r0_full], {"round": 1, "size": {"light": True}}, False),
        ("round 0 recorded, no current round", [r0_light], None, True),
        ("an old record without light keeps the full path", [r0_old], {"round": 1}, False),
        ("a later current round is not read as round 0", [], {"round": 1, "size": {"light": True}}, False)):
    got = light_path.light_of(rounds, cur)
    h.test_result("light_of: %s" % name, got is want, str(got))

line = light_path.summary_line(123)
h.test_result("summary_line names the lines and the limit", "123" in line and "300" in line, line)
h.test_result("summary_line names one review and one fix round", "one review round" in line and "one fix round" in line,
              line)

h.summarize_and_exit()
