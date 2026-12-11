#!/usr/bin/env python3
"""Tower issue links: scripts/tower/issue_links.py issue-URL base lookup.

Assumed interface (the implementer must conform):

  issue_url_base(repo: str, home: Path) -> str | None:
    Globs home / "*.<repo>.flow.yaml" and matches the exact suffix .<repo>.flow.yaml.
    The owner is the prefix, which must match ^[A-Za-z0-9_-]+$ with no dots.
    Returns "https://github.com/<owner>/<repo>/issues/" only when there is exactly one match,
    both parts fully match ^[A-Za-z0-9._-]+$, and the file's provider is github (absent means github),
    and None otherwise.
    It is memoised by (home, repo), keyed on the matched file's name, mtime and size.
    Never forks git.
"""

import _test_harness  # noqa: F401  (isolates direct runs)
import os
import pathlib
import sys
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="tower-issue-links-")).resolve()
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
(home7 / "acme-widgets.flow.yaml").write_text("")  # matches "*widgets.flow.yaml" but not ".widgets.flow.yaml"

url = issue_url_base("widgets", home7)
h.test_result("exact suffix match ignores acme.widgets-extra and acme-widgets",
              url == "https://github.com/acme/widgets/issues/", repr(url))

# ---- memoization and mtime invalidation ----
home8 = TMP / "config_home8"
home8.mkdir()

# First call: no match
url1 = issue_url_base("widgets", home8)
h.test_result("first call with no files returns None", url1 is None, repr(url1))

# Add the file, then pin the directory's mtime back: the new file must be found without an mtime change
before = home8.stat()
(home8 / "acme.widgets.flow.yaml").write_text("")
os.utime(home8, ns=(before.st_atime_ns, before.st_mtime_ns))

# Second call: sees the new file (the cache is keyed on the matched names, not the directory mtime)
url2 = issue_url_base("widgets", home8)
h.test_result("a new file is found even when the directory mtime is unchanged",
              url2 == "https://github.com/acme/widgets/issues/", repr(url2))

# ---- no subprocess calls ----
home9 = TMP / "config_home9"
home9.mkdir()
(home9 / "acme.widgets.flow.yaml").write_text("")

# Monitor subprocess calls
original_run = subprocess.run
call_count = [0]

def mock_run(*args, **kwargs):
    call_count[0] += 1
    return original_run(*args, **kwargs)

subprocess.run = mock_run

url = issue_url_base("widgets", home9)
h.test_result("issue_url_base makes no subprocess calls", call_count[0] == 0, call_count[0])

subprocess.run = original_run

# ---- a cache hit proves memoisation: the second call does not read the file again ----
home10 = TMP / "config_home10"
home10.mkdir()
(home10 / "acme.widgets.flow.yaml").write_text('provider: "github"\n')
reads: list = []
real_read_text = pathlib.Path.read_text


def counting_read_text(self, *a, **kw):  # type: ignore[no-untyped-def]
    reads.append(str(self))
    return real_read_text(self, *a, **kw)


pathlib.Path.read_text = counting_read_text  # type: ignore[method-assign]
try:
    first = issue_url_base("widgets", home10)
    second = issue_url_base("widgets", home10)
finally:
    pathlib.Path.read_text = real_read_text  # type: ignore[method-assign]
h.test_result("memoised: two calls give the URL and read the flow.yaml once",
              first == second == "https://github.com/acme/widgets/issues/" and len(reads) == 1, repr(reads))

# Editing the provider in place (directory mtime untouched) invalidates the entry
before = home10.stat()
(home10 / "acme.widgets.flow.yaml").write_text('provider: "local"\n')
os.utime(home10, ns=(before.st_atime_ns, before.st_mtime_ns))
url = issue_url_base("widgets", home10)
h.test_result("an in-place provider edit is seen on the next call", url is None, repr(url))

# ---- provider (L1): only github repos get a link ----
home11 = TMP / "config_home11"
home11.mkdir()
(home11 / "repos.widgets.flow.yaml").write_text('base: "main"\nprovider: "local"\n')
url = issue_url_base("widgets", home11)
h.test_result("provider: local returns None", url is None, repr(url))

home12 = TMP / "config_home12"
home12.mkdir()
(home12 / "acme.widgets.flow.yaml").write_text('base: "main"\nprovider: "github"\n')
url = issue_url_base("widgets", home12)
h.test_result("provider: github returns the URL",
              url == "https://github.com/acme/widgets/issues/", repr(url))

home13 = TMP / "config_home13"
home13.mkdir()
(home13 / "acme.widgets.flow.yaml").write_text("provider: [unclosed\n")
url = issue_url_base("widgets", home13)
h.test_result("unparseable flow.yaml returns None", url is None, repr(url))

home14 = TMP / "config_home14"
home14.mkdir()
(home14 / "acme.widgets.flow.yaml").write_text("- a\n- b\n")
url = issue_url_base("widgets", home14)
h.test_result("a flow.yaml that is not a mapping returns None", url is None, repr(url))

# ---- full-match validation (L3) and repo-name rejection (L25) ----
h.test_result("repo 'a/b' returns None", issue_url_base("a/b", home) is None)
h.test_result("repo '../x' returns None", issue_url_base("../x", home) is None)
h.test_result("repo '..' returns None", issue_url_base("..", home) is None)
h.test_result("repo '' returns None", issue_url_base("", home) is None)
h.test_result("home None returns None", issue_url_base("widgets", None) is None)

home15 = TMP / "config_home15"
home15.mkdir()
try:
    (home15 / "acme\n.widgets.flow.yaml").write_text("")
    (home15 / "acme.widgets\n.flow.yaml").write_text("")
    newline_ok = True
except OSError:
    newline_ok = False
if newline_ok:
    url = issue_url_base("widgets", home15)
    h.test_result("owner with a trailing newline returns None", url is None, repr(url))
    url = issue_url_base("widgets\n", home15)
    h.test_result("repo with a trailing newline returns None", url is None, repr(url))

# ---- a glob error is not cached (L2) ----
home16 = TMP / "config_home16"
home16.mkdir()
(home16 / "acme.widgets.flow.yaml").write_text("")
real_glob = pathlib.Path.glob


def failing_glob(self, *a, **kw):  # type: ignore[no-untyped-def]
    raise OSError("transient")


pathlib.Path.glob = failing_glob  # type: ignore[method-assign]
try:
    url_err = issue_url_base("widgets", home16)
finally:
    pathlib.Path.glob = real_glob  # type: ignore[method-assign]
url_after = issue_url_base("widgets", home16)
h.test_result("a glob OSError gives None and is not cached",
              url_err is None and url_after == "https://github.com/acme/widgets/issues/",
              "%r %r" % (url_err, url_after))

h.summarize_and_exit()
