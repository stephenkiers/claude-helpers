#!/usr/bin/env python3
"""Spec test: the 'call' event says whether the reply parsed and whether the call timed out.

Run with: python3 tests/test_flow3_runner_call_fields_blind.py
"""
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).parent))

from _test_harness import Harness, REPO_ROOT  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

sys.path.insert(0, str(REPO_ROOT))
from scripts.flow3 import runner  # noqa: E402
from scripts.flow3.types import CallSpec  # noqa: E402

FAKE = REPO_ROOT / "tests" / "flow3_fake_claude.py"


class Sink:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.events: List[Dict[str, Any]] = []

    def next_call_dir(self, role: str) -> Path:
        d = self.root / "calls" / ("001-%s" % role)
        d.mkdir(parents=True)
        return d

    def event(self, kind: str, **fields: Any) -> None:
        self.events.append(dict(kind=kind, **fields))


def main() -> None:
    h = Harness("Flow v3 runner: call event parsed and timed_out")
    tmp = Path(temp_dir(prefix="flow3-call-fields-"))
    work = tmp / "work"
    work.mkdir()
    script = tmp / "script.json"
    script.write_text(json.dumps({"calls": [{"mode": "hang", "seconds": 30}]}))
    os.environ["FLOW3_HOME"] = str(tmp / "home")
    os.environ["FLOW3_CLAUDE_BIN"] = str(FAKE)
    os.environ["FLOW3_FAKE_SCRIPT"] = str(script)
    os.environ["FLOW3_FAKE_LOG"] = str(tmp / "log.jsonl")
    os.environ.pop("FLOW3_SLOTS", None)

    sink = Sink(tmp / "flow")
    result = runner.run(CallSpec(role="judge", prompt="do the thing", schema={}, cwd=work,
                                 label="L1", timeout_secs=1), sink)

    h.test_result("the call timed out with nothing to parse",
                  result.timed_out is True and result.parsed is False, repr(result))
    calls = [e for e in sink.events if e["kind"] == "call"]
    h.test_result("call event has parsed false", len(calls) == 1 and calls[0].get("parsed") is False, str(calls))
    h.test_result("call event has timed_out true", len(calls) == 1 and calls[0].get("timed_out") is True, str(calls))

    h.summarize_and_exit()


if __name__ == "__main__":
    main()
