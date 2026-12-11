#!/usr/bin/env python3
"""Why a reply on file did not release a parked flow (#984): unreleased_reason and replies_on_file."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
from _test_harness import Harness  # noqa: E402

from scripts.flow3.reply_state import replies_on_file, unreleased_reason  # noqa: E402

h = Harness("Flow v3 reply state")

BATCH = "2026-12-10T12:00:00.000000+00:00"
OLD = "20261210T115900000000Z"    # 11:59, before the batch
NEW = "20261210T120500123456Z"    # 12:05
NEWER = "20261210T121000000000Z"  # 12:10
READ_PARTIAL = {"answers": [], "directions": [], "unplaced": []}
READ_UNPLACED = {"answers": [], "directions": [], "unplaced": ["ship it on friday maybe", "and the other thing"]}

NEVER_READ = ("your reply of 12:05 UTC was saved but has not been read (the reading call is still running, or did "
              "not finish, for example a usage limit); if this note stays, send it again")

CASES = [
    ("no replies", BATCH, ["q1"], [], None),
    ("a reply older than the batch answered an earlier batch", BATCH, ["q1"], [(OLD, None)], None),
    ("a saved reply with no interpretation was never read", BATCH, ["q1"], [(NEW, None)], NEVER_READ),
    ("an interpreted reply with open cards names them", BATCH, ["q1", "q2"], [(NEW, READ_PARTIAL)],
     "your reply of 12:05 UTC left 2 question(s) open: q1, q2"),
    ("unplaced text is quoted", BATCH, ["q1"], [(NEW, READ_UNPLACED)],
     'your reply of 12:05 UTC left 1 question(s) open: q1; could not place: "ship it on friday maybe", '
     '"and the other thing"'),
    ("an interpreted reply with nothing open gives None", BATCH, [], [(NEW, READ_PARTIAL)], None),
    ("only the newest reply counts (an older unread one is superseded)", BATCH, ["q1"],
     [(NEW, None), (NEWER, READ_PARTIAL)], "your reply of 12:10 UTC left 1 question(s) open: q1"),
    ("only the newest reply counts (the newest is unread)", BATCH, ["q1"],
     [(OLD, READ_PARTIAL), (NEW, READ_PARTIAL), ("20261210T120500123457Z", None)],
     NEVER_READ),
    ("an unparseable stamp is skipped", BATCH, ["q1"], [("not-a-stamp", None)], None),
    ("an unparseable stamp beside a good one is skipped", BATCH, ["q1"],
     [(NEW, READ_PARTIAL), ("zzz", None)], "your reply of 12:05 UTC left 1 question(s) open: q1"),
    ("an unparseable batch time gives None", "garbage", ["q1"], [(NEW, None)], None),
    ("a naive batch time is read as UTC", "2026-12-10T12:00:00", ["q1"], [(NEW, None)], NEVER_READ),
]

for name, created, open_ids, replies, want in CASES:
    got = unreleased_reason(created, open_ids, replies)
    h.test_result(name, got == want, "got %r, want %r" % (got, want))

long_unplaced = {"answers": [], "directions": [], "unplaced": ["x" * 300, "y" * 50]}
got = unreleased_reason(BATCH, ["q1"], [(NEW, long_unplaced)]) or ""
quoted = got.split("could not place: ", 1)[-1]
h.test_result("the quoted unplaced text is capped near 120 characters", 0 < len(quoted) <= 130 and "..." in quoted, got)

# replies_on_file
tmp = Path(temp_dir(prefix="flow3-reply-state-"))
h.test_result("a flow with no human folder has no replies", replies_on_file(tmp) == [])
human = tmp / "human"
human.mkdir()
(human / (OLD + "-reply.md")).write_text("old\n")
(human / (OLD + "-reply.interpretation.json")).write_text(json.dumps(READ_PARTIAL))
(human / (NEW + "-reply.md")).write_text("new\n")
(human / (NEWER + "-reply.md")).write_text("newer\n")
(human / (NEWER + "-reply.interpretation.json")).write_text("{not json")
(human / (NEW + "-direction.md")).write_text("a direction, not a reply\n")
got_files = replies_on_file(tmp)
h.test_result("replies_on_file lists replies oldest first with their interpretations",
              got_files == [(OLD, READ_PARTIAL), (NEW, None), (NEWER, None)], repr(got_files))
h.test_result("replies_on_file feeds unreleased_reason",
              unreleased_reason(BATCH, ["q1"], got_files)
              == "your reply of 12:10 UTC was saved but has not been read (the reading call is still running, or did "
                 "not finish, for example a usage limit); if this note stays, send it again")

h.summarize_and_exit()
