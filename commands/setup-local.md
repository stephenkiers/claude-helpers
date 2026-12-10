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
`projects/<owner>.<name>.md`, `evidence/`, `VERSION`, and `sources.yaml` (one `<repo-key>: include |
principles-only | exclude` line per repo). `~/.claude/principles.md` is then a link into the profile.

**Setup step (in `install.sh` and this command):**

1. If `profile_repo:` is already set in `~/.claude/preferences.yaml`, nothing is asked.
2. Otherwise ask the user for the path, or offer to create a new one. Blank means skip.
   - Existing repo: run `./install.sh --profile <path>`.
   - New repo: run `./install.sh --create-profile <path>`. This creates a local git repo with the fixed
     layout and records the path.
3. **Skip:** `./install.sh --skip-profile` records nothing and leaves `~/.claude/principles.md` as a
   plain local file. With no terminal and no profile flag, the step does nothing.
4. **Adopt existing files:** if `~/.claude/principles.md` or `<config_home>/*.principles.md` already
   exist as real files, run `python3 -m scripts.flow3 profile setup --adopt` (add `--path <path>` if
   no profile is recorded yet). Adopt brings those existing principle files under the profile.

If the profile step fails, install prints the error, finishes the rest, and exits 1. Fix the path
and re-run with `--profile` or `--create-profile`.

**Everyday commands** (run from the repo root; `flow3` is `python3 -m scripts.flow3`):

- `flow3 profile add --id ID --title T --statement S --spirit S --revisit-if R [--scope personal|project]
  [--key KEY] [--quote Q --session SID] [--date D]` adds a principle. `--scope project` writes a
  per-project file; `--quote`, `--session` and `--date` store the evidence behind it.
- `flow3 profile mode {include,principles-only,exclude} [--key KEY]` sets how one repo's principles are
  shared. The default is `include`. `principles-only` keeps the principles and drops the quotes;
  `exclude` keeps the repo out of the profile.
- `flow3 profile push` pushes the profile repo. It **refuses** unless GitHub confirms the remote is
  PRIVATE (it refuses on public or unknown visibility; there is no override). Non-GitHub remotes
  (GitLab, self-hosted) are **not** supported yet: push those by hand.
- `--key` defaults to the current repo (taken from the git top level of the working directory). Outside
  a git repo, pass `--key` or the command exits 1 with `needs --key outside a git repo`.
- **Pull before you add.** Pull the profile repo first so you do not write over a newer copy.
- The first write from a repo with no mode set asks once which mode to use. With no terminal, that
  write is principles-only and nothing is recorded.

## `/setup-local --check` (read-only drift report)

When the argument is `--check`, run `./install.sh --check` from the repo root instead of installing
and report its output verbatim. It creates, removes and moves nothing, makes no network calls, and it
runs from a linked worktree too (the linked-worktree refusal in step 2 does not apply to `--check`). Lines: `unlinked:` (repo file
with no link in `~/.claude`), `wrong-link:` (link points elsewhere), `stale:` (link into this repo
whose target is gone), `not-ours:` (a real user file in the way; informational). Profile lines:
`profile-missing:` (the configured profile is unusable: unparseable preferences, a missing path, not a git
work tree, or a missing, unreadable or newer VERSION; or a planned link is absent),
`profile-wrong-link:` (a profile link points somewhere else), `profile-dangling:` (a profile link whose
target is gone), `profile-not-a-link:` (a real file sits where a profile link should be; run
`flow3 profile setup --adopt` to move it). With no profile configured there are no profile lines.
Exit 0 means no drift, 1 means drift: tell the user to re-run `/setup-local`. Missing links are the usual reason
North Star Nick's inputs are absent.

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
