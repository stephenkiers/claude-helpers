#!/usr/bin/env python3
"""
flow3 #1232 slice 3: every agent prompt that receives answers tells the agent that an answer in the person's own
words is the decision, and that a doubt about it is returned as a new question, never acted on silently.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from _test_harness import Harness  # noqa: E402
from scripts.flow3 import heal  # noqa: E402

h = Harness("flow3 typed-answer prompt text")

SENTENCE = ("An answer in the person's own words is the decision. Follow it. If you disagree, doubt it, or cannot "
            "tell what it means for your work, do not override or ignore it: return a question (status needs_answers, "
            "in `questions`) that quotes their words and says what you would do instead.")

PROMPTS = ["plan_synthesis_answers", "implementer", "work_answers", "fixer", "fix_unit", "test_author", "reviewer",
           "review_carl", "fix_review"]


def flat(text: str) -> str:
    return " ".join(text.split())


missing = [name for name in PROMPTS if SENTENCE not in flat((ROOT / "prompts" / "flow3" / (name + ".md")).read_text())]
h.test_result("every prompt that receives answers carries the typed-answer sentence", not missing, str(missing))
h.test_result("the base-merge resolver's ask text (heal.sync_base, used by ship) carries it too",
              SENTENCE in flat(heal._ASK_TEXT), heal._ASK_TEXT[-400:])

if __name__ == "__main__":
    h.summarize_and_exit()
