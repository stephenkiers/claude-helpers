#!/usr/bin/env python3
"""Tests for where the check queue's limit comes from (#605): env, flow.yaml, the per-repo file, the default."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _test_harness import Harness  # noqa: E402
from _tempdirs import temp_dir  # noqa: E402

TMP = Path(temp_dir(prefix="check-queue-limit-")).resolve()
CONFIG = TMP / "config"
QUEUE = TMP / "queue"
os.environ["HOME"] = str(TMP / "home")
os.environ["FLOW3_HOME"] = str(TMP / "home" / ".claude" / "flow3")
os.environ["FLOW3_CONFIG_HOME"] = str(CONFIG)
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(QUEUE)
for _name in ("CLAUDE_CHECK_QUEUE_HELD", "CLAUDE_CHECK_MAX_CONCURRENT", "CLAUDE_CHECK_QUEUE_MAX_WAIT"):
    os.environ.pop(_name, None)

from scripts.workflow import check_queue as cq  # noqa: E402

CLI = ROOT / "scripts" / "check-queue.py"
LIMIT_ENV = "CLAUDE_CHECK_MAX_CONCURRENT"
HELD_ENV = "CLAUDE_CHECK_QUEUE_HELD"

h = Harness("Check queue limit")


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_repo(name, url=None, commit=False):
    """A git repo under TMP, with `url` as its origin when given."""
    path = TMP / name
    path.mkdir()
    sh(["git", "init", "-q", "-b", "main", str(path)], TMP)
    if url:
        sh(["git", "remote", "add", "origin", url], path)
    if commit:
        sh(["git", "config", "user.name", "t"], path)
        sh(["git", "config", "user.email", "t@example.invalid"], path)
        sh(["git", "commit", "-q", "--allow-empty", "-m", "init"], path)
    return path


def set_flow(repo, value):
    """Write the repo's .claude/flow.yaml: an int sets check.max_concurrent, a str is raw text, None removes it."""
    path = repo / ".claude" / "flow.yaml"
    if value is None:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(value, int):
        path.write_text('provider: local\ncheck:\n  full: "true"\n  max_concurrent: %d\n' % value)
    else:
        path.write_text(value)


def set_repo_file(repo, value):
    """Write the per-repo limit file: an int is the limit, a str is raw text, None removes it."""
    path = cq.repo_limit_file(repo)
    if value is None:
        if path is not None and path.exists():
            path.unlink()
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(value, str):
        path.write_text(value)
    else:
        path.write_text(json.dumps({"check": {"max_concurrent": value}}))
    return path


def set_env(value):
    if value is None:
        os.environ.pop(LIMIT_ENV, None)
    else:
        os.environ[LIMIT_ENV] = value


def cli(args, cwd, extra=None, drop=()):
    env = dict(os.environ)
    env.update(extra or {})
    for key in drop:
        env.pop(key, None)
    r = subprocess.run([sys.executable, str(CLI)] + list(args), cwd=str(cwd), env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=120)
    return r.returncode, r.stdout, r.stderr


def resolve_in_child(cwd, env_value=None):
    """resolve_limit in a fresh process, so each warning is seen on its own. Returns (value, source, stderr)."""
    code = ("import json, sys\nfrom pathlib import Path\nsys.path.insert(0, %r)\n"
            "from scripts.workflow import check_queue as cq\n"
            "r = cq.resolve_limit(Path(sys.argv[1]))\nprint(json.dumps([r.value, r.source]))\n" % str(ROOT))
    env = dict(os.environ)
    env.pop(LIMIT_ENV, None)
    if env_value is not None:
        env[LIMIT_ENV] = env_value
    r = subprocess.run([sys.executable, "-c", code, str(cwd)], cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
    try:
        value, source = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        value, source = None, None
    return value, source, r.stderr


def wait_until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(0.02)


# ---- T1: precedence --------------------------------------------------------------------------------
repo = make_repo("widgets", "git@github.com:acme/widgets.git")

PRECEDENCE = [
    # (rule name, env, flow.yaml, repo file, expected value, expected source)
    ("env beats flow.yaml and repo file", "3", 2, 5, 3, "env"),
    ("with env unset, flow.yaml beats repo file", None, 2, 5, 2, "flow.yaml"),
    ("with only a repo file, the repo file wins", None, None, 5, 5, "repo-file"),
    ("nothing set gives the default 1", None, None, None, 1, "default"),
    ("env 0 gives value 0", "0", None, None, 0, "env"),
    ("a repo file with 0 gives value 0", None, None, 0, 0, "repo-file"),
]
for name, env_value, flow, file_value, want_value, want_source in PRECEDENCE:
    set_env(env_value)
    set_flow(repo, flow)
    set_repo_file(repo, file_value)
    got = cq.resolve_limit(repo)
    h.test_result("precedence: %s" % name, tuple(got) == (want_value, want_source)
                  and got.value == want_value and got.source == want_source, str(got))
    want_limit_for = want_value if want_value > 0 else None
    h.test_result("precedence: %s (limit_for is %s)" % (name, want_limit_for),
                  cq.limit_for(repo) == want_limit_for, str(cq.limit_for(repo)))
set_env(None)
set_flow(repo, None)
set_repo_file(repo, None)
h.test_result("ResolvedLimit is a (value, source) named tuple",
              cq.ResolvedLimit(2, "env") == (2, "env") and cq.DEFAULT_LIMIT == 1)

# ---- T2: bad sources fall through loudly -------------------------------------------------------------
loud = make_repo("loud", "git@github.com:acme/loud.git")
for bad in ("abc", "", "-1"):
    for file_value, want in ((4, (4, "repo-file")), (None, (1, "default"))):
        set_repo_file(loud, file_value)
        value, source, err = resolve_in_child(loud, bad)
        mentions = [line for line in err.splitlines() if LIMIT_ENV in line]
        where = "repo file" if file_value is not None else "default"
        h.test_result("bad env %r warns once and falls through to the %s" % (bad, where),
                      len(mentions) == 1 and (value, source) == want and value is not None,
                      "got %r, stderr %r" % ((value, source), err))
set_repo_file(loud, None)

set_flow(loud, "base: main\n")  # exists but has no check.full: invalid
for file_value, want in ((4, (4, "repo-file")), (None, (1, "default"))):
    set_repo_file(loud, file_value)
    value, source, err = resolve_in_child(loud)
    lines = [line for line in err.splitlines() if line.strip()]
    where = "repo file" if file_value is not None else "default"
    h.test_result("invalid flow.yaml warns once and falls through to the %s" % where,
                  len(lines) == 1 and (value, source) == want, "got %r, stderr %r" % ((value, source), err))
set_flow(loud, None)

CORRUPT = [
    ("bad JSON", "{not json"),
    ("a string value", json.dumps({"check": {"max_concurrent": "2"}})),
    ("a negative value", json.dumps({"check": {"max_concurrent": -1}})),
]
for name, text in CORRUPT:
    set_repo_file(loud, text)
    value, source, err = resolve_in_child(loud)
    lines = [line for line in err.splitlines() if line.strip()]
    h.test_result("corrupt repo file (%s) warns once and gives default 1" % name,
                  len(lines) == 1 and (value, source) == (1, "default"), "got %r, stderr %r" % ((value, source), err))
set_repo_file(loud, None)

# ---- T3: a repo with no remote -----------------------------------------------------------------------
lonely = make_repo("lonely")
h.test_result("no remote: repo_limit_file is None", cq.repo_limit_file(lonely) is None, str(cq.repo_limit_file(lonely)))
CONFIG.mkdir(parents=True, exist_ok=True)
planted = CONFIG / "lonely.repo.json"
planted.write_text(json.dumps({"check": {"max_concurrent": 3}}))
got = cq.resolve_limit(lonely)
h.test_result("no remote: a <dirname>.repo.json in the config home is ignored",
              tuple(got) == (1, "default"), str(got))
try:
    cq.write_repo_limit(lonely, 2)
    raised = False
except ValueError:
    raised = True
h.test_result("no remote: write_repo_limit raises ValueError", raised)
before = sorted(p.name for p in CONFIG.rglob("*"))
rc, out, err = cli(["limit", "2"], lonely)
after = sorted(p.name for p in CONFIG.rglob("*"))
h.test_result("no remote: `limit 2` exits 2 and creates no file", rc == 2 and before == after,
              "rc %d, out %r, err %r, new %r" % (rc, out, err, sorted(set(after) - set(before))))
planted.unlink()

# ---- T4: the `limit` subcommand ----------------------------------------------------------------------
saved_config = os.environ["FLOW3_CONFIG_HOME"]
fresh_config = TMP / "config-t4"
os.environ["FLOW3_CONFIG_HOME"] = str(fresh_config)
gadgets = make_repo("gadgets", "git@github.com:acme/gadgets.git", commit=True)
path = cq.repo_limit_file(gadgets)
h.test_result("the repo file is <config home>/<owner>.<name>.repo.json",
              path == fresh_config / "acme.gadgets.repo.json", str(path))

rc, out, err = cli(["limit", "2"], gadgets)
data = json.loads(path.read_text()) if path.is_file() else None
h.test_result("`limit 2` creates the config dir and the file",
              rc == 0 and fresh_config.is_dir() and data == {"check": {"max_concurrent": 2}}, out + err)
h.test_result("`limit 2` prints what it wrote and the effective limit",
              "wrote" in out and str(path) in out and "limit 2 (from repo-file)" in out, out + err)

rc, out, err = cli(["limit"], gadgets)
h.test_result("`limit` prints the effective limit and its source",
              rc == 0 and "limit 2 (from repo-file)" in out, out + err)

path.write_text(json.dumps({"note": "keep me", "check": {"max_concurrent": 1}}))
rc, out, err = cli(["limit", "3"], gadgets)
data = json.loads(path.read_text())
h.test_result("`limit 3` keeps unrelated keys already in the file",
              rc == 0 and data.get("note") == "keep me" and data["check"]["max_concurrent"] == 3, str(data))

rc, out, err = cli(["limit", "0"], gadgets)
h.test_result("`limit 0` writes 0", rc == 0 and json.loads(path.read_text())["check"]["max_concurrent"] == 0,
              out + err)

for bad in ("-1", "x"):
    before_bytes = path.read_bytes()
    rc, out, err = cli(["limit", bad], gadgets)
    h.test_result("`limit %s` exits 2 and leaves the file alone" % bad,
                  rc == 2 and path.read_bytes() == before_bytes, "rc %d %s" % (rc, out + err))

path.write_text("{this is not json")
before_bytes = path.read_bytes()
rc, out, err = cli(["limit", "3"], gadgets)
h.test_result("an unparseable file makes `limit 3` exit 2 and leaves the bytes unchanged",
              rc == 2 and path.read_bytes() == before_bytes, "rc %d %s" % (rc, out + err))
try:
    cq.write_repo_limit(gadgets, 3)
    raised = False
except ValueError:
    raised = True
h.test_result("write_repo_limit raises ValueError on an unparseable file", raised and path.read_bytes() == before_bytes)
path.unlink()
try:
    cq.write_repo_limit(gadgets, -1)
    raised = False
except ValueError:
    raised = True
h.test_result("write_repo_limit raises ValueError on a negative value", raised)

rc, out, err = cli(["limit", "2"], gadgets, extra={LIMIT_ENV: "4"})
h.test_result("with the env set, `limit 2` still writes but prints the env limit",
              rc == 0 and json.loads(path.read_text())["check"]["max_concurrent"] == 2
              and "limit 4 (from env)" in out, out + err)
h.test_result("write_repo_limit returns the file path", cq.write_repo_limit(gadgets, 2) == path)
h.test_result("read_repo_limit reads it back", cq.read_repo_limit(gadgets) == 2)

wt = TMP / "gadgets-wt"
sh(["git", "worktree", "add", "-q", "-b", "side", str(wt)], gadgets)
h.test_result("two worktrees of one repo resolve the same file",
              cq.repo_limit_file(wt) == cq.repo_limit_file(gadgets)
              and tuple(cq.resolve_limit(wt)) == (2, "repo-file"), str(cq.repo_limit_file(wt)))
os.environ["FLOW3_CONFIG_HOME"] = saved_config

# ---- T5: re-entrancy survives a scrubbed env ---------------------------------------------------------
reent = make_repo("reent", "git@github.com:acme/reent.git")
key = cq.queue_key(reent)
with cq.slot(reent, "outer", limit=1, max_wait=5) as outer:
    outer_ticket = (outer.state_dir / outer.name) if outer.state_dir and outer.name else None
    os.environ.update(outer)
    try:
        with cq.slot(reent, "inner", limit=1, max_wait=5) as inner:
            inner_ok = (dict(inner) == {HELD_ENV: outer[HELD_ENV]} and inner.state_dir is None)
            child_env = {k: v for k, v in os.environ.items() if k != HELD_ENV}
            child_env.update(inner)
            child_env[LIMIT_ENV] = "1"
            child_env["CLAUDE_CHECK_QUEUE_MAX_WAIT"] = "5"
            t0 = time.monotonic()
            r = subprocess.run([sys.executable, str(CLI), "run", "--", "true"], cwd=str(reent), env=child_env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
            elapsed = time.monotonic() - t0
        outer_survives = outer_ticket is not None and outer_ticket.exists()
    finally:
        os.environ.pop(HELD_ENV, None)
h.test_result("outer slot holds the turn", outer == {HELD_ENV: key}, str(dict(outer)))
h.test_result("inner slot yields Held with the outer keys and no state_dir", inner_ok, str(dict(inner)))
h.test_result("outer ticket still exists after the inner slot exits", outer_survives)
events = QUEUE / key / "events.jsonl"
event_kinds = []
if events.exists():
    for line in events.read_text().splitlines():
        try:
            event_kinds.append(json.loads(line).get("event"))
        except ValueError:
            pass
h.test_result("a child started with the inner slot's env runs well under the max-wait",
              r.returncode == 0 and elapsed < 3.5, "rc %d, %.1fs, %s" % (r.returncode, elapsed, r.stderr))
h.test_result("no max-wait event was logged", "max-wait" not in event_kinds, str(event_kinds))

# ---- T6: the ticket records the limit at enqueue time ------------------------------------------------
snap = make_repo("snap", "git@github.com:acme/snap.git")
snap_key = cq.queue_key(snap)
set_repo_file(snap, 1)


def snap_ticket(label):
    d = QUEUE / snap_key
    for p in sorted(d.glob("*.json")) if d.is_dir() else []:
        try:
            data = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if data.get("label") == label:
            return data
    return None


def take_turn():
    with cq.slot(snap, "waiter", on_wait=lambda p, lim: None):
        pass


with cq.slot(snap, "holder", on_wait=lambda p, lim: None) as held:
    waiter = threading.Thread(target=take_turn)
    waiter.daemon = True
    waiter.start()
    first = wait_until(lambda: snap_ticket("waiter"))
    set_repo_file(snap, 3)
    time.sleep(2.5)
    later = snap_ticket("waiter")
waiter.join(30)
h.test_result("the holder took a queued turn from the repo file", bool(held), str(dict(held)))
h.test_result("a waiting ticket records limit and limit_source at enqueue time",
              first is not None and first.get("limit") == 1 and first.get("limit_source") == "repo-file", str(first))
h.test_result("changing the repo file while it waits does not change the recorded limit",
              later is not None and later.get("limit") == 1 and later.get("limit_source") == "repo-file", str(later))
set_repo_file(snap, None)

# ---- T7: status --all uses each key's own limit ------------------------------------------------------
root7 = TMP / "queue-t7"
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(root7)
alpha = make_repo("alpha", "git@github.com:acme/alpha.git")
beta = make_repo("beta", "git@github.com:acme/beta.git")
gone = TMP / "was-here"
gone.mkdir()
set_repo_file(alpha, 1)
set_repo_file(beta, 2)
key_a, key_b, key_c = cq.queue_key(alpha), cq.queue_key(beta), "gone-0123456789"


def plant(qkey, cwd, labels):
    d = root7 / qkey
    d.mkdir(parents=True, exist_ok=True)
    for i, label in enumerate(labels, 1):
        (d / ("%010d.json" % i)).write_text(json.dumps({"pid": os.getpid(), "started": "", "cwd": str(cwd),
                                                        "label": label, "enqueued": time.time()}))


plant(key_a, alpha, ["a1", "a2", "a3"])
plant(key_b, beta, ["b1", "b2", "b3"])
plant(key_c, gone, ["c1", "c2"])
shutil.rmtree(str(gone))

st = cq.status(None)


def split(qkey):
    groups = st.get(qkey, {})
    return ([t.get("label") for t in groups.get("running", [])], [t.get("label") for t in groups.get("waiting", [])])


def repos(qkey):
    groups = st.get(qkey, {})
    return {t.get("repo") for kind in ("running", "waiting") for t in groups.get(kind, [])}


h.test_result("status --all: limit 1 key runs one, the rest wait", split(key_a) == (["a1"], ["a2", "a3"]),
              str(split(key_a)))
h.test_result("status --all: limit 2 key runs two, the rest wait", split(key_b) == (["b1", "b2"], ["b3"]),
              str(split(key_b)))
h.test_result("status --all: a key whose cwd is gone uses limit 1 and hides nothing",
              split(key_c) == (["c1"], ["c2"]) and key_a in st and key_b in st, str(sorted(st)))
h.test_result("status --all: each ticket carries its repo label",
              repos(key_a) == {"acme.alpha"} and repos(key_b) == {"acme.beta"} and repos(key_c) == {"-"},
              "%s %s %s" % (repos(key_a), repos(key_b), repos(key_c)))
rc, out, err = cli(["status", "--all"], TMP)
lines = out.splitlines()
h.test_result("`status --all` prints the repo label beside the key",
              rc == 0 and any(key_a in line and "acme.alpha" in line for line in lines)
              and any(key_b in line and "acme.beta" in line for line in lines), out + err)
os.environ["CLAUDE_CHECK_QUEUE_DIR"] = str(QUEUE)

h.summarize_and_exit()
