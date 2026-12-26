#!/usr/bin/env python3
"""The Mac is held awake while flow3 works, and sleep between events reaches the telemetry."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _test_harness  # noqa: E402

sys.path.insert(0, str(_test_harness.REPO_ROOT))

import json  # noqa: E402
import os  # noqa: E402
import time  # noqa: E402
from unittest import mock  # noqa: E402

from _tempdirs import temp_dir  # noqa: E402
from scripts.flow3 import awake, cli  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402

h = _test_harness.Harness("Flow v3: keeping the Mac awake")


def check(name, ok, detail=""):
    h.test_result(name, bool(ok), str(detail))


tmp = Path(temp_dir(prefix="flow3-awake-"))
fake = tmp / "caffeinate"
fake.write_text('#!/bin/sh\necho "$@" > "%s"\n' % (tmp / "args"))
fake.chmod(0o755)
with mock.patch.dict(os.environ, {"CLAUDE_CAFFEINATE": "1", "CLAUDE_CAFFEINATE_BIN": str(fake)}):
    proc = awake.hold()
    if proc is not None:
        proc.wait(timeout=10)
args = (tmp / "args").read_text().split() if (tmp / "args").exists() else []
check("hold runs caffeinate tied to this process", args == ["-i", "-s", "-w", str(os.getpid())], args)
with mock.patch.dict(os.environ, {"CLAUDE_CAFFEINATE": "0", "CLAUDE_CAFFEINATE_BIN": str(fake)}):
    check("the off switch wins", awake.hold() is None)

with mock.patch.object(awake, "hold") as held:
    cli.main(["status"])
    check("a reading command holds nothing", held.call_count == 0, held.call_count)
    cli.main(["drive", "nobody/nothing", "1", "resume"])
    check("a working command holds the Mac awake", held.call_count == 1, held.call_count)

flow = FlowDir(Path(temp_dir(prefix="flow3-awake-")))
awake.slept_since_last_event()
real = time.time
with mock.patch.object(awake.time, "time", lambda: real() + 600):
    flow.event("check")
flow.event("check")
rows = [json.loads(line) for line in (flow.path / "events.jsonl").read_text().splitlines()]
check("sleep between events is stamped on the next one", abs(rows[0].get("slept_before_ms", 0) - 600000) < 5000, rows[0])
check("an awake gap is not stamped", "slept_before_ms" not in rows[1], rows[1])

h.summarize_and_exit()
