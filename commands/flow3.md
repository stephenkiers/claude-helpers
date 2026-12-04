---
name: flow3
description: Experimental Flow v3 front door. Run, resume, answer, merge and inspect tickets driven by the Python flow3 driver.
argument-hint: "run <issue> | status | inbox | reply | merge <issue> | fleet start 12,13>14 | watch [fleet id] | ..."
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

The commands that take `--repo-root` are `init`, `doctor`, `tests-command`, `run`, `principles init`, `fleet start` and `fleet board`.

## Commands

Pass the human's arguments through to the driver as they typed them. The surface:

- `init`, `doctor`: set up and check the repo. `run` refuses until `doctor` has passed.
- `tests-command PATTERN COMMAND`: save the command that runs one kind of spec test file (for example `'*.rs'`), when a flow stops because `check.tests` has none for it.
- `principles init`, `principles suggest`
- `run <issue> [--detach]`, `resume <issue> [--detach]`
- `status`, `inbox`: add `--json` for machine output
- `reply`, `answer <issue>`, `say <issue> <text>`
- `gate <issue>`, `merge <issue> --merge | --send-back NOTES | --stop [NOTES]`
- `overrule <issue> <question> <option> --reason TEXT`
- `stop-screen <issue>`, `why <issue> <query>`
- `abandon <issue>`: put a stopped flow away (its record is moved, not deleted). Only when the human asks.
- `fleet start 12,13>14 [--max N] [--rule TEXT]`, `fleet status [id]`
- `fleet board [id] [--wait] [--timeout SECONDS] [--json]`: everything a fleet needs from the human, in one list. `--json` prints the board as JSON
- `fleet rule <id> TEXT`, `fleet rulings [id]`: state a rule for the whole fleet, and list what is in force
- `watch [fleet id]`: not a driver command; see "Watching a fleet" below

With no arguments, run `inbox` and show it.

## Relaying a human's answer

Exit codes: 0 fine, 1 error (one line on stderr), 2 the flow stopped for a human.

When the inbox shows open questions, show the driver's rendering unchanged, ask the human with
AskUserQuestion (or in prose), and pass the reply to `reply` on stdin, exactly as given, through a quoted
heredoc so nothing is expanded or altered:

```bash
python3 -m scripts.flow3 reply <<'FLOW3_REPLY'
<the human's words, verbatim>
FLOW3_REPLY
```

A reply is either `<card id>: <option id>` lines or free text. Never choose an option for the human, never
shorten their words, and never answer a merge gate: merging needs the human's explicit `merge --merge`.

When a flow stops (exit 2), run `stop-screen <issue>` and show it. Do not retry on your own.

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

For a stop on the board, run `stop-screen <issue>` and show it. Say what you would do and why, and run
`resume <issue>` only when the human says so. For a merge gate, run `gate <issue>` and show it; the human
decides. If the human asks to change an answer the board lists as reused, run the `overrule` command shown
beside it with their choice and their reason.

## Rules

- Everything the driver prints is for the human; relay it, do not summarise it away.
- Use `printf '%s'`, never `echo`, when piping text anywhere, and `jq --arg` to build JSON.
- Do not touch `~/.claude/flow3`. Read it with the driver's commands only.
