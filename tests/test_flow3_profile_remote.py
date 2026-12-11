#!/usr/bin/env python3
"""Tests for the profile repo README and for creating its private GitHub remote.

No network: `gh` is a fake script on PATH that adds a github.com remote the way `gh repo create
--source --remote` does, and SSH pushes go through a fake ssh that serves a local bare repo.
"""

import _test_harness  # noqa: F401  (isolates direct runs)

import argparse
import builtins
import contextlib
import io
import os
import subprocess
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "config")
os.environ["HOME"] = str(TMP / "userhome")
os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
os.environ["GIT_TERMINAL_PROMPT"] = "0"
os.environ.pop("GH_HOST", None)
for _who in ("AUTHOR", "COMMITTER"):
    os.environ["GIT_%s_NAME" % _who] = "Test"
    os.environ["GIT_%s_EMAIL" % _who] = "test@example.com"
(TMP / "userhome").mkdir()

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, profile  # noqa: E402

h = Harness("Flow v3 profile README and remote creation")

GH_LOG = TMP / "gh.log"
SSH_LOG = TMP / "ssh.log"
FAKE_BIN = TMP / "bin"

# Only shell builtins and git. `api user` answers the login, `repo create` adds the remote that the
# real gh would add, and anything else (`repo view`) answers the visibility JSON.
FAKE_GH = r'''#!/bin/sh
echo "host=$GH_HOST $*" >> "%(log)s"
if [ "$1" = "api" ]; then
    [ "$FAKE_GH_API_EXIT" = "0" ] || { echo "not logged in" >&2; exit "$FAKE_GH_API_EXIT"; }
    echo "$FAKE_GH_LOGIN"
    exit 0
fi
if [ "$1 $2" = "repo create" ]; then
    [ "$FAKE_GH_CREATE_EXIT" = "0" ] || { echo "name already exists" >&2; exit "$FAKE_GH_CREATE_EXIT"; }
    name="$3"
    source=""
    remote=""
    while [ $# -gt 0 ]; do
        case "$1" in
            --source) source="$2"; shift ;;
            --remote) remote="$2"; shift ;;
        esac
        shift
    done
    git -C "$source" remote add "$remote" "git@github.com:$FAKE_GH_LOGIN/$name.git" || exit 1
    echo "https://github.com/$FAKE_GH_LOGIN/$name"
    exit 0
fi
printf "%%s\n" "$FAKE_GH_OUT"
exit 0
''' % {"log": GH_LOG}


def script(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)
    return path


script(FAKE_BIN / "gh", FAKE_GH)
os.environ["PATH"] = str(FAKE_BIN) + os.pathsep + os.environ["PATH"]


def fake_gh(visibility="PRIVATE", api_exit=0, create_exit=0, login="octo"):
    os.environ["FAKE_GH_OUT"] = '{"visibility":"%s"}' % visibility
    os.environ["FAKE_GH_API_EXIT"] = str(api_exit)
    os.environ["FAKE_GH_CREATE_EXIT"] = str(create_exit)
    os.environ["FAKE_GH_LOGIN"] = login
    GH_LOG.write_text("")


def git(root, *args):
    return subprocess.run(["git", "-C", str(root)] + list(args), check=True,
                          capture_output=True, text=True).stdout.strip()


def bare_for(name):
    """A bare repo that serves every SSH push, so a push that goes out really lands somewhere."""
    bare = TMP / (name + "-bare.git")
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True)
    ssh = script(TMP / (name + "-ssh"),
                 '#!/bin/sh\necho "$@" >> "%s"\nexec git receive-pack "%s"\n' % (SSH_LOG, bare))
    os.environ["GIT_SSH_COMMAND"] = str(ssh)
    os.environ["GIT_SSH_VARIANT"] = "simple"
    SSH_LOG.write_text("")
    return bare


def commits(bare):
    return set(git(bare, "rev-list", "--all").split())


def new_profile(name):
    root = TMP / name
    profile.init_layout(root)
    return root


def error_of(fn):
    try:
        fn()
    except profile.ProfileError as exc:
        return str(exc)
    return None


def created(log=None):
    return "repo create" in (GH_LOG.read_text() if log is None else log)


def t1_readme():
    root = new_profile("t1-readme")
    readme = root / "README.md"
    h.test_result("T1 init writes README.md", readme.is_file())
    text = readme.read_text()
    h.test_result("T1 README says how to use it on another machine",
                  "./install.sh --profile" in text and "private" in text.lower(), text[:200])
    h.test_result("T1 README names every layout entry",
                  all(n in text for n in ("principles.md", "projects/", "evidence/", "sources.yaml", "VERSION")))
    h.test_result("T1 README is committed with the layout",
                  "README.md" in git(root, "ls-files").splitlines()
                  and git(root, "rev-list", "--count", "HEAD") == "1"
                  and git(root, "status", "--porcelain") == "")
    readme.write_text("mine\n")
    git(root, "commit", "-q", "-am", "my own readme")
    profile.init_layout(root)
    h.test_result("T1 init never overwrites an existing README", readme.read_text() == "mine\n")
    h.test_result("T1 a README does not add a link", all("README" not in str(t) for _l, t in profile.plan_links(root)))


def t2_create_remote():
    root, bare = new_profile("t2-profile"), bare_for("t2")
    fake_gh()
    head = git(root, "rev-parse", "HEAD")
    url = profile.create_remote(root)
    log = GH_LOG.read_text()
    h.test_result("T2 returns the new remote URL", url == "git@github.com:octo/t2-profile.git", repr(url))
    h.test_result("T2 the repo is created private, named after the directory",
                  "repo create t2-profile --private" in log, log)
    h.test_result("T2 gh is pinned to github.com", "host=github.com repo create" in log, log)
    h.test_result("T2 visibility is confirmed before the push",
                  "repo view github.com/octo/t2-profile --json visibility" in log, log)
    h.test_result("T2 the commit is pushed", head in commits(bare))
    branch = git(root, "symbolic-ref", "--short", "HEAD")
    h.test_result("T2 the branch tracks the new remote",
                  git(root, "rev-parse", "--abbrev-ref", branch + "@{upstream}") == "origin/" + branch)


def t3_refusals():
    root = new_profile("t3-has-remote")
    git(root, "remote", "add", "origin", "git@github.com:octo/elsewhere.git")
    fake_gh()
    message = error_of(lambda: profile.create_remote(root))
    h.test_result("T3 an existing remote is refused", message is not None and "already has a remote" in message,
                  repr(message))
    h.test_result("T3 an existing remote creates nothing", not created())

    spaced = new_profile("t3 bad name")
    fake_gh()
    message = error_of(lambda: profile.create_remote(spaced))
    h.test_result("T3 an unusable name is refused", message is not None and "not a usable GitHub repo name" in message,
                  repr(message))
    h.test_result("T3 an unusable name creates nothing", not created())

    failing, bare = new_profile("t3-gh-fails"), bare_for("t3-gh-fails")
    fake_gh(create_exit=1)
    message = error_of(lambda: profile.create_remote(failing))
    h.test_result("T3 a gh failure is reported", message is not None and "gh repo create failed" in message,
                  repr(message))
    h.test_result("T3 a gh failure leaves no remote and pushes nothing",
                  profile.push_url(failing) is None and commits(bare) == set())


def t4_not_private():
    # gh made the repo but it does not read back as PRIVATE: nothing may be pushed.
    root, bare = new_profile("t4-public"), bare_for("t4")
    fake_gh(visibility="PUBLIC")
    message = error_of(lambda: profile.create_remote(root))
    h.test_result("T4 a repo that is not private is not pushed",
                  message is not None and "nothing was pushed" in message and "is public" in message, repr(message))
    h.test_result("T4 nothing reached the remote", commits(bare) == set() and SSH_LOG.read_text() == "")


def setup(*args):
    return subprocess.run([sys.executable, "-m", "scripts.flow3", "profile", "setup", *args], cwd=str(ROOT),
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)


def reset_prefs():
    prefs = profile.prefs_file()
    if prefs.exists():
        prefs.unlink()
    link = Path(os.environ["HOME"]) / ".claude" / "principles.md"
    if link.is_symlink():
        link.unlink()


def t5_cli_flag():
    reset_prefs()
    target, bare = TMP / "t5-profile", bare_for("t5")
    fake_gh()
    done = setup("--path", str(target), "--create", "--create-remote")
    out = done.stdout + done.stderr
    h.test_result("T5 setup --create --create-remote succeeds", done.returncode == 0, out)
    h.test_result("T5 it reports the new private repo",
                  "created and pushed: git@github.com:octo/t5-profile.git (private)" in out, out)
    h.test_result("T5 the layout commit is pushed", git(target, "rev-parse", "HEAD") in commits(bare))
    h.test_result("T5 the profile is recorded", profile.profile_path() == target)
    h.test_result("T5 it is no longer called local-only", "local-only" not in out, out)


def t6_cli_no_flag_no_terminal():
    reset_prefs()
    target = TMP / "t6-profile"
    fake_gh()
    done = setup("--path", str(target), "--create")
    out = done.stdout + done.stderr
    h.test_result("T6 setup --create without a terminal succeeds", done.returncode == 0, out)
    h.test_result("T6 nothing is created or asked without a terminal", GH_LOG.read_text() == "", GH_LOG.read_text())
    h.test_result("T6 the output says how to add the remote later",
                  "local-only profile (no remote)" in out and "--create-remote" in out, out)


def t7_cli_flag_gh_not_ready():
    reset_prefs()
    target = TMP / "t7-profile"
    fake_gh(api_exit=1)
    done = setup("--path", str(target), "--create", "--create-remote")
    out = done.stdout + done.stderr
    h.test_result("T7 a gh that is not signed in is a warning, not a failure",
                  done.returncode == 0 and "warning: no GitHub repo was created" in out, out)
    h.test_result("T7 the profile is still recorded and local-only",
                  profile.profile_path() == target and not created() and "local-only" in out, out)

    relink = setup("--relink", "--create-remote")
    h.test_result("T7 --relink refuses --create-remote", relink.returncode != 0
                  and "stays offline" in relink.stdout + relink.stderr, relink.stdout + relink.stderr)


class _Terminal:
    def isatty(self):
        return True


def ask(target, answer, create=True):
    """Run setup in-process as if on a terminal; returns (the questions asked, whether gh created)."""
    reset_prefs()
    fake_gh()
    asked = []

    def fake_input(prompt=""):
        asked.append(prompt)
        return answer

    real_stdin, real_input = cli.sys.stdin, builtins.input
    cli.sys.stdin, builtins.input = _Terminal(), fake_input
    try:
        args = argparse.Namespace(skip=False, path=str(target), create=create, adopt=False)
        cli._profile_setup(args)
    finally:
        cli.sys.stdin, builtins.input = real_stdin, real_input
    return asked, created()


def t8_offer():
    bare_for("t8")
    asked, made = ask(TMP / "t8-yes", "y")
    h.test_result("T8 a new profile on a terminal is offered a private repo, named with the account",
                  len(asked) == 1 and "octo/t8-yes" in asked[0] and "[y/N]" in asked[0], repr(asked))
    h.test_result("T8 yes creates it", made)

    for label, answer in (("blank", ""), ("no", "n"), ("other", "maybe")):
        asked, made = ask(TMP / ("t8-" + label), answer)
        h.test_result("T8 %s answer creates nothing" % label, len(asked) == 1 and not made, repr(asked))

    existing = new_profile("t8-existing")
    asked, made = ask(existing, "y", create=False)
    h.test_result("T8 an existing profile is never asked", asked == [] and not made, repr(asked))
    asked, made = ask(existing, "y", create=True)
    h.test_result("T8 --create on a profile that already exists is not asked either", asked == [] and not made,
                  repr(asked))


def t9_install_sh():
    home = TMP / "t9-home"
    home.mkdir()
    target, bare = TMP / "t9-profile", bare_for("t9")
    fake_gh()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FLOW3_", "XDG_"))}
    env["HOME"] = str(home)
    done = subprocess.run(["bash", str(ROOT / "install.sh"), "--from-worktree", "--create-profile", str(target),
                           "--profile-remote"], capture_output=True, text=True, env=env,
                          stdin=subprocess.DEVNULL, timeout=180)
    out = done.stdout + done.stderr
    h.test_result("T9 install.sh --create-profile --profile-remote succeeds", done.returncode == 0, out[-800:])
    h.test_result("T9 install.sh created and pushed the private repo",
                  "created and pushed" in out and git(target, "rev-parse", "HEAD") in commits(bare), out[-800:])
    h.test_result("T9 the new profile carries the README", (target / "README.md").is_file())

    text = (ROOT / "install.sh").read_text()
    h.test_result("T9 the install prompt explains the three answers",
                  all(s in text for s in ("Profile repo (optional)", "new:<path>", "(blank)", "<path>       use")))


LATE_BIN = TMP / "late-bin"
# A gh whose repo create fails after the repo exists on GitHub (no local remote is added). `repo view`
# answers the visibility in LATE_VIS, or exits 1 when LATE_VIS is unset (no such repo).
LATE_GH = r'''#!/bin/sh
echo "host=$GH_HOST $*" >> "%(log)s"
if [ "$1" = "api" ]; then
    echo "octo"
    exit 0
fi
if [ "$1 $2" = "repo create" ]; then
    [ -z "$LATE_ORIGIN_IN" ] || git -C "$LATE_ORIGIN_IN" remote add origin git@github.com:octo/half.git
    echo "boom: connection reset" >&2
    exit 1
fi
if [ "$1 $2" = "repo view" ]; then
    [ -n "$LATE_VIS" ] || { echo "Could not resolve to a Repository" >&2; exit 1; }
    echo "{\"visibility\":\"$LATE_VIS\"}"
    exit 0
fi
exit 0
''' % {"log": GH_LOG}
script(LATE_BIN / "gh", LATE_GH)


@contextlib.contextmanager
def late_gh(visibility=None):
    """Put the failing gh first on PATH; LATE_VIS (if any) is what its repo view reports."""
    saved = os.environ["PATH"]
    os.environ["PATH"] = str(LATE_BIN) + os.pathsep + saved
    if visibility is None:
        os.environ.pop("LATE_VIS", None)
    else:
        os.environ["LATE_VIS"] = visibility
    GH_LOG.write_text("")
    try:
        yield
    finally:
        os.environ["PATH"] = saved
        os.environ.pop("LATE_VIS", None)


def t10_late_failure_private_recipe():
    root, bare = new_profile("t10-late-private"), bare_for("t10")
    with late_gh(visibility="PRIVATE"):
        message = error_of(lambda: profile.create_remote(root))
    h.test_result("T10 a gh failure after the create starts 'gh repo create failed: '",
                  message is not None and message.startswith("gh repo create failed: "), repr(message))
    h.test_result("T10 a private repo that exists is named and given the recipe",
                  message is not None and "octo/t10-late-private" in message and "exists" in message.lower()
                  and "remote add origin https://github.com/octo/t10-late-private.git" in message
                  and "profile push" in message, repr(message))
    h.test_result("T10 the failed create adds no remote and pushes nothing",
                  profile.push_url(root) is None and commits(bare) == set() and SSH_LOG.read_text() == "",
                  repr(message))


def t25_late_failure_with_remote_already_written():
    root = new_profile("t25-late-origin")
    os.environ["LATE_ORIGIN_IN"] = str(root)
    try:
        with late_gh(visibility="PRIVATE"):
            message = error_of(lambda: profile.create_remote(root))
    finally:
        os.environ.pop("LATE_ORIGIN_IN", None)
    h.test_result("T25 when the failed create left the remote behind, the recipe is set-url, not add",
                  message is not None and profile.push_url(root) is not None
                  and "remote set-url origin https://github.com/octo/t25-late-origin.git" in message
                  and "remote add origin" not in message, repr(message))


def t11_late_failure_public_or_no_probe():
    public = new_profile("t11-late-public")
    with late_gh(visibility="PUBLIC"):
        message = error_of(lambda: profile.create_remote(public))
    h.test_result("T11 a late failure whose repo reads back public says it is not private",
                  message is not None and message.startswith("gh repo create failed: ")
                  and "not private" in message.lower(), repr(message))
    h.test_result("T11 a public repo is given no private-repo recipe",
                  message is not None and "remote add origin" not in message, repr(message))

    missing = new_profile("t11-late-missing")
    with late_gh(visibility=None):
        message = error_of(lambda: profile.create_remote(missing))
    lowered = (message or "").lower()
    h.test_result("T11 a probe that finds no repo adds no extra text",
                  message is not None and message.startswith("gh repo create failed: ")
                  and "not private" not in lowered and "exists" not in lowered
                  and "remote add origin" not in message, repr(message))
    h.test_result("T11 no remote is added in either case",
                  profile.push_url(public) is None and profile.push_url(missing) is None)


def t12_setup_late_failure_is_a_warning():
    reset_prefs()
    target = TMP / "t12-profile"
    with late_gh(visibility="PRIVATE"):
        done = setup("--path", str(target), "--create", "--create-remote")
    out = done.stdout + done.stderr
    h.test_result("T12 a late gh failure in setup is a warning and exits 0",
                  done.returncode == 0 and "warning:" in out and "gh repo create failed" in out, out)
    h.test_result("T12 the profile stays local-only", profile.push_url(target) is None, out)


def t13_dash_names_never_reach_gh():
    for name in ("--public", "-x"):
        root = new_profile(name)
        fake_gh()
        message = error_of(lambda: profile.create_remote(root))
        h.test_result("T13 a profile directory named %r is refused as a repo name" % name,
                      message is not None and "not a usable GitHub repo name" in message, repr(message))
        h.test_result("T13 gh is never asked to create a repo named %r" % name,
                      not created(), GH_LOG.read_text())


def t14_skip_with_create_remote_is_usage_error():
    reset_prefs()
    fake_gh()
    done = setup("--skip", "--create-remote")
    out = done.stdout + done.stderr
    h.test_result("T14 --skip with --create-remote is a usage error that names the flag",
                  done.returncode != 0 and "--create-remote" in out, out)
    h.test_result("T14 nothing is created", not created(), GH_LOG.read_text())


def t15_setup_flag_with_existing_origin():
    reset_prefs()
    root = new_profile("t15-has-origin")
    git(root, "remote", "add", "origin", "git@github.com:octo/elsewhere.git")
    fake_gh()
    done = setup("--path", str(root), "--create", "--create-remote")
    out = done.stdout + done.stderr
    h.test_result("T15 --create-remote on a profile with an origin says so and that nothing was created",
                  "already has a remote" in out and "nothing created" in out, out)
    h.test_result("T15 no repo is created for it", not created(), GH_LOG.read_text())
    h.test_result("T15 setup still exits 0", done.returncode == 0, out)


def t16_public_readback_is_a_hard_stop():
    reset_prefs()
    target, bare = TMP / "t16-profile", bare_for("t16")
    fake_gh(visibility="PUBLIC")
    done = setup("--path", str(target), "--create", "--create-remote")
    out = done.stdout + done.stderr
    h.test_result("T16 a public read-back makes setup exit non-zero and names the public remote",
                  done.returncode != 0 and "is public; make it private" in out and "Traceback" not in out, out)
    h.test_result("T16 nothing is pushed", commits(bare) == set() and SSH_LOG.read_text() == "", out)


def t17_flag_non_terminal_prints_then_creates():
    reset_prefs()
    target, bare = TMP / "t17-profile", bare_for("t17")
    fake_gh()
    done = setup("--path", str(target), "--create", "--create-remote")
    out = done.stdout + done.stderr
    h.test_result("T17 the flag path prints 'would create <login>/<name> (private)'",
                  "would create octo/t17-profile (private)" in out, out)
    h.test_result("T17 without a terminal the flag creates without asking", "[y/N]" not in out and created(), out)
    h.test_result("T17 the layout commit is pushed", git(target, "rev-parse", "HEAD") in commits(bare), out)


def ask_capture(target, answer="", eof=False, create_remote=False, interrupt=False):
    """Run setup in-process on a terminal; returns (return code, questions asked, whether gh created, output)."""
    reset_prefs()
    fake_gh()
    asked = []

    def fake_input(prompt=""):
        asked.append(prompt)
        if eof:
            raise EOFError
        if interrupt:
            raise KeyboardInterrupt
        return answer

    real_stdin, real_input = cli.sys.stdin, builtins.input
    cli.sys.stdin, builtins.input = _Terminal(), fake_input
    out = io.StringIO()
    try:
        args = argparse.Namespace(skip=False, path=str(target), create=True, adopt=False,
                                  create_remote=create_remote)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = cli._profile_setup(args)
    finally:
        cli.sys.stdin, builtins.input = real_stdin, real_input
    return rc, asked, created(), out.getvalue()


def t18_terminal_flag_confirms():
    bare_for("t18")
    rc, asked, made, out = ask_capture(TMP / "t18-yes", answer="yes", create_remote=True)
    h.test_result("T18 on a terminal the flag still asks, naming the account and repo",
                  len(asked) == 1 and "[y/N]" in asked[0] and "octo/t18-yes" in asked[0], repr(asked))
    h.test_result("T18 yes with the flag creates the repo", made, out)

    rc, asked, made, out = ask_capture(TMP / "t18-no", answer="n", create_remote=True)
    h.test_result("T18 no with the flag creates nothing, says so, and exits 0",
                  len(asked) == 1 and not made and "nothing created" in out and rc == 0, repr((rc, out)))


def t19_offer_path_prints_would_create():
    bare_for("t19")
    rc, asked, made, out = ask_capture(TMP / "t19-offer", answer="n")
    h.test_result("T19 the offer path prints 'would create octo/<name> (private)' before asking",
                  "would create octo/t19-offer (private)" in out and len(asked) == 1, out)


def t20_eof_at_question_is_no():
    bare_for("t20")
    for create_remote in (False, True):
        label = "flag" if create_remote else "offer"
        rc, asked, made, out = ask_capture(TMP / ("t20-eof-" + label), eof=True, create_remote=create_remote)
        h.test_result("T20 EOF at the question (%s path) creates nothing and exits 0" % label,
                      rc == 0 and len(asked) == 1 and not made and "Traceback" not in out, repr((rc, out)))


def t26_ctrl_c_at_question_is_no():
    bare_for("t26")
    for create_remote in (False, True):
        label = "flag" if create_remote else "offer"
        try:
            rc, asked, made, out = ask_capture(TMP / ("t26-int-" + label), interrupt=True,
                                               create_remote=create_remote)
        except KeyboardInterrupt:
            rc, asked, made, out = None, [], False, "KeyboardInterrupt escaped"
        h.test_result("T26 Ctrl-C at the question (%s path) creates nothing and exits 0" % label,
                      rc == 0 and len(asked) == 1 and not made, repr((rc, out)))
    h.test_result("T26 Ctrl-C with the flag says nothing was created", "nothing created" in out, out)


def t21_gh_login_rules():
    for login in ("bad.name", "-lead", "trail-"):
        fake_gh(login=login)
        result = profile.gh_login()
        h.test_result("T21 the login %r is rejected" % login,
                      isinstance(result, tuple) and result[0] is None, repr(result))
    fake_gh(login="octo-cat1")
    result = profile.gh_login()
    h.test_result("T21 the login octo-cat1 is accepted",
                  isinstance(result, tuple) and result[0] == "octo-cat1", repr(result))


def t22_readme_lists_itself():
    root = new_profile("t22-readme")
    text = (root / "README.md").read_text()
    rows = [line for line in text.splitlines() if line.lstrip().startswith("|") and "README.md" in line]
    h.test_result("T22 the generated README has a row for README.md in its What-is-in-here table",
                  "What is in here" in text and len(rows) >= 1, text[:400])


def t23_create_remote_docstring_has_raises():
    doc = profile.create_remote.__doc__ or ""
    h.test_result("T23 create_remote's docstring has a Raises section naming ProfileError",
                  "Raises" in doc and "ProfileError" in doc, doc[:300])


def t24_dash_name_cli_warns_before_any_would_create():
    reset_prefs()
    target = TMP / "--public"
    fake_gh()
    done = setup("--path", str(target), "--create", "--create-remote")
    out = done.stdout + done.stderr
    h.test_result("T24 a dash-named profile prints no 'would create' line", "would create" not in out, out)
    h.test_result("T24 the warning names the unusable repo name",
                  "warning:" in out and "not a usable GitHub repo name" in out, out)
    h.test_result("T24 gh is never asked to create a repo", not created(), GH_LOG.read_text())
    h.test_result("T24 setup exits 0 and the profile stays local-only", done.returncode == 0, out)


CASES = [
    ("T1 README", t1_readme),
    ("T2 create remote", t2_create_remote),
    ("T3 refusals", t3_refusals),
    ("T4 not private", t4_not_private),
    ("T5 cli flag", t5_cli_flag),
    ("T6 cli no flag", t6_cli_no_flag_no_terminal),
    ("T7 cli gh not ready", t7_cli_flag_gh_not_ready),
    ("T8 offer", t8_offer),
    ("T9 install.sh", t9_install_sh),
    ("T10 late failure private", t10_late_failure_private_recipe),
    ("T11 late failure public or no probe", t11_late_failure_public_or_no_probe),
    ("T12 setup late failure", t12_setup_late_failure_is_a_warning),
    ("T13 dash names", t13_dash_names_never_reach_gh),
    ("T14 skip with create-remote", t14_skip_with_create_remote_is_usage_error),
    ("T15 flag with existing origin", t15_setup_flag_with_existing_origin),
    ("T16 public read-back", t16_public_readback_is_a_hard_stop),
    ("T17 flag non-terminal", t17_flag_non_terminal_prints_then_creates),
    ("T18 terminal flag", t18_terminal_flag_confirms),
    ("T19 offer prints would-create", t19_offer_path_prints_would_create),
    ("T20 EOF is no", t20_eof_at_question_is_no),
    ("T21 gh_login rules", t21_gh_login_rules),
    ("T22 README lists itself", t22_readme_lists_itself),
    ("T23 create_remote docstring", t23_create_remote_docstring_has_raises),
    ("T24 dash name CLI warns first", t24_dash_name_cli_warns_before_any_would_create),
    ("T25 late failure, remote already written", t25_late_failure_with_remote_already_written),
    ("T26 Ctrl-C is no", t26_ctrl_c_at_question_is_no),
]

for case_name, case in CASES:
    try:
        case()
    except Exception:
        h.test_result("%s ran without error" % case_name, False, traceback.format_exc())

h.summarize_and_exit()
