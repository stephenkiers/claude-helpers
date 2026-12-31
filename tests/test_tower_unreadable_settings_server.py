#!/usr/bin/env python3
"""Tower API over a bad view.json or control.json: refuse to overwrite it, and say why. Socket-free."""

import _test_harness  # noqa: F401  (isolates direct runs)
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-unreadable-server-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for sub in ("userhome", "flow3", "tower", "checkout", "tower/alpha", "tower/beta"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower import server as tower_server  # noqa: E402

TOWER = TMP / "tower"
WORK = str(TMP / "checkout")
PORT = 8789
H = Harness("Tower server: unreadable settings files")
app = tower_server.TowerApp(PORT, dist_dir=TMP / "nodist")
HEAD = {"Host": "127.0.0.1:%d" % PORT, "X-Tower-Token": app.token}
VIEW = app.home / "view.json"
TWO = json.dumps({"repos": {"alpha": {"shown": True, "color": "#112233"},
                            "beta": {"shown": False, "color": "#445566"}}}).encode()
CHANGES = ({"repo": "alpha", "shown": False}, {"repo": "alpha", "color": "#778899"})
AS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


def call(method: str, path: str, body: Any = None) -> Tuple[int, Any]:
    raw = b"" if body is None else json.dumps(body).encode()
    status, _, data = app.handle(method, path, HEAD, raw)
    return status, json.loads(data.decode())


def refusal(path: Path) -> str:
    return ("Not saved: %s cannot be read or is not valid. Repair it or move it aside, then try again: %s"
            % (path.name, path))


def refused(url: str, body: Any, path: Path) -> None:
    status, out = call("POST", url, body)
    assert status == 409 and out.get("error") == refusal(path), "%s %r" % (status, out)


def control(repo: str, data: Optional[bytes]) -> Path:
    path = TOWER / repo / "control.json"
    path.parent.mkdir(exist_ok=True)
    if data is not None:
        path.write_bytes(data)
    return path


def check(name: str, fn: Any) -> None:
    try:
        fn()
        H.test_result(name, True)
    except Exception as exc:  # noqa: BLE001
        H.test_result(name, False, "%s: %s" % (type(exc).__name__, exc))


def t2_bad_view_is_not_overwritten() -> None:
    for data in (TWO[:-20], b"", b'{"repos": "\xff"}', b"null", b"[]", b'{"repos": []}'):
        for body in CHANGES:
            VIEW.write_bytes(data)
            refused("/api/view", body, VIEW)
            assert VIEW.read_bytes() == data, "changed %r" % data


def t3_locked_view() -> None:
    VIEW.write_bytes(TWO)
    VIEW.chmod(0)
    try:
        for body in CHANGES:
            refused("/api/view", body, VIEW)
    finally:
        VIEW.chmod(0o600)
    assert VIEW.read_bytes() == TWO


def t3_view_is_a_directory() -> None:
    VIEW.unlink(missing_ok=True)
    VIEW.mkdir()
    try:
        for body in CHANGES:
            refused("/api/view", body, VIEW)
    finally:
        VIEW.rmdir()


def t4_good_view_saves() -> None:
    for data in (None, b"{}", b'{"other": 1}'):
        VIEW.unlink(missing_ok=True)
        if data is not None:
            VIEW.write_bytes(data)
        status, out = call("POST", "/api/view", CHANGES[0])
        assert status == 200, "%r: %s %r" % (data, status, out)
        doc = json.loads(VIEW.read_text())
        assert doc["repos"]["alpha"] == {"shown": False}, doc
        assert data != b'{"other": 1}' or doc.get("other") == 1, doc


def t5_snapshot_then_repair() -> None:
    bad = TWO[:-20]
    VIEW.write_bytes(bad)
    status, out = call("GET", "/api/snapshot")
    assert status == 200 and out["view"]["repos"] == {}, "%s %r" % (status, out.get("view"))
    assert VIEW.read_bytes() == bad
    VIEW.write_bytes(TWO)
    status, out = call("POST", "/api/view", CHANGES[0])
    assert status == 200, "%s %r" % (status, out)
    assert json.loads(VIEW.read_text())["repos"]["beta"] == {"shown": False, "color": "#445566"}


def t6_register_repo() -> None:
    for repo, data in (("cut", b'{"paused": tr'), ("arr", b"[]"), ("locked", b'{"paused": true}')):
        if repo == "locked" and AS_ROOT:
            continue
        path = control(repo, data)
        if repo == "locked":
            path.chmod(0)
        try:
            refused("/api/repo", {"repo": repo, "repo_root": WORK}, path)
        finally:
            path.chmod(0o600)
        assert path.read_bytes() == data, repo
    for repo, data, want in (("fresh", None, {"repo_root": WORK}),
                             ("held", b'{"paused": true}', {"paused": True, "repo_root": WORK})):
        path = control(repo, data)
        status, out = call("POST", "/api/repo", {"repo": repo, "repo_root": WORK})
        assert status == 200 and json.loads(path.read_text()) == want, "%s %s %r" % (repo, status, out)


def last_error(repo: str) -> Optional[str]:
    status, out = call("GET", "/api/snapshot")
    assert status == 200, status
    return out["orchestrators"][repo]["last_error"]


PROBLEM = ("Cannot start new tickets: Tower cannot tell whether this repo is paused. "
           "control.json cannot be read or is not valid.")


def t11_snapshot_says_why() -> None:
    for repo, running in (("idle", False), ("live", True)):
        path = control(repo, b'{"paused": ')
        if running:
            (path.parent / "orchestrator.json").write_text(json.dumps(
                {"pid": os.getpid(), "running": True, "last_tick": None, "last_error": None}))
        got = last_error(repo)
        assert str(got).startswith(PROBLEM), "%s: %r" % (repo, got)
        path.write_text('{"paused": false}')
        assert last_error(repo) is None, "%s after repair: %r" % (repo, last_error(repo))


class FakeSupervisor:
    def __init__(self) -> None:
        self.started: list = []

    def start(self, repo: str, root: str) -> None:
        self.started.append((repo, root))


def t12_start_over_bad_control() -> None:
    app.supervisor = fake = FakeSupervisor()
    data = b'{"repo_root": '
    path = control("stuck", data)
    want = last_error("stuck")
    status, out = call("POST", "/api/orchestrator", {"repo": "stuck", "action": "start"})
    assert status == 409 and str(want).startswith(PROBLEM) and out["error"] == want, "%s %r" % (status, out)
    assert not fake.started and path.read_bytes() == data, fake.started
    control("empty", None)
    status, out = call("POST", "/api/orchestrator", {"repo": "empty", "action": "start"})
    assert status == 400 and "repo_root" in out["error"], "%s %r" % (status, out)
    assert not fake.started, fake.started


check("T2: a bad view.json is refused and left as it was", t2_bad_view_is_not_overwritten)
if not AS_ROOT:
    check("T3: a mode 000 view.json is refused and left as it was", t3_locked_view)
check("T3: a directory at view.json is a 409", t3_view_is_a_directory)
check("T4: a missing, empty or repos-less view.json saves", t4_good_view_saves)
check("T5: the snapshot reads over a bad view.json and a repair works", t5_snapshot_then_repair)
check("T6: POST /api/repo keeps a bad control.json", t6_register_repo)
check("T11: the snapshot says why new tickets cannot start", t11_snapshot_says_why)
check("T12: start without repo_root is refused over a bad control.json", t12_start_over_bad_control)

H.summarize_and_exit()
