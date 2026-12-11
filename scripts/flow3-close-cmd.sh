#!/usr/bin/env bash
# Sourced by commands/cleanup.md (steps 2.5 and 2.5b); works under bash and zsh.
#
# flow3_close_cmd prints one command that closes the flow3 record later. ${1} is the verified PR number; when it is
# empty the command omits --pr, and merged-elsewhere then uses the PR the flow recorded (or exits 3 if it has none).
# It runs from anywhere: from the helpers directory when it is known, else via /flow3.
# Reads ISSUE_NUM, MAIN_WORKTREE, CURRENT_BRANCH and (optionally) CLAUDE_HELPERS_DIR from the caller.
flow3_close_cmd() {
  L_PR_OPT=""
  if [ -n "${1-}" ]; then L_PR_OPT=" --pr ${1}"; fi
  if [ -n "${CLAUDE_HELPERS_DIR-}" ]; then
    printf '(cd %q && PYTHONPATH=. python3 -m scripts.flow3 merged-elsewhere %s --repo-root %q --branch %q%s)\n' "$CLAUDE_HELPERS_DIR" "$ISSUE_NUM" "$MAIN_WORKTREE" "$CURRENT_BRANCH" "$L_PR_OPT"
  else
    printf '/flow3 merged-elsewhere %s --repo-root %q --branch %q%s\n' "$ISSUE_NUM" "$MAIN_WORKTREE" "$CURRENT_BRANCH" "$L_PR_OPT"
  fi
  if [ -z "${1-}" ]; then echo "(If flow3 recorded no PR for this ticket, add: --pr <merged PR number>)"; fi
}
