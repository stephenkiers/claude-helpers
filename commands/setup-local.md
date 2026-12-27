---
name: setup-local
argument-hint: [--check]
description: Use when the user says "/setup-local", "setup this machine", "re-sync", or "install claude-helpers". Symlinks this repo's commands, reviewers, prompts, agents, and scripts into ~/.claude/ so they're available everywhere. Idempotent and safe to re-run.
---

# Setup Local

Install (or re-sync) this repo's helpers into `~/.claude/` using file-level symlinks, so that
edits in this repo are immediately live and personal/project-specific files can coexist alongside
repo files. This is idempotent — safe to run any time.

## What it does

Requires `python3` 3.10+ (used by `scripts/workflow/`) — `install.sh` checks this first and fails
with a clear message if it's missing or too old.

Runs `./install.sh` from the repo root, which:
- Creates **file-level symlinks** from `~/.claude/{commands,reviewers,prompts,agents,scripts}/` into
  this repo's corresponding directories, so your personal files can coexist alongside repo files.
- Links only regular files (skips directories like `__pycache__`).
- Prunes stale symlinks that point into this repo (dangling links or non-regular-file targets).
- Creates `~/.claude/preferences.yaml` from `prompts/preferences.yaml.template` if missing
  (never overwrites an existing file).
- Writes an empty `.metadata_never_index` into every `<repos-root>/*/worktrees/` folder that lacks one,
  so Spotlight skips worktrees (ADR-0010). An existing marker is left untouched. If one cannot be
  written, install names the folder, finishes the rest, and exits 1.
- Symlinks `prompts/style-guide.json` (the shipped default) into `~/.claude/prompts/style-guide.json`
  like any other file under `prompts/`; note that `~/.claude/style-guide.json` (the personal style
  guide) is never auto-created from a template (unlike preferences.yaml), only via `/generate-style-guide`
  or manual copying of `prompts/style-guide.json.template`.
- Registers telemetry hooks in `~/.claude/settings.json` (opt-in via `--with-telemetry`; see below).
- Registers the `check-route` PreToolUse Bash hook in `~/.claude/settings.json` for all sessions (see
  "Check routing hook" below).
- Sets up the private profile repo (see "Profile repo" below): asks for a path, or creates one, and
  records it as `profile_repo:` in `~/.claude/preferences.yaml`. Skipped when you pass `--skip-profile`,
  or when there is no terminal and no `--profile` / `--create-profile` flag.

Because these are file-level symlinks (not directory symlinks), you can drop your own personal or
project-specific commands/reviewers into `~/.claude/{dir}/` and they will coexist with the repo's
files untouched.

**Note on project-specific overrides:** When adopting this helpers repo in an existing project, first
add `.claude/project.yaml` to `.gitignore` before creating it, so it stays local and never gets
tracked. See `~/.claude/reviewers/README.md` for the full context on local overrides.

## Check routing hook

The `check-route` hook (`scripts/check-route-guard.py`) is a PreToolUse Bash hook. It sends raw heavy
check commands (for example `npm test`, `pytest`, `cargo test`) through the repo's per-repo check
queue (`scripts/check-queue.py`, ADR-0021) instead of letting them run unqueued. It is a convenience
hook for all sessions. It is **not** a guardrail, and it is outside the control matrix in ADR-0008.

- **What it denies and why:** a heavy check run directly, when the repo's concurrency limit is
  greater than 0. The deny message (stderr, prefixed `check-route:`) gives the exact rerun form:
  `cd <repo> && python3 ~/.claude/scripts/check-queue.py run --label <label> -- <command>`. Run that
  in the background and wait for it, because the queue wait can outlast the Bash tool timeout.
- **Off switch:** `CLAUDE_CHECK_ROUTE=0` in the environment turns the hook off.
- **Limit 0:** the hook never denies when the repo's limit is 0.
- **Fails open:** any internal error allows the command.
- **Deny only, never rewrite:** the hook never changes or runs the command. It only allows or denies.
- **Bypasses are expected:** `bash -c`, `eval`, `make`, scripts, and inline env assignments are not
  classified. Subprocess checks (flow3, the merge queue, `checks validate`, `validation.py`) are not
  seen by the hook.
- **Settings lag:** a change to `settings.json` takes about 30 s to hot-load in running sessions.
- **direnv limit:** a direnv `CLAUDE_CHECK_MAX_CONCURRENT` only reaches sessions started inside the
  repo, because direnv exports it only there. Sessions started elsewhere use the other limit sources
  (flow3 `flow.yaml`, the per-repo file, then 1).

## Steps

1. Resolve the repo root (the directory this command lives in).
2. Run `./install.sh` from the repo root (which performs all the symlinking, pruning, and
   preferences bootstrapping described above). From a linked worktree it refuses and prints the main
   worktree's path: run it there instead, unless the user explicitly asked to install this branch
   (then pass `--from-worktree`).
3. **Verify** by listing the five target directories and confirming the new symlinks resolve.
4. Report a concise summary: how many files were linked, how many were pruned, how many were backed
   up, and whether `preferences.yaml` was created.

## Profile repo

Your principles can live in a private profile repo instead of a plain file. Layout: `principles.md`,
`projects/<owner>.<name>.md`, `evidence/`, `VERSION`, `sources.yaml` (one `<repo-key>: include |
principles-only | exclude` line per repo), and a `README.md` that explains the repo and how to use it
on another machine. `~/.claude/principles.md` is then a link into the profile.

**Setup step (in `install.sh` and this command):**

1. If `profile_repo:` is already set in `~/.claude/preferences.yaml`, nothing is asked. A plain
   `./install.sh` only repairs the profile links (`profile setup --relink`). It works offline, and a
   file that has not been adopted is a warning, not a failure.
2. Otherwise ask the user for the path, or offer to create a new one. Blank means skip. Say what a
   profile repo is when you ask (the `install.sh` prompt does).
   - Existing repo: run `./install.sh --profile <path>`.
   - New repo: run `./install.sh --create-profile <path>`. This creates a local git repo with the fixed
     layout and records the path.
   - **Private GitHub repo for it (optional).** A profile with no remote stays on one machine. Ask the
     user whether to create a private GitHub repo for it, and only on a yes add `--profile-remote`
     (with `--profile` or `--create-profile`, or alone for the profile already recorded). It runs
     `gh repo create <directory name> --private` under the account `gh` is signed in as, confirms the
     repo reads back as private, and pushes. Never pass the flag unasked. It prints
     `would create <account>/<name> (private)` first, then asks on a terminal (default no), even when
     the flag is given; without a terminal it creates after printing only. Run from a terminal,
     `install.sh` asks this itself (default no) after it creates a profile. Alone, for a recorded
     profile, the flag runs the full setup (visibility check), which is stricter than the plain run's
     relink: a public remote or a link blocked by a real file fails the install. If the profile already
     has a remote, it says so and creates nothing. If `gh` is missing or signed out, or the user declines
     or the create fails, it is a warning and the profile stays local-only. If the create failed but a
     repo of that name now exists on GitHub, the warning says so and gives the manual `git remote add`
     recipe (`git remote set-url` if the failed create already wrote the remote) only when that repo is private (a non-private repo of that name is named and must not be used); nothing is adopted automatically. If the new repo reads back as public, setup stops with an
     error before linking or recording anything, and nothing is pushed. If its visibility cannot be
     confirmed, it is a warning and `flow3 profile push` refuses until it can be.
3. **Skip:** `./install.sh --skip-profile` records nothing and leaves `~/.claude/principles.md` as a
   plain local file. With no terminal and no profile flag, the step does nothing.
4. **Adopt existing files:** if `~/.claude/principles.md` or `<config_home>/*.principles.md` already
   exist as real files, run `python3 -m scripts.flow3 profile setup --adopt` (add `--path <path>` if
   no profile is recorded yet). Adopt brings those existing principle files under the profile.
   The module runs from the claude-helpers checkout; the error message prints the full command.

If the profile step fails, install prints the error, finishes the rest, and exits 1. Fix the path
and re-run with `--profile <new path>` (the repo moved) or `--create-profile` (a new one).

**Everyday commands** (`flow3` is `python3 -m scripts.flow3`):

- **Run them from the repo whose principles you mean, not from claude-helpers.** `profile add` and
  `profile mode` take the source key from the git repo of the working directory (its `origin` remote).
  Running `flow3` from the claude-helpers checkout would key the write to claude-helpers. So keep the
  work repo as the working directory and point `PYTHONPATH` at claude-helpers:
  `PYTHONPATH=<claude-helpers> python3 -m scripts.flow3 profile add ...`. Or pass `--key` explicitly.
  A repo with no `origin` remote must pass `--key`, because its key would otherwise depend on its
  directory name.
- `PYTHONPATH=<claude-helpers> python3 -m scripts.flow3 profile add --id ID --title T --statement S --spirit S
  --revisit-if R [--scope personal|project] [--key KEY] [--quote Q --session SID] [--date D]` adds a
  principle. `--scope project` writes a per-project file; `--quote`, `--session` and `--date` store the
  evidence behind it. `--session` or `--date` need `--quote`. The success line names the key and its mode.
- `profile mode {include,principles-only,exclude} [--key KEY]` sets how one repo's principles are
  shared. The default is `include`. `principles-only` keeps the principles and drops the quotes;
  `exclude` keeps the repo out of the profile. Tightening a mode does not remove anything already
  committed. The command lists what is still in the profile for that key and warns about it. Remove
  those items yourself if you want them gone. Personal principles are not tagged by source, so they
  are not listed: check `principles.md` by hand. If a bad row in `sources.yaml` keeps the new mode from
  taking effect, the command fails and names the row.
- **Quotes need a mode of `include`, and the mode is the human's decision.** An agent never sets a
  repo's mode to `include` itself: it raises the principle and the question with the human, who
  approves both, and runs `profile mode` only with their answer. If the mode is unset or
  `principles-only`, the quote is not stored, and the command says so on stderr.
- `flow3 profile push` pushes the profile repo. It **refuses** unless GitHub confirms the remote is
  PRIVATE (it refuses on public or unknown visibility; there is no override). Non-GitHub remotes
  (GitLab, self-hosted) are **not** supported yet: push those by hand.
- Outside a git repo, pass `--key` or the command exits 1 with `needs --key outside a git repo`.
- **Pull before you add.** Pull the profile repo first so you do not write over a newer copy.
- **After pulling the profile repo on another machine, run `flow3 profile setup` (or `./install.sh`)**
  to link new `projects/<key>.md` files. Until then, their principles are not applied here.
- The first write from a repo with no mode set asks once which mode to use. With no terminal, that
  write is principles-only and nothing is recorded. Set a mode with `flow3 profile mode <mode> --key <key>`.
- **Git history keeps everything once it is committed.** Removing a file, or a mode change, does not
  remove it from history, and a remote that was already pushed to keeps it too.

## `/setup-local --check` (read-only drift report)

When the argument is `--check`, run `./install.sh --check` from the repo root instead of installing
and report its output verbatim. It creates, removes and moves nothing, makes no network calls, and it
runs from a linked worktree too (the linked-worktree refusal in step 2 does not apply to `--check`). Lines: `unlinked:` (repo file
with no link in `~/.claude`), `wrong-link:` (link points elsewhere), `stale:` (link into this repo
whose target is gone), `not-ours:` (a real user file in the way; informational), `missing-marker:` (a
`worktrees/` folder under the repos root has no `.metadata_never_index`; this can be any repo, so exit 1
does not always mean link drift here). Profile lines:
`profile-missing:` (the configured profile is unusable: unparseable preferences, a missing path, not a git
work tree, or a missing, unreadable or newer VERSION; or a planned link is absent),
`profile-wrong-link:` (a profile link points somewhere else), `profile-dangling:` (a profile link whose
target is gone), `profile-not-a-link:` (a real file sits where a profile link should be; run
`flow3 profile setup --adopt` to move it). With no profile configured there are no profile lines.
Exit 0 means no drift, 1 means drift: tell the user to re-run `/setup-local` (or `./install.sh`, or
`flow3 profile setup`), which relinks the profile repo once one is recorded. A plain `./install.sh`
relinks too; `profile check` names what to do for the cases relinking cannot fix. Missing links are the usual reason North Star Nick's inputs are absent.

## Optional: Option+Arrow word jumping (opt-in)

This is **not** done by default and only matters for zsh users on macOS who want Option+Left/Right to
jump word-by-word in the terminal. **Only do this if the user explicitly asks for it.**

If asked, append the following to `~/.zshrc` (only if not already present), and tell the user what
you changed and that they should restart their shell:

```zsh
# Option+Arrow word jumping (added by claude-helpers /setup-local)
bindkey "^[[1;3D" backward-word
bindkey "^[[1;3C" forward-word
```

Never modify `~/.zshrc` unless the user opts in.

## Optional: Usage telemetry (opt-in)

This is **not** done by default. Telemetry registration requires passing `--with-telemetry` to
`./install.sh`. **Only do this if the user explicitly asks for it.**

If asked, run:

```bash
./install.sh --with-telemetry
```

This registers four hooks (SessionStart, SessionEnd, SubagentStart, SubagentStop) in
`~/.claude/settings.json` that call `scripts/run-metrics.py` to log local, observational usage
telemetry — no data leaves your machine. See [`docs/metrics.md`](../docs/metrics.md) for the full
schema and privacy details.

Without the flag, no hooks are registered — this is the default, and running `/setup-local` without
the flag is exactly as safe and inert on this front as before. Never register telemetry hooks
unless the user opts in.
