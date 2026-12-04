# Tower proof of concept: build report

Written during the unattended overnight build. Newest entries at the bottom.

## Defaults taken (no questions asked)

- Tickets in a wave with internal dependencies (wave 2: T06/T08/T09/T13 before T07/T10) are run as sub-waves 2a and 2b. Each sub-wave is checked and committed.
- Subagents write files only and run their own tests; the orchestrator runs `just check-minimum` and commits after each wave.
