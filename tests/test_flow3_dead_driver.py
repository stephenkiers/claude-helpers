#!/usr/bin/env python3
"""scripts/flow3/dead_driver.py: the dead-driver rule, its reason line, and the driver.log tail (#984)."""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _tempdirs import temp_dir  # noqa: E402
from _test_harness import Harness  # noqa: E402

from scripts.flow3 import dead_driver  # noqa: E402

h = Harness("flow3 dead driver")
NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


def ago(secs: float) -> str:
    return (NOW - timedelta(seconds=secs)).isoformat()


# died(status, alive, last_event_ts, now, grace_secs) -> expected
DIED = [
    ("running, dead, old event", ("running", False, ago(3600), NOW, 120), True),
    ("running, dead, event inside the grace period", ("running", False, ago(60), NOW, 120), False),
    ("running, dead, event exactly at the grace period", ("running", False, ago(120), NOW, 120), False),
    ("running, dead, event just past the grace period", ("running", False, ago(121), NOW, 120), True),
    ("running, alive, old event", ("running", True, ago(3600), NOW, 120), False),
    ("stopped, dead, old event", ("stopped", False, ago(3600), NOW, 120), False),
    ("waiting_human, dead, old event", ("waiting_human", False, ago(3600), NOW, 120), False),
    ("merge_gate, dead, old event", ("merge_gate", False, ago(3600), NOW, 120), False),
    ("done, dead, old event", ("done", False, ago(3600), NOW, 120), False),
    ("running, dead, empty timestamp counts as old", ("running", False, "", NOW, 120), True),
    ("running, dead, unparseable timestamp counts as old", ("running", False, "yesterday", NOW, 120), True),
    ("running, alive, empty timestamp", ("running", True, "", NOW, 120), False),
    ("a naive timestamp is read as UTC", ("running", False, (NOW - timedelta(seconds=30)).replace(tzinfo=None).isoformat(),
                                          NOW, 120), False),
    ("a naive now is read as UTC", ("running", False, ago(3600), NOW.replace(tzinfo=None), 120), True),
    ("the default grace period covers a slow detached start",
     ("running", False, ago(dead_driver.GRACE_SECS - 1), NOW, dead_driver.GRACE_SECS), False),
]
for name, args, want in DIED:
    got = dead_driver.died(*args)
    h.test_result("died: %s" % name, got is want, "got %r" % got)
h.test_result("died: the default grace period is used when none is passed",
              dead_driver.died("running", False, ago(dead_driver.GRACE_SECS - 1), NOW) is False
              and dead_driver.died("running", False, ago(dead_driver.GRACE_SECS + 1), NOW) is True)

# describe(last_event, log_tail) -> substrings that must appear, substrings that must not
DESCRIBE = [
    ("a full event", {"kind": "stage_start", "stage": "implement", "ts": "2026-06-01T11:00:00.123456+00:00"}, ["x"],
     ["the driver exited without recording a stop", "last event: stage_start (implement) at 2026-06-01T11:00:00"],
     ["no output", ".123456"]),
    ("an event with no stage", {"kind": "call", "ts": "2026-06-01T11:00:00+00:00"}, ["x"],
     ["last event: call at 2026-06-01T11:00:00"], ["()"]),
    ("an event with no ts", {"kind": "transition", "stage": "plan"}, ["x"], ["last event: transition (plan)"], [" at "]),
    ("an empty event", {}, ["x"], ["the driver exited without recording a stop", "no event was recorded"],
     ["last event"]),
    ("an empty log tail", {"kind": "stage_start", "stage": "review"}, [], ["driver.log has no output"], []),
]
for name, event, tail, wants, nots in DESCRIBE:
    got = dead_driver.describe(event, tail)
    h.test_result("describe: %s" % name, all(w in got for w in wants) and not any(n in got for n in nots)
                  and "\n" not in got, got)

# log_tail(flow_path, lines, max_chars)
tmp = Path(temp_dir(prefix="flow3-dead-driver-"))
missing = tmp / "missing"
missing.mkdir()
with_log = tmp / "with-log"
with_log.mkdir()
(with_log / "driver.log").write_text("".join("line %d\n" % i for i in range(1, 41)) + "\n\n")
not_a_file = tmp / "dir-log"
(not_a_file / "driver.log").mkdir(parents=True)
bad_bytes = tmp / "bad-bytes"
bad_bytes.mkdir()
(bad_bytes / "driver.log").write_bytes(b"ok\n\xff\xfe broken\n")
LOG_TAIL = [
    ("a missing file", (missing,), {}, []),
    ("a directory, not a file", (not_a_file,), {}, []),
    ("a flow path that does not exist", (tmp / "nowhere",), {}, []),
    ("the last 15 non-empty lines by default", (with_log,), {}, ["line %d" % i for i in range(26, 41)]),
    ("a smaller line count", (with_log,), {"lines": 3}, ["line 38", "line 39", "line 40"]),
    ("zero lines", (with_log,), {"lines": 0}, []),
    ("a character cap keeps the newest whole lines", (with_log,), {"max_chars": 15}, ["line 39", "line 40"]),
    ("bytes that are not UTF-8 are replaced, not raised", (bad_bytes,), {}, ["ok", "�� broken"]),
]
for name, args, kwargs, want in LOG_TAIL:
    got = dead_driver.log_tail(*args, **kwargs)
    h.test_result("log_tail: %s" % name, got == want, "got %r" % got)

big = tmp / "big"
big.mkdir()
(big / "driver.log").write_text("x" * 100000 + "\n" + "".join("tail %d\n" % i for i in range(5)))
got = dead_driver.log_tail(big, max_chars=200)
h.test_result("log_tail: a large log is read from its end only, and the cut first line is dropped",
              got == ["tail %d" % i for i in range(5)], "got %r" % got)

h.summarize_and_exit()
