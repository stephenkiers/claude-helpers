# Local CI. No GitHub Actions in this repo — this is the gate.
# `just check` is what /shipit, /cleanup, and /merge-and-cleanup call via .claude/repo-cache.json.

# Run everything: lint + typecheck + tests. Exits non-zero on first failure.
check: lint typecheck test

# ruff (Python: unused imports, undefined names, bare excepts — see ruff.toml for the
# deliberately narrow rule set) + shellcheck (every tracked *.sh file).
lint:
    ruff check .
    python3 scripts/check-pseudonyms.py
    shellcheck $(git ls-files '*.sh')

test:
    python3 tests/run_all.py

# mypy over scripts/workflow/ only (see mypy.ini). Run from the repo root so the
# cache never lands under an install.sh-mirrored directory. Invoked via `python3 -m`
# rather than the bare `mypy` binary since a `pip install --user` console script
# isn't guaranteed to be on PATH, but the module always is once installed.
typecheck:
    @python3 -c "import mypy" 2>/dev/null || { echo "mypy not found. Install with: pip install -r requirements-dev.txt"; exit 1; }
    python3 -m mypy

# Auto-fix what ruff can fix safely, leave the rest for manual review.
fix:
    ruff check . --fix

# Minimum check: lint + typecheck + tests for changed files (see scripts/check-minimum.py), plus the
# Tower web check when tower-web/ differs from the merge base with origin/main.
check-minimum:
    python3 scripts/check-minimum.py
    @if git diff --quiet "$(git merge-base HEAD origin/main 2>/dev/null || echo HEAD)" -- tower-web; then echo "web-check: no tower-web changes, skipped"; else just web-check; fi

# Inform-only test guard (#1077): what this branch adds to the tests against the per-ticket caps
# (scripts/testctl/guard.py). Always exits 0. Not part of `just check`.
test-guard:
    python3 -m scripts.testctl guard --inform --base origin/main

# Read-only, under a CPU budget (default 30 min; resumes an unfinished run), in the repo's check queue at low
# priority. Not part of `just check`. Extra args pass through; docs/testctl-mutation.md has a weekly schedule.
# Periodic mutation run (#1097): pseudo-tested functions and surviving mutants
mutation-run *ARGS:
    python3 -m scripts.testctl mutation {{ARGS}}

# flow3 suitability acceptance cases (tests/fixtures/flow3_suitability_cases.json) against the real model, through
# the same judge the driver uses. Exits non-zero on any mismatch or failed check. Not part of `just check`: calls the model.
suitability-eval:
    python3 scripts/flow3-suitability-eval.py

# Tower web UI: Biome lint, tsc, Vitest and build (tower-web/package.json "check"). Not part of `just check`.
# Skips with a message when tower-web/node_modules is absent (run `cd tower-web && npm ci` first).
web-check:
    @if [ ! -d tower-web/node_modules ]; then echo "web-check: tower-web/node_modules absent, skipped (cd tower-web && npm ci)"; else cd tower-web && npm run check; fi

# Start Tower: install and build the web app when needed, then serve it. Extra args go to `tower up`
# (e.g. `just tower --repo alpha --repo-root ~/src/alpha`, `just tower --live`). With --live it first asks whether
# to resume flows parked by a shutdown or cut off.
[positional-arguments]
tower *ARGS:
    #!/usr/bin/env bash
    set -euo pipefail
    cd tower-web
    if [ ! -d node_modules ]; then npm ci; fi
    if [ ! -f dist/index.html ] || [ -n "$(find src index.html package.json package-lock.json vite.config.ts -newer dist/index.html 2>/dev/null | head -1)" ]; then
        npm run build
    fi
    cd ..
    for arg in "$@"; do
        if [ "$arg" = "--live" ]; then
            python3 -m scripts.flow3 startup --ask || echo "warning: could not check for flows to resume" >&2
            break
        fi
    done
    exec python3 -m scripts.tower up "$@"
