# Tower proof of concept: overnight build instructions

Build the proof of concept in `docs/tower/PLAN.md` and `docs/tower/issues.json`, wave by wave, overnight and
unattended.

- Orchestrate with background subagents, one per ticket. Tickets in one wave run in parallel; a wave starts
  only when the wave before it is integrated.
- Run ticket subagents on sonnet, except T07, T10 and T12, which run on opus.
- For each ticket, a separate subagent writes the tests from the acceptance lines in `issues.json` without
  seeing the implementation. The implementer does not edit those tests; if a test looks wrong, record it in
  `docs/tower/REPORT.md` and decide as the orchestrator.
- After each wave run `just check-minimum`, fix what is red, and commit locally. If a commit is blocked by the
  sandbox, leave the work uncommitted, note it in `docs/tower/REPORT.md`, and go on.
- Never push, open a pull request, create or comment on an issue, or merge.
- Never run a flow3 command that changes state (`run`, `resume`, `reply`, `answer`, `merge`) against the live
  `~/.claude/flow3`. Tests use temporary `TOWER_HOME` and `FLOW3_HOME` directories.
- Do not stop to ask anything. Take the sensible default, record it in `docs/tower/REPORT.md`, and keep going.
- Finish with ticket T18: the end-to-end test, `docs/tower/USING.md`, and an honest `docs/tower/REPORT.md`
  listing what was built, what was not, every acceptance line not met, and every deviation from the plan.
