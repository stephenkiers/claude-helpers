#!/usr/bin/env python3
"""
Tests for a worker that is blocked because it has no shell (scripts/flow3/heal.py blocked_stop).
A `needs: shell` stop is the plan's fault, not the environment's: it is classed `implement` and its
text says to re-plan. Also checks the plan_synthesis prompt tells the planner not to put run steps in units.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-blocked-shell-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import heal, schemas  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

h = Harness("flow3 blocked shell")

_flow = FlowDir.create("blockedshell", 1, "Blocked shell", TMP)
CTX = SimpleNamespace(flow=_flow)


def stop(role: str, needs: str, what: str, reason: str) -> "heal.Blocked":
    out = {"status": "blocked", "summary": "blocked",
           "blocked": {"needs": needs, "what": what, "reason": reason}}
    return heal.blocked_stop(CTX, role, out, None, [])  # type: ignore[arg-type]


# T1
s = stop("implementer", "shell", "cargo test x200", "I have no shell.")
h.test_result("T1: shell stop is class implement", s.cls == "implement", s.cls)
h.test_result("T1: needs is shell and not resumable", s.needs == "shell" and s.resumable is False)
for word in ("plan", "re-plan", "cargo test x200", "I have no shell."):
    h.test_result("T1: reason contains %r" % word, word in s.reason, s.reason)
h.test_result("T1: reason does not say environment", "environment" not in s.reason, s.reason)

# T2
s = stop("fixer", "shell", "git merge origin/main", "I cannot run git.")
h.test_result("T2: fixer shell stop is class implement", s.cls == "implement", s.cls)
h.test_result("T2: fixer shell stop says re-plan", "re-plan" in s.reason, s.reason)

# T3
h.test_result("T3: every BLOCKED_NEEDS value is a 3-tuple of strings",
              all(isinstance(v, tuple) and len(v) == 3 and all(isinstance(x, str) for x in v)
                  for v in heal.BLOCKED_NEEDS.values()), str(heal.BLOCKED_NEEDS))
shell = heal.BLOCKED_NEEDS["shell"]
h.test_result("T3: shell class is implement", shell[0] == "implement", str(shell))
h.test_result("T3: shell fix sentence is non-empty and says re-plan",
              bool(shell[2]) and "re-plan" in shell[2], str(shell))

# T4
EXPECT = {
    "environment": ("environment", "a change to the environment (a tool, a dependency or a setting)"),
    "other_file": ("implement", "a change in a file it may not edit"),
    "human": ("human", "a decision from a person"),
}
for need, (cls, phrase) in EXPECT.items():
    h.test_result("T4: BLOCKED_NEEDS[%s] is (class, phrase, '')" % need,
                  heal.BLOCKED_NEEDS[need] == (cls, phrase, ""), str(heal.BLOCKED_NEEDS[need]))
    s = stop("implementer", need, "X", "Y.")
    want = 'the implementer cannot finish from here: it needs %s (X). It said: "Y."' % phrase
    h.test_result("T4: %s stop class" % need, s.cls == cls, s.cls)
    h.test_result("T4: %s stop reason is unchanged" % need, s.reason == want, s.reason)

# T5
h.test_result("T5: heal and schemas BLOCKED_NEEDS keys match",
              set(heal.BLOCKED_NEEDS) == set(schemas.BLOCKED_NEEDS))

# T6
s = stop("implementer", "shell", "cargo test", "very long. " * 60)
h.test_result("T6: the long shell reason is capped", len(s.reason) <= 301, str(len(s.reason)))
h.test_result("T6: the capped shell reason still says re-plan", "re-plan" in s.reason, s.reason)
h.test_result("T6: the fix sentence comes before the quote",
              s.reason.find("re-plan") < s.reason.find("It said:"), s.reason)

# T6b: a long `what` must not squeeze out the worker's quote (the quote reservation)
FIX = "Drop or move that step with `flow3 say <issue>` and resume, or abandon and re-plan; the setup is not at fault."
s = stop("implementer", "shell", "x" * 300, "very long. " * 60)
h.test_result("T6b: long what and long reason stay within 300 chars", len(s.reason) <= 300, str(len(s.reason)))
h.test_result("T6b: the full fix sentence is present", FIX in s.reason, s.reason)
quote = s.reason.split('It said: "', 1)[1] if 'It said: "' in s.reason else ""
h.test_result("T6b: at least about 59 chars of the quote follow 'It said: \"'", len(quote) >= 59, repr(quote))

# T6c: a short reason reserves only its own length, so the `what` keeps the rest of the room
said = "I cannot run it."
s = stop("implementer", "shell", "x" * 300, said)
h.test_result("T6c: long what and short reason stay within 300 chars", len(s.reason) <= 300, str(len(s.reason)))
h.test_result("T6c: the full short reason is quoted", s.reason.endswith('It said: "%s"' % said), s.reason)
h.test_result("T6c: the fix sentence is present", FIX in s.reason, s.reason)
what_text = s.reason[s.reason.index(" (") + 2:s.reason.index("). " + FIX)] if ("). " + FIX) in s.reason else ""
h.test_result("T6c: what gets more than a 60-char reserve when the reason is short", len(what_text) > 60,
              str(len(what_text)))

# T7
text = (ROOT / "prompts" / "flow3" / "plan_synthesis.md").read_text()
low = text.lower()
h.test_result("T7: prompt says unit steps are file edits only", "file edits only" in low or "only file edits" in low)
h.test_result("T7: prompt mentions 'no shell'", "no shell" in low)
h.test_result("T7: the 'Steps are file edits only' rule names `test_spec` and the check stage",
              any("`test_spec`" in ln and "check stage" in ln
                  for ln in text.splitlines() if "Steps are file edits only" in ln))
why_ok = any(re.search(r"shell|run", text[m.start():m.start() + 400], re.I)
             for m in re.finditer(r"^\s*(?:[-*]\s*)?Why:", text, re.M)
             if "shell" in text[max(0, m.start() - 600):m.start() + 400].lower())
h.test_result("T7: a 'Why:' line explains the no-shell rule", why_ok)

h.summarize_and_exit()
