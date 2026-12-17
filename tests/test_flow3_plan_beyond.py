#!/usr/bin/env python3
"""Table tests for the pure decision in scripts/flow3/steps/plan_beyond.py (#1066): only a finding recommended
"fix here" becomes a card; one recommended "file it" (or with no known recommendation) is filed, "leave it" is left."""

import _test_harness  # noqa: F401  (isolates direct runs)

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _test_harness import Harness  # noqa: E402

from scripts.flow3.steps.plan_beyond import _question, decide, recommended_option  # noqa: E402

h = Harness("flow3 plan beyond-the-ticket decision")

# (recommended, decision, the card's recommended option). The synthesis's schema says fix_here / file_it /
# leave_it; the card's option ids are fix / file_it / leave. Both spellings are read.
TABLE = [
    ("fix_here", "card", "fix"),
    ("fix", "card", "fix"),
    ("file_it", "file", "file_it"),
    ("leave_it", "leave", "leave"),
    ("leave", "leave", "leave"),
    (" leave_it ", "leave", "leave"),
    (None, "file", "file_it"),
    ("", "file", "file_it"),
    ("maybe", "file", "file_it"),
]
for rec, want, want_opt in TABLE:
    b = {} if rec is None else {"recommended": rec}
    got = (decide(b), recommended_option(b))
    h.test_result("recommended %r -> %s" % (rec, want), got == (want, want_opt), repr(got))

# The leave risk is each option's own `risk`, never buried in the consequence (where a reader cuts it off).
opts = {o["id"]: o for o in _question("B1", {"leave_risk": "Anyone can read it."})["options"]}
h.test_result("leave risk is a separate field",
              opts["leave"].get("risk") == "Anyone can read it." and "Anyone" not in opts["leave"]["consequence"]
              and opts["file_it"].get("risk") == "Until that issue is done: Anyone can read it."
              and "Anyone" not in opts["file_it"]["consequence"] and "risk" not in opts["fix"], repr(opts))
bare = _question("B2", {})["options"]
h.test_result("no leave risk, no risk field", not any("risk" in o for o in bare), repr(bare))

h.summarize_and_exit()
