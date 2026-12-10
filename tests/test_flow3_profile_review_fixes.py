#!/usr/bin/env python3
"""Regression tests for the review findings on scripts/flow3/profile.py and cli.py."""
import argparse
import contextlib
import inspect
import io
import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))
os.environ['GIT_CONFIG_GLOBAL'] = os.devnull
os.environ['GIT_CONFIG_NOSYSTEM'] = '1'
os.environ['GIT_TERMINAL_PROMPT'] = '0'
for _who in ('AUTHOR', 'COMMITTER'):
    os.environ['GIT_%s_NAME' % _who] = 'Test'
    os.environ['GIT_%s_EMAIL' % _who] = 'test@example.com'

from _test_harness import Harness  # noqa: E402

from scripts.flow3 import cli  # noqa: E402
from scripts.flow3 import principles  # noqa: E402
from scripts.flow3 import profile as pm  # noqa: E402


@contextlib.contextmanager
def _raises(expected):
    try:
        yield
    except expected:
        return
    raise AssertionError('did not raise %s' % expected.__name__)


class _MonkeyPatch:
    def __init__(self):
        self._undo = []
        self._env = dict(os.environ)
        self._cwd = os.getcwd()

    def setattr(self, target, name, value):
        self._undo.append((target, name, getattr(target, name)))
        setattr(target, name, value)

    def setenv(self, name, value):
        os.environ[name] = value

    def chdir(self, path):
        os.chdir(path)

    def undo(self):
        for target, name, value in reversed(self._undo):
            setattr(target, name, value)
        os.environ.clear()
        os.environ.update(self._env)
        os.chdir(self._cwd)


class _Capsys:
    def __init__(self, out, err):
        self._out, self._err = out, err

    def readouterr(self):
        result = SimpleNamespace(out=self._out.getvalue(), err=self._err.getvalue())
        for buf in (self._out, self._err):
            buf.seek(0)
            buf.truncate()
        return result


def _parametrize(name, values):
    def mark(fn):
        fn.params = (name, values)
        return fn
    return mark


def _git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True, check=True)


def _principle(pid='P-one', statement='Keep the work small and reversible.', title='Small steps',
               spirit='Reversibility beats speed.', revisit_if='Reviews become the bottleneck.'):
    return principles.Principle(id=pid, title=title, statement=statement, spirit=spirit,
                                revisit_if=revisit_if, scope='personal')


def profile(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('FLOW3_CONFIG_HOME', str(tmp_path / 'cfg'))
    root = tmp_path / 'profile'
    pm.init_layout(root)
    return root


def _clean(root):
    return _git(root, 'status', '--porcelain').stdout.strip() == ''


# ---- r0-1: explicit github.com host for gh

def test_visibility_uses_explicit_github_host(tmp_path, monkeypatch):
    calls = []

    class Done:
        returncode = 0
        stdout = '{"visibility": "PRIVATE"}'
        stderr = ''

    monkeypatch.setattr(pm, 'push_url', lambda root, remote='origin': 'git@github.com:o/n.git')
    monkeypatch.setattr(pm.subprocess, 'run', lambda argv, **kw: calls.append(argv) or Done())
    state, _url, _reason = pm.remote_visibility(tmp_path)
    assert state == 'private'
    assert 'github.com/o/n' in calls[0]


# ---- r0-2 / r0-9 / r0-27 / r0-39 / r0-46: validation before any write

@_parametrize('pid', ['a:b', 'my id'])
def test_bad_principle_id_is_rejected_and_tree_unchanged(profile, pid):
    with _raises(pm.ProfileError):
        pm.add_principle(profile, _principle(pid=pid), 'personal', 'owner.name',
                         evidence=pm.Evidence('a quote that is long enough', 's1', '2026-01-01'))
    assert _clean(profile)


def test_newline_injection_in_statement_is_rejected(profile):
    with _raises(pm.ProfileError):
        pm.add_principle(profile, _principle(statement='fine\n## P-x: y'), 'personal', 'owner.name')
    assert _clean(profile)


# ---- r0-3 / r0-19 / r0-28 / r0-35 / r0-42 / r0-50: principles-only quote guard

def _principles_only(profile):
    pm.set_source_mode(profile, 'owner.name', 'principles-only')


def test_quote_in_title_is_refused_for_principles_only(profile):
    _principles_only(profile)
    quote = 'the quoted sentence that must never reach the profile'
    with _raises(pm.ProfileError):
        pm.add_principle(profile, _principle(title=quote), 'personal', 'owner.name',
                         evidence=pm.Evidence(quote, 's1', '2026-01-01'))
    assert _clean(profile)


def test_reflowed_quote_is_refused_for_principles_only(profile):
    _principles_only(profile)
    quote = 'a quote that spans\nlines  with doubled spaces in it'
    statement = 'a quote that spans lines with doubled spaces in it, reflowed.'
    with _raises(pm.ProfileError):
        pm.add_principle(profile, _principle(statement=statement), 'personal', 'owner.name',
                         evidence=pm.Evidence(quote, 's1', '2026-01-01'))


# ---- r0-4 / r0-30 / r0-31: sources.yaml parsing

@_parametrize('line', ['owner.name exclude', 'owner.name=exclude'])
def test_malformed_exclude_line_is_exclude(profile, line):
    (profile / 'sources.yaml').write_text(line + '\n', encoding='utf-8')
    assert pm.source_mode(profile, 'owner.name') == 'exclude'


def test_later_exclude_line_overrides_earlier_include(profile):
    (profile / 'sources.yaml').write_text('owner.name: include\nowner.name: exclude\n', encoding='utf-8')
    assert pm.source_mode(profile, 'owner.name') == 'exclude'


def test_source_mode_is_case_insensitive(profile):
    (profile / 'sources.yaml').write_text('Owner.Name: exclude\n', encoding='utf-8')
    assert pm.source_mode(profile, 'owner.name') == 'exclude'


def test_invalid_value_warns_and_excludes(profile, capsys):
    (profile / 'sources.yaml').write_text('owner.name: inclde\n', encoding='utf-8')
    assert pm.source_mode(profile, 'owner.name') == 'exclude'
    assert 'inclde' in capsys.readouterr().err


def test_malformed_line_without_colon_warns_and_excludes(profile, capsys):
    (profile / 'sources.yaml').write_text('owner.name include\n', encoding='utf-8')
    assert pm.source_mode(profile, 'owner.name') == 'exclude'
    err = capsys.readouterr().err
    assert 'sources.yaml' in err
    assert 'owner.name include' in err


# ---- r0-5: credentials never printed

def test_redact_removes_credentials():
    assert 'TOKEN' not in pm._redact('https://user:TOKEN@github.com/o/n')


# ---- r0-6 / r0-40: adopt keeps a link when commit fails

def test_adopt_leaves_link_when_commit_fails(profile, tmp_path, monkeypatch):
    link = tmp_path / 'home' / '.claude' / 'principles.md'
    link.parent.mkdir(parents=True, exist_ok=True)
    link.write_text('- a real principle\n', encoding='utf-8')

    def boom(*args, **kwargs):
        raise pm.ProfileError('commit exploded')

    monkeypatch.setattr(pm, '_commit', boom)
    with _raises(pm.ProfileError):
        pm._adopt(profile, link, profile / 'principles.md')
    assert link.is_symlink()
    assert link.resolve() == (profile / 'principles.md').resolve()


# ---- r0-16 / r0-32 / r0-41: rollback on failed commit, retry succeeds

def test_failed_commit_rolls_back_and_retry_succeeds(profile, monkeypatch):
    before = (profile / 'principles.md').read_bytes()
    real_commit = pm._commit
    monkeypatch.setattr(pm, '_commit', lambda *a, **k: (_ for _ in ()).throw(pm.ProfileError('hook')))
    with _raises(pm.ProfileError):
        pm.add_principle(profile, _principle(), 'personal', 'owner.name')
    assert (profile / 'principles.md').read_bytes() == before
    monkeypatch.setattr(pm, '_commit', real_commit)
    result = pm.add_principle(profile, _principle(), 'personal', 'owner.name')
    assert result.committed


# ---- r0-11 / r0-24 / r0-26 / r0-36 / r0-43: tracking ref after push

def test_push_updates_tracking_ref(profile, tmp_path, monkeypatch):
    bare = tmp_path / 'remote.git'
    subprocess.run(['git', 'init', '--bare', '-q', str(bare)], check=True)
    _git(profile, 'remote', 'add', 'origin', str(bare))
    _git(profile, 'add', '-A')
    _git(profile, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '--allow-empty', '-qm', 'x')
    monkeypatch.setattr(pm, 'remote_visibility',
                        lambda root, remote='origin': ('private', str(bare), 'private on GitHub'))
    pm.push(profile)
    ahead = _git(profile, 'rev-list', '--count', 'origin/' + _git(profile, 'symbolic-ref', '--short', 'HEAD').stdout.strip() + '..HEAD')
    assert ahead.stdout.strip() == '0'


# ---- r0-17 / r0-52 / r0-54: push timeout and env

def test_push_uses_timeout_and_no_prompt(profile, monkeypatch):
    seen = {}
    real_git = pm._git

    def fake_git(root, args, **kwargs):
        if args[:1] == ['push']:
            seen.update(kwargs)

            class Done:
                returncode = 0
                stdout = ''
                stderr = ''
            return Done()
        return real_git(root, args, **kwargs)

    monkeypatch.setattr(pm, 'remote_visibility', lambda root, remote='origin': ('private', 'https://github.com/o/n', 'ok'))
    monkeypatch.setattr(pm, '_git', fake_git)
    pm.push(profile)
    assert seen['timeout'] == pm._PUSH_TIMEOUT_S
    assert seen['env']['GIT_TERMINAL_PROMPT'] == '0'


# ---- r0-15 / r0-37: ask runs while the lock is free

def test_mode_prompt_runs_without_holding_lock(profile):
    seen = {}

    def ask(prompt):
        with pm.lock(profile):  # would time out after 30s if add_principle held the lock
            seen['ok'] = True
        return 'include'

    pm.add_principle(profile, _principle(), 'personal', 'owner.name', interactive=True, ask=ask)
    assert seen.get('ok') is True
    assert pm.source_mode(profile, 'owner.name') == 'include'


# ---- r0-34 / r0-44: subdirectory rejected, linked worktree locks

def test_subdirectory_of_a_repo_is_rejected(profile):
    sub = profile / 'projects'
    with _raises(pm.ProfileError):
        pm.validate_root(sub)


def test_linked_worktree_lock_works(profile, tmp_path):
    wt = tmp_path / 'wt'
    _git(profile, 'worktree', 'add', '-q', str(wt))
    pm.validate_root(wt)
    with pm.lock(wt):
        pass


# ---- r0-8 / r0-25: setup --create initialises an empty clone (.git only)

def test_setup_create_initialises_git_only_dir(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    target = tmp_path / 'clone'
    subprocess.run(['git', 'init', '-q', str(target)], check=True)
    monkeypatch.setattr(pm, 'remote_visibility', lambda root, remote='origin': ('none', None, 'none'))
    args = argparse.Namespace(skip=False, path=str(target), create=True, adopt=False)
    assert cli._profile_setup(args) == 0
    assert (target / 'VERSION').read_text(encoding='utf-8') == '1\n'


# ---- r0-22: setup --adopt uses the recorded profile

def test_setup_adopt_uses_recorded_profile_without_tty(profile, monkeypatch, capsys):
    pm.set_profile_path(profile)
    monkeypatch.setattr(pm, 'remote_visibility', lambda root, remote='origin': ('none', None, 'none'))
    monkeypatch.setattr(cli.sys, 'stdin', type('T', (), {'isatty': lambda self: False})())
    args = argparse.Namespace(skip=False, path=None, create=False, adopt=True)
    assert cli._profile_setup(args) == 0


# ---- r0-45: symlinked preferences keep their link

def test_set_profile_path_keeps_symlinked_prefs(tmp_path, profile):
    real = tmp_path / 'dotfiles' / 'preferences.yaml'
    real.parent.mkdir()
    real.write_text('other: 1\n', encoding='utf-8')
    prefs = tmp_path / 'prefs.yaml'
    os.symlink(real, prefs)
    pm.set_profile_path(profile, prefs)
    assert prefs.is_symlink()
    assert 'profile_repo:' in real.read_text(encoding='utf-8')


# ---- r0-10 / r0-20: in-repo principles file warning

def test_project_add_warns_when_in_repo_file_shadows(profile, tmp_path, monkeypatch, capsys):
    repo = tmp_path / 'repo'
    repo.mkdir()
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    (repo / 'docs').mkdir()
    (repo / 'docs' / 'principles.md').write_text('x\n', encoding='utf-8')
    monkeypatch.chdir(repo)
    monkeypatch.setattr(pm, 'remote_visibility', lambda root, remote='origin': ('none', None, 'none'))
    monkeypatch.setenv('FLOW3_PROFILE_REPO', str(profile))
    pm.set_profile_path(profile)
    args = argparse.Namespace(id='P-one', title='t', statement='s', spirit='sp', revisit_if='r',
                              scope='project', key='owner.name', quote=None, session=None, date=None,
                              profcommand='add')
    cli._profile_add(args)
    assert 'wins over the profile' in capsys.readouterr().err


# ---- r0-47: no-op commit with an unrelated dirty file

def test_noop_mode_with_unrelated_dirty_file_returns_zero(profile):
    pm.set_source_mode(profile, 'owner.name', 'include')
    (profile / 'principles.md').write_text('unrelated edit\n', encoding='utf-8')
    pm.set_source_mode(profile, 'owner.name', 'include')


def _run(h, fn, extra, label):
    monkeypatch = _MonkeyPatch()
    out, err = io.StringIO(), io.StringIO()
    problem = ''
    with tempfile.TemporaryDirectory(prefix='flow3-test-') as tmp:
        tmp_path = Path(tmp).resolve()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                monkeypatch.setenv('HOME', str(tmp_path / 'userhome'))
                monkeypatch.setenv('FLOW3_HOME', str(tmp_path / 'flows'))
                (tmp_path / 'userhome').mkdir()
                made = {'tmp_path': tmp_path, 'monkeypatch': monkeypatch, 'capsys': _Capsys(out, err)}
                names = inspect.signature(fn).parameters
                if 'profile' in names:
                    made['profile'] = profile(tmp_path, monkeypatch)
                fn(**{n: made[n] for n in names if n in made}, **extra)
        except Exception:
            problem = traceback.format_exc()
        finally:
            monkeypatch.undo()
    h.test_result(label, not problem, problem)


def main():
    h = Harness('Flow v3 profile review fixes')
    tests = [(n, f) for n, f in list(globals().items()) if n.startswith('test_')]
    for name, fn in tests:
        key, values = getattr(fn, 'params', (None, [None]))
        for value in values:
            extra = {key: value} if key else {}
            _run(h, fn, extra, '%s %r' % (name, value) if key else name)
    h.summarize_and_exit()


if __name__ == '__main__':
    main()
