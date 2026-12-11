#!/usr/bin/env python3
"""check_queue.status(): each live ticket is running or waiting by its own recorded limit."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="check-queue-status-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(TMP / "queue")
for _name in ("CLAUDE_CHECK_QUEUE_HELD", "CLAUDE_CHECK_MAX_CONCURRENT", "CLAUDE_CHECK_QUEUE_MAX_WAIT"):
    os.environ.pop(_name, None)

from scripts.workflow import check_queue  # noqa: E402

h = Harness("Check queue status")

repo = TMP / "repo"
subprocess.run(["git", "init", "-q", str(repo)], check=True)
key = check_queue.queue_key(repo)
state_dir = check_queue.queue_root() / key
state_dir.mkdir(parents=True, exist_ok=True)

# Every ticket belongs to this test process, so it is live. Ticket 5 has no recorded limit and falls
# back to the limit resolved for the repo (env 5).
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "5"
me = os.getpid()
started = check_queue._start_time(me)
rows = [
    ("0000000001.json", {"limit": 1}),   # position 1, limit 1: running
    ("0000000002.json", {"limit": 1}),   # position 2, limit 1: waiting
    ("0000000003.json", {"limit": 0}),   # limit 0 is opted out: running
    ("0000000004.json", {"limit": 2}),   # position 4, limit 2: waiting
    ("0000000005.json", {}),             # no recorded limit: resolved env 5, position 5: running
]
for i, (fname, extra) in enumerate(rows):
    body = {"pid": me, "started": started, "cwd": str(repo), "label": "check", "enqueued": time.time() + i}
    body.update(extra)
    (state_dir / fname).write_text(json.dumps(body))

st = check_queue.status(repo)
entry = st.get(key, {})
running = [t.get("_file") for t in entry.get("running", [])]
waiting = [t.get("_file") for t in entry.get("waiting", [])]
h.test_result("status() splits live tickets into running and waiting by each ticket's own limit",
              running == ["0000000001.json", "0000000003.json", "0000000005.json"]
              and waiting == ["0000000002.json", "0000000004.json"],
              "running=%r waiting=%r" % (running, waiting))
h.test_result("status() puts every ticket in exactly one of running or waiting",
              len(running) + len(waiting) == len(rows), "running=%r waiting=%r" % (running, waiting))

h.summarize_and_exit()
