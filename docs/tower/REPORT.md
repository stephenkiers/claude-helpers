# Tower proof of concept: build report

Written during the unattended overnight build. Newest entries at the bottom.

## Defaults taken (no questions asked)

- Tickets in a wave with internal dependencies (wave 2: T06/T08/T09/T13 before T07/T10) are run as sub-waves 2a and 2b. Each sub-wave is checked and committed.
- Subagents write files only and run their own tests; the orchestrator runs `just check-minimum` and commits after each wave.
- Each ticket gets a blind test writer first: it sees PLAN.md, issues.json, flow3, and the modules finished in earlier waves, but never the module it tests. Then an implementer makes those tests pass and does not edit them. The implementer may add a `tests/test_tower_<name>_extra.py` for scope the blind tests leave out.
- Wave 3 runs as 3a (T14 web shell, types and API client, plus T17 CLI) and then 3b (T15, T16). T15 and T16 depend on T14's `types.ts` and `api.ts`.
- Python tests follow the repo's existing style: plain scripts with `tests/_test_harness.py`, not unittest classes.

## Wave 1 (T01–T05)

- T02 deviation: `reader.py` does not call `scripts.flow3.inbox.collect()`, because that call is not read-only. `is_running` creates `.run.lock` with `O_CREAT`, `FlowDir.all` creates directories, and `collect` raises on a corrupt flow. The reader instead reuses flow3's pure helpers, including the private `inbox._parse` and `inbox._last_ts`, and copies the `flow_row` and `collect` row logic. Risk: if `inbox.flow_row` or `collect` change, `reader.py` has to follow. The liveness probe opens `.run.lock` read-only and takes a non-blocking shared lock for an instant. flow3's own `inbox.is_running` probe takes the same kind of lock, so the orchestrator accepts that race as no worse than today's.
- T04 default: re-adding an issue that is still active is refused. Re-adding a removed issue replaces its record.
- Wave 1 check: lint and typecheck passed. `check-minimum` fell back to the full suite, because the branch's earlier `docs/tower/` and `tower-web/` files can't be mapped to tests, and 6 of 398 suites failed. None of the six is a Tower suite. Three hit sandbox write denials: `test_cleanup_command_shell_syntax` (mktemp in `/var/folders`), `test_merge_queue_stop_paths` (`/tmp`) and `test_search_claude`. `test_expert_review_status` and `test_test_change_check` pass when run alone. `test_fleet` is a wall-clock-bound serial suite that ran under load. All Tower suites passed. The orchestrator treats these six as environmental and does not fix them, and they will recur in every wave's check.
