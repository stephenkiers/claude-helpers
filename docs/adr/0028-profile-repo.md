# ADR-0028: Profile repo — a private, per-user principles store

**Status:** Accepted

## Context

Each person's working principles (the rules they want Claude to apply across projects) are personal
data. They should follow the person from machine to machine, but they must not land in a public code
repository, and they must not be scattered across machines by hand.

This ADR records a dedicated **profile repo**: a git repository the user owns and keeps private, holding
the principles store. The claude-helpers tooling reads it through local links and writes to it through a
single gate. The design was agreed in planning for ticket #700 ("profile repo, private, per user
principles"). Placeholder names are used throughout (`<owner>`, `<name>`, `<key>`, `<config_home>`).

## Decision

### 1. Layout v1

The profile repo is a plain git repository with this layout:

```
principles.md              # personal principles (shared across all projects)
projects/<owner>.<name>.md # one principles file per project, keyed by repo
evidence/<key>/<id>.md     # the quotes behind each principle, one folder per source repo
sources.yaml               # per-project source modes, one `key: mode` per line
VERSION                    # layout version, content "1\n"
README.md                  # what the repo is and how to use it on another machine (2026-12-10 amendment)
```

- `LAYOUT_VERSION` is `1`. `read_version` reads `VERSION`; a repo with an unknown version is refused.
- `sources.yaml` holds one `key: include|principles-only|exclude` line per project key. It is the
  record of the human's answer for each key (see §4).
- Principle ids and source keys are validated before use (`validate_principle_id`, `validate_key`), so
  they cannot escape the layout.

### 2. Links into the local config

Claude reads principles from fixed local paths. The profile repo feeds them through symbolic links:

- Personal: `~/.claude/principles.md` → `<profile>/principles.md`.
- Per project: `<config_home>/<key>.principles.md` → `<profile>/projects/<key>.md`.
  `<config_home>` honours `FLOW3_CONFIG_HOME`.

Rules:

- **The in-repo file wins.** A link is only ever created where there is no real file. If a real file
  already exists at the link path, the link is not made silently.
- **The add path creates the project link.** Adding a project principle creates its link if it is
  missing.
- **Adopting existing real files.** `profile setup --adopt` (through `apply_links(..., adopt=True)`)
  moves an existing real file into the profile repo and replaces it with a link. Without `--adopt`, a
  real file is an error that names `setup --adopt`. A foreign link is an error that names the link and
  its target and says to remove or repoint it by hand, since `--adopt` only moves real files.
- **Check first, then change.** Every planned link is checked before any is made, and `setup` reports all
  blockers at once. A profile path that cannot be recorded is refused before anything moves.
- **Relink only.** `profile setup --relink` repairs the links of the recorded profile. It makes no network
  call, skips blocked links with a warning, and succeeds. A plain `./install.sh` uses it, so an unadopted
  file never fails an install. Explicit setup (`--profile`, `--create-profile`) stays strict and checks
  the remote's visibility, as does every push.
- Links are created atomically and non-destructively; a link that points elsewhere is reported, not
  overwritten.

`check_links` reports each link as `ok`, `missing`, `wrong-link`, `dangling` or `not-a-link`.

### 3. The single write gate and its modes

`add_principle` is the only path that adds principle or evidence content from a source session, and it
applies the mode gate and the quote check. Other writers are narrower:

- `init_layout` writes the initial layout files (`principles.md`, `sources.yaml`, `VERSION`, `README.md`
  (see the 2026-12-10 amendment), and the `projects/` and `evidence/` directories).
- `profile mode` (`set_source_mode`) writes `sources.yaml`.
- `setup --adopt` (`_adopt`) moves existing principle files into the profile verbatim and commits them.
  It skips only `exclude` keys and applies no quote check, so adopted content is not checked against the
  modes.

Each project key has one of three modes:

| Mode | Meaning |
|---|---|
| `include` | The principle is written, and its evidence (quotes, source session, date) is stored under `evidence/`. This is the default. |
| `principles-only` | The principle is written; no quotes or evidence are stored. |
| `exclude` | Nothing is written for this key. |

Rules for mode resolution:

- **Unset key.** When a key has no entry in `sources.yaml`, an interactive add asks once (`ask`); an empty
  answer means `include`. The answer is recorded in `sources.yaml`, so it is never asked again.
- **The human decides.** The human approves each principle and each repo's mode. No hint or doc tells an
  agent to set a mode to `include`; an agent asks.
- **Unset key, no terminal or failed prompt.** If there is no terminal (`interactive=False`), or the
  prompt raises or returns an invalid value, the add falls back to `principles-only` and records nothing.
- **Invalid or unreadable key entry.** `source_mode` returns `exclude` for an entry that is invalid or
  unreadable. Failing closed means no quotes leak from a damaged file.
- **The `--key` default.** `profile mode` and `profile add` take `--key`; when it is omitted, the key is
  `repoconfig.repo_key(<git toplevel of cwd>)`. Outside a git repo without `--key`, the command exits 1
  with `needs --key outside a git repo`. A repo with no `origin` remote must also pass `--key`, because
  its fallback key is its directory name, which differs between a checkout and its linked worktrees.
- **Malformed rows.** `sources.yaml` rows are read and written by one classifier (`_source_row_key`). A
  colon-less line such as `owner.repo include` counts as a row for `owner.repo`, and a mode change replaces
  it. Keys may be quoted. A row whose key is not valid makes every source `exclude` until it is fixed,
  and `profile mode` then exits 1 naming the row instead of reporting success.

Scope is `personal` or `project`. A project add checks the project link first and raises before writing
if a real file is in the way. A personal add checks `~/.claude/principles.md` the same way, creates the
link when it is missing, and raises before writing if a real file or a foreign link is in the way, so a
personal principle is never recorded without taking effect.

Evidence headers are checked before any write: the date must be `YYYY-MM-DD` and the session may contain
only `A-Z a-z 0-9 . _ : -`, so a header can never forge a `source:` line.

**Leftovers when a mode tightens.** `profile mode principles-only|exclude` does not remove what the repo
already contributed. `leftovers_for` lists it: each quote block tagged `source: <key>` under `evidence/`
(by its `## <date> <session>` header), and for `exclude`, `projects/<key>.md` and its link. A file that also
holds another source's blocks is marked, so it is never deleted whole. The command prints the list and
warns that these items are still committed, the next `profile push` publishes them, and git history keeps
them even after the files are removed (and so does any remote already pushed to). Nothing is deleted
automatically. An evidence file that cannot be read is listed too, to be checked by hand. The project
link is outside the profile repo, so it is listed separately as not pushed.

**Limit: personal principles are not tracked by source.** A `--scope personal` add writes to
`principles.md` with no source, so `leftovers_for` cannot list it. The command says so, and `principles.md`
has to be checked by hand.

**One folder per repo for evidence.** Principle ids are not unique across repos, so quotes always go to
`evidence/<key>/<id>.md`. Flat `evidence/<id>.md` files written by an earlier version are left where they
are and are still listed. The block-level listing above marks a file that was mixed by hand.

### 4. Commit and push are separate steps

`add_principle` commits locally when it writes (`committed` in the result). Pushing is a separate command,
`profile push`, and is never run as part of an add. The only other caller of `push()` is `create_remote`
(the 2026-12-10 amendment), so its first push goes through the same gate.

Push fails closed. Before pushing, `remote_visibility` must return `private` for the resolved push URL of
the remote. Anything else (`public`, `unknown`, `none`) refuses the push with a message starting
`refusing to push:`; for a public repo the message says it `is public`. There is no override flag.

### 5. GitHub only; other hosts by hand

Visibility is checked with `gh repo view github.com/<owner>/<name> --json visibility`, using the `gh` on PATH.
The host is explicit, so `GH_HOST` cannot redirect the query. It runs with a
timeout (`GH_TIMEOUT_S = 20`). Only GitHub URLs are parsed. A non-GitHub remote gives `unknown` without
calling `gh`, so the push is refused.

Self-hosted and GitLab remotes are **not supported** for now. The user pushes those by hand until the
gap becomes a real problem; this is to be revisited then. The refusal is the safe default, not a bug.

### 6. Drift: `--check`

`profile check` and `./install.sh --check` report profile drift as lines beginning:

- `profile-missing:` — the configured profile is unusable (unparseable preferences, a missing path, not a
  git work tree, or a missing, unreadable or newer VERSION), or a planned link is absent;
- `profile-wrong-link:` — a link points somewhere other than the profile repo;
- `profile-dangling:` — a link whose target is gone;
- `profile-not-a-link:` — a real file sits where a link should be.

Drift makes the check exit 1. With no profile configured (no `profile_repo` in
`~/.claude/preferences.yaml`), no profile lines are added and the check is unchanged.

The profile path is stored as `profile_repo: <abs path>` in `~/.claude/preferences.yaml`.

### 7. Public-repo guard

The profile repo must never be a public code repository, and the tooling must not treat it as one. The
push gate in §4 is the enforcement point: the visibility check runs against the live remote on every
push, so a repo made public after setup still cannot be pushed. Tests in
`tests/test_profile_public_repo_guard.py` pin this behaviour.

## Consequences

- **Gains:** principles follow the user across machines, stay out of public repos, and every write is
  one reviewable, committed step. Unset or damaged settings fail toward less data, not more.
- **Costs:** the user must have a `gh`-authenticated GitHub account for pushes to work; other hosts need
  a manual push. Links depend on local paths, so `install.sh --check` must be run after moving a machine.
- **Limits:** modes are per project key, not per principle. The one-time mode prompt is recorded in
  `sources.yaml`; changing a mode later goes through `profile mode`, not by editing the file by hand.
- **Revisit:** GitLab and self-hosted remotes, once the manual push becomes a pain point.

## Amendment 2026-12-10: a README in the layout, and an opt-in private remote at setup

**Context.** The first real setup showed two gaps. The install prompt did not say what a profile repo
is. And `--create` left a local-only repo with nothing in it to explain itself, so getting it to a
second machine meant creating a GitHub repo by hand, which is the step where a repo is most easily
made public by mistake.

**Decision.**

1. **README.** `init_layout` writes `README.md` with the rest of the layout, in the same commit. It
   says what each path holds, that the repo must stay private, and how to use it on another machine.
   It is not read by any tool and has no link. The layout version stays `1`: a profile without a
   README is valid, an existing README is never overwritten, and setup never adds one to an existing
   profile (a commit made on a second machine would diverge from the first).
2. **Clearer prompts.** `install.sh` and `profile setup` explain the profile repo and the answers they
   accept before asking for a path.
3. **Opt-in private remote.** `profile setup --create-remote` (`./install.sh --profile-remote`), for a
   profile with no `origin`, runs `gh repo create <directory name> --private --source <root> --remote
   origin` under the account `gh` is signed in as, then pushes through the §4 push gate. So the first
   push, like every later one, happens only after GitHub reports the repo as `PRIVATE`. `gh` runs with
   `GH_HOST=github.com`.
   - **Print first, then confirm.** Setup always prints `would create <account>/<name> (private)` before
     it creates anything. On a terminal it then asks, default no, even when the flag is given. Without a
     terminal, the flag creates after the printed line alone.
   - **When it is offered without the flag:** only for a profile created in that run, on a terminal,
     with `gh` signed in. The question names `<account>/<name>` and the default answer is no.
   - **Never:** on `--relink` (which stays offline and refuses the flag), or with `--skip` (a usage error
     together with `--create-remote`). For a profile that already has a remote, setup says so and
     creates nothing.
   - **Failure is a warning, with one hard stop.** A missing or signed-out `gh`, a declined question (Ctrl-C counts as no), or a
     failed create is a warning: the profile stays local-only, setup still links and records it, and it
     exits 0. If the create failed but a repo of that name now exists on GitHub, the warning says so and
     gives the manual `git remote add` recipe (`git remote set-url` if the failed create already wrote the remote) only when a private repo of that name exists (a non-private repo of that name is named and must not be used); nothing is adopted automatically. A new repo that reads
     back as public is a hard stop: setup exits with an error before linking or recording anything, and
     nothing has been pushed. A repo whose visibility cannot be confirmed is a warning, and
     `flow3 profile push` refuses until it can be confirmed.

**Consequences.** Setup can now make one outward-facing call, which §2 did not have. It is bounded by
the explicit yes or flag, the forced `--private`, and the unchanged push gate. The repo name is the
directory name and the owner is always the signed-in account; an organisation or another name is still
done by hand. §5 is unchanged: GitHub only.

**Limits.** Without a terminal, `--create-remote` acts on the printed line alone, so an unattended run
creates and pushes to whichever account `gh` is signed in as. The printed line is the only record of
which account that was. Check `gh auth status` before running it unattended.
