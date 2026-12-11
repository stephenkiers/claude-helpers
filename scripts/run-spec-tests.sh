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
      # Route to run_all.py only for this repo's own suites: the file sits in $(pwd -P)/tests,
      # its basename is test_*.py, and that tests/ dir has run_all.py and _test_harness.py.
      # Everything else (other repos, helper or spec files, scratch projects) runs as python3.
      d=$(cd "$(dirname "$f")" 2>/dev/null && pwd -P)
      if [ "$d" = "$(pwd -P)/tests" ] && [ -f "$d/run_all.py" ] && [ -f "$d/_test_harness.py" ] \
        && case "${f##*/}" in test_*.py) true ;; *) false ;; esac; then
        python3 "$d/run_all.py" "${f##*/}" || exit 1
      else
        python3 "$f" || exit 1
      fi
      ;;
  esac
done
