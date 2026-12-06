#!/usr/bin/env python3
"""
Ordering checks for the pre-warm wiring in commands/implement-with-haiku.md.

Run with: python3 tests/test_implement_with_haiku_prewarm_order.py
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from _test_harness import Harness, REPO_ROOT

DOC = REPO_ROOT / "commands" / "implement-with-haiku.md"
text = DOC.read_text()

SNAPSHOT = 'primary-checkout-drift.py" snapshot'
COMPUTE = 'implement-prewarm.py" compute'
RESOLVE = 'implement-prewarm.py" resolve'
LEDGER_APPEND = 'implement-ledger.py" append'

h = Harness("IMPLEMENT-WITH-HAIKU PREWARM ORDER TEST SUITE")


def first(needle, start=0):
    return text.find(needle, start)


snapshot = first(SNAPSHOT)
fallback = first("Single-unit fallback")
step4a = first("## Step 4a")
compute = first(COMPUTE)
gate = first("stage-begin --stage integration-gate")

for name, pos in [("snapshot", snapshot), ("fallback", fallback), ("step4a", step4a),
                  ("compute launch", compute), ("integration-gate stage-begin", gate)]:
    h.test_result(f"{name} present", pos >= 0)

if min(snapshot, fallback, step4a, compute, gate) >= 0:
    h.test_result("snapshot before Single-unit fallback", snapshot < fallback)
    h.test_result("snapshot before Step 4a", snapshot < step4a)
    h.test_result("snapshot before compute launch", snapshot < compute)
    h.test_result("compute launch before integration-gate stage-begin", compute < gate)

# resolve inside Round sizing, before that section's ledger append
sec_start = first("## Round sizing")
h.test_result("Round sizing section present", sec_start >= 0)
if sec_start >= 0:
    nxt = text.find("\n## ", sec_start + 1)
    sec_end = nxt if nxt >= 0 else len(text)
    section = text[sec_start:sec_end]
    r = section.find(RESOLVE)
    a = section.find(LEDGER_APPEND)
    h.test_result("resolve appears inside Round sizing", r >= 0)
    h.test_result("Round sizing has a ledger append", a >= 0)
    if r >= 0 and a >= 0:
        h.test_result("resolve before Round sizing ledger append", r < a)

# No fenced block mixes prewarm and ledger commands
blocks = re.findall(r"^```[^\n]*\n(.*?)^```", text, re.S | re.M)
mixed = [b for b in blocks if "implement-prewarm.py" in b and "implement-ledger.py" in b]
h.test_result("some fenced block uses implement-prewarm.py",
              any("implement-prewarm.py" in b for b in blocks))
h.test_result("no fenced block contains both prewarm and ledger", not mixed)

h.summarize_and_exit()
