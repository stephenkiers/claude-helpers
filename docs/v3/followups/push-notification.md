Issue: https://github.com/stephenkiers/claude-helpers/issues/649
Parent ticket: #638 (flow3 front door doesn't watch a detached flow)

# flow3: push a notification when a detached flow stops or needs the human

## Problem

A detached flow runs its driver as a background process. Today, the only way the human learns that the flow
has stopped, is waiting on a question, reached the merge gate, or died is by asking the front door
(`python3 -m scripts.flow3 wait ISSUE`, or the `/flow3` skill's watch loop) while a Claude Code session is
alive and watching. When the session is not alive (closed terminal, session ended, machine asleep), nothing
reaches the human. A flow can sit in `waiting_human` for hours without anyone knowing. #638 fixed the
in-session case; this ticket covers the out-of-session case.

## Research: how an external process can ping back into a running Claude Code session

Verification status: this research was written without a live Claude Code session or web access in the
authoring run. Items marked **unverified** were recalled from memory of the Claude Code documentation and
must be checked against the current docs before the design is final. Items with a repo file source were
read from this repository.

| Option | How it works | Needs the session alive? | Tool permission in `commands/flow3.md` allowed-tools | Failure modes | Source |
|---|---|---|---|---|---|
| Bash `run_in_background` with completion notice | The session starts a Bash command with `run_in_background: true`; when the command exits, Claude Code injects a completion notice into the conversation on the next turn. Used by this repo's fleet runner. | Yes. The session must still be running for the notice to be delivered, and the notice arrives only when the session next takes a turn. | `Bash` (already needed by the front door). | Notice only fires on process exit, so it cannot signal "stopped" while the driver is still alive. Lost if the session ends. Waiting in the background holds a shell. | `commands/expert-fleet.md:45`, `commands/expert-fleet.md:174` (repo). Notice semantics: **unverified** against current docs. |
| Monitor / file-watch tool | A tool (if present in the installed Claude Code) that streams output or file changes into the session as they happen. | Yes. | **Unverified**: whether a Monitor tool exists in the installed version and what its permission name is. | Availability depends on the Claude Code version. Unknown behaviour when the session is idle. | **Unverified**. No repo file uses it. |
| Scheduled wake-up (`ScheduleWakeup`) | The session schedules itself to resume after a delay; on wake it can poll state. | Yes, the session must be open. It only re-enters the session, it does not push. | `ScheduleWakeup` is already granted to `agents/flow-plan.md:5`. CLAUDE.md:448 and `commands/expert-plan.md:620` say it must never be used to wait for children. | Used as a poll only; a 1800 s fallback heartbeat already exists in `commands/expert-flow.md:58`. Cannot wake an idle, closed session. | `commands/expert-flow.md:58`, `CLAUDE.md:448` (repo). |
| Stop hook | A `Stop` hook runs when Claude Code finishes a turn; it can inject context or block. This is the event that fires when a session goes quiet, not when a flow stops. | Yes, it runs only inside a session that is ending a turn. | Hooks are configured in `settings.json` or in agent frontmatter (`agents/flow-implement.md:6`), not in `allowed-tools`. | A Stop hook from the driver's own session cannot be reached by a detached driver. Blocking or slow hooks stall the session. | Hook frontmatter shape: `agents/flow-implement.md:6`, `agents/expert-reviewer.md:114` (repo). Stop semantics: **unverified**. |
| Notification hook | A `Notification` hook runs when Claude Code emits a notification (for example, when it needs the human). It does not accept outside input. | Yes. | Hook config only. | Fires for Claude's own prompts, not for flow state. Does not help a closed session. | **Unverified**. Not used in this repo. |
| OS notification (macOS `osascript`) | The driver (or a watcher) calls `osascript -e 'display notification ...'` to show a banner on the Mac. | No. Works with the session closed, as long as the machine is awake and logged in. | None. It is a shell call from the driver or a watcher, not a Claude tool. | Mac only. Fails silently if the user has notifications off or the session is headless. Text must reach osascript as argv, never as AppleScript source (requirement 7). No delivery to a phone. Needs the driver or watcher to run, so a dead driver needs a separate watcher. | **Unverified** for macOS behaviour on this machine. Platform is darwin (see environment). |
| Reading `watch.json` from a watcher | Not a session ping. A small watcher process polls `watch.json` (from #638 unit U1) and fires one of the options above. | No, for the watcher; the ping goes through whichever channel it fires. | None for the watcher. | Stale entries if the watcher is not running. Must treat a missing or corrupt file as no information. | `scripts/flow3/watch.py:107` (touch), `scripts/flow3/watch.py:144` (read_entry), `scripts/flow3/watch.py:199` (verdict) (repo). |

Conclusion from the table: the only channel that reaches a closed session is an OS notification (or other
push channel). Every in-session option needs the session open, so they can only serve the "session is still
alive but idle" case. A fully out-of-session ping needs a channel outside Claude Code.

## Proposal

Use `watch.json` (from #638 AC5, written by `touch` in `scripts/flow3/watch.py`) as the trigger source.

- A watcher or driver hook reads the entry for `<repo>/<flow name>` and fires when the verdict for that
  flow changes to one of: `stopped`, `waiting` (state `waiting_human`), `merge-gate`, or `died` (dead
  driver: no live `.run.lock` holder, status not terminal).
- The ping goes to the session that started the ticket, using the best channel available: an in-session
  channel if the session is alive, and an OS notification otherwise.
- The watcher re-reads `watch.json` on a short poll (the existing `WAIT_POLL_SECS` of 5 s is a reasonable
  default) and records the last fired `ts` so one state change pings once.

## Requirements

1. **Optional, configured per repo.** Off by default. Enabled by a repo-level setting; no ping fires for a
   repo that has not opted in.
2. **Bounded by a short timeout.** Any outbound call (osascript, a notifier, a session ping) has a hard
   timeout (proposed: 5 s). A hung channel is killed, not waited on.
3. **Never blocking or failing the driver's exit or stop path.** Every notification call is wrapped so that
   an exception, a non-zero exit, or a timeout is logged and swallowed. The driver's exit code and its
   state writes do not depend on it. This matches the `touch` rule that a watch-file failure never reaches
   the flow.
4. **Fired only where the stop or waiting_human state is written**, not from a `finally` block. A `finally`
   also runs on crashes and on paths where the state is not final, which would produce spurious pings.
   The trigger point is the code that writes `stopped` or `waiting_human` to the flow state.
5. **No new `allowed-tools` for the front door** unless the chosen channel needs one. If it does, that is an
   amendment to `commands/flow3.md`, decided in the open questions below.
6. **Idempotent per state change.** One ping per transition, keyed by the watch entry's `ts`.
7. **No AppleScript injection.** Notification text (flow name, issue title, card text) must never be put into
   AppleScript source. Pass it as argv, for example:
   `osascript -e 'on run argv' -e 'display notification (item 1 of argv) with title (item 2 of argv)' -e 'end run' -- TEXT TITLE`,
   run via `subprocess` with a list and no shell. Strip control characters and cap each field at 200 characters
   before sending. Issue titles and card text come from GitHub and are attacker-influenced.

## Open questions

1. **Channel choice.** Which channel should be the primary? Options: (a) OS notification only (works with
   the session closed; Mac only); (b) in-session ping via Bash background notice (session must be open);
   (c) a remote push service (needs a credential and an outbound call, so it needs a separate review for
   secrets handling). Recommendation: (a) first, since it covers the closed-session case that this ticket
   is about, and add (b) later for the open-session case.
2. **Decision record.** Does flow3 need its own ADR or a `docs/v3` design note covering the `watch.json`
   side effect (`scripts/flow3/state.py` calls watch.touch on every event, and watch.touch writes watch.json, shared across repos) and the
   notification side effect? No accepted ADR covers this today, and `docs/adr/0026-expert-flow-v2-driver.md`
   is not the right document to amend. Track the answer on #649. Decide before the implementation unit starts.
3. **Dead-driver detection source.** `died` means no live lock holder and a status other than `stopped`,
   `merge_gate` or `done`, or `waiting_human` with no open card. Is that enough, or does the watcher also need
   a heartbeat timestamp older than N seconds to avoid a false alarm during a slow step?
4. **Where the watcher runs.** A long-lived process per user, a `launchd` agent, or a check run by the
   front door when it is invoked? The front door option only works while someone runs it.

## Link back

This follow-up belongs to #638. The in-session watch loop, `wait` subcommand, and `watch.json` file that
this proposal reuses were delivered by #638 units U1 to U5. The research above is unit U6 of that ticket.
