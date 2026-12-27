#!/usr/bin/env python3
"""Tower command queue: the four human-step commands, and no pasted result left in the store (T29)."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-commands-steps-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["HOME"] = str(TMP / "userhome")
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import human_steps  # noqa: E402
from scripts.tower import commands  # noqa: E402

HOME = Path(os.environ["TOWER_HOME"])
h = Harness("Tower human-step commands")

STEP = human_steps.step_id("Create the API key", "the key id", "before_build")
MARK = "pasted-value-7f3a9c41"
VALID = {
    "step_done": {"repo": "r", "issue": 1, "step": STEP, "result": MARK},
    "step_drop": {"repo": "r", "issue": 1, "step": STEP, "reason": "not needed", "outcome": "finished"},
    "step_reopen": {"repo": "r", "issue": 1, "step": STEP},
    "step_confirm": {"repo": "r", "issue": 1, "keep": [STEP], "build": "steps_only"},
}
_n = [0]


def fresh() -> str:
    _n[0] += 1
    return "repo%d" % _n[0]


def files_under(repo):
    d = HOME / repo
    return [p for p in d.rglob("*") if p.is_file()] if d.exists() else []


def leaks(repo):
    return [str(p.relative_to(HOME)) for p in files_under(repo) if MARK.encode() in p.read_bytes()]


def accepted(kind, payload):
    repo = fresh()
    try:
        commands.submit(repo, kind, dict(payload))
    except ValueError as exc:
        h.test_result("%s accepts %r" % (kind, payload), False, str(exc))
        return
    h.test_result("%s accepts %r" % (kind, payload), len(commands.pending(repo)) == 1)


# --- good payloads ---
for kind, payload in VALID.items():
    accepted(kind, payload)
accepted("step_done", {"repo": "r", "issue": 1, "step": STEP})
accepted("step_drop", {"repo": "r", "issue": 1, "step": STEP, "reason": "not needed"})
accepted("step_drop", dict(VALID["step_drop"], outcome="not_happening"))
accepted("step_confirm", dict(VALID["step_confirm"], keep=[], build="build"))
accepted("step_confirm", dict(VALID["step_confirm"], build="dont_build"))

# --- bad payloads: (kind, field, bad value); MISSING removes the field ---
MISSING = object()
BAD = [(kind, field, MISSING) for kind, fields in (
    ("step_done", ("issue", "step")),
    ("step_drop", ("issue", "step", "reason")),
    ("step_reopen", ("issue", "step")),
    ("step_confirm", ("issue", "keep", "build")),
) for field in fields]
BAD += [(kind, "issue", "1") for kind in VALID]
BAD += [(kind, "step", bad) for kind in ("step_done", "step_drop", "step_reopen") for bad in ("", 7)]
BAD += [
    ("step_done", "result", 7),
    ("step_done", "result", [MARK]),
    ("step_drop", "reason", ""),
    ("step_drop", "reason", 7),
    ("step_drop", "outcome", "abandoned"),
    ("step_confirm", "keep", STEP),
    ("step_confirm", "keep", [7]),
    ("step_confirm", "build", "maybe"),
]
for kind, field, bad in BAD:
    payload = dict(VALID[kind])
    if bad is MISSING:
        del payload[field]
    else:
        payload[field] = bad
    repo = fresh()
    try:
        commands.submit(repo, kind, payload)
        refused = False
    except ValueError:
        refused = True
    h.test_result("%s with %s=%s is refused, nothing written" % (kind, field, "missing" if bad is MISSING else repr(bad)),
                  refused and files_under(repo) == [])


# --- the pasted result does not outlive the command ---
def claimed():
    repo = fresh()
    cid = commands.submit(repo, "step_done", dict(VALID["step_done"]))
    row = commands.claim_one(repo) or {}
    h.test_result("the claimed step_done hands the result to the orchestrator",
                  (row.get("payload") or {}).get("result") == MARK, repr(row))
    return repo, cid


def check_clean(label, repo, cid, want):
    got = (commands.status(repo, cid) or {}).get("status")
    h.test_result("no result left in the store after %s" % label, got == want and leaks(repo) == [],
                  "status=%r leaks=%r" % (got, leaks(repo)))


for label, outcome, want in (("success", {"ok": True}, "ok"),
                             ("an error", {"ok": False, "error": "refused"}, "error"),
                             ("a dry run", {"ok": True, "gateway": {"dry_run": True}}, "dry_run")):
    repo, cid = claimed()
    commands.complete(repo, cid, outcome)
    check_clean(label, repo, cid, want)

repo, cid = claimed()
commands.recover_running(repo)
check_clean("an interrupted run", repo, cid, "error")

repo = fresh()
cid = commands.submit(repo, "step_done", dict(VALID["step_done"]))
commands.complete(repo, cid, {"ok": True})
check_clean("finishing while still pending", repo, cid, "ok")

repo = fresh()
cid = commands.submit(repo, "step_done", dict(VALID["step_done"]), ttl_secs=1)
commands.claim_one(repo, now_ns=10 ** 19)
check_clean("expiry", repo, cid, "expired")

# rejected on claim: files submit() would never write
no_step = {k: v for k, v in VALID["step_done"].items() if k != "step"}
for label, text in (
        ("a bad payload", json.dumps({"id": "abc123", "kind": "step_done", "payload": no_step, "ts": 1})),
        ("a non-string result", json.dumps({"id": "abc123", "kind": "step_done", "ts": 1,
                                            "payload": dict(VALID["step_done"], result=[MARK])})),
        ("a mismatched id", json.dumps({"id": "fff", "kind": "step_done", "payload": VALID["step_done"], "ts": 1})),
        ("an unreadable file", '{"payload": {"result": "%s"' % MARK)):
    repo = fresh()
    (HOME / repo / "commands").mkdir(parents=True)
    (HOME / repo / "commands" / "00000000000000000001-abc123.json").write_text(text)
    commands.claim_one(repo)
    check_clean("rejecting %s" % label, repo, "abc123", "rejected")

# --- F25: tab and carriage return are accepted as the CLI accepts them; other control characters are not ---
for kind, key, extra in (("step_done", "result", {}), ("step_drop", "reason", {"outcome": "finished"})):
    accepted(kind, dict(VALID[kind], **{key: "col1\tcol2\r\nline two"}))
    for bad in ("a\x00b", "a\x1bb", "a\x0cb", "a\x7fb"):
        repo = fresh()
        try:
            commands.submit(repo, kind, dict(VALID[kind], **{key: bad}))
            refused = False
        except ValueError:
            refused = True
        h.test_result("%s %s with %r is refused" % (kind, key, bad), refused and files_under(repo) == [])

# --- F32: the limits are exact (at the limit accepted, one over refused) ---
accepted("step_done", dict(VALID["step_done"], result="x" * human_steps.MAX_RESULT))
repo = fresh()
try:
    commands.submit(repo, "step_done", dict(VALID["step_done"], result="x" * (human_steps.MAX_RESULT + 1)))
    refused = False
except ValueError as exc:
    refused = "not accepted" in str(exc)
h.test_result("a result one over MAX_RESULT is refused, nothing written", refused and files_under(repo) == [])
ids = [human_steps.step_id("Step %d" % i, "", "before_build") for i in range(commands.STEP_KEEP_MAX + 1)]
accepted("step_confirm", dict(VALID["step_confirm"], keep=ids[:commands.STEP_KEEP_MAX]))
repo = fresh()
try:
    commands.submit(repo, "step_confirm", dict(VALID["step_confirm"], keep=ids))
    refused = False
except ValueError:
    refused = True
h.test_result("keeping one more than STEP_KEEP_MAX steps is refused", refused and files_under(repo) == [])

# --- F40: a temp file left by a killed write is swept, and a leftover never lends its mode to a new write ---
import stat  # noqa: E402
import time  # noqa: E402
repo = fresh()
cdir = HOME / repo / "commands"
cdir.mkdir(parents=True)
old_tmp = cdir / ".00000000000000000001-abc123.json.tmp"
old_tmp.write_text(MARK)
os.chmod(old_tmp, 0o644)
new_tmp = cdir / ".00000000000000000002-def456.json.tmp"
new_tmp.write_text("fresh")
os.utime(old_tmp, (time.time() - 3600, time.time() - 3600))
commands.recover_running(repo)
h.test_result("recover_running removes a stale temp file and keeps a fresh one",
              not old_tmp.exists() and new_tmp.exists())
repo = fresh()
cdir = HOME / repo / "commands"
cdir.mkdir(parents=True)
target = cdir / "00000000000000000003-aaa111.json"
leftover = cdir / (".00000000000000000003-aaa111.json.tmp")
leftover.write_text("old leftover")
os.chmod(leftover, 0o666)
commands._write_private(target, {"id": "aaa111", "kind": "step_done", "payload": {}, "ts": 3})
h.test_result("a write over a leftover temp file ends 0600 and without the leftover's content",
              stat.S_IMODE(target.stat().st_mode) == 0o600 and "old leftover" not in target.read_text()
              and not leftover.exists())

h.summarize_and_exit()
