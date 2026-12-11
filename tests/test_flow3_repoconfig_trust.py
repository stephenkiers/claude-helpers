#!/usr/bin/env python3
"""Trust-boundary follow-ups to #709: the principles path is normalised for protection, the in-repo
budget cannot be NaN or infinite, and the doctor's summary and warnings are checked through the CLI."""

import _test_harness  # noqa: F401  (isolates direct runs)
import contextlib
import io
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _tempdirs import temp_dir  # noqa: E402
TMP = Path(temp_dir(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ["HOME"] = str(TMP / "userhome")  # no personal git config or principles file leaks in
(TMP / "userhome").mkdir()
os.environ["CLAUDE_CHECK_MAX_CONCURRENT"] = "0"

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli, repoconfig  # noqa: E402
from scripts.flow3.context import Ctx  # noqa: E402
from scripts.flow3.repoconfig import ConfigError  # noqa: E402
from scripts.flow3.state import FlowDir  # noqa: E402
from scripts.flow3.steps import work  # noqa: E402

h = Harness("Flow v3 repo config trust follow-ups")

BASE = 'provider: local\ncheck:\n  full: "true"\n'
CONSENSUS = BASE + "questions:\n  panel_stances: true\n  consensus: apply\n"


def sh(args, cwd):
    subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def make_repo(name, in_repo=None, outside=None):
    """A clone with main pushed, an empty config home of its own, and the given config files."""
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    (clone / "README.md").write_text("hi\n")
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    cfg_home = TMP / (name + "-cfg")
    cfg_home.mkdir()
    os.environ["FLOW3_CONFIG_HOME"] = str(cfg_home)
    if in_repo is not None:
        path = clone / ".claude" / "flow.yaml"
        path.parent.mkdir()
        path.write_text(in_repo)
    if outside is not None:
        repoconfig.external_config_file(clone).write_text(outside)
    return clone


def case(fn):
    """Run one behaviour; an exception fails it without hiding the others."""
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        h.test_result(fn.__name__, False, "%s: %s" % (type(exc).__name__, exc))


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = cli.main(argv)
    return rc, out.getvalue(), err.getvalue()


def p1_principles_forms_are_normalised_for_protection():
    h.test_result("P1 the default principles path is protected as written",
                  repoconfig.always_protected(repoconfig.parse(BASE)) == [".claude/flow.yaml", "docs/principles.md"],
                  str(repoconfig.always_protected(repoconfig.parse(BASE))))
    for raw in ("./docs/p.md", "docs//p.md"):
        cfg = repoconfig.parse(BASE + "principles: %s\n" % raw)
        paths = repoconfig.always_protected(cfg)
        h.test_result("P1 principles %s protects docs/p.md" % raw,
                      paths == [".claude/flow.yaml", raw, "docs/p.md"], str(paths))


def p2_work_protects_normalised_principles():
    for raw in ("./docs/p.md", "docs//p.md"):
        name = "p2" + str(abs(hash(raw)))
        repo = make_repo(name, in_repo=BASE + "principles: %s\n" % raw)
        cfg = repoconfig.load(repo)
        flow = FlowDir.create(name, 1, "Ticket p2", repo)
        paths = work.protected_paths(Ctx(flow=flow, cfg=cfg, repo_root=repo, provider=None))
        h.test_result("P2 work.protected_paths covers principles %s" % raw,
                      paths[:2] == [".claude/flow.yaml", raw] and "docs/p.md" in paths, str(paths))


def n1_non_finite_budgets_are_rejected():
    for field in ("soft_usd", "hard_usd"):
        for value in (".nan", ".inf", "-.inf"):
            text = BASE + "budget:\n  %s: %s\n" % (field, value)
            try:
                repoconfig.parse(text)
                ok = False
            except ConfigError as exc:
                ok = ("budget.%s" % field) in str(exc)
            h.test_result("N1 budget.%s: %s is rejected" % (field, value), ok)


def n2_in_repo_nan_budget_fails_to_load():
    repo = make_repo("n2", in_repo=BASE + "budget:\n  soft_usd: .nan\n  hard_usd: .nan\n")
    try:
        repoconfig.load(repo)
        ok = False
    except ConfigError as exc:
        ok = "budget" in str(exc)
    h.test_result("N2 an in-repo nan budget is a ConfigError", ok)


def d1_doctor_summary_counts_ignored_keys():
    repo = make_repo("d1", in_repo=CONSENSUS)
    rc, out, err = run_cli(["doctor", "--repo-root", str(repo)])
    h.test_result("D1 doctor with in-repo widening keys passes and says so",
                  rc == 0 and "Doctor passed with 1 trust-widening key(s) ignored" in out, out + err)


def d2_doctor_with_outside_config_is_plain():
    repo = make_repo("d2", in_repo=CONSENSUS, outside=CONSENSUS)
    rc, out, err = run_cli(["doctor", "--repo-root", str(repo)])
    h.test_result("D2 doctor with an outside config prints the plain summary",
                  rc == 0 and "Doctor passed: " in out and "trust-widening" not in out, out + err)


for fn in (p1_principles_forms_are_normalised_for_protection, p2_work_protects_normalised_principles,
           n1_non_finite_budgets_are_rejected, n2_in_repo_nan_budget_fails_to_load,
           d1_doctor_summary_counts_ignored_keys, d2_doctor_with_outside_config_is_plain):
    case(fn)

h.summarize_and_exit()
