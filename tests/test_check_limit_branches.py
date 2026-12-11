#!/usr/bin/env python3
"""Branches of the #605 check limit not covered elsewhere: doctor notes, subdirectory resolve, per-ticket status, write errors."""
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

TMP = Path(temp_dir(prefix="check-limit-branches-")).resolve()
CONFIG = TMP / "config"
QUEUE = TMP / "queue"
os.environ["HOME"] = str(TMP / "home")
os.environ["FLOW3_HOME"] = str(TMP / "home" / ".claude" / "flow3")
os.environ["FLOW3_CONFIG_HOME"] = str(CONFIG)
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(QUEUE)
for _name in ("CLAUDE_CHECK_QUEUE_HELD", "CLAUDE_CHECK_MAX_CONCURRENT", "CLAUDE_CHECK_QUEUE_MAX_WAIT"):
    os.environ.pop(_name, None)

from scripts.flow3 import repoconfig  # noqa: E402
from scripts.workflow import check_queue as cq  # noqa: E402

LIMIT_ENV = "CLAUDE_CHECK_MAX_CONCURRENT"
h = Harness("Check limit branches")


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_repo(name, url="git@github.com:acme/%s.git", flow_limit=None):
    path = TMP / name
    path.mkdir()
    sh(["git", "init", "-q", "-b", "main", str(path)], TMP)
    if url:
        sh(["git", "remote", "add", "origin", url % name if "%s" in url else url], path)
    if flow_limit is not None:
        cfg = path / ".claude" / "flow.yaml"
        cfg.parent.mkdir(parents=True)
        cfg.write_text('provider: local\ncheck:\n  full: "true"\n  max_concurrent: %d\n' % flow_limit)
    return path


def write_file(repo, text):
    path = cq.repo_limit_file(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def notes_for(repo):
    """The doctor's limit notes for a repo with a flow.yaml, or for one without, a default-config stand-in."""
    cfg = repoconfig.load(repo)
    return repoconfig._limit_notes(cfg, repo)


def has(notes, *parts):
    return any(all(p in n for p in parts) for n in notes)


# ---- doctor notes ---------------------------------------------------------------------------------------
fl = make_repo("fl", flow_limit=1)

repo_src = make_repo("reposrc", flow_limit=None)
# a flow.yaml without max_concurrent, so the per-repo file is the source
(repo_src / ".claude").mkdir()
(repo_src / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n')
path = write_file(repo_src, json.dumps({"check": {"max_concurrent": 2}}))
n = notes_for(repo_src)
h.test_result("doctor: repo-file source is named with its path",
              has(n, "check limit is 2", "from repo-file", str(path)), str(n))

path = write_file(repo_src, json.dumps({"check": {"max_concurrent": 0}}))
n = notes_for(repo_src)
h.test_result("doctor: 0 from the repo file gets the opted-out note",
              has(n, "check limit is 0", "repo-file", "opted out"), str(n))

path = write_file(repo_src, "{not json")
n = notes_for(repo_src)
h.test_result("doctor: an invalid file is not reported as '(not present)'",
              not has(n, "not present") and has(n, str(path), "present but not used"), str(n))
path = write_file(repo_src, json.dumps({"check": {"max_concurrent": -3}}))
n = notes_for(repo_src)
h.test_result("doctor: a skipped (negative) value is not reported as '(not present)'",
              not has(n, "not present") and has(n, str(path), "present but not used")
              and has(n, "check limit is 1", "from default"), str(n))
path.unlink()
n = notes_for(repo_src)
h.test_result("doctor: a missing file says '(not present)' and the default applies",
              has(n, str(path), "(not present)") and has(n, "check limit is 1", "from default"), str(n))

noorigin = make_repo("noorigin", url=None)
(noorigin / ".claude").mkdir()
(noorigin / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n')
n = notes_for(noorigin)
h.test_result("doctor: no origin remote says there is no per-repo file",
              has(n, "none (no origin remote)") and has(n, "from default"), str(n))

zero_env = make_repo("zeroenv", flow_limit=2)
os.environ[LIMIT_ENV] = "0"
n = notes_for(zero_env)
h.test_result("doctor: 0 from env gets the opted-out note",
              has(n, "check limit is 0", "from env", "opted out"), str(n))
os.environ[LIMIT_ENV] = "4"
write_file(zero_env, json.dumps({"check": {"max_concurrent": 3}}))
n = notes_for(zero_env)
h.test_result("doctor: env override names the env var and the overridden flow.yaml value",
              has(n, "check limit is 4", "from env") and has(n, "overrides flow.yaml")
              and has(n, "flow.yaml sets check.max_concurrent 2", "overridden by env"), str(n))
os.environ.pop(LIMIT_ENV)

yaml_zero = make_repo("yamlsrc", flow_limit=2)
write_file(yaml_zero, json.dumps({"check": {"max_concurrent": 3}}))
n = notes_for(yaml_zero)
h.test_result("doctor: disagreement note puts flow.yaml's 2 first and the file's 3 second",
              has(n, "is 2 in flow.yaml but 3 in %s; flow.yaml wins" % cq.repo_limit_file(yaml_zero)), str(n))
h.test_result("doctor: set flow.yaml limit is reported as configured, not default",
              has(n, "check limit is 2 (from flow.yaml)") and not has(n, "from default"), str(n))

# ---- resolve_limit from a subdirectory -------------------------------------------------------------------
sub = repo_src / "a" / "b"
sub.mkdir(parents=True)
write_file(repo_src, json.dumps({"check": {"max_concurrent": 2}}))
h.test_result("resolve_limit from a subdirectory reads the repo-file limit",
              tuple(cq.resolve_limit(sub)) == (2, "repo-file"), str(cq.resolve_limit(sub)))
ysub = yaml_zero / "pkg"
ysub.mkdir()
h.test_result("resolve_limit from a subdirectory reads flow.yaml at the repo root",
              tuple(cq.resolve_limit(ysub)) == (2, "flow.yaml"), str(cq.resolve_limit(ysub)))

# ---- write_repo_limit failure paths ----------------------------------------------------------------------
wr = make_repo("wr")
wpath = cq.repo_limit_file(wr)
wpath.parent.mkdir(parents=True, exist_ok=True)
wpath.write_bytes(b"\xff\xfe\x80 not utf-8")
before = wpath.read_bytes()
try:
    cq.write_repo_limit(wr, 2)
    raised = None
except ValueError as e:
    raised = e
except Exception as e:  # noqa: BLE001
    raised = "wrong type %r" % e
h.test_result("write_repo_limit: a non-UTF-8 file raises ValueError and is left untouched",
              isinstance(raised, ValueError) and wpath.read_bytes() == before, repr(raised))
wpath.unlink()

wpath.mkdir()  # exists, but cannot be read as a file: OSError on read
try:
    cq.write_repo_limit(wr, 2)
    raised = None
except ValueError as e:
    raised = e
except Exception as e:  # noqa: BLE001
    raised = "wrong type %r" % e
h.test_result("write_repo_limit: an unreadable existing path raises ValueError", isinstance(raised, ValueError),
              repr(raised))
wpath.rmdir()

saved_config = os.environ["FLOW3_CONFIG_HOME"]
blocker = TMP / "blocker"
blocker.write_text("a file where the config dir should be")
os.environ["FLOW3_CONFIG_HOME"] = str(blocker)
try:
    cq.write_repo_limit(wr, 2)
    raised = None
except ValueError as e:
    raised = e
except Exception as e:  # noqa: BLE001
    raised = "wrong type %r" % e
h.test_result("write_repo_limit: a write that fails with OSError raises ValueError",
              isinstance(raised, ValueError) and blocker.read_text().startswith("a file"), repr(raised))
os.environ["FLOW3_CONFIG_HOME"] = saved_config

# ---- status(): each ticket is classified by its own recorded limit ---------------------------------------
st_repo = make_repo("stat")
write_file(st_repo, json.dumps({"check": {"max_concurrent": 1}}))
skey = cq.queue_key(st_repo)
sdir = QUEUE / skey
sdir.mkdir(parents=True)
tickets = [("t1", 2), ("t2", 2), ("t3", 2), ("t4", 0), ("t5", None)]
for i, (label, lim) in enumerate(tickets, 1):
    body = {"pid": os.getpid(), "started": "", "cwd": str(st_repo), "label": label, "enqueued": time.time()}
    if lim is not None:
        body["limit"] = lim
    (sdir / ("%010d.json" % i)).write_text(json.dumps(body))
got = cq.status(st_repo).get(skey, {})
running = [t["label"] for t in got.get("running", [])]
waiting = [t["label"] for t in got.get("waiting", [])]
# t1,t2 within their limit 2; t3 is index 3 > 2 so waits; t4 limit 0 always runs; t5 has no limit and the
# fresh limit is 1, index 5 > 1, so it waits.
h.test_result("status: each ticket uses its own recorded limit (0 always runs; none falls back to the fresh limit)",
              running == ["t1", "t2", "t4"] and waiting == ["t3", "t5"], "running %s waiting %s" % (running, waiting))

h.summarize_and_exit()
