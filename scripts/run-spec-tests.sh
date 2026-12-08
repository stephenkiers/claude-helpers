#!/usr/bin/env bash
# Run named spec test files one by one; exit non-zero at the first failure.
# tower-web tests run under vitest from the tower-web directory; everything else runs as python3.
# Used by flow.yaml's check.tests so the config holds one plain command, not a shell chain.
set -u
for f in "$@"; do
  case "$f" in
    */tower-web/*)
      (cd "${f%/tower-web/*}/tower-web" && npx vitest run "${f#*/tower-web/}") || exit 1
      ;;
    tower-web/*)
      (cd tower-web && npx vitest run "${f#tower-web/}") || exit 1
      ;;
    *)
      # This repo's tests/ run through the sibling run_all.py so they get suite_env.
      d=$(cd "$(dirname "$f")" 2>/dev/null && pwd -P)
      if [ "$d" = "$(pwd -P)/tests" ]; then
        python3 "$(dirname "$f")/run_all.py" "$(basename "$f")" || exit 1
      else
        python3 "$f" || exit 1
      fi
      ;;
  esac
done
