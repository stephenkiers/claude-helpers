#!/usr/bin/env python3
"""
Tests for #1375 T2: defuse also quotes 'Needs #N' lines, so text copied into a split ticket body cannot declare a
dependency through the Needs form.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _test_harness import Harness  # noqa: E402

from scripts.flow3.plan_split import defuse  # noqa: E402
from scripts.tower import addplan  # noqa: E402

h = Harness("flow3 plan split defuse needs")

SOURCE = "intro\nNeeds #3 and #4.\noutro"

defused = defuse(SOURCE)
h.test_result("Needs line is quoted, other lines unchanged",
              defused.split("\n") == ["intro", "> Needs #3 and #4.", "outro"], repr(defused))
h.test_result("defused Needs line declares no requirements", addplan.body_requirements(defused) == [],
              str(addplan.body_requirements(defused)))

h.summarize_and_exit()
