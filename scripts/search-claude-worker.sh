#!/bin/bash
# shellcheck shell=bash
set -u

# Worker script for search-claude.sh, invoked via xargs -P for parallel per-file processing.
#
# Positional arguments:
#   1: workdir         - Temporary directory for output files
#   2: limit           - Max results per search (used by grep -m)
#   3: exclude_session - Session ID to skip (or empty)
#   4: have_tac        - 1 if tac is available, 0 otherwise
#   5: nwords          - Number of query words that follow
#   6..5+nwords: query_words - Search terms (all must match via AND)
#   last: filepath     - JSONL file to process (always the final argument, appended by xargs)
#
# Creates a unique output file in $workdir and writes intermediate records to it.
#
# Exit contract:
#   0 - the file was fully scanned (match or no match), no path was given, or the file
#       no longer exists (deleted between find and scan).
#   1 - the file was not fully scanned (unreadable, reverse or grep error, mktemp failed,
#       write failed). The caller must treat this as an incomplete search.
# The worker must never exit 255: xargs stops the whole fan-out on 255.

workdir="$1"
limit="$2"
exclude_session="$3"
have_tac="$4"
nwords="$5"
shift 5

if ! [[ "$nwords" =~ ^[0-9]+$ ]]; then
  echo "search-claude-worker: bad word count" >&2
  exit 1
fi

# No path given: GNU xargs runs the command once on empty input.
if [ $# -le "$nwords" ]; then
  exit 0
fi

query_words=("${@:1:$nwords}")
shift "$nwords"
filepath="$1"

# The file may have vanished after find listed it.
if [ ! -e "$filepath" ]; then
  exit 0
fi
if [ ! -r "$filepath" ]; then
  [ -e "$filepath" ] || exit 0
  echo "search-claude: cannot read $filepath" >&2
  exit 1
fi

# --- Create unique output file for this worker ---
# Each worker needs a unique temp file. Use mktemp with appropriate pattern.
# The pattern requires X's to be replaced with random characters (6+ X's works best on macOS).
outfile=$(mktemp "$workdir/worker.XXXXXX") || { echo "search-claude: cannot create temp file in $workdir" >&2; exit 1; }

# --- Helper: extract file mtime ---
get_mtime() {
  local fpath="$1"
  stat -f %m "$fpath" 2>/dev/null || stat -c %Y "$fpath" 2>/dev/null || echo 0
}

# --- Reverse-line-order helper ---
reverse_stdin() {
  if [ "$have_tac" -eq 1 ]; then
    tac
  else
    tail -r
  fi
}

# --- Helper: extract cwd, first prompt, and sessionId in one pass ---
extract_file_metadata() {
  local fpath="$1"
  local cwd="" prompt="" sid=""
  # grep locates the first candidate line for each field; jq parses the JSON correctly.
  # This replaces the former awk regex extraction, which could mis-parse values containing
  # embedded quotes or JSON-like substrings.
  local cwd_line prompt_line sid_line
  cwd_line=$(grep -m1 '"cwd":' "$fpath" 2>/dev/null)
  prompt_line=$(grep -m1 '"type":"user"' "$fpath" 2>/dev/null)
  sid_line=$(grep -m1 '"sessionId":' "$fpath" 2>/dev/null)
  [ -n "$cwd_line" ] && cwd=$(printf '%s' "$cwd_line" | jq -r '.cwd // empty' 2>/dev/null)
  [ -n "$prompt_line" ] && prompt=$(printf '%s' "$prompt_line" \
    | jq -r 'first(.. | objects | select(has("text")) | .text | select(type == "string" and length > 0)) // (.text? // empty)' \
    2>/dev/null | head -1)
  [ -n "$sid_line" ] && sid=$(printf '%s' "$sid_line" | jq -r '.sessionId // empty' 2>/dev/null)
  # Validate: cwd must be an absolute path; sessionId must be hex/hyphens only (UUID shape)
  [[ "${cwd:-}" =~ ^/ ]] || cwd=""
  [[ "${sid:-}" =~ ^[0-9a-fA-F-]+$ ]] || sid=""
  printf '%s\x1f%s\x1f%s' "${cwd:-}" "${prompt:-}" "${sid:-}"
}

# --- Helper: fallback cwd decode from directory name (rare path) ---
decode_cwd_from_path() {
  local fpath="$1"
  local dir_encoded
  dir_encoded=$(basename "$(dirname "$fpath")")
  printf '%s' "$dir_encoded" | sed 's|^-|/|; s|-|/|g'
}

# --- Main per-file processing ---

# Skip self-session if EXCLUDE_SESSION is set
if [ -n "$exclude_session" ]; then
  base=$(basename "$filepath" .jsonl)
  if [ "$base" = "$exclude_session" ]; then
    exit 0
  fi
fi

# Determine if this is a subagent file
IS_SUBAGENT=0
if [[ "$filepath" =~ /subagents/ ]]; then
  IS_SUBAGENT=1
fi

# Select only lines matching ALL query words via grep chaining
matched_lines=""
is_first_word=1
for pattern in "${query_words[@]}"; do
  if [ "$is_first_word" -eq 1 ]; then
    # The trailer line holds three statuses: reverse, grep, reverse.
    scan=$(reverse_stdin < "$filepath" | grep -m "$limit" -iF -- "$pattern" | reverse_stdin; echo "${PIPESTATUS[*]}")
    if [[ "$scan" == *$'\n'* ]]; then
      statuses="${scan##*$'\n'}"
      matched_lines="${scan%$'\n'*}"
    else
      statuses="$scan"
      matched_lines=""
    fi
    read -r rev_rc grep_rc rev2_rc <<< "$statuses"
    if [ "$grep_rc" -ge 2 ] || [ "$rev2_rc" -ne 0 ]; then
      [ -e "$filepath" ] || exit 0
      echo "search-claude: error scanning $filepath" >&2
      exit 1
    fi
    # grep -m stops reading early on purpose once it has returned exactly $limit lines. The
    # reverser then dies of SIGPIPE (141), or gets EPIPE (1) when the caller ignores SIGPIPE,
    # which bash cannot undo. Accept any non-zero reverser status only in that case.
    if [ "$rev_rc" -ne 0 ]; then
      matched_count=$(printf '%s' "$matched_lines" | grep -c '')
      if [ "$grep_rc" -ne 0 ] || [ "$matched_count" -ne "$limit" ]; then
        [ -e "$filepath" ] || exit 0
        echo "search-claude: error scanning $filepath" >&2
        exit 1
      fi
    fi
    # grep_rc 1 means no match: matched_lines stays empty.
    is_first_word=0
  else
    matched_lines=$(printf '%s' "$matched_lines" | grep -iF -- "$pattern")
    rc=$?
    if [ "$rc" -ge 2 ]; then
      [ -e "$filepath" ] || exit 0
      echo "search-claude: error scanning $filepath" >&2
      exit 1
    fi
  fi
  if [ -z "$matched_lines" ]; then
    break
  fi
done

if [ -z "$matched_lines" ]; then
  exit 0
fi

# Extract file-level metadata
file_mtime=$(get_mtime "$filepath")
file_metadata=$(extract_file_metadata "$filepath")
cwd="${file_metadata%%$'\x1f'*}"
rest="${file_metadata#*$'\x1f'}"
first_prompt="${rest%%$'\x1f'*}"
sid_from_file="${rest#*$'\x1f'}"
if [ -z "$cwd" ]; then
  cwd=$(decode_cwd_from_path "$filepath")
fi
if [ -z "$first_prompt" ]; then
  first_prompt="(no user prompt yet)"
fi
first_prompt=$(printf '%.80s' "$first_prompt")
# Strip ANSI/CSI escape sequences and C0 control characters before emitting to terminal
first_prompt=$(printf '%s' "$first_prompt" | tr -d '\001-\037\177')

# Determine kind and parent session id
if [ "$IS_SUBAGENT" -eq 1 ]; then
  kind="subagent"
  dir_part=$(dirname "$(dirname "$filepath")")
  PARENT_SESSION_ID=$(basename "$dir_part")
else
  kind="session"
  PARENT_SESSION_ID="$sid_from_file"
  if [ -z "$PARENT_SESSION_ID" ]; then
    PARENT_SESSION_ID=$(basename "$filepath" .jsonl)
  fi
fi

# Emit one lightweight intermediate record per matched line to our output file
while IFS= read -r line; do
  if [ -z "$line" ]; then
    continue
  fi
  if ! printf '%s\x1f%s\x1f%s\x1f%s\x1f%s\x1f%s\n' "$file_mtime" "$cwd" "$PARENT_SESSION_ID" "$kind" "$first_prompt" "$line" >> "$outfile"; then
    echo "search-claude: cannot write results for $filepath" >&2
    exit 1
  fi
done <<< "$matched_lines"

exit 0
