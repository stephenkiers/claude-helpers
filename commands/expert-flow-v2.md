---
description: "Experimental, not for real tickets: v2 /expert-flow stub that runs one ticket through the Python driver (scripts/flow_driver, ADR-0026) from worktree to ship. Merge is a human gate; --auto-merge is refused."
allowed-tools: Bash(python3 "$HOME/.claude/scripts/flow_driver/__main__.py":*), Bash(python3 "$HOME/.claude/scripts/fleet.py" wait:*), Read, Task, SendMessage
---

experimental, not for real tickets

# Expert Flow v2 (one ticket, worktree through ship)

This stub drives one ticket through the v2 driver at `scripts/flow_driver/`. The steps run in order: worktree, plan,
track, implement, review, fix, verify, ship, then the merge gate. The merge gate always asks the human, healed or not,
and `start` refuses `--auto-merge`. Flows live under
`~/.claude/flows-v2/<repo>/`. v2 never continues a v1 flow and never edits v1 files.

The stub is a dumb executor. The driver decides. The stub runs the command the driver names, reads the directive file it
points to, and obeys it. It never guesses a verb or a path, and it never writes a receipt.

## Rules

- **Run one `driver next` at a time**, never two in parallel. A `locked` refusal means another call holds the flow lock.
  Print the refusal and STOP. Do not retry.
- Only the driver creates or changes `state.json`, `answers/` and `fleet-ask.json`. The stub does not touch them, and
  the stub does not run any command that would.
- A driver call that yields a directive must print a `NEXT: <VERB> <absolute directive file>` line, and exit 0.
  Accept it only when the line matches that form, the directive file is readable, and the verb is one of
  SPAWN, MERGE, RESUME, WAIT, ASK, PARK, STOP or DONE. Anything else is STOP.
- The one exception is an assess SPAWN. Its `next` stdout carries a second line, `REPLY-DELIMITER: <hex>`, directly
  after the `NEXT: SPAWN <file>` line. That line is minted fresh for each `next` emission and is never written to
  disk. Accept it only when it matches that form. Any other second line is STOP.
- Every command below begins with `python3 "$HOME/.claude/scripts/flow_driver/__main__.py"`, the prefix the Bash grant
  matches. Run them verbatim, with the flow dir from the invocation.

## Driver subcommands

| Subcommand | Use |
|---|---|
| `init --flow <dir> --worktree <abs path> [--repo OWNER/NAME]` | Create a new v2 flow. Prints `INIT flow=... run_id=...`. `--repo` is needed when the repo name has an underscore. |
| `start --flow <dir> [--gates] [--audit] [--no-assess]` | The first `next` of an initialized flow. `--gates` turns on the step gates (an ASK after plan, implement, review, fix and verify). `--audit` (opt-in, off by default) runs a fidelity audit after each landed plan, implement, review or fix receipt: the driver emits a SPAWN for the auditor (prompt `audit-<step>`, verdict file `steps/audit-<step>-a<attempt>.md`), WAITs until the verdict line lands, advances on `pass`, and stops `audit-rejected` on `reject: <reason>` (recover with `retry`; for an allowlisted reason such as a reduced run the human may `recover --choice accept --note <why>`, which records the audit as passed. Never choose accept yourself). A malformed verdict halts `audit-error`. `assess` is on by default; `--no-assess` skips it. The stage runs between a landed verify and ship: SPAWN for the assessor (a foreground Task whose SPAWN carries `reply.command` only; there is no `reply.delimiter` field in the directive, and the delimiter is the `REPLY-DELIMITER:` line printed on `next` stdout. Pass the assessor reply on stdin to `reply.command` through a quoted heredoc, `<reply.command> <<'<that delimiter>'`, with the assessor reply verbatim and then the delimiter alone on its own line; never write the reply to a file; then run `next --after spawn-launched`; a launch error takes the `spawn-failed` path) (records file `steps/07-assess-records.txt`), WAIT, then one ASK batch answered per item with `answer --flow <dir> --item <id> --text <option> [--note <why>]` (Drop needs a note); bad records halt `assess-error`. Also sweeps expired flows of this repo (see Retention). |
| `next --flow <dir> [--after <label>] [--nonce <hex>]` | One loop step. With no `--after` it is a re-entry, which is how a later session resumes a parked flow. `--nonce` (8 lowercase hex characters) is accepted only with `--after notification` or `--after spawn-failed` and names the spawn the event belongs to; a `spawn-failed` nonce that is not the live spawn is refused. |
| `answer --flow <dir> --text <answer> [--note <text>] [--item <id>]` | Record the human's answer for a parked attempt. Prints to stderr. One answer per attempt. `--note` only for an option that takes a note (Redo, Drop). `--item` answers one item of a parked assess batch. |
| `recover --flow <dir> --choice retry\|take-over\|keep-previous\|resume` | Answer a stopped step. `retry` works only after a FAILED receipt or an audit rejection and at most twice per step. `resume` re-asks a step gate the human paused or a merge they held, and re-spawns a step (or assessor) whose launch failed (a `spawn-failed` STOP). `keep-previous` is refused: no redo lineage is built. |
| `assess-reply --flow <dir> --nonce <nonce>` | Record the assessor reply on stdin for the live assess spawn. Only the SPAWN's `reply.command` calls it, with the heredoc delimiter taken from the `REPLY-DELIMITER:` line that `next` printed. A refused nonce writes nothing, and a second reply for the same spawn does not overwrite the recorded one. |
| `clear-live --flow <dir> --reason <text>` | Clear a live `spawned` or `resumed` record, logged with its nonce. Only for a `wait-timeout`, `resume-failed`, `subagent-gone-no-receipt` or `notification-unattributed` STOP. Three of these reopen the step, archiving any incomplete receipt first, so the next `next` re-spawns it with a fresh nonce and spends no Retry: `wait-timeout`, `subagent-gone-no-receipt` and `notification-unattributed`. A timed-out audit or assessor is cleared the same way and re-spawns on the next `next`. `resume-failed` only clears: clear-live does not reopen a `resume-failed` STOP, so it is not a way to re-spawn a failed RESUME. Clearing is a human action. **Warning:** `clear-live` is only safe for an agent known to be gone. Clearing a record whose agent is alive re-spawns and recreates the concurrent-writer hazard (two step agents in one worktree). |
| `abandon --flow <dir>` | Mark the flow abandoned. Refused while an attempt is `spawned` or `resumed`, and the refusal names `clear-live`. Deletes nothing. |
| `retro --flow <dir>` | Not built for v2: it exits 3 (`not-yet-built`). Refused for v1 flows. |
| `status --json --flow <dir>` | Read-only JSON of the flow. |
| `list [--repo OWNER/NAME]` | Read-only. One row per flow: `owner<TAB>path<TAB>step<TAB>status`. v1 rows show `v1`. |

Exit codes: 0 is success. 1 is a refusal, with the reason on stderr. 2 is a usage error, such as a flow path outside
both roots. 3 is not-yet-built. Any non-zero exit is STOP: print stderr and end.

Invocation flags map to subcommands like this. `--list` is `list`. `--abandon` is `abandon --flow`. `--retro` is
`retro --flow`. `--recover <choice>` is `recover --flow --choice`. `--flow <dir>` with no other verb is a re-entry,
`next --flow <dir>`. `--auto-merge` is passed to `start`, which prints `STOP auto-merge-refused: ...`, exits 1, and
creates no state. Print that and end. Any other flag is STOP.

## Start

A new ticket runs `init` with the flow dir and the absolute worktree path from the invocation, then `start`:

    python3 "$HOME/.claude/scripts/flow_driver/__main__.py" init --flow <dir> --worktree <abs worktree>
    python3 "$HOME/.claude/scripts/flow_driver/__main__.py" start --flow <dir>

Accept the `NEXT:` line from `start`, read its directive file, and take the action for its verb below.

## Verbs

After each event, run the directive's `next_command`, with ` --after <label>` appended. Each action names its label.

- **SPAWN**: launch `Task` in the background with `subagent_type` set to the directive's `agent_type` and the prompt
  "Read and follow <prompt_file>". Keep the agent id this session gets for this step and attempt, together with the
  directive's `nonce`. Then run `next --after spawn-launched`. If the `Task` launch errors and gives no agent id (for
  example `Agent type '<agent>' not found`), run `next --after spawn-failed --nonce <nonce>`, print the launch error and
  the driver's STOP message, and end the turn.
- **MERGE**: launch `Task` exactly as for SPAWN (`subagent_type` from the directive's `agent_type`, the prompt from its
  prompt file), and keep the directive's `nonce` with the agent id the same way. Never run MERGE without a directive
  file the driver printed. A launch error with no agent id is handled as in SPAWN: `next --after spawn-failed --nonce
  <nonce>`, print the error and the driver's message, end the turn.
- **RESUME**: `SendMessage` to the agent this session spawned for this step and attempt, saying the answer is at the
  directive's `answer_file`. On success run `next --after resume-sent`, which yields WAIT. If this session does not hold
  that agent id, do not guess: run `next --after resume-failed`, then print `RESUME FAILED: no agent id in this session`
  and end.
- **WAIT, end-turn**: end the turn. The completion notification wakes the stub, which runs
  `next --after notification --nonce <nonce>`. The nonce is the one recorded with the agent whose notification arrived.
  If the session cannot tell which agent's notification it is, omit `--nonce`: the driver fails closed to STOP
  `notification-unattributed`. A nonce this flow never issued fails the same way. A nonce that matches a previously
  issued nonce of this flow (a stale duplicate from an earlier attempt) is logged as `notification-foreign` and ignored,
  which is WAIT. Never guess a nonce.
- **WAIT, foreground**: run `python3 "$HOME/.claude/scripts/fleet.py" wait <receipt_file>`. When the directive's
  `require_change` is true, run `python3 "$HOME/.claude/scripts/fleet.py" wait --require-change <receipt_file>`
  instead, and `settled` then means the receipt changed from its bytes at wait start and now holds a Decision line or the
  `<!-- awaiting-answers:` marker. It prints `settled` when the receipt holds a Decision line or the `<!-- awaiting-answers:`
  marker, and `timeout` otherwise. Run `next --after wait-settled` on `settled` and `next --after wait-timeout` on `timeout`. A timeout never means success;
  the driver decides from disk. `fleet.py wait --require-change` snapshots the receipt bytes when the call starts, so a receipt that completes in the gap between the driver printing WAIT and the wait call starting costs a full timeout (accepted latency).
- **ASK**: print the question file contents, the `answer_file` path and the `answer_command`, then end the turn. On the
  human's next message, run `answer_command` with the human's text in place of `<your answer>`, then run
  `next --after human-continue`.
- **PARK**: print the same three things and end the session. A later session re-enters with `next --flow <dir>`.
- **STOP**: print the reason from the directive file and end. See Recovery for `step-failed`.
- **DONE**: print a line that names the flow dir, and end.

## Recovery

A FAILED step receipt is STOP `step-failed` and nothing more. The driver never retries it on its own. The human chooses:

- `recover --flow <dir> --choice retry`, then `next --flow <dir>` (a new attempt, at most two retries per step), or
- `recover --flow <dir> --choice take-over`, which leaves the step to the human.

A `spawn-failed` STOP means the step agent (or the assessor) never launched: no attempt is recorded as failed and the
live record is cleared. Restart the session (or run `/setup-local`), then `recover --flow <dir> --choice resume`, then
`next --flow <dir>`, which re-spawns the same step with the same agent. A `run-dir-unresolved` STOP means the merge's run
directory could not be resolved; print the reason and end, as for any other STOP.

Stop and print the directive's reason for any other STOP, including `ship-head-differs`,
`ship-pr-closed`, `expected-head-mismatch`, `north-star-preflight`, `hook-preflight`, `uncarried-direction`,
`ledger-error`, `gh-error`, `retry-cap`, `malformed-cap`, `wait-timeout`, `subagent-gone-no-receipt`,
`notification-unattributed`, `spawn-failed` and `run-dir-unresolved`. Do not work around any of them.

## Receipt and markers

The step prompt the driver writes tells the step to write its receipt and marker, then end its turn. The driver reads
the receipt on the next call. The stub only waits, through the driver. It never writes a receipt.

## Retention

`start` removes finished flows of this repo (status `done` or `abandoned`) whose `updated` stamp is more than 30 days
old, and their whole flow directories. It never touches a running flow, the flow it was asked to start, or any v1 flow.
`list` and `status` never delete anything.

## Known gaps

- The Ask block in `prompts/flow-reference.md` resolves `FLOW_DIR` empty under `flows-v2`. The stub does not use it.
  ASK and PARK instead point at driver-written question and answer paths. Do not follow any Ask block from that file.
- Not wired into the loop: `resume --redo <step>` (exits 3 as not-yet-built), `recover --choice keep-previous`
  (refused), the base-stale auto-rebase, the flow-healer heal, and the Unknown-skill auto-retry.
  Their decisions exist only as table entries in `scripts/flow_driver/recovery.py` that the loop never reads.
  Retry and take-over are wired through `recover`, and redo is wired only through a step gate (`start --gates`).
  A failed step stops; see Recovery.
- **parked-awaiting-answer, resumed:** an incomplete receipt is held and never re-run (ADR-0026 Decision 8: never malformed, fingerprint not stored; #549). While the receipt stays incomplete, it is held and exited only by a WAIT timeout (foreground: STOP wait-timeout, then the human's clear-live) or clear-live (end-turn, no time bound). A receipt that becomes well-formed is classified normally (Landed or Stale). A LIVE resumed agent that writes a second `<!-- awaiting-answers:` marker (a step that asks several questions across a resume, such as plan briefs, review rulings or fix per-item asks) also gets WAIT, not a new ASK; in end-turn mode there is no timer, so it stalls until the human runs `clear-live`, and in foreground mode it burns the 540s default timeout and then STOPs with `wait-timeout`. This is accepted behavior (plan ruling Q1 = A: multi-ask receipts are held, not re-run), pinned by the test `test_549_08_multi_marker_placeholder_is_held`; #556 tracks changing it. The unbounded hold in end-turn mode is tracked in #533.
- Fleet behaviour is a later layer (ADR-0026). `--auto-merge` is not supported, by design.
