#!/usr/bin/env python3
"""The 'call' event says how long the call really took, and how much of that the machine slept."""
import _test_harness  # noqa: F401  (isolates direct runs)

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent))

from _test_harness import Harness, REPO_ROOT  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

sys.path.insert(0, str(REPO_ROOT))
from scripts.flow3 import runner  # noqa: E402
from scripts.flow3.types import CallSpec  # noqa: E402


class Sink:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.events: List[Dict[str, Any]] = []

    def next_call_dir(self, role: str) -> Path:
        d = self.root / "calls" / ("%03d-%s" % (len(self.events) + 1, role))
        d.mkdir(parents=True)
        return d

    def event(self, kind: str, **fields: Any) -> None:
        self.events.append(dict(kind=kind, **fields))


def main() -> None:
    h = Harness("Flow v3 runner: call wall time and sleep")
    tmp = Path(temp_dir(prefix="flow3-call-timing-"))
    work = tmp / "work"
    work.mkdir()
    script = tmp / "script.json"
    script.write_text(json.dumps({"calls": [{}, {}]}))
    os.environ["FLOW3_HOME"] = str(tmp / "home")
    os.environ["FLOW3_CLAUDE_BIN"] = str(REPO_ROOT / "tests" / "flow3_fake_claude.py")
    os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
    os.environ["FLOW3_FAKE_LOG"] = str(tmp / "log.jsonl")
    os.environ.pop("FLOW3_SLOTS", None)
    sink = Sink(tmp / "flow")
    spec = CallSpec(role="judge", prompt="p", schema={}, cwd=work, label="L1")

    runner.run(spec, sink)
    awake = sink.events[-1]
    h.test_result("an awake call records wall time and no sleep",
                  awake["wall_ms"] > 0 and awake["slept_ms"] == 0 and awake["api_retries"] == 0
                  and awake["slot_wait_ms"] >= 0, str(awake))

    # A 600s nap: the wall clock moves on, the awake clock does not.
    real = time.time
    ticks = iter([0.0])  # the first read is the launch; every later one is 600s further on
    with mock.patch.object(runner.time, "time", lambda: real() + next(ticks, 600.0)):
        launched = runner._launch([sys.executable, "-c", "pass"], spec, 30)
    h.test_result("a nap during the call is recorded as sleep",
                  599000 <= launched["slept_ms"] <= 601000 and launched["wall_ms"] >= launched["slept_ms"],
                  str(launched))

    h.summarize_and_exit()


if __name__ == "__main__":
    main()
