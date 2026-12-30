# Tower: one place to run and answer every flow (proof of concept)

Status: proof of concept, built on the `tower-poc` branch, not validated on real tickets. `/setup-local`
(`install.sh`) links every file under `scripts/`, so `scripts/tower/` is linked into `~/.claude/scripts/tower/`
like everything else there; nothing else (no command, hook or ADR) is wired up. The ticket list is `issues.json`
beside this file; this page is the design they share.

## The problem

The human is the limit. With many flows in flight across several repos, almost all of them are waiting for an
answer, a merge decision or a look at a stop. Today those items are spread over a global inbox
and many open Claude sessions, with no priority, no timers and no single view.

## The goal

1. Tickets are planned and created elsewhere. Once started, they are run by a per-repo **orchestrator**, a
   plain Python process. There is no fleet to start: you add tickets, with dependencies, a priority and an
   the orchestrator runs them, with a board filter and precedent tracking.
2. One local **web app** shows every repo's flows: what needs you first, a board of every ticket by stage with
   timers, and the precedents in force. Repos can be shown, hidden or paused.
3. The app never talks to a model. It calls a local **API**, the API writes a **command** to the repo's queue,
   and the orchestrator carries it out through the flow3 CLI. A free-text answer is interpreted by the
   driver's own headless model call, as it is today.
4. Every change of state is recorded with its time, so the app can show how long a ticket has been where it
   is and what has gone stale.
5. Past decisions in the same repo are shown on each card as precedent, most recent first. Repos never share
   state or precedent.

## Parts

```
browser ──HTTP──> API server ──writes──> <repo>/commands/*.json
   ^                  │                          │ consumed by
   └── snapshot <─────┘                  per-repo orchestrator ──CLI──> flow3 (run, resume, reply, merge)
                      reads                      │ writes
                 flow3 state (read-only, except tickets.json    <repo>/events.jsonl, receipts/, $FLOW3_HOME/<repo>/tickets.json (via scripts.flow3.tickets),
                 and _shutdown.json)                            $FLOW3_HOME/_shutdown.json (own repo's entries, via scripts.flow3.shutdown)
```

| Part | Module | Job |
|---|---|---|
| Paths and files | `scripts/tower/paths.py`, `store.py` | Per-repo directories, atomic writes, locks |
| Reader | `scripts/tower/reader.py` | Read flow3 state for one repo, read-only |
| Timeline | `scripts/tower/timeline.py` | Append a row when a flow changes stage or status; time in state; stale |
| Tickets | `scripts/flow3/tickets.py` (re-exported by `scripts/tower/tickets.py`) | The per-repo ticket registry flow3 owns: priority, dependencies, state, source |
| Commands | `scripts/tower/commands.py` | The queue the API writes and the orchestrator consumes |
| Orchestrator | `scripts/tower/orchestrator.py` | One per repo: consume commands, admit and launch tickets, record the timeline |
| Flow3 gateway | `scripts/tower/flow3cli.py` | The only place that runs a flow3 command |
| Precedents | `scripts/tower/precedents.py` | A repo's decisions, retire overlay, similar-decision lookup (no model) |
| Queue view | `scripts/tower/needs.py` | Order what needs the human; group by ticket; top N |
| Disk | `scripts/tower/disk.py` | Worktree sizes beside ticket state; report only |
| API | `scripts/tower/server.py` | Loopback HTTP, token, snapshot and command endpoints, static files |
| App | `tower-web/` | TypeScript, React, Vite, TanStack Query and Router, Tailwind; built to `tower-web/dist`, which the API server serves |
| CLI | `scripts/tower/cli.py`, `__main__.py` | `python3 -m scripts.tower up | add | status | token` |

The Python side uses the standard library only, because flow3 is Python and the orchestrator calls straight into it.
The web app is the one part with node packages. It lives in `tower-web/`, outside `scripts/`, because `install.sh` links
every file under `scripts/` into `~/.claude`.

## State

`$TOWER_HOME` (default `~/.claude/tower`):

```
view.json                       each repo's colour, and, only while there is no views.json, which repos the macOS alert and flow3 inbox cover (a browser window's view is in its address, not here); repos[repo] has shown (bool) and color (palette name, #rrggbb or null; hex is stored in lowercase); written only by the API's view command handler; POST /api/view body: shown? (boolean) and/or color? (palette name, #rrggbb or null), at least one required, anything else is 400; invalid stored colours are dropped from the snapshot; a missing file starts empty; a file that cannot be read or is not valid makes a save answer 409 (`Not saved: view.json cannot be read or is not valid. ...`), is never overwritten, and the snapshot shows it as an empty view
views.json                      the saved quick filters: version, and per filter id, name, repos (null is every repo), board and needs; Default always exists, and the macOS alert and flow3 inbox cover its repos; written only by POST /api/views (create, update, rename, delete); an unreadable or newer file is never written; holds repo names, so not for a public repo
views-history/                  the newest 20 earlier versions of views.json, one per save
views.v<N>.bak.json             views.json before its first save by a Tower with a later version; never overwritten
token                           the API token, mode 0600
<repo>/tickets.json.migrated    the pre-#675 registry, renamed after its one-time import
<repo>/events.jsonl             append-only timeline
<repo>/commands/<ts>-<id>.json  written by the API (temp file, then rename); consumed by the orchestrator
<repo>/commands-done/           consumed commands with their result
<repo>/receipts/<id>.json       what a reply did, card by card
<repo>/precedents-retired.json  ids of decisions the human retired from suggestion; a file that cannot be read or is not valid is never overwritten, and retiring or restoring a decision fails until it is repaired
<repo>/control.json             paused or not; the orchestrator writes it, and so does POST /api/repo, which writes repo_root while the orchestrator is stopped; a file that cannot be read or is not valid is never overwritten, and it holds launches and the repo's automatic resumes and sends-on of answered or steps-completed flows until it is repaired (running flows carry on; the snapshot shows the reason as that orchestrator's last_error, and `tower up` prints `not started: <repo>: ...` for it)
card-feedback.jsonl             "This card isn't helping" notes (#1395); appended by the API, under a flock
```

`$FLOW3_HOME/<repo>/tickets.json` (default `~/.claude/flow3/<repo>/tickets.json`):

```
tickets.json                    written by flow3 (FlowDir.create) and by Tower only through scripts.flow3.tickets
tickets.lock                    write lock for the registry
```

Flow3's own state under `$FLOW3_HOME` is never written by Tower, with two exceptions: the ticket registry, which Tower writes only through `scripts.flow3.tickets` ([ADR-0027](../adr/0027-shared-ticket-registry.md)), and its own repo's entries in the shutdown record `_shutdown.json`, which Tower updates only through `scripts.flow3.shutdown` ([ADR-0030](../adr/0030-flow3-shutdown.md)). Everything else there changes only through flow3 commands.

## Ticket registry structure

Rows in `$FLOW3_HOME/<repo>/tickets.json` carry a `source` field (`tower`, `flow3` or `backfill`; a missing value means `tower`). The grace check, backoff, requeue, `unseen` count and `next_to_launch` apply to Tower-sourced rows only. The `state` field is authoritative only for `tower` queue handling; every other reader takes status from the flow dir. The `requires` field (named `depends_on` before #783; old rows load as `requires`) holds a ticket back until each listed issue's flow is done or the issue is closed; `related` is a hint that never affects order (see USING.md, "Requires and related"). At a live (`--live`) orchestrator start, a one-time backfill imports the pre-#675 `$TOWER_HOME/<repo>/tickets.json` and auto-discovers any flow directories not yet recorded; a dry-run start skips it. A legacy row that collides with a flow3 or backfill row is merged (Tower's priority and `requires` are copied and the row becomes a Tower row, keeping its state); a malformed legacy row is skipped and reported by its position; an unreadable flow directory is reported and the rest are still backfilled. The legacy file is renamed to the first free `tickets.json.migrated[.N]` name, and is left alone when it is the live registry itself.

Tower `add` on a row flow3 started is decided by the flow directory: a live flow is adopted, a done flow is refused, and no flow directory (an abandoned start) means the row is replaced by a fresh Tower queued row. Rows are never pruned; once a repo passes about 1,000 rows, old done and removed rows should be compacted.

If flow3 could not write a registry row when a flow was created (the registry lock was busy or the write failed; flow creation only warns), the flow is missing from the registry until the running orchestrator's periodic backfill records it, within about one minute (every 12 ticks at a 5 s poll, live mode only). Until then the flow gets priority 30 and does not appear in registry-based views. Its status still comes from its flow directory `state.json`.

## Rules that hold everywhere

- **Repos are sandboxed.** An orchestrator touches one repo's directory. Nothing reads another repo's
  decisions. The app shows all repos, but each request names its repo.
- **One writer per file under `$TOWER_HOME`.** The API writes commands and `card-feedback.jsonl`. The
  orchestrator writes everything else. Two files under `$FLOW3_HOME` are shared, and Tower and flow3 both write them, always under a flock:
  the ticket registry, through `scripts.flow3.tickets`, and the shutdown record, through
  `scripts.flow3.shutdown`. The shutdown record covers every repo; an orchestrator changes only its own
  repo's entries.
- **No model in Tower.** Similar-decision lookup is by kind, themes and recency, not a model call.
- **Nothing merges without a human click.** A merge is a command the human sent; the orchestrator never
  creates one.
- **Priority jumps the waiting line; it never kills running work.**
- **The server binds to 127.0.0.1**, checks the `Host` and `Origin` headers, and requires the token on every
  request that is not the page itself.

## Priority

A ticket's priority is a whole number 0-100, default 30; higher goes first (#1129). The words `urgent`,
`high`, `normal` and `low` are accepted as input for 100, 65, 30 and 10; only numbers are stored. Inside
flow3 the number is turned into a band where `FLOW3_PRIORITY` is read (100 urgent, 65-99 high, 30-64
normal, 0-29 low). A change applies at the next step Tower starts. It decides, in order: which queued ticket the
orchestrator launches next, which parked ticket it resumes next, the server order of `needs.entries` (which
the needs-you view adopts on first load and on Re-sort; between those, new arrivals, priority-100 ones included, are
appended to the sticky order), who gets the next free model slot inside flow3, and which waiting check of a repo
runs next. `needs.entries` and `flow3 inbox` order by score, not priority alone (#1130): effective priority plus age,
quick return, kind and broken-merge bonuses, defined in `scripts/flow3/score.py`. Both queues order by the same score
(#1131): the ticket's effective priority, re-read every 5 s while it waits, plus the boosts its last answered card
carried, plus 35 points for every 120 s waited. The check queue keeps its classes (merge-gate checks first, low
background checks last) and manual moves above the score. `needs.entries` carries every repo; each
browser window shows, counts and notifies only the repos in its view (the saved filter in `?view=`, Default when
absent, changed by `?repos=`), and every
repo's chip shows how many of its unblocked tickets need you.

## Timers

The orchestrator compares each flow's `(stage, status)` with what it saw last and appends
`{ts, flow, issue, from, to}` when it differs. Time in state is now minus the last row for that flow; before
any row exists it is the flow's `last_activity`. A ticket is stale when it has waited on the human longer than
`stale.waiting_hours` (default 12), or shows as running with no live process.

## Ticket row seam

`TicketRow` (with `TicketHeader`) in `tower-web/src/components/` is the one ticket surface. The needs-you view
and the ticket page's Needs you tab both render it; the Board card is the only other ticket surface.
`TicketRow` is split into `useTicketRow.ts` (its state, queries, commands and effects), `MergeGate.tsx` and `StopBox.tsx` (their markup), all in the same folder, with `TicketRow.tsx` keeping the export and props.

## Snapshot structure

`GET /api/snapshot` returns repo_meta, needs entries, and view with colours. Repo_meta includes the colour
assigned to each repo and the issue_url_base (the GitHub issues URL prefix, derived from flow.yaml in the config home).
Needs has a top list (capped at 3), a rest count per repo, and entries (every waiting ticket, sorted). Every entry
comes from one definition in `scripts/tower/needs.py`, which the tickets' `needs_you` flags, the Board, the Needs you
page, the tab count and the macOS alert all use. Each entry has a `kind` (`decision`, `merge`, `problem`,
`information` or `your_steps`) and a `status` (`waiting_human`, `merge_gate`, `stopped`, `launch_failed`,
`ready_to_close` or `human_steps`). Card and option
shapes the app reads are assumed, all optional and rendered defensively: `Expert.criticisms` (`[{option, problem}]`,
the opposers of an option) and `Expert.stance`, from lane A's `questions.py`; card-level `impact` (#676); option
`impact` (#639); option `affects` (`[{issue, how}]`, #679). Re-check these when #676, #639 and #679 merge.

## The app

- **Needs you** (default). Every waiting ticket is one collapsible row; the top row starts expanded. Enrichment
  (similar decisions) is capped at the first 3 entries of each repo; later entries carry `enriched: false` and
  the UI says "Similar past decisions load for the first 3 tickets of each repo in Needs you order." The list order is sticky with a
  "Re-sort (N changed)" button.

  **Merge-gate head.** Every merge-gate entry has a `head` key: flow3's `ship.head`, or null when none is recorded. When set, the row shows its short sha. Merge sends it with the flow name,
  and the orchestrator refuses with "decide again" if the branch moved since the decision. A refusal means look
  again and decide again. If the refusal keeps repeating because the branch no longer matches the shipped commit
  (for example after a commit added by hand at the gate), deciding again cannot help, because `ship.head` changes
  only when the ship stage runs; the way forward is Send back, which re-ships and records a new head. Rows without
  a head merge unchecked, with a visible note. The check proves the branch had not moved before the decision was
  handled, not that the merged commit equals it, since the merge stage may still merge base into the branch before
  merging. Send back and Stop are not blocked by a moved branch. The ticket page's `/api/flow` read still uses the live head
  and logs a warning when it cannot. Each row shows a tag row (repo pill, stage, epic, tags, summary like "2 questions · waiting 5m"),
  then option mini-cards (described in USING.md, "Needs you": a vote tally that opens the reasons, Select this option),
  then similar decisions. Card order: context, "Why it matters" impact line (impact,
  else risk, else outcome), "Hard to undo" when reversible is false, the decision, the option mini-cards, similar decisions.
  One dictation box per ticket sends free text for that ticket only. After a reply the receipt shows how each card was taken.
  Merge gates and stops get their own actions inside their rows. There is no per-repo count block any more. A search box
  finds tickets by number, text or state.
- **Board.** One card per ticket. Columns are Not started, Error, then the stages through done. A card shows the
  issue, title, effective priority, time in state, one marker for what it waits on (Blocked wins) and neutral
  tags. Filter by repo, epic, minimum priority, needs me, blocking, blocked and search (search does not match
  priority). Cards are in launch order: effective priority, then oldest first. USING.md has the details.
- **Ticket page.** `/ticket/<repo>/<issue>`, opened from a Board card or a notification: a header, then the
  tabs Needs you, Overview and Journal. Priority is set here (presets 100/65/30/10, other numbers shown as is).
  An old `/flow/<repo>/<flow>` address leads here.
- **Precedents.** One repo at a time: every decision with its question, answer, kind, themes and date. A
  decision can be retired from suggestion.
- **Repos.** A chip per repo: show or hide it in this window, show only it, and pause (the orchestrator starts
  nothing new). **Show all** follows the chips when some repo is hidden.
- **Disk.** Worktree sizes beside ticket state, with a suggested action. Nothing is deleted.
- **Copy command.** Each ticket has the shell line that opens Claude in its worktree.
  Every error has one too, which opens Claude in the folder for that error (#1564).
- **Notifications.** Two notifiers; routing between them is a follow-up, so one new item can raise both.
  - A macOS alert, sent by a Tower started with `up` on the Mac that runs it. It reads `needs.entries` for repos
    in the saved Default filter, or before any filter was saved not hidden in `view.json` (every needs-you kind, human steps included; one summary at start, each new item once, or one summary
    when more than 3 arrive in one poll; a `not_fit` stop never alerts).
  - A browser notification, once you allow it with "Enable notifications", when a repo that window shows gains an item. Items
    come from the ticket row's `needs_you`, else its needs entry. Clicking it opens the ticket page.

  A repo a window hides never notifies there, whatever the priority. The tab title counts what needs you in the
  repos the window shows, and names the repo when it shows exactly one. The browser keeps polling every 5 s; no WebSocket or SSE.

  Exception: a finished split parent that only waits for Start has a **Start** button on its card in Not started,
  from `split.can_start`. It is not in the server's needs list, so it has no marker and is not in Needs you,
  "Needs me only", the Board's "need you" count, the tab count or notifications. This is a temporary gap, to be
  closed by moving the rule to the server.

## Building it safely

The machine this is built on has real flows in flight.

- Tower reads the live `$FLOW3_HOME` only through `reader.py`, `scripts.flow3.tickets` and
  `scripts.flow3.shutdown`, and reads create nothing there. Tower writes `$FLOW3_HOME` only to the ticket
  registry, through `scripts.flow3.tickets`, and to its own repo's entries in the shutdown record, through
  `scripts.flow3.shutdown`, each under its lock. A dry run does not write the shutdown record; the start-up
  migration runs only with `--live`.
- Every test sets `TOWER_HOME` and `FLOW3_HOME` to temporary directories and uses fake flow data.
- While building: no `git push`, no merge, no GitHub issue or comment, no flow3 `run`, `resume`, `reply`,
  `answer` or `merge` against the live home. The gateway takes a `dry_run` flag, on by default until the
  human turns it off with `up --live`.
- Changes to `scripts/flow3/` (tickets T11 and T12) are small and covered by tests. T11 only adds fields to
  decision records. T12 does change shared flow3 behaviour: the slot waiter protocol (a waiter file per
  waiting process, ordering by priority with aging, heartbeat and stale cleanup) runs on every flow3 model
  call, Tower-launched or not, whether or not `FLOW3_PRIORITY` is set. With it unset everywhere the order is
  arrival order, as before, but the mechanism is new (documented in `docs/v3/INTERFACES.md`, runner.py).
  Skipping the protocol when `FLOW3_PRIORITY` is unset was rejected: it would let terminal-launched runs jump
  ahead of prioritised ones.
- Recommended before this goes toward main: split T11 and T12 into a separate flow3 change, reviewed on the
  flow3 track, so shared scheduler changes do not land under a Tower proof-of-concept label.

## Not in the proof of concept

Deleting worktrees or build output; a model-based precedent matcher across the repo; auto-applying
precedent; any cross-repo sharing.

## Build order

Waves in `issues.json`: 1 foundations, 2 orchestrator and API, 3 the app, 4 flow3 changes and polish. Tickets
in one wave touch different files and can be built at the same time. After each wave: `just check-minimum`,
then one local commit.
