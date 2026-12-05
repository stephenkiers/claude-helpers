#!/usr/bin/env python3
"""Tower issue links: scripts/tower/issue_links.py issue-URL base lookup.

Assumed interface (the implementer must conform):

  issue_url_base(repo: str, home: Path) -> str | None:
    Globs home / "*.<repo>.flow.yaml" and matches the exact suffix .<repo>.flow.yaml.
    The owner is the prefix, which must match ^[A-Za-z0-9_-]+$ with no dots.
    Returns "https://github.com/<owner>/<repo>/issues/" only when there is exactly one match
    and both parts match ^[A-Za-z0-9._-]+$, and None otherwise.
    It is memoised by (home, repo) and invalidated when home's mtime changes.
    Never forks git.
"""
import os
import sys
import tempfile
import time
from pathlib import Path
from subprocess import run

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="tower-issue-links-")).resolve()
os.environ["TOWER_HOME"] = str(TMP / "tower")
os.environ["FLOW3_HOME"] = str(TMP / "flow3")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["XDG_CONFIG_HOME"] = str(TMP / "config")
(TMP / "userhome").mkdir()
(TMP / "config").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.tower.issue_links import issue_url_base  # noqa: E402

h = Harness("Tower issue links")

# ---- single match and URL building ----
home = TMP / "config_home"
home.mkdir()
(home / "acme.widgets.flow.yaml").write_text("")

url = issue_url_base("widgets", home)
h.test_result("single match acme.widgets returns URL",
              url == "https://github.com/acme/widgets/issues/", repr(url))

# ---- multiple matches ----
home2 = TMP / "config_home2"
home2.mkdir()
(home2 / "acme.widgets.flow.yaml").write_text("")
(home2 / "other.widgets.flow.yaml").write_text("")

url = issue_url_base("widgets", home2)
h.test_result("two matches return None", url is None, repr(url))

# ---- no matches ----
home3 = TMP / "config_home3"
home3.mkdir()

url = issue_url_base("widgets", home3)
h.test_result("no match returns None", url is None, repr(url))

# ---- missing directory ----
url = issue_url_base("widgets", TMP / "nonexistent")
h.test_result("missing directory returns None", url is None, repr(url))

# ---- owner with dot (invalid) ----
home4 = TMP / "config_home4"
home4.mkdir()
(home4 / "acme.foo.bar.flow.yaml").write_text("")

url = issue_url_base("bar", home4)
h.test_result("owner acme.foo with dot returns None", url is None, repr(url))

# ---- owner with hyphen (valid) ----
home5 = TMP / "config_home5"
home5.mkdir()
(home5 / "acme-co.widgets.flow.yaml").write_text("")

url = issue_url_base("widgets", home5)
h.test_result("owner acme-co with hyphen returns URL",
              url == "https://github.com/acme-co/widgets/issues/", repr(url))

# ---- repo with dot (valid) ----
home6 = TMP / "config_home6"
home6.mkdir()
(home6 / "acme.my.lib.flow.yaml").write_text("")

url = issue_url_base("my.lib", home6)
h.test_result("repo my.lib with dot returns URL",
              url == "https://github.com/acme/my.lib/issues/", repr(url))

# ---- exact suffix matching ----
home7 = TMP / "config_home7"
home7.mkdir()
(home7 / "acme.widgets.flow.yaml").write_text("")
(home7 / "acme.widgets-extra.flow.yaml").write_text("")

url = issue_url_base("widgets", home7)
h.test_result("exact suffix match ignores acme.widgets-extra",
              url == "https://github.com/acme/widgets/issues/", repr(url))

# ---- memoization and mtime invalidation ----
home8 = TMP / "config_home8"
home8.mkdir()

# First call: no match
url1 = issue_url_base("widgets", home8)
h.test_result("first call with no files returns None", url1 is None, repr(url1))

# Touch the directory to change mtime
time.sleep(0.01)
(home8 / "acme.widgets.flow.yaml").write_text("")

# Second call: should re-glob due to mtime change
url2 = issue_url_base("widgets", home8)
h.test_result("after mtime change, new file is found",
              url2 == "https://github.com/acme/widgets/issues/", repr(url2))

# ---- no subprocess calls ----
home9 = TMP / "config_home9"
home9.mkdir()
(home9 / "acme.widgets.flow.yaml").write_text("")

# Monitor subprocess calls
import subprocess
original_run = subprocess.run
call_count = [0]

def mock_run(*args, **kwargs):
    call_count[0] += 1
    return original_run(*args, **kwargs)

subprocess.run = mock_run

url = issue_url_base("widgets", home9)
h.test_result("issue_url_base makes no subprocess calls", call_count[0] == 0, call_count[0])

subprocess.run = original_run

h.summarize_and_exit()
