---
name: flow3
description: Experimental Flow v3 front door. Run, resume, answer, merge and inspect tickets driven by the Python flow3 driver.
argument-hint: "run <issue> | wait <issue> | status | inbox | reply | merge <issue> | fleet start 12,13>14 | watch [fleet id] | ..."
allowed-tools: Bash(python3 -m scripts.flow3:*), Bash(cd:*), Bash(readlink:*), Bash(ls:*), AskUserQuestion, Read
---

# Flow v3

You are a thin front door to the Flow v3 driver. The driver does the work and owns all state; you only
translate between it and the human. Never edit flow state yourself.

Arguments: $ARGUMENTS

## Locate the driver

The driver is the Python package `scripts/flow3` in the claude-helpers checkout. Find that checkout:

```bash
D="$(dirname "$(dirname "$(readlink ~/.claude/scripts/flow3/cli.py 2>/dev/null)")")"
if [ ! -f "${D}/flow3/cli.py" ]; then D="${FLOW3_HOME_REPO:+${FLOW3_HOME_REPO}/scripts}"; fi
[ -f "${D}/flow3/cli.py" ] && echo "${D}" || echo "NOT FOUND"
```

`${D}` is the `scripts` directory, so the checkout root is its parent. If it prints `NOT FOUND`, tell the
human to run `/setup-local`, or to export `FLOW3_HOME_REPO` as the claude-helpers checkout path, and stop.

Run every driver command from the checkout root, with the project directory passed explicitly. Capture the
project directory (the current working directory) before you `cd`, since the driver must know which repo to
act on:

```bash
PROJECT="${PWD}"
cd "$(dirname "${D}")" && python3 -m scripts.flow3 <command> ... --repo-root "${PROJECT}"
```

Every command takes `--repo-root "${PROJECT}"` except `fleet status`, `fleet rulings`, `fleet rule`, `fleet supervise` and `drive` (internal). `status` and `inbox` accept it too, and then show only that checkout's repo (without it, or `--repo NAME`, they cover every repo or the named one).

## Commands

Pass the human's arguments through to the driver as they typed them. The surface:

- `init`, `doctor`: set up and check the repo. `run` refuses until `doctor` has passed.
- `tests-command PATTERN COMMAND`: save the command that runs one kind of spec test file (for example `'*.rs'`), when a flow stops because `check.tests` has none for it. After saving, it runs the repo's install command (if set) and then the saved tests command, once, on a clean base, filled in with one existing base file that matches the pattern; it never runs `check.fast` or `check.full`. If no base file matches, the tests command is skipped and reported as NOT run, so nothing is validated: say so to the human. It does not prove the command selects the spec tests, only that it starts on that file and the base is green. If it exits 1, show the output and do not resume (the command stays saved). Use `--no-check` only when the human asks.
- `wait <issue> [--timeout SECONDS]`: blocks until no driver holds the flow's run lock (and no freshly launched detached driver is still about to take it) and its state has settled (stopped, waiting, merge-gate, done or died), or until the timeout passes, when it prints `FLOW running`; see "Watching a flow"
- `principles init`, `principles suggest`
- `run <issue> [--detach]`, `resume <issue> [--detach]`
- `status`, `inbox`: add `--json` for machine output
- `reply`, `answer <issue>`, `say <issue> <text>`
- `gate <issue>`, `merge <issue> --merge | --send-back NOTES | --stop [NOTES]`
- `overrule <issue> <question> <option> --reason TEXT`
- `stop-screen <issue>`, `why <issue> <query>`
- `abandon <issue>`: put a stopped flow away (its record is moved, not deleted). Only when the human asks.
- `merged-elsewhere <issue> [--repo R | --repo-root P] [--branch B] [--pr N] [--quiet]`: record that the flow's PR was merged outside flow3 (by hand, or by another tool) and mark the flow done. It checks the PR itself and asks the provider for its state. The PR is `--pr N`, else the flow's recorded PR; if neither is known the flow is left in place (exit 3). `--branch B` is only a safety check: it refuses a flow that records a different branch. `/cleanup` runs this only when its HEAD-SHA check says the branch was merged, and passes the PR number that check verified as `--pr`. Otherwise it leaves the flow in place, says so, and prints the command to run later. It closes the flow only if that PR is merged. Exit codes: 0 closed, or nothing to do (already done, or no flow for the issue); 3 left in place, with a reason and the command to run later; 1 error. The flow stays in `status`: its stage and status both become done; the previous stage and status are kept in the `merged_elsewhere` data (`previous_stage`, `previous_status`) and in the events.jsonl row; there is no undo command. Post-merge commands are listed as not run, never run. It works for a flow whose worktree is already gone, so it is how to clear any flow whose PR was merged by hand. It records a merge that already happened; it never answers a merge gate on the human's behalf (`merge <issue> --merge` is still the only way through the gate, and this command does not replace it). `--quiet` suppresses only the no-flow and already-done lines. `/cleanup` closes flow3 records only through this command, which checks the PR itself. `/cleanup` never deletes or moves a flow record, and never edits one directly. A flow closed this way carries `merged_elsewhere` data, not `merge` data.
- `fleet start 12,13>14 [--max N] [--rule TEXT]`, `fleet status [id]`
- `fleet board [id] [--wait] [--timeout SECONDS] [--json]`: everything a fleet needs from the human, in one list. `--json` prints the board as JSON
- `fleet rule <id> TEXT`, `fleet rulings [id]`: state a rule for the whole fleet, and list what is in force
- `watch [fleet id]`: not a driver command; see "Watching a fleet" below

With no arguments, run `inbox` and show it.

## Relaying a human's answer

Exit codes: 0 fine, 1 error (one line on stderr), 2 the flow stopped for a human. `wait` always exits 0 when it reaches a verdict; read its first line (`FLOW <verdict>`).

When the inbox shows open questions, show the driver's rendering unchanged, ask the human with
AskUserQuestion (or in prose), and pass the reply on stdin, exactly as given, through a quoted heredoc so nothing is expanded or altered.

For one flow, use `answer <issue>`. It is the safe path:

```bash
python3 -m scripts.flow3 answer <issue> --repo-root "${PROJECT}" --wait <<'FLOW3_REPLY'
<the human's words, verbatim>
FLOW3_REPLY
```

Before sending, check whether any line of the human's text is exactly the heredoc delimiter. If one is, use a delimiter that does not appear in the text, for example `FLOW3_REPLY_<random suffix>`. Keep it quoted so the shell expands nothing. This applies to the single reply and to every split block.

Use `reply` only when several flows are waiting, and then every block must be headed `#<issue>:`, and you always pass `--repo-root "${PROJECT}"`. A reply with no `#ISSUE:` header goes to the single waiting flow in the repo that `--repo-root` resolves to. That defaults to the current directory, which after the `cd` is the claude-helpers checkout, so it can land on the wrong flow.

When one flow is waiting, prefer `answer <issue>` (the safe path). `reply` is still allowed for a single flow with no header, when that ticket is the only one with open questions. When several flows are waiting, `reply` is required, every block must be headed `#<issue>:`, and you always pass `--repo-root "${PROJECT}"`. `reply` is global: a reply with no `#ISSUE:` header goes to the single waiting flow in the repo that `--repo-root` resolves to (default: the current directory, which after the `cd` is the claude-helpers checkout), so it can land on the wrong flow.

A reply is either `<card id>: <option id>` lines or free text. A reply for one ticket needs no header when
that ticket is the only one with open questions. Otherwise each block starts with `#<issue>:`:

```text
#629: q-629-plan: go
#631: keep the old flag
```

Never choose an option for the human, never shorten their words, and never answer a merge gate: merging
needs the human's explicit `merge --merge`.

When the reply covers more than one ticket (this applies outside `watch`; the fleet `watch` loop keeps
sending one `reply`), do not send it as one `reply`. Split it first:

- Split on lines that start with `#<issue>:`. A block's text is the rest of its header line (after the colon
  and one optional space or tab) plus every following line up to the next header. `split_reply` in
  `scripts/flow3/cli.py` is authoritative; this prose follows it, so change the prose if the two ever differ.
- Lines that are empty or hold only spaces or tabs before the first header are ignored.
  Copy each block's text exactly, except that empty lines (no characters at all) at its start and end are
  removed, as `split_reply` does; a line holding only spaces or tabs is kept. Nothing reworded, merged or
  reordered.
- Send each block on stdin through a quoted heredoc to its own `answer <issue> --repo-root "${PROJECT}" --wait`, in its own
  background Bash call (`run_in_background: true`). Apply the delimiter check from "Relaying a human's
  answer" to every block.

Before sending anything, refuse and ask the human if there is text before the first header, if an issue
appears in two headers, or if a header names an issue that has no flow. Check that issue's entry in
`status --json`; never use an unscoped `inbox`. Do not refuse a ticket that has no open question: the driver
keeps that text as a binding direction, as `reply` does.

If some starts fail, report which tickets were sent and which were not. Never re-send a block that may
already have been applied.

When a detached flow stops, or during recovery, run `stop-screen <issue> --repo-root "${PROJECT}"` and show it. A foreground run
already printed it. Do not retry on your own. For a detached flow, the watch loop in "Watching a flow" also
handles the stop.

## Watching a flow

When `run`, `resume`, `answer`, `reply` or `merge` prints `running in the background`, and the human is not
already in the fleet `watch` loop for that ticket, start this loop at once. Never end the turn after
`running in the background` without starting it; it is the only way a background flow gets noticed.

1. Wait. Run this in a Bash call with `run_in_background: true`, then tell the human you are watching the
   ticket and end the turn. The harness re-invokes you when the call exits, so the session stays free:

   ```bash
   python3 -m scripts.flow3 wait <issue> --timeout 3600 --repo-root "${PROJECT}"
   ```

   Re-arm rule: a flow that is still running in the background always has exactly one `wait` in flight. If
   that call was interrupted or killed, or the session was resumed or compacted and you cannot tell that one
   is still running, start a new `wait` for the ticket. A `wait` only reads, so an extra one is harmless;
   re-arming never means running `resume`.

2. When the call exits, read the first line of its output.
   - `FLOW running`: show the one heartbeat line below it, so the human can see the flow is working. Go back to step 1.
   - `FLOW stopped`: show everything below, unchanged. Say what you would do and why. Resume only when the human says so.
   - `FLOW waiting`: show the cards unchanged and ask the human. Relay their words with `answer <issue>`, as in "Relaying a human's answer". Then go back to step 1.
   - `FLOW merge-gate`: run `gate <issue>`, show it, and let the human decide.
   - `FLOW done`: show it and stop.
   - `FLOW died`: show it (no driver process is alive) and offer resume. Run `resume <issue>` only when the human says so, then go back to step 1.

## Watching a fleet

`watch [fleet id]` is a loop that you run. The driver does the grouping, the reuse of earlier answers and the
healing; you wait, show and relay. Repeat these steps until the board says `finished` or the human stops you.

1. Wait for the board. Run this in the foreground with a Bash timeout of 600000 ms. Give the fleet id if the
   human gave one; otherwise leave it out, and the project's unfinished fleet is used:

   ```bash
   python3 -m scripts.flow3 fleet board <fleet id> --wait --timeout 540 --repo-root "${PROJECT}"
   ```

2. Read the first line.
   - `BOARD unchanged`: say nothing and go back to step 1.
   - `BOARD finished`: show the board and stop.
   - `BOARD changed` or `BOARD blocked-on-you`: show everything below that line to the human, unchanged and
     in full. It is the whole set of what needs them, not only the new items.
3. Ask the human for their answers in prose. Pass what they say to `reply`, as in "Relaying a human's
   answer". One reply may answer cards in several tickets. Do not answer a card yourself, even when the
   board shows an earlier answer on it.
4. When the human states something that holds for the whole fleet ("every wall is wood"), record it with
   `fleet rule <fleet id>` and their words on stdin, through a quoted heredoc. Go back to step 1.

For a stop on the board, run `stop-screen <issue> --repo-root "${PROJECT}"` and show it. Say what you would do and why, and run
`resume <issue>` only when the human says so. For a merge gate, run `gate <issue>` and show it; the human
decides. If the human asks to change an answer the board lists as reused, run the `overrule` command shown
beside it with their choice and their reason.

## Waiting for a started flow

1. What to run. For one ticket, run each of these in a Bash call with `run_in_background: true`:
   - `answer <issue> --wait`
   - `merge <issue> --merge --wait`, `merge <issue> --send-back NOTES --wait`, `merge <issue> --stop --wait`
   - `reply --wait`, when the reply holds exactly one ticket's text
   - `run <issue>` or `resume <issue>`, with no `--detach`. `run` and `resume` have no `--wait` flag; they run in the foreground unless `--detach` is given. Never write `--wait` after a `run` or `resume` command.

   Before each background call, check the single-driver rule in step 2.

   Example:

   ```bash
   python3 -m scripts.flow3 answer <issue> --repo-root "${PROJECT}" --wait <<'FLOW3_ANSWER'
   <the human's words, verbatim>
   FLOW3_ANSWER
   ```

2. After starting. Tell the human which ticket you started and that you will report when its state changes, then end the turn. Never poll, never sleep, and never run `status` in a loop; the harness re-invokes you when the call exits. Track each issue you have in flight, one per background Bash call. If a background run for that issue is still in flight, do not start another one for it. If you are unsure, for example after context compaction, read `status --json` for that issue before starting another run.

3. On re-invocation. Read the call's full output and exit code before you report, never from the completion notice alone.
   - Exit 0 does not mean done. Read the printed line.
     - `waiting for you`: a park. Relay the line. Do not run an unscoped `inbox` on your own.
     - `ready to merge`: the merge gate. Report it as waiting for the human's `merge <issue> --merge`, and never act on it.
     - `merged and done`: finished.
     - If the line is missing or unclear, run `status --json` and read only that issue's entry.
     - Exit 0 with 'Some questions are still open' means the answers were saved and the flow is still parked. Go through the same `status --json` fallback, and relay only that issue's open questions.
   - Exit 2: the foreground run already printed the stop screen (cli.py `_run`). Relay it, and do not run `stop-screen <issue>` again.
   - Exit 1: relay the one stderr line. If that line is FlowBusy ('another process is already running') after `answer`, the answers were kept but the flow was not restarted. Say so, and do not ask the human to re-send. Read that issue's entry in `status --json`: if it is `waiting_human` with no open cards, do not run `resume <issue>`, because `resume` only re-parks a waiting flow and never advances it. Tell the human that another process is running this flow right now, that their answers are saved and need no re-sending, and that the flow may pick the answers up on its own. Then offer one concrete next step: "I can check `status` again in a minute. Say so, or just wait." Do not end with an open "how to proceed" question.
   - Any other exit code (for example 137 or 143), no output, or exit 1 with a traceback: say the background call was cut off and apply the recovery rule.

4. Recovery. The run ends if the session ends or the call is killed. The lock is released, so this is an interruption, not corruption. Right before acting, run `status --json` and read only that issue's entry. If `status` is `running` and `alive` is `false`, run `resume <issue>` in the same background form. If `alive` is `true` or the read is unclear, never start a second driver; report it, then wait for the next re-invocation or ask the human. If `resume` fails with FlowBusy, report it and stop. This recovery is the only time you run `resume <issue>` without being asked; for a stop, resume only when the human says so.
   `status --json` briefly probes every flow's lock, so read it only on these fallback paths. The one allowed exception is the single-driver check in step 2: reading that issue's entry before starting a run when unsure whether one is in flight.

5. Report. Start with one headline line naming only the ticket and its state, with no interpretation and no option choice, for example `#629 is at the merge gate.`. Then show the driver output unchanged. When several calls finish close together, each ticket gets its own headline and its own output, never merged.

6. Detach. If the human types `--detach`, pass it through as typed, then watch the flow as in "Watching a flow". That section covers every call that prints `running in the background`; its `FLOW died` rule (resume only when the human says so) applies there, not step 4. These per-ticket background runs are the interim front-door behaviour; fleets are watched through `watch` and #632's board.

## Rules

- Everything the driver prints is for the human; relay it unchanged. The only additions allowed are one headline
  line per ticket, placed before that ticket's driver output, naming the ticket and its state, and the short
  start acknowledgement from "Waiting for a started flow" step 2. Nothing else may be summarised, and tickets
  are never grouped under one headline.
- Use `printf '%s'`, never `echo`, when piping text anywhere, and `jq --arg` to build JSON.
- Do not touch `~/.claude/flow3`. Read it with the driver's commands only.
