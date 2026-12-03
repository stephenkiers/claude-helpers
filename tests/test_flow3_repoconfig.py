#!/usr/bin/env python3
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
TMP = Path(tempfile.mkdtemp(prefix="flow3-test-")).resolve()
os.environ["FLOW3_HOME"] = str(TMP / "home")
os.environ.pop("FLOW3_CONFIG_HOME", None)  # this suite checks the default location; run_all pins it
os.environ.pop("CLAUDE_CHECK_MAX_CONCURRENT", None)  # run_all pins it to 0; this suite asserts doctor's default and flow.yaml limit notes

from _test_harness import Harness  # noqa: E402


def sh(args, cwd):
    return subprocess.run(args, cwd=str(cwd), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True).stdout.strip()


def make_repo(name, files=None):
    """A bare origin plus a clone with main pushed. Returns (clone, origin)."""
    origin = TMP / (name + "-origin.git")
    clone = TMP / name
    sh(["git", "init", "--bare", "-q", "-b", "main", str(origin)], TMP)
    sh(["git", "clone", "-q", str(origin), str(clone)], TMP)
    sh(["git", "config", "user.name", "t"], clone)
    sh(["git", "config", "user.email", "t@example.invalid"], clone)
    for rel, text in (files or {"README.md": "hi\n"}).items():
        p = clone / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", "init"], clone)
    sh(["git", "push", "-q", "origin", "main"], clone)
    sh(["git", "remote", "set-head", "origin", "main"], clone)
    return clone, origin


def commit_push(clone, rel, text, msg, branch="main"):
    p = clone / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    sh(["git", "add", "-A"], clone)
    sh(["git", "commit", "-q", "-m", msg], clone)
    sh(["git", "push", "-q", "origin", "HEAD:" + branch], clone)
    return sh(["git", "rev-parse", "HEAD"], clone)

import json  # noqa: E402

from scripts.flow3 import config, repoconfig  # noqa: E402
from scripts.flow3.repoconfig import ConfigError  # noqa: E402

h = Harness("Flow v3 repoconfig")


def raises(text, needle):
    try:
        repoconfig.parse(text)
    except ConfigError as exc:
        return needle in str(exc)
    return False


# defaults
cfg = repoconfig.parse("check:\n  full: just check\n")
h.test_result("defaults", cfg.base == "main" and cfg.provider == "github" and cfg.install is None
              and cfg.check_fast == "just check" and cfg.check_timeout_secs == 900
              and cfg.merge_method == "squash" and cfg.merge_command is None
              and cfg.pre_merge == () and cfg.post_merge == () and cfg.protected_paths == ()
              and cfg.principles == "docs/principles.md" and cfg.models == {}
              and cfg.soft_usd == config.SOFT_BUDGET_USD and cfg.hard_usd == config.HARD_BUDGET_USD, str(cfg))
full = repoconfig.parse("""
base: develop
provider: local
install: npm ci
check: {fast: npm run lint, full: npm test, timeout_secs: 60}
merge:
  method: command
  command: just merge {pr}
  pre_merge: [a, b]
  post_merge: [c]
protected_paths: [db/migrations/, package-lock.json]
principles: docs/p.md
budget: {soft_usd: 5, hard_usd: 9.5}
models: {"*": haiku, reviewer: opus}
""")
h.test_result("all keys parsed", full.base == "develop" and full.provider == "local"
              and full.install == "npm ci" and full.check_fast == "npm run lint"
              and full.check_full == "npm test" and full.check_timeout_secs == 60
              and full.merge_method == "command" and full.merge_command == "just merge {pr}"
              and full.pre_merge == ("a", "b") and full.post_merge == ("c",)
              and full.protected_paths == ("db/migrations/", "package-lock.json")
              and full.principles == "docs/p.md" and full.soft_usd == 5 and full.hard_usd == 9.5
              and full.models == {"*": "haiku", "reviewer": "opus"}, str(full))

# errors name the key
h.test_result("missing check.full", raises("base: main\n", "check.full"))
h.test_result("missing check.full (empty check)", raises("check: {}\n", "check.full"))
h.test_result("unknown top-level key", raises("check: {full: x}\nbogus: 1\n", "bogus"))
h.test_result("unknown nested key (check)", raises("check: {full: x, slow: y}\n", "check.slow"))
h.test_result("unknown nested key (merge)", raises("check: {full: x}\nmerge: {how: y}\n", "merge.how"))
h.test_result("unknown nested key (budget)", raises("check: {full: x}\nbudget: {max: 1}\n", "budget.max"))
h.test_result("wrong type: base", raises("base: [a]\ncheck: {full: x}\n", "base"))
h.test_result("wrong type: timeout", raises("check: {full: x, timeout_secs: soon}\n", "check.timeout_secs"))
h.test_result("wrong type: commit_hooks", raises("check: {full: x}\ncommit_hooks: never\n", "commit_hooks"))
h.test_result("wrong type: format", raises("check: {full: x}\nformat: [a]\n", "format"))
h.test_result("wrong type: check.base", raises("check: {full: x, base: sometimes}\n", "check.base"))
h.test_result("wrong type: timeout bool", raises("check: {full: x, timeout_secs: true}\n", "check.timeout_secs"))

# check.per_unit and check.confirm_red (#571)
h.test_result("check.per_unit defaults off and check.confirm_red defaults on",
              cfg.check_per_unit is False and cfg.check_confirm_red is True)
knobs = repoconfig.parse("check: {full: x, per_unit: true, confirm_red: false}\n")
h.test_result("check.per_unit and check.confirm_red parse", knobs.check_per_unit is True and knobs.check_confirm_red is False)
h.test_result("wrong type: check.per_unit", raises("check: {full: x, per_unit: often}\n", "check.per_unit"))
h.test_result("wrong type: check.confirm_red", raises("check: {full: x, confirm_red: 1}\n", "check.confirm_red"))
plain = repoconfig.render({"check": {"full": "just check"}})
h.test_result("the template explains both keys and sets neither by default",
              "# per_unit: true" in plain and "# confirm_red: false" in plain
              and repoconfig.parse(plain).check_per_unit is False and repoconfig.parse(plain).check_confirm_red is True, plain)
set_ = repoconfig.parse(repoconfig.render({"check": {"full": "just check", "per_unit": True, "confirm_red": False}}))
h.test_result("render keeps per_unit and confirm_red when they are set",
              set_.check_per_unit is True and set_.check_confirm_red is False)
# check.max_concurrent
h.test_result("check.max_concurrent defaults to no limit",
              repoconfig.parse("check: {full: x}\n").check_max_concurrent is None)
h.test_result("check.max_concurrent parses", repoconfig.parse("check: {full: x, max_concurrent: 2}\n")
              .check_max_concurrent == 2)
for bad in ("0", "-1", "true", "two", "1.5"):
    h.test_result("bad check.max_concurrent: %s" % bad,
                  raises("check: {full: x, max_concurrent: %s}\n" % bad, "check.max_concurrent"))
h.test_result("the template explains max_concurrent and keeps it unset",
              "# max_concurrent:" in plain and repoconfig.parse(plain).check_max_concurrent is None)
h.test_result("render keeps max_concurrent when it is set",
              repoconfig.parse(repoconfig.render({"check": {"full": "just check", "max_concurrent": 1}}))
              .check_max_concurrent == 1)
h.test_result("wrong type: protected_paths", raises("check: {full: x}\nprotected_paths: a\n", "protected_paths"))
h.test_result("wrong type: check not a mapping", raises("check: just check\n", "check"))
h.test_result("wrong type: budget", raises("check: {full: x}\nbudget: {soft_usd: lots}\n", "budget.soft_usd"))
h.test_result("budget soft above hard", raises("check: {full: x}\nbudget: {soft_usd: 9, hard_usd: 1}\n", "budget.soft_usd"))
h.test_result("bad provider", raises("check: {full: x}\nprovider: gitlab\n", "provider"))
h.test_result("bad merge method", raises("check: {full: x}\nmerge: {method: rebase}\n", "merge.method"))
h.test_result("command method needs command", raises("check: {full: x}\nmerge: {method: command}\n", "merge.command"))
h.test_result("bad model", raises("check: {full: x}\nmodels: {reviewer: gpt}\n", "models.reviewer"))
h.test_result("unknown model role", raises("check: {full: x}\nmodels: {wizard: opus}\n", "models.wizard"))
h.test_result("not a mapping", raises("- a\n- b\n", "mapping"))
h.test_result("invalid yaml", raises("check: [unclosed\n", "YAML"))
h.test_result("empty file", raises("", "check.full"))

# render / parse round trip
vals = {"base": "main", "provider": "local", "install": "npm ci",
        "check": {"fast": "just check-minimum", "full": "just check"}}
rt = repoconfig.parse(repoconfig.render(vals))
h.test_result("render round trip", rt.base == "main" and rt.provider == "local" and rt.install == "npm ci"
              and rt.check_fast == "just check-minimum" and rt.check_full == "just check", str(rt))
rich = {"base": 'we"ird', "provider": "github", "check": {"full": "make check && echo 'x: y'"},
        "merge": {"method": "command", "command": "just merge {pr}", "pre_merge": ["a b"], "post_merge": ["c"]},
        "protected_paths": ["db/"], "models": {"*": "haiku"}, "budget": {"soft_usd": 3, "hard_usd": 7}}
rt2 = repoconfig.parse(repoconfig.render(rich))
h.test_result("render round trip with quoting and every section",
              rt2.base == 'we"ird' and rt2.check_full == "make check && echo 'x: y'"
              and rt2.merge_command == "just merge {pr}" and rt2.pre_merge == ("a b",)
              and rt2.protected_paths == ("db/",) and rt2.models == {"*": "haiku"} and rt2.hard_usd == 7, str(rt2))
text = repoconfig.render(vals)
h.test_result("render is commented", text.count("#") >= 3)
h.test_result("render without a check command is rejected by parse", raises(repoconfig.render({"base": "main"}), "check.full"))

# detect
jf, _ = make_repo("justy", {"justfile": "check:\n    echo ok\n\ncheck-minimum:\n    echo fast\n",
                            "requirements.txt": "x\n"})
d = repoconfig.detect(jf)
h.test_result("detect justfile", d["check"] == {"full": "just check", "fast": "just check-minimum"}
              and d["base"] == "main" and d["install"] == "pip install -r requirements.txt"
              and d["provider"] == "local", str(d))
jf2, _ = make_repo("justy2", {"justfile": "check:\n    echo ok\n"})
h.test_result("detect justfile without check-minimum", repoconfig.detect(jf2)["check"]["fast"] == "just check")
pk, _ = make_repo("pkg", {"package.json": json.dumps({"scripts": {"test": "jest"}}), "package-lock.json": "{}"})
d = repoconfig.detect(pk)
h.test_result("detect package.json test", d["check"]["full"] == "npm run test" and d["install"] == "npm ci", str(d))
pk2, _ = make_repo("pkg2", {"package.json": json.dumps({"scripts": {"test": "jest", "check": "tsc"}})})
h.test_result("detect prefers scripts.check", repoconfig.detect(pk2)["check"]["full"] == "npm run check")
mk, _ = make_repo("mk", {"Makefile": "test:\n\techo\n"})
h.test_result("detect Makefile", repoconfig.detect(mk)["check"]["full"] == "make test")
nothing, _ = make_repo("nothing")
h.test_result("detect nothing", repoconfig.detect(nothing)["check"] == {} and repoconfig.detect(nothing)["install"] is None)
sh(["git", "remote", "set-url", "origin", "git@github.com:acme/widgets.git"], nothing)
h.test_result("detect github provider", repoconfig.detect(nothing)["provider"] == "github")

# repo_name
h.test_result("repo_name from origin URL", repoconfig.repo_name(nothing) == "widgets")
sh(["git", "remote", "set-url", "origin", "https://github.com/acme/other-thing.git/"], nothing)
h.test_result("repo_name strips .git and trailing slash", repoconfig.repo_name(nothing) == "other-thing")
plain = TMP / "my repo!"
plain.mkdir()
sh(["git", "init", "-q", str(plain)], TMP)
h.test_result("repo_name falls back to a safe directory name", repoconfig.repo_name(plain) == "my-repo", repoconfig.repo_name(plain))
sh(["git", "remote", "add", "origin", "https://x.example/a/..git"], plain)
h.test_result("repo_name is always one safe component", "/" not in repoconfig.repo_name(plain)
              and repoconfig.repo_name(plain) not in ("", ".", ".."))

# check.tests and questions.trust
BASE_YAML = 'provider: local\ncheck:\n  full: "true"\n'
t = repoconfig.parse(BASE_YAML)
h.test_result("check.tests defaults to None and questions.trust to low", t.check_tests is None and t.questions_trust == "low")
t = repoconfig.parse('provider: local\ncheck:\n  full: "true"\n  tests: "pytest {files}"\nquestions:\n  trust: normal\n')
h.test_result("check.tests and questions.trust parse", t.check_tests == "pytest {files}" and t.questions_trust == "normal")
h.test_result("check.tests without {files} is rejected",
              raises('provider: local\ncheck:\n  full: "true"\n  tests: "pytest"\n', "check.tests"))
h.test_result("questions.trust must be low or normal", raises(BASE_YAML + "questions:\n  trust: high\n", "questions.trust"))
h.test_result("an unknown questions key is rejected", raises(BASE_YAML + "questions:\n  mode: x\n", "questions"))
text = repoconfig.render({"check": {"full": "just check", "tests": "pytest -q {files}"}, "questions": {"trust": "normal"}})
rt = repoconfig.parse(text)
h.test_result("template round trip keeps check.tests and questions.trust",
              rt.check_tests == "pytest -q {files}" and rt.questions_trust == "normal", text)
text = repoconfig.render({"check": {"full": "just check"}})
rt = repoconfig.parse(text)
h.test_result("template without tests: commented example, trust low",
              rt.check_tests is None and rt.questions_trust == "low" and "# tests:" in text and "trust: \"low\"" in text
              and "lets the driver measure" in text, text)

# doctor
def write_cfg(repo, check, extra=""):
    p = repo / ".claude" / "flow.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('provider: local\ncheck:\n  full: "%s"\n%s' % (check, extra))
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", "cfg"], repo)
    sh(["git", "push", "-q", "origin", "main"], repo)


green, _ = make_repo("green", {"ok.txt": "yes\n"})
write_cfg(green, "test -f ok.txt && echo green", 'install: "echo installing"\n')
rep = repoconfig.doctor(green)
h.test_result("doctor passes on a green repo", rep.ok, "\n".join(rep.lines))
h.test_result("doctor reports each step", any("install" in x for x in rep.lines)
              and any("skip checks" in x for x in rep.lines) and any("base" in x for x in rep.lines), str(rep.lines))
h.test_result("doctor warns when fast and full are the same command",
              any(x.startswith("note check.fast") for x in rep.lines), str(rep.lines))
h.test_result("doctor says a red mid-flow check is re-run once when the one command is also the full check",
              any("check.confirm_red: false" in x for x in rep.lines)
              and not any("check.per_unit is on" in x for x in rep.lines), str(rep.lines))
h.test_result("check.base defaults to false and parses true",
              repoconfig.load(green).check_base is False)
h.test_result("doctor notes the default limit 1 when check.max_concurrent is unset",
              any(x == "note check limit is 1 (from default)" for x in rep.lines)
              and not any("check.max_concurrent is" in x for x in rep.lines), str(rep.lines))
cap = green / ".claude" / "flow.yaml"
cap.write_text(cap.read_text().replace("  full:", "  max_concurrent: 2\n  full:"))
sh(["git", "add", "-A"], green)
sh(["git", "commit", "-q", "-m", "cap"], green)
sh(["git", "push", "-q", "origin", "main"], green)
rep_cap = repoconfig.doctor(green)
h.test_result("doctor notes check.max_concurrent 2 from flow.yaml when it is set",
              rep_cap.ok and any("check.max_concurrent is 2" in x for x in rep_cap.lines)
              and any(x == "note check limit is 2 (from flow.yaml)" for x in rep_cap.lines)
              and not any("(from default)" in x for x in rep_cap.lines), str(rep_cap.lines))
name = repoconfig.repo_name(green)
doc_json = Path(os.environ["FLOW3_HOME"]) / name / "doctor.json"
h.test_result("doctor writes doctor.json", doc_json.exists()
              and set(json.loads(doc_json.read_text())) == {"config_hash", "base_sha", "ts"})
h.test_result("doctor_passed after a pass", repoconfig.doctor_passed(green))
h.test_result("doctor leaves no extra worktree", len(sh(["git", "worktree", "list"], green).splitlines()) == 1)
write_cfg(green, "test -f ok.txt && echo changed")
h.test_result("doctor_passed flips false when flow.yaml changes", not repoconfig.doctor_passed(green))
repoconfig.doctor(green)
h.test_result("doctor_passed true again after re-running doctor", repoconfig.doctor_passed(green))

# the flow.yaml kept outside the repo
h.test_result("repo_key is owner.name from the origin URL", repoconfig.repo_key(nothing) == "acme.other-thing",
              repoconfig.repo_key(nothing))
noremote = TMP / "noremote"
noremote.mkdir()
sh(["git", "init", "-q", str(noremote)], TMP)
h.test_result("repo_key falls back to the directory name without a remote",
              repoconfig.repo_key(noremote) == "noremote", repoconfig.repo_key(noremote))
ext = repoconfig.external_config_file(green)
h.test_result("the outside file sits beside the state root, named for the repo",
              ext.parent == Path(os.environ["FLOW3_HOME"]).parent / "claude-helpers"
              and ext.name == repoconfig.repo_key(green) + ".flow.yaml", str(ext))
h.test_result("without an outside file the repo's own flow.yaml is in force",
              repoconfig.config_file(green) == green / ".claude" / "flow.yaml")
ext.parent.mkdir(parents=True, exist_ok=True)
ext.write_text('provider: local\ncheck:\n  full: "echo outside"\n')
h.test_result("an outside flow.yaml wins whole over the repo's own",
              repoconfig.config_file(green) == ext and repoconfig.load(green).check_full == "echo outside"
              and not repoconfig.load(green).install)
h.test_result("doctor_passed flips false when an outside flow.yaml appears", not repoconfig.doctor_passed(green))
rep = repoconfig.doctor(green)
h.test_result("doctor names the outside file it parsed", rep.ok and str(ext) in rep.lines[0], str(rep.lines))
ext.write_text('provider: local\ncheck:\n  full: "echo outside again"\n')
h.test_result("doctor_passed flips false when the outside flow.yaml changes", not repoconfig.doctor_passed(green))
ext.unlink()
only = TMP / "only-outside"
only.mkdir()
sh(["git", "init", "-q", "-b", "main", str(only)], TMP)
repoconfig.external_config_file(only).write_text('provider: local\ncheck:\n  full: "true"\n')
h.test_result("a repo with no .claude directory loads from the outside file alone",
              repoconfig.load(only).check_full == "true" and not (only / ".claude").exists())
os.environ["FLOW3_CONFIG_HOME"] = str(TMP / "elsewhere")
h.test_result("FLOW3_CONFIG_HOME moves the outside files",
              repoconfig.external_config_file(only).parent == TMP / "elsewhere")
del os.environ["FLOW3_CONFIG_HOME"]

red, _ = make_repo("red", {"ok.txt": "yes\n"})
write_cfg(red, "echo the suite is broken; exit 1")
rep = repoconfig.doctor(red)
h.test_result("doctor does not run the checks by default: a red base passes",
              rep.ok and any(x.startswith("skip checks") for x in rep.lines) and not any("full check:" in x for x in rep.lines),
              "\n".join(rep.lines))
(Path(os.environ["FLOW3_HOME"]) / repoconfig.repo_name(red) / "doctor.json").unlink()
rep = repoconfig.doctor(red, run_checks=True)
h.test_result("doctor --checks FAILS on a red full check", not rep.ok
              and any(x.startswith("FAIL") and "full check" in x and "exited 1" in x for x in rep.lines),
              "\n".join(rep.lines))
h.test_result("failed doctor says what the check printed", any("suite is broken" in x for x in rep.lines))
red_json = Path(os.environ["FLOW3_HOME"]) / repoconfig.repo_name(red) / "doctor.json"
h.test_result("failed doctor writes no doctor.json", not red_json.exists() and not repoconfig.doctor_passed(red))
h.test_result("doctor removed its worktree after failing", len(sh(["git", "worktree", "list"], red).splitlines()) == 1)

bad, _ = make_repo("badcfg")
rep = repoconfig.doctor(bad)
h.test_result("missing flow.yaml is a failed report, not an exception", not rep.ok and "flow.yaml" in rep.lines[0])
write_cfg(bad, "true", "bogus: 1\n")
rep = repoconfig.doctor(bad)
h.test_result("invalid flow.yaml is a failed report naming the key", not rep.ok and "bogus" in rep.lines[0])
write_cfg(bad, "true", "base: nope\n")
rep = repoconfig.doctor(bad)
h.test_result("missing base branch fails doctor", not rep.ok and any("base" in x and "FAIL" in x for x in rep.lines))

slow, _ = make_repo("slow")
write_cfg(slow, "sleep 30", "")
sh(["sed", "-i.bak", "s/^check:/check:\\n  timeout_secs: 1/", str(slow / ".claude" / "flow.yaml")], slow)
(slow / ".claude" / "flow.yaml.bak").unlink()
sh(["git", "add", "-A"], slow)
sh(["git", "commit", "-q", "-m", "t"], slow)
sh(["git", "push", "-q", "origin", "main"], slow)
rep = repoconfig.doctor(slow, run_checks=True)
h.test_result("doctor --checks fails on a timed-out check", not rep.ok and any("timed out" in x for x in rep.lines), "\n".join(rep.lines))

# doctor and check.tests
nt, _ = make_repo("notests", {"ok.txt": "yes\n"})
write_cfg(nt, "true")
rep = repoconfig.doctor(nt)
h.test_result("doctor notes that check.tests is missing", rep.ok and any(x.startswith("note check.tests is not set") for x in rep.lines),
              "\n".join(rep.lines))


def write_tests_cfg(repo, tests):
    (repo / ".claude" / "flow.yaml").write_text('provider: local\ncheck:\n  full: "true"\n  tests: "%s"\n' % tests)
    sh(["git", "add", "-A"], repo)
    sh(["git", "commit", "-q", "-m", "cfg2"], repo)
    sh(["git", "push", "-q", "origin", "main"], repo)


write_tests_cfg(nt, "true {files}")
rep = repoconfig.doctor(nt, run_checks=True)
h.test_result("doctor ok when the check.tests program resolves", rep.ok and any(x.startswith("ok   tests:") for x in rep.lines)
              and not any("check.tests is not set" in x for x in rep.lines), "\n".join(rep.lines))
write_tests_cfg(nt, "no-such-test-runner-xyz {files}")
rep = repoconfig.doctor(nt, run_checks=True)
h.test_result("doctor FAILS when the check.tests program is missing", not rep.ok and any(x.startswith("FAIL tests:") for x in rep.lines),
              "\n".join(rep.lines))
# -- round 2 (spec-blind author): F4 doctor runs check.tests once; F17 trust value is case-sensitive
import tempfile as _tempfile  # noqa: E402
cnt_dir = Path(_tempfile.mkdtemp(prefix="f4-count-")).resolve()
(cnt_dir / "count.py").write_text("open(%r, 'a').write('x')\n" % str(cnt_dir / "runs.txt"))
write_tests_cfg(nt, "python3 %s {files}" % (cnt_dir / "count.py"))
repoconfig.doctor(nt, run_checks=True)
runs_txt = cnt_dir / "runs.txt"
n_tests_runs = len(runs_txt.read_text()) if runs_txt.exists() else 0
h.test_result("F4: doctor runs check.tests exactly once", n_tests_runs == 1, "runs=%d" % n_tests_runs)
h.test_result("F17: questions.trust is exact: Normal (capitalised) is rejected",
              raises(BASE_YAML + "questions:\n  trust: Normal\n", "questions.trust"))


# round 3: {files} anywhere inside a quoted span is rejected
for tmpl in ('sh -c "pytest {files}"', 'pytest "--junitxml=x {files}"', "sh -c 'pytest {files}'", 'pytest "{files}"'):
    h.test_result("round 3: check.tests %s is rejected, naming the placeholder" % tmpl,
                  raises('provider: local\ncheck:\n  full: "true"\n  tests: %s\n' % json.dumps(tmpl), "{files}"))
for tmpl in ("pytest -q {files}", 'pytest -k "a b" {files}', "FOO='x y' pytest {files}"):
    tt = repoconfig.parse('provider: local\ncheck:\n  full: "true"\n  tests: %s\n' % json.dumps(tmpl))
    h.test_result("round 3: check.tests %s still parses" % tmpl, tt.check_tests == tmpl)


# doctor gates check.tests behind run_checks, like the other check runs
write_tests_cfg(nt, "no-such-test-runner-xyz {files}")
rep = repoconfig.doctor(nt)
h.test_result("doctor without --checks does not run check.tests: a missing runner does not FAIL, and the skip is noted",
              rep.ok and not any("tests:" in x and x.startswith(("ok", "FAIL", "WARN")) for x in rep.lines)
              and any(x.startswith("skip checks") and "check.tests" in x for x in rep.lines), "\n".join(rep.lines))
rep = repoconfig.doctor(nt, run_checks=True)
h.test_result("doctor --checks FAILS on a missing check.tests program, exit 127",
              not rep.ok and any(x.startswith("FAIL tests:") and "127" in x for x in rep.lines), "\n".join(rep.lines))


# comments.trust_org_members
h.test_result("comments.trust_org_members defaults to False",
              repoconfig.parse("check: {full: x}\n").comments_trust_org_members is False)
h.test_result("comments.trust_org_members parses as bool true",
              repoconfig.parse("check: {full: x}\ncomments:\n  trust_org_members: true\n").comments_trust_org_members is True)
h.test_result("comments.trust_org_members parses as bool false",
              repoconfig.parse("check: {full: x}\ncomments:\n  trust_org_members: false\n").comments_trust_org_members is False)
h.test_result("comments.trust_org_members rejects string value",
              raises("check: {full: x}\ncomments:\n  trust_org_members: maybe\n", "comments.trust_org_members"))
h.test_result("comments.trust_org_members rejects number",
              raises("check: {full: x}\ncomments:\n  trust_org_members: 1\n", "comments.trust_org_members"))

h.summarize_and_exit()
