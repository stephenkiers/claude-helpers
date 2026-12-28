#!/bin/bash
set -e

# The caller's directory, captured before anything changes it: relative profile paths are
# resolved against it, not against the claude-helpers checkout that run_profile_setup enters.
CALLER_PWD="$PWD"

# Usage: ./install.sh [--with-zsh-keybindings] [--with-telemetry] [--check] [--from-worktree]
#                     [--profile PATH] [--create-profile PATH] [--profile-remote] [--skip-profile]
#   Every install run also writes an empty .metadata_never_index into each <repos-root>/*/worktrees
#   folder that lacks one, so Spotlight skips worktrees. A failed write makes install exit 1.
#   --check                  Read-only drift report: repo files not linked into ~/.claude, wrong or
#                            stale links, worktrees/ folders without the Spotlight marker
#                            (missing-marker:), and profile-* drift (flow3 profile check). Exit 0 =
#                            no drift, 1 = drift. Changes nothing and makes no network calls.
#   --with-zsh-keybindings   Also add Option+Arrow word jumping to ~/.zshrc (opt-in).
#   --with-telemetry         Register telemetry hooks in ~/.claude/settings.json (opt-in).
#   --from-worktree          Allow installing from a linked git worktree (refused by default).
#   --profile PATH           Use the existing profile repo at PATH (recorded in preferences.yaml).
#   --create-profile PATH    Create a new profile repo at PATH, then record it.
#   --profile-remote         If the profile repo has no remote, create a private GitHub repo for it
#                            (named after its directory, under the account gh is signed in as) and
#                            push. It prints the account and name first, then asks on a terminal
#                            (default no); without a terminal it creates after printing only. Works
#                            with --profile, --create-profile, or alone for the recorded profile.
#                            Alone, for a recorded profile, it runs the full profile setup (network
#                            visibility check; a public remote or a link blocked by a real file fails
#                            the install), stricter than the plain run's offline relink. If the
#                            profile already has a remote, it says so and creates nothing. Needs gh;
#                            a failure is a warning. Cannot be combined with --skip-profile.
#   --skip-profile           Do not set up a profile repo (no prompt, nothing recorded).
#   With no profile flag, a recorded profile is only relinked (offline; blocked links are warnings),
#   and an interactive run with no profile_repo: set explains the profile repo and asks for one
#   (blank skips). A profile created from a terminal also offers the private GitHub repo (default no).
WITH_ZSH_KEYBINDINGS=0
FROM_WORKTREE=0
WITH_TELEMETRY=0
CHECK_ONLY=0
PROFILE_PATH=""
CREATE_PROFILE_PATH=""
SKIP_PROFILE=0
PROFILE_REMOTE=0
while [ $# -gt 0 ]; do
    case "$1" in
        --with-zsh-keybindings) WITH_ZSH_KEYBINDINGS=1 ;;
        --with-telemetry) WITH_TELEMETRY=1 ;;
        --check) CHECK_ONLY=1 ;;
        --from-worktree) FROM_WORKTREE=1 ;;
        --skip-profile) SKIP_PROFILE=1 ;;
        --profile-remote) PROFILE_REMOTE=1 ;;
        --profile|--create-profile)
            if [ $# -lt 2 ]; then
                echo "Error: $1 needs a PATH" >&2
                exit 1
            fi
            if [ "$1" = "--profile" ]; then
                PROFILE_PATH="$2"
            else
                CREATE_PROFILE_PATH="$2"
            fi
            shift
            ;;
    esac
    shift
done

if [ "$PROFILE_REMOTE" -eq 1 ] && [ "$SKIP_PROFILE" -eq 1 ]; then
    echo "Error: --profile-remote cannot be used with --skip-profile" >&2
    exit 1
fi

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
CLAUDE_DIR="$HOME/.claude"

# Resolve a git path (e.g. --git-dir, --git-common-dir) to an absolute, symlink-free path.
# Prints nothing when REPO_DIR is not a git checkout. Uses only rev-parse + cd/pwd, so it does
# not depend on newer git flags such as --path-format (git 2.31+).
abs_git_path() {
    local p
    p=$(git -C "$REPO_DIR" rev-parse "$1" 2>/dev/null) || return 0
    [ -n "$p" ] && (cd "$REPO_DIR" && cd "$p" && pwd -P)
    return 0
}

# Refuse to install from a linked worktree: every ~/.claude link would point into a feature
# branch that lags main and is deleted at /cleanup, so merged work silently never goes live.
# Exempt: --check (read-only, so it is safe from any checkout), --from-worktree (explicit opt-in),
# a non-git copy (no git dir, so the guard does not apply), and the main worktree (git-dir ==
# git-common-dir). Bare-repo layouts are skipped too: their first worktree entry is the bare repo,
# which has no working tree to point the user at.
if [ "$CHECK_ONLY" -eq 0 ] && [ "$FROM_WORKTREE" -eq 0 ]; then
    GIT_DIR_ABS=$(abs_git_path --git-dir)
    GIT_COMMON_ABS=$(abs_git_path --git-common-dir)
    # Inside a work tree but unable to resolve either git dir (an unusual or very old git): say so
    # rather than skipping the guard silently. Not a git copy at all stays quiet, as documented.
    if { [ -z "$GIT_DIR_ABS" ] || [ -z "$GIT_COMMON_ABS" ]; } \
        && git -C "$REPO_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
        echo "WARNING: could not resolve the git dirs of $REPO_DIR; the linked-worktree guard did not run" >&2
    fi
    if [ -n "$GIT_DIR_ABS" ] && [ -n "$GIT_COMMON_ABS" ] && [ "$GIT_DIR_ABS" != "$GIT_COMMON_ABS" ]; then
        # Only a linked worktree reaches here, so the worktree list is read just for the message.
        WORKTREE_LIST=$(git -C "$REPO_DIR" worktree list --porcelain 2>/dev/null || true)
        MAIN_CHECKOUT=$(printf '%s\n' "$WORKTREE_LIST" | sed -n '1s/^worktree //p')
        MAIN_IS_BARE=$(printf '%s\n' "$WORKTREE_LIST" | sed -n '2p')
        if [ -n "$MAIN_CHECKOUT" ] && [ "$MAIN_IS_BARE" != "bare" ]; then
            echo "ERROR: $REPO_DIR is a linked worktree; install from the main worktree instead:" >&2
            echo "  cd $MAIN_CHECKOUT && ./install.sh" >&2
            echo "(pass --from-worktree to install from this worktree anyway)" >&2
            exit 1
        fi
    fi
fi

# The one enumeration of repo files that get linked; install and --check both use it.
# A real file at a managed path is informational only (reported as not-ours, not drift):
# install backs it up to .bak, --check just reports it. The exit code ignores it.
list_source_files() {
    find "$1" -type f -not -path '*/__pycache__/*'
}

# PreToolUse hooks, keyed by id. Two ids may share a matcher (bash and check-route both use Bash);
# each id is its own matcher group, so the flow-bash-guard group is never touched by the route guard.
PRETOOL_HOOK_IDS='agent skill bash check-route'

# Matcher per hook id (case, not `declare -A`: macOS ships bash 3.2).
hook_matcher() {
    case "${1}" in
        agent) echo "Agent|Task" ;;
        skill) echo "Skill" ;;
        bash|check-route) echo "Bash" ;;
    esac
}

# Hook command per hook id (case, not `declare -A`: macOS ships bash 3.2).
hook_command() {
    case "${1}" in
        agent) echo "$HOME/.claude/scripts/flow-agent-guard.py --agent auto" ;;
        skill) echo "$HOME/.claude/scripts/flow-skill-guard.py --agent auto" ;;
        bash) echo "$HOME/.claude/scripts/flow-bash-guard.py --agent auto" ;;
        check-route) echo "$HOME/.claude/scripts/check-route-guard.py" ;;
    esac
}

# --check: read-only. Reports drift, creates/removes/moves nothing.
if [ "$CHECK_ONLY" -eq 1 ]; then
    drift=0

    # Check for missing flow agent hooks in settings.json
    SETTINGS_FILE="$CLAUDE_DIR/settings.json"
    if command -v jq &> /dev/null && [ -e "$SETTINGS_FILE" ] && jq empty "$SETTINGS_FILE" 2>/dev/null; then
        for id in $PRETOOL_HOOK_IDS; do
            matcher=$(hook_matcher "$id")
            cmd=$(hook_command "$id")
            if ! jq --arg matcher "$matcher" --arg cmd "$cmd" \
                '(.hooks.PreToolUse // []) | any(.matcher == $matcher and .hooks[]?.command == $cmd)' \
                "$SETTINGS_FILE" 2>/dev/null | grep -q "true"; then
                echo "hook-missing: PreToolUse $matcher ($(basename "${cmd%% *}"))"
                drift=1
            fi
        done
    elif ! command -v jq &> /dev/null || [ ! -e "$SETTINGS_FILE" ] || ! jq empty "$SETTINGS_FILE" 2>/dev/null; then
        # settings.json is missing or invalid
        if [ ! -e "$SETTINGS_FILE" ]; then
            echo "hook-missing: settings.json does not exist"
            drift=1
        fi
    fi

    for dir in commands reviewers prompts agents scripts; do
        target_dir="$CLAUDE_DIR/$dir"
        source_dir="$REPO_DIR/$dir"
        [ -d "$source_dir" ] || continue
        if [ -L "$target_dir" ]; then
            echo "dir-symlink: $target_dir (./install.sh replaces it with a real directory)"
            drift=1
            # Report once per directory: the per-file checks would only repeat the same drift.
            continue
        fi
        while IFS= read -r source_file; do
            rel_path="${source_file#"$source_dir"/}"
            target_file="$target_dir/$rel_path"
            if [ -L "$target_file" ]; then
                if [ "$(readlink "$target_file")" != "$source_file" ]; then
                    echo "wrong-link: $target_file"
                    drift=1
                fi
            elif [ -e "$target_file" ]; then
                echo "not-ours: $target_file"
            else
                echo "unlinked: $target_file"
                drift=1
            fi
        done < <(list_source_files "$source_dir")
        if [ -d "$target_dir" ]; then
            while IFS= read -r entry; do
                link_target=$(readlink "$entry")
                case "$link_target" in
                    "$REPO_DIR"/*)
                        if [ ! -f "$link_target" ]; then
                            echo "stale: $entry"
                            drift=1
                        fi
                        ;;
                esac
            done < <(find "$target_dir" -type l)
        fi
    done
    # worktrees/ folders without the Spotlight marker (ADR-0010): read-only, prints missing-marker: lines.
    # A checkout without the helper is skipped, never drift.
    if command -v python3 >/dev/null 2>&1 && [ -f "$REPO_DIR/scripts/workflow/spotlight.py" ]; then
        SPOT_RC=0
        SPOT_OUT=$(cd "$REPO_DIR" && python3 -m scripts.workflow.spotlight check) || SPOT_RC=$?
        [ -z "$SPOT_OUT" ] || printf '%s\n' "$SPOT_OUT"
        if [ "$SPOT_RC" -ne 0 ]; then
            drift=1
            # Exit 1 with no missing-marker: line means the helper itself could not run or list.
            case "$SPOT_OUT" in
                *missing-marker:*) ;;
                *) echo "spotlight-check-failed: could not list worktrees/ folders (see the error above)" ;;
            esac
        fi
    fi
    # Profile repo drift (flow3 #700): read-only, no network. Lines start profile-*.
    # With no profile_repo: recorded in preferences.yaml there is nothing to check, so add no lines
    # and do not run python at all (the module may not be present in every checkout).
    if command -v python3 >/dev/null 2>&1 \
        && grep -Eq '^profile_repo:[[:space:]]*[^[:space:]]' "$CLAUDE_DIR/preferences.yaml" 2>/dev/null; then
        if PROFILE_OUT=$(cd "$REPO_DIR" && python3 -m scripts.flow3 profile check 2>&1); then
            PROFILE_RC=0
        else
            PROFILE_RC=$?
        fi
        if [ -n "$PROFILE_OUT" ]; then
            printf '%s\n' "$PROFILE_OUT"
        fi
        if [ "$PROFILE_RC" -ne 0 ]; then
            drift=1
        fi
    fi
    if [ "$drift" -eq 0 ]; then
        echo "No drift: every repo file is linked into $CLAUDE_DIR"
    else
        echo "Drift found: run ./install.sh (or /setup-local) to fix" >&2
    fi
    exit "$drift"
fi

# scripts/workflow/ (ADR-0013) requires python3 3.10+ and PyYAML for reading project.yaml.
# Fail loudly and early rather than mid-workflow with an opaque "command not found" or traceback.
MIN_PY_MAJOR=3
MIN_PY_MINOR=10
if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 not found, but scripts/workflow/ (used by /track-and-start, /shipit," >&2
    echo "/cleanup, /merge-and-cleanup) requires Python ${MIN_PY_MAJOR}.${MIN_PY_MINOR}+." >&2
    echo "Install it via https://www.python.org/downloads/ or your platform package manager" >&2
    echo "(e.g. 'brew install python3' on macOS), then re-run ./install.sh." >&2
    exit 1
fi

# Capture stderr from version check to detect broken shims (e.g., corrupt symlink).
# The check is the `if` condition itself (not a separate assignment) so `set -e`
# doesn't abort the script the instant python3 exits non-zero.
if ! stderr_out=$(python3 -c "import sys; sys.exit(0 if sys.version_info >= (${MIN_PY_MAJOR}, ${MIN_PY_MINOR}) else 1)" 2>&1); then
    if [ -n "$stderr_out" ]; then
        # Interpreter ran but errored (e.g., broken shim)
        echo "Error: python3 failed to run: $stderr_out" >&2
    else
        # Version check failed (interpreter is too old)
        # Wrap the version retrieval as an if condition to handle failure under set -e
        if stderr_out=$(python3 -c 'import platform; print(platform.python_version())' 2>&1); then
            FOUND_VERSION="$stderr_out"
            echo "Error: python3 ${FOUND_VERSION} found, but scripts/workflow/ (used by /track-and-start, /shipit," >&2
            echo "/cleanup, /merge-and-cleanup) requires Python ${MIN_PY_MAJOR}.${MIN_PY_MINOR}+." >&2
            echo "Install a newer python3 via https://www.python.org/downloads/ or your platform package" >&2
            echo "manager (e.g. 'brew install python3' on macOS), then re-run ./install.sh." >&2
        else
            echo "Error: python3 version check failed (could not retrieve version string) — this may indicate a broken or corrupted python3 installation." >&2
        fi
    fi
    exit 1
fi

# PyYAML is required for reading project.yaml (ADR-0013 Amendment 7)
if ! python3 -c "import yaml" 2>/dev/null; then
    echo "Error: PyYAML not found, but scripts/workflow/ requires it for reading project.yaml." >&2
    echo "Install it via: pip3 install PyYAML" >&2
    echo "Or on macOS with Homebrew: brew install pyyaml" >&2
    echo "Then re-run ./install.sh." >&2
    exit 1
fi

echo "Installing Claude helpers from $REPO_DIR"

mkdir -p "$CLAUDE_DIR"

for dir in commands reviewers prompts agents scripts; do
    target_dir="$CLAUDE_DIR/$dir"
    source_dir="$REPO_DIR/$dir"

    # If it's a directory-level symlink, remove it so we can replace with a real dir
    if [ -L "$target_dir" ]; then
        echo "Removing directory symlink $target_dir"
        rm "$target_dir"
    fi

    mkdir -p "$target_dir"

    # Recursively link all files (except those in __pycache__ directories)
    while IFS= read -r source_file; do
        # Compute the relative path from source_dir to source_file
        rel_path="${source_file#"$source_dir"/}"
        target_file="$target_dir/$rel_path"
        target_subdir="$(dirname "$target_file")"

        # Create subdirectories as needed
        mkdir -p "$target_subdir"

        if [ -L "$target_file" ] && [ "$(readlink "$target_file")" = "$source_file" ]; then
            continue  # already correct
        fi

        if [ -e "$target_file" ] && [ ! -L "$target_file" ]; then
            echo "Backing up $target_file to $target_file.bak"
            mv "$target_file" "$target_file.bak"
        fi

        ln -sf "$source_file" "$target_file"
        echo "Linked $target_file -> $source_file"
    done < <(list_source_files "$source_dir")

    # Prune stale symlinks that point into this repo (including nested ones)
    while IFS= read -r entry; do
        [ -L "$entry" ] || continue
        link_target=$(readlink "$entry")
        case "$link_target" in
            "$REPO_DIR"/*)
                if [ ! -f "$link_target" ]; then
                    echo "Pruned $entry (target gone: $link_target)"
                    rm "$entry"
                fi
                ;;
        esac
    done < <(find "$target_dir" -type l)

    # Clean up empty subdirectories left behind by pruning
    find "$target_dir" -type d -empty -delete 2>/dev/null || true
done

if [ ! -e "$CLAUDE_DIR/preferences.yaml" ]; then
    cp "$REPO_DIR/prompts/preferences.yaml.template" "$CLAUDE_DIR/preferences.yaml"
    echo "Created $CLAUDE_DIR/preferences.yaml from template"
fi

# Keep Spotlight out of every worktrees/ folder under the repos root (ADR-0010). Runs after the
# preferences bootstrap because repos_root: is read from there. A failed write is reported and install
# continues, but the script exits 1 at the end.
MARKER_FAILED=0
if [ -f "$REPO_DIR/scripts/workflow/spotlight.py" ]; then
    if ! (cd "$REPO_DIR" && python3 -m scripts.workflow.spotlight ensure); then
        echo "Error: could not write the Spotlight marker in every worktrees/ folder (see above)." >&2
        MARKER_FAILED=1
    fi
fi

# Profile repo (flow3 #700). Runs after the preferences bootstrap so profile_repo: can be recorded.
# A failure is reported and install continues, but the script exits 1 at the end.
PROFILE_FAILED=0
# Make a profile path absolute against the caller's directory (CALLER_PWD), expanding a leading ~.
abs_profile_path() {
    local p="$1"
    case "$p" in
        "~") p="$HOME" ;;
        \~/*) p="$HOME/${p#\~/}" ;;
    esac
    case "$p" in
        /*) printf '%s\n' "$p" ;;
        *) printf '%s/%s\n' "$CALLER_PWD" "$p" ;;
    esac
}
run_profile_setup() {
    # The failure's own message says what to do (a missing directory, a public remote, or a
    # real file that needs --adopt), so no generic hint is printed here.
    # --profile-remote: create the private GitHub repo. Full setup is stricter than relink, and setup
    # asks first on a terminal (default no). Without the flag, setup offers one only for a profile
    # it has just created, and only on a terminal.
    if [ "$PROFILE_REMOTE" -eq 1 ]; then
        set -- "$@" --create-remote
    fi
    if ! (cd "$REPO_DIR" && python3 -m scripts.flow3 profile setup "$@"); then
        echo "Error: profile setup failed (see above)." >&2
        PROFILE_FAILED=1
    fi
}
if [ "$SKIP_PROFILE" -eq 0 ]; then
    if [ -n "$PROFILE_PATH" ]; then
        run_profile_setup --path "$(abs_profile_path "$PROFILE_PATH")"
    elif [ -n "$CREATE_PROFILE_PATH" ]; then
        run_profile_setup --path "$(abs_profile_path "$CREATE_PROFILE_PATH")" --create
    elif [ "$PROFILE_REMOTE" -eq 1 ]; then
        # Asked for by flag: full setup of the recorded profile, stricter than the offline relink
        # (visibility check), so the private GitHub repo can be created. Setup asks first on a terminal.
        run_profile_setup
    elif grep -Eq '^profile_repo:[[:space:]]*[^[:space:]]' "$CLAUDE_DIR/preferences.yaml" 2>/dev/null; then
        # A profile is already recorded: re-apply its links (new projects/<key>.md files pulled from
        # another machine, or repaired links) without asking again. Offline: no visibility check,
        # and a link blocked by a real file is a warning, not an install failure.
        run_profile_setup --relink
    elif [ -t 0 ]; then
        cat << 'PROFILE_HELP'

Profile repo (optional)
  A private git repo that holds your principles (the rules you want Claude to apply across
  projects), so they follow you from machine to machine. See commands/setup-local.md, "Profile repo".
    <path>       use a profile repo you already have, for example one cloned from another machine
    new:<path>   create one there, for example new:~/Repositories/claude-profile
                 (you are then offered a private GitHub repo for it, if gh is signed in)
    (blank)      skip for now; you are asked again next time unless you pass --skip-profile
PROFILE_HELP
        printf 'Profile repo path: '
        read -r PROFILE_ANSWER || PROFILE_ANSWER=""
        case "$PROFILE_ANSWER" in
            "") ;;
            new:*) run_profile_setup --path "$(abs_profile_path "${PROFILE_ANSWER#new:}")" --create ;;
            *) run_profile_setup --path "$(abs_profile_path "$PROFILE_ANSWER")" ;;
        esac
    fi
fi

# Opt-in only: add Option+Arrow word jumping to ~/.zshrc (pass --with-zsh-keybindings)
if [ "$WITH_ZSH_KEYBINDINGS" -eq 1 ]; then
    ZSHRC="$HOME/.zshrc"
    if [ -f "$ZSHRC" ] && ! grep -q 'bindkey.*backward-word' "$ZSHRC"; then
        cat >> "$ZSHRC" << 'KEYBINDINGS'

# Option+Arrow word jumping (added by claude-helpers install.sh)
bindkey "^[[1;3D" backward-word
bindkey "^[[1;3C" forward-word
KEYBINDINGS
        echo "Added Option+Arrow word jumping to $ZSHRC (restart your shell to apply)"
    else
        echo "Option+Arrow word jumping already in $ZSHRC (skipped)"
    fi
fi

# Register telemetry hooks in ~/.claude/settings.json (idempotent)
if [ "$WITH_TELEMETRY" -eq 1 ]; then
    if command -v jq &> /dev/null; then
        SETTINGS_FILE="$CLAUDE_DIR/settings.json"

        # Create settings.json if it doesn't exist
        if [ ! -e "$SETTINGS_FILE" ]; then
            echo '{}' > "$SETTINGS_FILE"
        fi

        # Validate existing JSON
        if ! jq empty "$SETTINGS_FILE" 2>/dev/null; then
            echo "Warning: $SETTINGS_FILE is not valid JSON, skipping telemetry hook registration"
        else
            # Define the four telemetry hooks
            for hook_event in "SessionStart" "SessionEnd" "SubagentStart" "SubagentStop"; do
                case "$hook_event" in
                    SessionStart)
                        subcommand="session-begin"
                        ;;
                    SessionEnd)
                        subcommand="session-end"
                        ;;
                    SubagentStart)
                        subcommand="agent-begin"
                        ;;
                    SubagentStop)
                        subcommand="agent-end"
                        ;;
                esac

                hook_command="python3 \$HOME/.claude/scripts/run-metrics.py $subcommand 2>/dev/null || true"

                # Hooks live under the top-level "hooks" key; each event maps to an array of
                # matcher groups, each with its own nested "hooks" array — this two-level nesting
                # is Claude Code's actual hook config schema (confirmed by live-capturing a real
                # SubagentStart/SubagentStop payload against this exact config shape).
                # Check if a run-metrics.py hook for this subcommand already exists (pattern match,
                # so it works even if old unguarded entries exist without the 2>/dev/null || true suffix).
                if jq --arg event "$hook_event" --arg subcommand "$subcommand" \
                    '((.hooks[$event] // []) | any(.hooks[]?.command | test("run-metrics\\.py.*" + $subcommand)))' \
                    "$SETTINGS_FILE" 2>/dev/null | grep -q "true"; then
                    # Hook already registered for this event/subcommand
                    continue
                fi

                # Add a new matcher group with this hook to the event's array
                TMP_SETTINGS=$(mktemp "$SETTINGS_FILE.XXXXXX")
                jq --arg event "$hook_event" --arg cmd "$hook_command" \
                    '.hooks[$event] = ((.hooks[$event] // []) + [{"hooks": [{"type": "command", "command": $cmd}]}])' \
                    "$SETTINGS_FILE" > "$TMP_SETTINGS"
                if jq empty "$TMP_SETTINGS" 2>/dev/null; then
                    mv "$TMP_SETTINGS" "$SETTINGS_FILE"
                else
                    echo "Warning: jq produced invalid JSON while registering $hook_event hook; leaving $SETTINGS_FILE unchanged" >&2
                    rm -f "$TMP_SETTINGS"
                fi
            done
            echo "Telemetry hooks registered in $SETTINGS_FILE"
        fi
    else
        echo "Warning: jq not found; skipping telemetry hook registration (manual setup available in docs/metrics.md)" >&2
    fi
else
    SETTINGS_FILE="$CLAUDE_DIR/settings.json"
    if command -v jq &> /dev/null && [ -e "$SETTINGS_FILE" ] && jq empty "$SETTINGS_FILE" 2>/dev/null && \
        jq -e '[(.hooks.SessionStart // []), (.hooks.SessionEnd // []), (.hooks.SubagentStart // []), (.hooks.SubagentStop // [])] | flatten | any(.hooks[]?.command | test("run-metrics\\.py"))' \
            "$SETTINGS_FILE" &> /dev/null; then
        echo "Telemetry hooks already registered in $SETTINGS_FILE (pass --with-telemetry to re-check)"
    else
        echo "Telemetry hooks not registered (pass --with-telemetry to opt in; see docs/metrics.md)"
    fi
fi

# Register PreToolUse hooks for flow agents (always, not opt-in)
if command -v jq &> /dev/null; then
    SETTINGS_FILE="$CLAUDE_DIR/settings.json"

    # Create settings.json if it doesn't exist
    if [ ! -e "$SETTINGS_FILE" ]; then
        echo '{}' > "$SETTINGS_FILE"
    fi

    # Validate existing JSON
    if ! jq empty "$SETTINGS_FILE" 2>/dev/null; then
        echo "Warning: $SETTINGS_FILE is not valid JSON, skipping flow agent hook registration" >&2
    else
        for id in $PRETOOL_HOOK_IDS; do
            matcher=$(hook_matcher "$id")
            cmd=$(hook_command "$id")

            # Check if this hook already exists by matching the command exactly
            if jq --arg matcher "$matcher" --arg cmd "$cmd" \
                '(.hooks.PreToolUse // []) | any(.matcher == $matcher and .hooks[]?.command == $cmd)' \
                "$SETTINGS_FILE" 2>/dev/null | grep -q "true"; then
                # Hook already registered
                continue
            fi

            # Add a new matcher group with this hook to the PreToolUse array
            TMP_SETTINGS=$(mktemp "$SETTINGS_FILE.XXXXXX")
            jq --arg matcher "$matcher" --arg cmd "$cmd" \
                '.hooks.PreToolUse = ((.hooks.PreToolUse // []) + [{"matcher": $matcher, "hooks": [{"type": "command", "command": $cmd}]}])' \
                "$SETTINGS_FILE" > "$TMP_SETTINGS"
            if jq empty "$TMP_SETTINGS" 2>/dev/null; then
                mv "$TMP_SETTINGS" "$SETTINGS_FILE"
            else
                echo "Warning: jq produced invalid JSON while registering PreToolUse hook $id ($matcher); leaving $SETTINGS_FILE unchanged" >&2
                rm -f "$TMP_SETTINGS"
            fi
        done
        echo "PreToolUse hooks registered in $SETTINGS_FILE"
    fi
else
    echo "Warning: jq not found; skipping flow agent hook registration (manual setup available in docs/adr/0008-machine-enforced-agent-guardrails.md)" >&2
fi

echo ""
echo "Claude helpers installed!"
echo ""
echo "Verify with: ls -la ~/.claude/commands/ ~/.claude/reviewers/ ~/.claude/prompts/ ~/.claude/agents/ ~/.claude/scripts/"

if [ "$MARKER_FAILED" -eq 1 ]; then
    echo "Install finished, but the Spotlight marker step failed (see the error above)." >&2
fi
if [ "$PROFILE_FAILED" -eq 1 ]; then
    echo "Install finished, but the profile repo step failed (see the error above)." >&2
fi
if [ "$MARKER_FAILED" -eq 1 ] || [ "$PROFILE_FAILED" -eq 1 ]; then
    exit 1
fi
