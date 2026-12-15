#!/usr/bin/env python3
"""Tower server: a client that resets its connection gets one stderr line, not a traceback; any other
handler exception still prints its traceback. Drives TowerServer.handle_error directly."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-server-disconnect-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["HOME"] = str(TMP / "userhome")
for sub in ("userhome", "tower"):
    (TMP / sub).mkdir()

from _test_harness import Harness  # noqa: E402
from scripts.tower import server as tower_server  # noqa: E402

h = Harness("Tower server: client disconnect handling")
srv = tower_server.make_server(0, dist_dir=TMP / "no-dist", home=TMP / "tower")


def stderr_of(exc: BaseException) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stderr(buf):
        try:
            raise exc
        except BaseException:
            srv.handle_error(None, ("127.0.0.1", 52313))
    return buf.getvalue()


try:
    for exc in (ConnectionResetError(54, "reset"), BrokenPipeError(32, "pipe"), ConnectionAbortedError(53, "abort")):
        name = type(exc).__name__
        out = stderr_of(exc)
        h.test_result("%s: one line naming the client" % name,
                      out.count("\n") == 1 and "127.0.0.1:52313" in out and name in out, repr(out))
        h.test_result("%s: no traceback" % name, "Traceback" not in out, repr(out))
    out = stderr_of(ValueError("real bug"))
    h.test_result("other exceptions keep the traceback", "Traceback" in out and "real bug" in out, repr(out))
    h.test_result("handler idle timeout is set", tower_server._Handler.timeout == 60)
finally:
    srv.server_close()

h.summarize_and_exit()
