# Using Tower

Tower is a local control panel for flow3. It watches every flow3 ticket in the repos you give it,
lists what needs a human in one place, and drives flow3 for you: it launches queued tickets,
forwards your answers, and runs merge, stop and resume commands. It is a proof of concept; read
[REPORT.md](REPORT.md) before trusting it with real flows.

**Stop Tower before updating the claude-helpers checkout** — if Tower is running while you pull new code, it will continue using the old executable in memory. When the registry schema changes, a stale Tower would miss new fields and lose dependencies. Always `Ctrl-C` to stop Tower before `git pull` or `git checkout`, and restart it after updating.

Tower never writes flow3's state itself. It reads `$FLOW3_HOME` (default `~/.claude/flow3`) and
changes things only by running `python3 -m scripts.flow3 ...` commands. Its own state lives in
`$TOWER_HOME` (default `~/.claude/tower`).

Tower is the way to run linked tickets. It launches each ticket with `flow3 run --detach`.

## Start it

One command, from the claude-helpers checkout:

```sh
just tower --repo alpha --repo-root ~/Repositories/alpha/worktrees/main   # first time
just tower                                                               # later: same repos again
```

`just tower` runs `npm ci` if `tower-web/node_modules` is missing and rebuilds `tower-web/dist/` if any
web source is newer than the last build, then runs `python3 -m scripts.tower up` with your arguments
(`--live`, `--port N` and the rest pass through). The steps it automates:

1. Build the web app once (and after every change to `tower-web/`):

   Node 24.19.0 or later is required (`engines` in `tower-web/package.json`).

   ```sh
   cd tower-web
   npm ci          # first time only; never symlink node_modules from another worktree
   npm run build   # writes tower-web/dist/, which the Python server serves
   ```

2. Start the server and one orchestrator per repo, from the claude-helpers checkout:

   ```sh
   python3 -m scripts.tower up --repo alpha --repo-root ~/Repositories/alpha/worktrees/main
   ```

   Pass `--repo NAME --repo-root PATH` once per repo. The name must match the repo name flow3 uses
   in `$FLOW3_HOME`. Tower remembers each repo's root in `$TOWER_HOME/<repo>/control.json`, so the
   next `python3 -m scripts.tower up` with no `--repo` starts the same repos again.

   Other options: `--port N` (default 8787), `--live` (see below), `--poll-secs S` (default 5).

3. Open the address it prints, `http://127.0.0.1:8787/#<token>` (`#token=<token>` works too). The
   page removes the token from the address bar, and the browser remembers it across tabs and
   restarts, so later Tower links work without it. The token is remembered separately for each
   address and port, so `localhost`, `127.0.0.1` and another `--port` each need their own first
   visit. If the page shows `missing or wrong X-Tower-Token`, open the printed link again in a new
   tab; that replaces the saved token. `python3 -m scripts.tower token` prints the token again.
   The token stays until the browser's site data is cleared, and anything later served on the same
   address and port can read it. To revoke it, delete `$TOWER_HOME/token`, restart Tower and open
   the new link.

Stop it with Ctrl-C. Only one Tower may drive a repo at once: a second `up` for the same repo
fails with one line naming the lock.

## Dry run (the default)

Without `--live`, Tower runs in **dry run**. It reads flows, builds the needs-you list, and accepts
your commands, but the flow3 gateway only records the command it would have run; no flow3 process
starts and no flow in `$FLOW3_HOME` changes (the ticket registry still records the tickets you add,
and the start-up migration does not run). The page shows a dry-run banner. Use dry run to check
that Tower sees your flows correctly before you let it act.

With `--live`, every command you give runs the real flow3 command, and queued tickets are launched
as slots free up.

## Restarting: `flow3 startup` and `tower up --live`

Before restarting the machine or Tower, run `python3 -m scripts.flow3 shutdown` and wait for
`Safe to restart.` Afterwards two separate things are needed:

- `python3 -m scripts.flow3 startup` is your permission: it ends the shutdown and launches nothing.
- `python3 -m scripts.tower up --live` is the engine that acts: it resumes the parked flows and launches queued
  tickets.

`just tower --live` can give that permission for you. When a shutdown is still draining, or a flow was cut off, it
lists them and asks `Resume these, and let new work start? [y/N]`. A yes runs `flow3 startup --recover` before
Tower starts. A no, or no terminal, changes nothing. `python3 -m scripts.tower up --live` never asks.

Starting Tower live before `startup` resumes no parked flow, and while the shutdown is draining it launches
nothing. After `startup`, parked flows and new tickets share the free slots in one priority order. A paused repo
has its parked flows resumed, but launches no new tickets. A flow that was not resumed shows the reason in
Tower. Dry run resumes nothing.

Tower never kills a step. For a stuck one, open Claude or kill the listed processes yourself; a killed step may
leave uncommitted files. Then run `flow3 startup --recover`. See
[Shutdown and startup](../v3/USING.md#shutdown-and-startup).

## Add a ticket

```sh
python3 -m scripts.tower add 42 --repo alpha --title "Fix the parser" --priority 70 --requires 40,41 --related 50
```

`--priority` is a whole number 0-100 (default 30); higher runs first. `urgent`, `high`, `normal` and `low`
are accepted in any case as 100, 65, 30 and 10; only numbers are stored, and rows or queued commands
written with the old words are still read. Re-adding a ticket without a priority keeps its stored number
(an adopted `/flow3 run` row, a ticket pulled in by a plan). A change of priority takes effect at the next step
Tower starts for the ticket; a flow3 driver already running keeps the value it was launched with, except that
its waiting checks and model calls re-read the priority every 5 s and reorder (#1131). From a
terminal, `python3 -m scripts.flow3 priority <issue> <n>` sets the number without starting anything.
The command is queued in
`$TOWER_HOME/alpha/commands/`; the running orchestrator picks it up on its next tick.
`python3 -m scripts.tower status` lists each repo's tickets (from `$FLOW3_HOME/<repo>/tickets.json`) and pending commands.
`python3 -m scripts.tower --help` (or `<subcommand> --help`) prints the options.

The web app has no form for this. Ask Claude to add the ticket to Tower, and it runs the command above.

### Open requirements and GitHub links

Adding a ticket looks for what it needs, using the checkout recorded for the repo (`control.json`):

- native blocked-by links (GitHub's issue dependencies; links to other repositories are ignored);
- `Requires: #N`, `Blocked by #N`, `Depends on #N` and `Needs #N` lines in the issue body (the phrase starts the
  line, a list bullet may precede it, the colon is optional, one line may name several issues; lines in
  code blocks are ignored). The `#N` must follow the phrase directly, so `Needs a decision on #5` is not read
  as a requirement.

Pressing Start on a split parent reads the same two sources for every open part, including parts whose order
was recorded at the split.

Each open requirement Tower does not hold is listed with its title, and so are its own requirements,
all the way down. `tower add` asks once for the whole list; `y` or `yes` accepts, anything else (or no
input) declines, and `--yes` accepts without asking. Nothing is imported without one of these.

- **Accept:** the listed tickets are queued (at priority 30, requirements first; one already stored keeps its number) and the imported
  links are recorded in `requires`, with `requires_source` (`github-link` or `body`).
- **Decline:** only the ticket you asked for is queued. Requirements you typed with `--requires` stay,
  so it waits for them and shows `requires #N, not queued`; imported links are not applied.

A dependency cycle is refused, naming it (`dependency cycle: #1 -> #2 -> #1`), and nothing is queued. A
lookup that fails is printed as a warning and drops no requirement you typed. A requirement you typed
that does not exist is refused. An imported one (a body line or link) that does not exist is kept, with a
warning naming the number, the ticket and the source, so **Decline** stays available. Without a usable checkout,
`tower add` queues the ticket as typed, and the web form reports that it has no issue provider. A
ticket Tower already holds is not searched again. `--title` defaults to the issue's title.

`POST /api/add-plan` (`repo`, `issue`, optional `requires`, `related`, `priority`, `title`) returns
`links`, `offers`, `warnings`, and the `accept` and `decline` add payloads. It writes nothing; the
caller sends one of the two lists, in order, to `POST /api/command`.

A required ticket launches at no lower a priority than any unfinished ticket that requires it, directly
or through a chain. This is worked out when launches are ordered and passed to the launched flow; the
priority stored on its Tower row does not change. The check queue and the model-slot queue use the same
inherited priority when they score the ticket's waiting checks and calls.

### Epics

```sh
python3 -m scripts.tower add 100 --repo alpha --epic
```

`--epic` is a flag. It queues issue #100 as an epic: a ticket that is never launched and only tracks
its requirements. Those are its GitHub sub-issues (same repository), the `- [ ] #N` and `- [x] #N`
task-list lines in its body, any `--requires`, and what an ordinary add would import. Links among the
sub-issues are imported as for any ticket.

The whole plan is printed once (the epic, each sub-issue with its title, the links between them with
their source, running flows with their stage) and asked about once. A closed one is marked
`closed (met only if its work is merged)`; see Requires and related. `y`,
`yes` or `--yes` queues everything; anything else queues nothing. A sub-issue with a running flow is
adopted and the flow is left alone. An epic whose own issue has a running flow is refused. Without an
issue provider, `--epic` needs `--requires`.

Running it again, or on a ticket Tower already holds, marks that ticket an epic and adds the newly
found requirements; none are removed.

The epic plan also lists, at most once per sub-issue that is being queued or is still editable, the lines
starting `Needs`, `After` or `Wait` that mention other sub-issues but were not read as requirements. A `Needs` line is
listed only when it was not read as a requirement, such as `Needs a decision on #5`. `After` and `Wait` lines are never read as requirements; they only warn. The list is a heuristic warning:
it does not stop `--yes`. For each listed sub-issue, the plan prints one
`tower requires` command that keeps its current requirements and adds every listed number. A sub-issue that
has already launched is pointed to `tower hold` instead, because its requirements can no longer change.

When every requirement is met or its issue is closed, the epic becomes `ready_to_close` (and goes back to
`queued` if one is reopened). A sub-issue closed without a merge, such as a won't-do, counts as finished for the
epic, while a ticket that requires it still waits (see [Requires and related](#requires-and-related)). Its Board card, in the merge gate column, shows **Close epic** and a close button, which sends the
`close_epic` command: the orchestrator runs `gh issue close` and marks the epic done. Tower never
closes an issue on its own; an epic whose issue is closed elsewhere is marked done. In a dry run,
Close closes nothing, and a failed close leaves the epic ready.

A ticket's `epic` field is the epics that require it (`#100 Title`), so the `epic:` search and filter
match by number or title. The tickets an epic requires share answers (see
[Epic groups](#epic-groups-shared-answers-and-rules)). The earlier free-text epic label is gone.

Each ticket row's `epic_links` lists the open epics that require it. Each link gives the epic's `issue`
and `title`, and `siblings`, the epic's other tickets. An epic's own `ticket_state` is worked out from
its members (the tickets it requires, following nested epics): `running` when any member is launched, has a
live flow, or is finished (done, or met outside Tower), and `not_started` when no member has started. An epic
becomes `ready_to_close` once the orchestrator has marked it so, which it does on a tick after every
requirement is met; until then it shows `running`.

### Split parents

A flow that finished as a split (it stopped with `split` and filed its parts) does not count as a running
flow. Its card on the Board is a split-parent card. It lists each part with its state (`not_queued`,
`waiting`, `queued`, `running`, `needs_you`, `stopped`, `split`, `launch_failed` or `done`) and what it waits
for. **Start** queues every open part at once. Parts already closed on GitHub are not queued and show as done
on the card. Parts already running, done or failed to launch keep their state and are not queued again. Before
it queues anything, Tower reads the parent and its parts from GitHub, and for every open part it reads the
blocked-by links on GitHub as well as the recorded order and the body lines. If something cannot be read, Start
refuses and queues nothing, so the order is never guessed. The refusal names the cause. When the order is read
at Start, the card says so.

Pressing Start makes the parent a queued epic, so the parent then goes through the same epic handling as
above: it waits for its parts and shows **Close** when they are all met. Close then works as for any epic.
`python3 -m scripts.tower add <parent> --repo alpha --epic` also works on a finished split, without
`flow3 abandon`. While any part is still missing from the card, Start stays on the card.

### Requires and related

`--requires` lists the issues that must be finished before this one launches. A requirement is met only
when its work is merged, not merely when its issue is closed. The rule, in order:

- its flow is `done`, or its registry row is `done` (including a `backfill` row, which has no PR
  evidence), or it is a finished epic: met (`merged`);
- its GitHub issue is closed and a merged pull request that closes it has a merge commit that is an
  ancestor of `origin/<base>`: met (`merged`);
- its GitHub issue is closed with no such merged pull request: **not met** (`closed-unmerged`).

A requirement may name a pull request number: it is met once that pull request is merged into
`origin/<base>`.

A closed issue counts as met (`closed`) only when `deps.strict_closed` is `false` in `flow.yaml`. The
default is `true`. Anything other than a true or false value there is a config error.

The Board, the launch decision, the epic readiness check and the flow3 worktree step all call one
function, so they give the same verdict for a given requirement. Epic readiness adds one thing: a closed
requirement counts for the epic whatever its verdict. They do not all look at the same list:
Tower's launch, the Board and epic readiness use the stored requirements only, while the flow3 worktree
step also gates on body lines and blocked-by links. A requirement found only in a body line or link
therefore stops the flow at the worktree step, not at launch.

| `why` | Meaning | Next step |
|---|---|---|
| `merged` | Its flow or registry row is done, or a merged pull request reached `origin/<base>`. Met. | None. |
| `override` | Reserved; there is no way to set it yet. | None. |
| `closed` | Its issue is closed and `deps.strict_closed` is `false`, or (on the Board) its flow finished with steps only and has no pull request. Met. | Set `deps.strict_closed` back to `true` to require merged work. A finished steps-only flow needs nothing. |
| `closed-unmerged` | Its issue is closed with no merged pull request that reached `origin/<base>`, including one merged into another branch. Not met. | Reopen the issue, link the merged PR, or set `deps.strict_closed: false`. |
| `unverified` | The merge or state lookup failed, or the merge commit is not in the local clone. Not met. | Fetch origin and retry; Tower checks again every few minutes. Or set `deps.strict_closed: false`. |
| `stopped` | Its flow stopped. Not met. | Resume the requirement's flow or fix what stopped it. |
| `open` | Its issue is open. Not met. | Nothing; this ticket starts once the requirement's work is merged. |
| `unknown` | Its state is not known yet. Not met. | Nothing; it is checked again on the next pass. |

A limit of the merge check: GitHub ignores closing keywords on a pull request that does not target the
repository's default branch. In a repo whose base is another branch, work merged outside flow3 can
therefore read as `closed-unmerged`. A `done` flow or registry row, or `deps.strict_closed: false`,
releases it.

Provenance: each requirement records where it came from: `github-link` (a native blocked-by link),
`body` (a `Requires:`, `Blocked by`, `Depends on` or `Needs` line in the issue body), `tower` (stored in
the registry), `split` (made by a plan split), `sub-issue` or `task-list` (an epic's sub-issues or task
list). The flow3 worktree step gates on the union of the stored requirements, body lines and blocked-by
links. A requirement that one source has and the stored list lacks is a conflict: doctor reports it as
`source-only`, and the worktree stop says it is in that source but not in the stored requirements. A
stored requirement that its own source no longer has is `stored-only`.

`flow3 doctor` reports dangling requirements (no live ticket and not readable on the remote), cycles,
closed-unmerged or unverified requirements, and conflicts as `WARN deps:` lines, and backfilled `done`
requirements as `note deps:` lines. These lines never change doctor's ok.

The orchestrator looks up the open requirements' issue states in one batched call per tick, only when some
queued ticket has a requirement no done flow meets, and saves the result to
`$TOWER_HOME/<repo>/issue_states.json`; the server reads that file and never calls GitHub. If the lookup
fails, the orchestrator logs a warning and treats every requirement it could not check as unmet, so a
ticket never launches early. The launcher never launches a ticket while a requirement is unmet, including when that requirement's flow has stopped.
A met requirement stays on the row; the board strikes it through.
Merge checks for closed requirements are not repeated on every tick: a requirement already proven merged
is not checked again unless it is reopened, and a `closed-unmerged` or `unverified` one is checked again
only every few minutes.
The same lookup also covers the issue of every flow that is waiting on you (stopped, waiting for an answer or
at the merge gate), so Needs you can tell finished work apart from work that still needs you (#1394).

Rollback: in `flow.yaml`, `deps: { strict_closed: false }` turns the strict rule off. A closed issue is
then met (`closed`) on every path, including the worktree step, which is the behaviour before the strict
rule. Remove the key, or set it to `true`, to restore the strict rule. The default is `true`.

`--related` lists issues that are related but impose no order. It never affects launching and is not
part of the cycle check; adding a ticket whose requirements would form a cycle is refused.

`tower add` without `--epic` on a ticket Tower already holds is refused, with a pointer to `tower requires` (see
"Changing a queued ticket's requirements" below). `tower add --epic` on a held ticket that has not launched
instead adds requirements to it (see Epics).

### Changing a queued ticket's requirements

```sh
python3 -m scripts.tower requires 42 --repo alpha --on 40,41
python3 -m scripts.tower requires 42 --repo alpha --none
```

`tower requires N --repo R --on A,B` replaces the whole requirement list of ticket N with A and B;
`--none` clears it. It is not an addition: any requirement left out of the list is dropped. The links
you type this way carry no `requires_source`. `--on` replaces the whole list, so to add one link, list the
existing requirements too. The command prints `#N requires: <old> -> <new>` (`(none)` for an empty list,
numbers as `#a, #b`), then a line saying the change is queued and is applied at the next orchestrator tick,
which can still refuse it (for example if the ticket launches first), then the command id.

The `<old>` list includes requirement edits still waiting for the orchestrator, so back-to-back edits of one
ticket, and a cycle between them, are judged in the order they were typed.

It applies to Tower tickets that are `queued`, `launch_failed` or `ready_to_close`. It is refused, and
nothing is queued, for:

- a ticket that has launched or is done;
- a dependency cycle, or a ticket that would require itself;
- a number the issue provider cannot return. If the provider was unreachable, retry the command.
- a ticket Tower does not hold, or one that was removed.

Without an issue provider (no usable checkout), the command warns and accepts the list as typed.

This changes Tower's ordering only. When the ticket launches, flow3 still stops it if its issue body has a
`Depends on #N` or `Blocked by #N` line naming an open issue. So when you drop such a requirement, edit the
issue body too, or the ticket launches and stops at once on the requirement you removed.

A ticket that already launched too early cannot be changed this way. Hold it with
`python3 -m scripts.tower hold N --repo R` until its requirements are met or it is released. Note that
re-running `tower add --epic` can add links back to the epic row itself, because that path only adds.
Check the epic's requirements after running it.

The snapshot API returns, for each ticket row, `requires` as
`[{issue, met, why, queued, source, label}]` (`why` is one of the values in the table above; `label` is `requires #N, not queued` for an unmet requirement Tower does not hold), `required_by` (the issues whose rows require this one,
computed on read and never stored) and `related`; `/api/flow` carries the same three fields. Each
`requires` entry also has `title`, `stage` (the flow's stage, else the ticket's state, else null),
`has_flow` and `flow` (the flow name or null), and `required_by_links` and `related_links` list the same
five (with `issue`) for the other two. A row
written before #783 with `depends_on` loads as `requires` and is rewritten in the new shape on the next
change to the registry.

### Ticket row fields (#1297)

Each row of the snapshot's `tickets` list also carries these fields. A repo whose read model failed
omits them, so every reader must treat them as optional.

- `registry_state`: the registry's own state value (today's registry values).
- `ticket_state`: the lifecycle Tower shows: `not_started`, `running`, `done` or `ready_to_close`.
  It is null when unknown.
- `state`: kept only for existing readers, and mirrors `registry_state`. New code reads `registry_state`
  or `ticket_state`. The follow-up ticket to #1297 removes `state`.
- `stage`: the stage of the newest matching flow (a done flow for a done ticket, otherwise a readable,
  unfinished one), or null when there is none.
- `needs_you` and `needs_you_kind`: whether a human is needed, and why. The kinds are `decision` (a
  question card), `problem` (a stop), `merge` (a merge gate), `information` and `your_steps` (human steps
  for you to do). A dead run counts as a stop. A stop that Tower is still retrying does not count. A ready-to-close
  epic counts as `information`. A ticket whose launch failed (registry `launch_failed`) with no live flow counts
  as `problem`, because Tower does not launch it again until a human requeues it, unless its issue is closed.
  These fields, `needs.entries`, the Board, the Needs you page, the tab count and the macOS alert all use one
  definition, `scripts/tower/needs.py`, so they agree. Each entry carries the same `kind` plus a `status`:
  `waiting_human`, `merge_gate`, `stopped`, `launch_failed`, `ready_to_close` or `human_steps` (the status of a
  `your_steps` entry).
- `held`: true when a placed hold (ticket, epic or repo) covers the ticket. A shutdown hold does not count,
  including the wait to be restarted, although it appears in `held_by`.
- `blocked` and `blocking`: a not-done ticket is `blocked` when one of its requirements is unmet; a done or
  removed ticket is never `blocked`. `blocking` is true when the ticket is an unmet requirement of another
  unfinished ticket and is not itself blocked: the server always reports `blocking: false` for a blocked
  ticket. Epic membership counts for neither. Both still pass on priority. When a ticket is displayed,
  `blocked` takes precedence over the other flags; the server keeps reporting `needs_you` and `held` as
  they are.
- `blocks`: the numbers of the unfinished tickets that wait on this one, in order, never epics. `blocking`
  is true exactly when this list is not empty.
- `priority_reason`: `{own, effective, inherited_from}`. `own` is the stored number, `effective` is the
  launch priority after inheritance, and `inherited_from` lists only the unfinished tickets (epics included),
  direct or through a chain, whose own priority raised this ticket's effective priority. Ties are all
  listed; the list is empty when nothing raised it. It is not a list of every ticket that requires this one
  (see `required_by`). See "Requires and related" above for how priority is inherited.
- `epic_links`: the open epics this ticket belongs to, each with `issue`, `title` and `siblings` (the
  epic's other tickets). See Epics above.

Adding an issue that a `/flow3 run` started depends on its flow directory. If the flow is still live,
Tower adopts the row, records its priority, `--requires` and `--related` lists, and leaves the running flow alone;
no second launch is queued. If the flow is done, the add is refused (`issue N is already done`). If
there is no flow directory (the run was abandoned), the row is replaced with a fresh Tower queued row.
Adding an issue Tower already recorded is refused. `tower add --epic` on such an issue is the exception: it
adds the new requirements to it (see Epics).

If a flow could not be recorded in the registry when it was created, it is missing from the registry
until the running orchestrator's periodic backfill records it, within about one minute (live mode only).
Until then it gets priority 30 and does not appear in registry-based views.

A ticket whose launch fails, or that shows no flow within five minutes of launching, goes to
`launch_failed` and is retried with a growing delay (30 s, then doubling, capped at ten minutes). After
three failed attempts it stays `launch_failed` until a `requeue` command (`POST /api/command` with
kind `requeue` and the issue) resets it to queued.

### Epic groups: shared answers and rules

An epic's group is the tickets it requires directly. A ticket required by several live epics belongs to
the lowest-numbered one; a done or removed member drops out. An epic is normally several tickets about one
topic, where one decision ("wood or brick?") would otherwise be asked once per ticket. A model is paid only
for judgment (are these two questions the same decision, and what does a free-text reply mean); the rest is
plain code. This layer was built on purpose before the v3 trial tracked in epic #582 and is not on the
single-ticket trial path; `questions.epic_answers: off` turns the matcher off. The trial would justify
keeping it with two kinds of evidence: groups where the same question really is asked in several tickets,
and reused answers that you did not overrule.

- **Rulings.** The ledger is `$FLOW3_HOME/<repo>/epics/epic-<N>/rulings.jsonl`, append-only. A row is
  written when you answer a card in a ticket of the group (`source: answer`) and when you state a rule
  (`source: stated`). Rows carry the question, the options offered, the option you chose, your words, the
  ticket and the batch of questions. An answer is never reused outside its epic, except within a split: the children of a split share the parent's rulings
  group (the parent's epic group, or `epic-<parent>` when no live epic owns it), so an answer given in one child can be
  reused in a sibling. The parent's own answers are written there too, and the matcher reads them like any group
  ruling. A line that is not JSON, or
  a row with no valid ruling id or source, is skipped and named on stderr; its id is not given to a later
  ruling.
- **Overruling.** Question ids repeat from one batch to the next, so an overrule is tied to the answer it
  replaces. When you gave that answer, the overrule appends a row that replaces that batch's ruling and no
  other. When the matcher gave it, the overrule changes that ticket only: it adds no ruling and does not
  withdraw the one the matcher used.
- **Reuse.** Before a question in another ticket of the group becomes a card, and again for open cards when
  the ledger grows, one matcher call (made by flow3, never by Tower) is given the question and the active
  rulings, and returns the ruling that decides it, the option, and `high` or `low` confidence. There is no
  call when there are no rulings. A call is shown every stated rule and at most 20 answered rulings, oldest
  first; a card with more is shown the rest on the next pass, so none is skipped. `questions.epic_answers`
  in the repo's `flow.yaml` sets what happens: `suggest` (the default) puts the earlier answer on the card
  and applies nothing, as does a `low` match; `apply` (opt-in) answers a `high` match for you; `off` makes
  no call. An applied answer has source `epic` and is listed at the merge gate with the other answers you
  did not give by hand.
- **Limits on applying.** A `risk` or `purpose` question (so any question about a protected path) is never
  answered this way; it gets the earlier answer as a note only. The same holds for a card the driver marks
  for you alone (a plan confirmation or a review deferral, for example). A match is applied only to an
  `architecture`, `behaviour`, `detail` or `fact` question, and only when the ruling is a rule you stated,
  or its kind is the question's kind and the option it chose is the one being applied (same id or label).
  An answer in your own words with no option chosen is never applied, whatever the matcher returns: a
  similar card shows it as "Your own words on #N", for context, and still waits for you. State it as a rule
  to have it applied. Unlike `questions.trust`, which stops a principle or recommendation answering for you,
  an epic ruling is your own answer; `suggest` is the conservative setting.
- **Failures.** A failed matcher call is not a stop: the question becomes a card. The sweep retries after 60
  seconds, at most 5 times for one state of the ledger; a new ruling starts the count again. The first and
  fifth failures are logged and journaled.
- **Sweep.** Each tick, for each group whose ledger has a ruling that some parked card has not been checked
  against, the orchestrator starts one detached `python3 -m scripts.flow3 epic sweep <repo> <N>`. Tower's
  sweep only answers cards (`--answer-only`); Tower then resumes the answered tickets within its running
  limit. At most
  one sweep runs per epic (a lock), and Tower starts one at most every 30 seconds per epic unless the
  ledger has grown. Not while the repo is paused.
- **Reused answers.** The ticket's flow page lists the answers taken from the ledger, each with the
  command that overrules it: `python3 -m scripts.flow3 overrule <issue> <question> <option|...> --repo
  <repo> --reason WHY`.
- **Make this a rule.** On the flow page, each answered card of a ticket in an epic group has a
  **Make this a rule for epic #N** button. It sends the `make_rule` command (`{issue, epic, text}`, the
  text being the card's question and the answer chosen); the orchestrator runs `python3 -m scripts.flow3
  epic rule <repo> <N> TEXT`, which adds a stated rule to the ledger. The command is refused when the
  ticket is not in that epic's group or the text is blank.
- **Group by epic.** Needs you has a **Group by epic** toggle that puts its rows under their epic, and rows
  no epic requires under *No epic*.
- **Ready epics.** An epic that is ready to close has a card among the rows, listing what it required, with a
  **Close** button. It is placed by its effective priority alone: it gets no age points, and a row with an
  equal score stays above it.
- **Also needs you.** Needs you ends with a plain list of tickets that need a human but have no row above:
  a ticket with `needs_you` true and no entry in `needs.entries`, in a repo this window shows. Each line gives the repo,
  the issue link, the title and the reason. It has no buttons. The search filters it, but its words are not
  counted in the search totals. The page says *Nothing is waiting on you.* only when this list is empty too, or *Nothing is waiting for you,
  based on current filters.* when this window hides a repo.

Which tickets need a human is decided by the ticket row's `needs_you` (see "Ticket row fields" above). The
Board's markers and its "N need you" line, notifications, the tab count and the Needs you page all use it, so a
launch-failed ticket, a ready-to-close epic and a held ticket that still waits on an answer count everywhere the
same way, with one exception: the Board's line leaves out blocked tickets. A split ticket that only waits for
Start does not count as needing you anywhere and has no marker. A repo this window hides raises no browser
notification from it and is not in its tab count, but every repo's chip shows how many of its unblocked tickets
need you. See [Window views](#window-views).

### Window views

Each browser window (or tab) has its own view: a saved filter ([Quick filters](#quick-filters)) and the changes you
made on top of it. Both are in the page address, so they survive a refresh, a bookmark and a link opened in a new
tab, and changing them in one window changes no other. The repos part of a view is the `repos` parameter:

- No `repos`: the repos of the window's filter. With **Default** as it is before you save anything, that is every
  repo Tower knows, including repos with `shown: false` in `view.json`.
- `?repos=*`: every repo, when the filter lists fewer.
- `?repos=alpha,beta`: exactly those repos. Unknown names are ignored, and dropped the next time you change the
  view. A comma inside a repo name is written `%2C`, a percent sign `%25` and a star `%2A`, before the usual address
  encoding.
- `?repos=`: no repo.

You change it with the eye on a repo's chip (hide or show), **Only show** in the chip's menu, and **Show all**,
which sits after the chips while some repo is hidden. The Orchestrators card's Hide/Show button and the ticket
page's **Show this repo** change the same thing. A change applies at once with no new request, since the page
always loads every repo, and Back undoes it. Ending on the filter's own repos removes `repos`, so the window
follows the filter again.

Which alerts follow which view:

| Follows this window | Follows the saved **Default** filter |
|---|---|
| browser notifications, the tab title and its count | the macOS alert, `flow3 inbox` |

Until you save a filter for the first time there is no `views.json`, and the macOS alert and `flow3 inbox` follow
`shown` in `view.json` instead. The page does not change that flag; `POST /api/view` still sets it
(`{"repo": "alpha", "shown": false}`). **The first save of any filter ends that**: from then on the `shown` flags in
`view.json` are ignored, and Default covers every repo until you update it. To keep a repo quiet, hide it and
**Update Default**. Default then lists the repos it covers, so a repo Tower learns about later also sends no
alerts and is left out of `flow3 inbox` until you show it and update Default again.

### Quick filters

A quick filter is a named view: which repos are shown, the Board's filters, and the Needs you page's search and
"Group by epic". The dropdown at the right of the repo chips names the filter this window uses, with `· changed`
when the window shows something else than the filter does.

- **Open it** with a click or Cmd+K (not Ctrl+K). Type part of a filter's name, or of a repo in its list, move with
  the up and down arrows, and press Enter to switch. Escape or a click elsewhere closes it.
- **Switching** drops every change on top, and Back brings them back. Choosing the filter you are already on clears
  your changes.
- **Save as new filter** saves what the window shows now, under a name of up to 60 characters. Two names may not
  differ only in case.
- **Update** (only offered when something changed) saves the window's changes into the filter it uses. A repo in the
  filter that Tower does not know at the moment stays in it.
- **Rename** and **Delete** are on each row; Delete asks first. Default has neither.
- **Updating Default** so that it loses a repo asks first, because the macOS alert and `flow3 inbox` follow Default.
- A filter saved while every repo is shown covers every repo, later ones included. Otherwise it is a fixed list, and
  a repo Tower learns about later is not in it.

The number beside a filter is how many unblocked tickets need you in its repos and match its Needs you search. Its
Board filters and your unsaved changes do not count, and zero shows no number. Useful searches: `kind:merge` lists
the tickets waiting for your merge decision, and `stage:merge` every ticket in the merge stage.

**In the address.** `view=<id>` names the filter, and no `view` is Default. Only what differs from the filter is
written after it: `repos` (above); `q`, `minPriority`, `needsMe`, `blocked`, `blocking` and `epic` for the Board; `nq`
and `byEpic` for Needs you. All of them stay in the address on every page.

**Filters are live.** Every window using a filter follows it, so an update, a rename or a delete made in one window
reaches the others with their next poll (5 s). A window whose filter was deleted shows Default and says
`That filter no longer exists. Showing Default.`

**Where they are kept.** Filters are in `$TOWER_HOME/views.json`, one indented file you can keep under version control
(a symlink stays a symlink). It holds the names of your repos, so do not commit it to a public repo. Before each save
the old file is copied to `$TOWER_HOME/views-history/`, which keeps the newest 20 copies. Before the first save of a
file from an older version, it is also copied to `views.v<N>.bak.json`, which Tower never overwrites. To go back,
replace `views.json` with one of the copies.

If the file cannot be read, or a newer Tower wrote it, Tower shows Default with every repo, the dropdown says why, and
saving is off so that nothing is overwritten. The macOS alert and `flow3 inbox` then hide nothing. If the page cannot
load the filters at all, it shows every repo under the line `Saved filters could not be loaded:` and keeps trying.

- **Panel consensus.** With `questions.consensus: apply` and `questions.panel_stances: true`, a question is
  answered by the panel when every live stance view favours one option, Contrarian Carl is included, the
  recommended option is that one, and no view marks it as needing a human. It is listed at the merge gate
  with the other answers you did not give by hand, and `overrule` changes it. At the default
  `consensus: show`, agreement is marked on the card but the question still comes to you.

Without a running orchestrator there is no sweep: run `python3 -m scripts.flow3 epic sweep <repo> <N>`
yourself, and `epic rule <repo> <N> TEXT` to state a rule.

Known limits:

- The matcher is a model judging that two questions are the same decision. A wrong `high` applies your
  earlier answer where it did not fit; the merge gate lists every such answer.
- Tickets that plan at the same moment all ask before any answer exists. Answer one and the sweep checks
  the rest.
- The `earlier` note is a third advisory line on a card, beside the recommendation and the principle pick.
  #613 and #614 rework that layout; the note's rendering should follow whichever lands first.

Not built: a model pre-pass that asks cross-cutting questions before any ticket starts; rulings in the
planners' prompts (today a settled question is raised, then answered by one small call); one epic across
repos; a notification for terminal-only use.

### Self-healing

Each tick the orchestrator heals some stops itself, for every ticket it
holds (not done, removed or an epic, on the issue's newest flow). Each heal is bounded, each send takes one
of the `max_running` slots, and nothing is sent while the repo is paused.

| Fault | Heal | Bound |
|---|---|---|
| A stop of class `limit` | `resume` once the stop is 15 min old, or 60 s after the limit resets when the stop records a later reset time | once per stop, twice per ticket for the class |
| A stop of class `merge-contended` | `resume` once the stop is 2 min old | once per stop, twice per ticket for the class |
| A stop of class `dependency` | `resume` once the issue its reason names is closed (and the stop is a minute old); until then it shows as waiting | once per stop, twice per ticket for the class |
| Every card of a parked ticket is answered but no driver picked it up | send `answered` after a 60 second grace | twice per batch of questions |
| The answered heal is used up and the ticket is still parked | shown in Needs you as a stop, `answered but not resumed` | - |
| Every blocking human step is done or dropped but no driver picked the ticket up | send `answered`; once the tries are used up, show it in Needs you as stalled | twice per ticket while it waits on those steps |

Tower also refreshes the human-step checklists of waiting tickets; if one refresh times out, that run stops and
the rest wait for the next one.

A resume you make by hand is not counted and does not reset the count. A send counts only when flow3
reports success (a dry run sends nothing). A `limit` stop records when the limit resets (`resets_at` in its
`stop.json`) when the driver knows it; Tower waits for that time, so a long limit does not use up both resumes
before it lifts. A reset time more than 7 days after the stop is ignored. While a retry is pending, Needs you does not show the stop; once
the retries for that class are used up, the stop is shown with "Tower retried and will not again." Any
other stop class is shown to you at once. The state is in `$TOWER_HOME/<repo>/heals.json`; when that file
is more than two minutes old (no orchestrator ticking), Needs you shows every stop.
A stop Tower is still retrying is not marked as needing you on the Board, and is hidden from the macOS alert as well as from Needs you.

### Sibling tickets

When flow3 plans a ticket, the sibling list the planner sees (for the `affects` field) comes from the
ticket's registry row: the tickets it requires, the tickets that require it, its related tickets (either
direction), and the other tickets of its epic group. Then come the other open issues and pull requests. A
ticket listed under several relations is shown once, under the closest one.

## Upgrading

The first live (`--live`) orchestrator start imports the pre-#675 `$TOWER_HOME/<repo>/tickets.json` into `$FLOW3_HOME/<repo>/tickets.json` and renames the legacy file to `tickets.json.migrated` (or `tickets.json.migrated.1` and so on, never overwriting an earlier one). A dry-run start does not migrate. A legacy row for an issue flow3 already recorded is merged into that row; malformed legacy rows are skipped and logged. A rollback means renaming it back. Rows are recorded under Tower's repo key; a `/flow3 run` from a terminal with a different repo name (the last part of the origin URL) writes to a different registry. That mismatch is known and not fixed here.

## Commands and their outcome

Every button in the page, and `tower add`, queues a command for one repo's orchestrator. The page
refuses a command (HTTP 409) when no orchestrator is running for that repo, so nothing waits on a repo
nobody is driving. `tower add` is the exception: it queues with no time limit and waits for the next
`up`.

The orchestrator claims each command before acting on it (`commands-running/`), so a crash
mid-command is finished as an error on the next start, never replayed. Each command ends in one
status: `ok`, `error`, `dry_run`, `expired` (no orchestrator claimed it within ten minutes) or
`rejected` (unreadable or invalid; moved to `commands-rejected/`, never acted on). The page shows
each command's status, and `GET /api/command?repo=&id=` returns it. A flow3 call that times out is
reported as an error that says flow3 may still be working, so check the flow before retrying.

The snapshot carries each repo's orchestrator liveness and its last tick error. A tick that raises
is logged and recorded, and the orchestrator keeps going.

## Running it unattended

`docs/tower/overnight-settings.json` is the Claude Code settings file used for the unattended
build. Its `deny` rules are advisory: they match command prefixes, and forms such as
`git -C . push`, `env python3 ...` or a script written and then run get around them. The real
control is the sandbox (`allowUnsandboxedCommands: false`). Do not reuse the file without the
sandbox, and do not read its deny list as a guarantee.

## Manage orchestrators

The gear at the start of the top bar opens `/orchestrators`, one card per repo side by side (the row
scrolls sideways). Each card shows whether the orchestrator is running, stopped or errored, its last
tick and last error, whether launches are paused, and how many live flows and open commands it has.
From the card you start and stop it, pause and resume launches, show or hide the repo in this window, edit its
checkout path (`POST /api/repo`, which writes `repo_root` into `control.json` and starts nothing),
and set its colour: pick one of eight colours, enter a custom hex under **Custom…**, or clear it (writes through `POST /api/view`, not `POST /api/repo`).
A path that no longer exists is flagged. The path can't be edited while the orchestrator runs, because
the running orchestrator keeps the old path in memory: stop it first. **Add repo** registers a repo by
name and path, even one flow3 has never run. When this Tower was started without start/stop support,
the page shows the exact `up --live` command to restart it with. A repo chip's menu keeps only the fast
actions (hide/show and **Only show** for this window, pause/resume, start/stop once the path is known), the colour picker, and an **Open orchestrator** link
to that repo's card. The chip shows the repo's colour behind its name; a custom colour looks the same in light and dark mode, and its text is black or white, whichever reads better.

**Remove** takes a repo off the board (`POST /api/repo/remove`). It needs a stopped orchestrator, no live
or unreadable flows and no open commands, and asks you to confirm. Nothing is deleted: its folders move to
`~/.claude/flow3/_removed/<repo>-<time>/`. To restore it, move `flow3/` back to `~/.claude/flow3/<repo>`
and `tower/` back to `~/.claude/tower/<repo>`. A repo comes back by itself if flow3 runs in it again.

## Monitor

The console icon beside the gear opens Monitor. Its sub-tabs are Disk, Running, Lineup and Timings, at
`/monitor/disk`, `/monitor/running`, `/monitor/lineup` and `/monitor/timings`. `/monitor` opens Disk.
Disk sizes are measured only when Disk is opened. Running and Timings use the snapshot that every page already loads, and the check queue shown on Lineup is also read by the Board's Queue link.

- **Disk.** The size of each flow's worktree and state, so you can see what to clean up. Sizes are
  measured with du and kept for ten minutes in disk-cache.json. Gone rows are collapsed behind a count,
  which also says how many are not finished.
- **Running.** Flows with status running in the repos this window shows, not those waiting on you or at the merge
  gate, so its number can differ from the live flows count on an orchestrator card. A running flow with
  no live process is marked "no live process". Flows that could not be read are listed separately. The
  orchestrator list shows each repo's orchestrator as running, running (with an error), errored or
  stopped, with its last tick and last error, and an "Open orchestrator" link to its card.
- **Lineup.** Shows the per-repo check queue: running checks
  first, then waiting checks in the order they will be granted (a merge-gate check, badged `gate`,
  goes ahead of older normal ones). Inside a class, moved checks come first, then the rest by score,
  highest first (#1131): the ticket's priority, plus the boosts its last answered card carried, plus 35
  points for every 120 s waited; a check with no ticket counts as 30 plus its wait. Each row gives the
  position, the flow it belongs to (`#issue title`, linking to its page) or else the check label and
  worktree folder, how long it has waited or run, and for a waiting check `score N`, its score now. The
  position and `behind` text count only checks of the same repo's queue. The ticket page's Overview tab shows one line when its flow has a check queued: `Tests: running for 3m 0s`
  or `Tests: waiting, 2nd in line (behind #670)`. It reads `GET /api/check-queue` every 5 seconds,
  which calls `check_queue.status` (the queue's own reader and ordering) and matches a ticket to a flow
  when the ticket's worktree and the flow's recorded worktree are the same path after `realpath`.
  The answer is cached for about 2 seconds, is separate from `/api/snapshot`, and never includes a
  pid. The server never writes ticket files itself; `status` removes tickets of dead processes, which is
  the queue's own housekeeping. Hiding a repo hides its checks too, in this window; a check with no matching
  flow is hidden when its `<owner>.<name>` key ends in a hidden repo's name.
  **Moving a waiting check.** A waiting row from a repo Tower has a checkout for shows Move to front, Up
  and Down. A move is a `check_move` command in Tower's command log (`POST /api/check-queue/move`); the
  repo's orchestrator runs it by calling `check_queue.move`, which does the whole edit under the queue lock:
  it checks the ticket still exists with the same enqueue time, is not running, and is not an old-format
  ticket, then writes only the ticket's `band` and `order` fields (never `priority`, which is shown as
  `gate`). A check moved past a merge-gate check takes that gate band, so the page asks first, and also warns
  when the check has waited, or its typical run time is long enough, that moving it behind others could
  run into the wait ceiling. A moved check shows a `moved` badge. Only the moved check changes place: because
  unmoved checks reorder by score as they wait, the move also pins the checks of its band ahead of it (they get
  `band` and `order` and show the `moved` badge too), and later checks sort by score behind them. A move or pin
  cannot be cleared: moving again only reorders (and can pin more). It ends when the ticket leaves the queue (its
  check finishes, or its waiter gives up or dies), and a later run of the check is unpinned. The same edit is available from the
  terminal: `check-queue.py move <ticket-file> --to front|up|down` (`status` prints each ticket's file name).
  A dry-run Tower records the command and moves nothing. A waiter that vanished or started in the meantime
  is refused with a plain reason; nothing is ever removed.
  **Short lane.** Checks in a repo's short lane (its own queue, key `<owner>.<name>.short`) are listed with a
  `short` label and can be moved within that lane like any other waiting check; the short lane's limit is set
  in `flow.yaml` (`check.max_concurrent_short`) or the environment (`CLAUDE_CHECK_MAX_CONCURRENT_SHORT`),
  not from Tower.
  **Concurrency limit.** The lineup header shows each repo's limit and where it came from. When the limit
  comes from the per-repo file or the default, you can set it to 0 to 8 (`POST /api/check-queue/limit`, a
  `check_limit` command that calls `check_queue.write_repo_limit`). It is read-only, with the reason, when
  `CLAUDE_CHECK_MAX_CONCURRENT` or `flow.yaml` decides it, or when the repo has no `origin` remote. Saving 0
  warns first that checks then bypass the queue. A new limit applies to checks queued after the change,
  not to checks already waiting.
- **Timings.** Read-time figures and the slow-read badge; see [Timings](#timings).

## The tabs

- **Stop recovery buttons.** A stopped ticket's stop shows the blocked need, the blocked spec files, the
  worktree and the check log (opened on demand). On an `other_file` stop, the buttons are:
  **I fixed it, resume** (replaces plain Resume whenever the stop is blocked; refused with the reason
  when nothing changed in the worktree), and **Release spec files and resume** (shown only when the stop
  is `other_file` and names at least one spec file; it releases exactly those files for one attempt, and
  flow3 refuses any `protected_paths` file). Plain **Resume** remains on stops without a block.
  The release button stays visible in that case too. If flow3 refuses the release (the files were already
  released for this stop and the tree is unchanged, or a file is protected), the refusal is shown in the
  Tower receipt; the server decides, not the button.
  A worktree with uncommitted changes is refused by a plain resume until the changes are committed:
  the stop shows **Commit and resume** (flow3 `resume --commit`). When the stop also qualifies for release,
  the same prompt offers **Commit, release and resume**, which commits the changes and releases the named
  spec files for one attempt; the button text names those files. A release ends at the next dirty stop, so
  it must be asked for again there. Protected files in the dirty list are marked "(protected)" and are
  shown. The one exception: after a dead driver (the stop follows a driver that died while running, or an
  agent was stopped by the commit), **Commit and resume** refuses protected files and lists them; commit or
  revert them by hand in the worktree, then resume. Tower's Commit and resume shows that refusal in the
  receipt; it does not hide the button.
- **Needs you.** One collapsible row per ticket. One ticket is **selected**, outlined in blue and open. It keeps its place in the list while every other row follows the server's order live. Clicking or typing in another ticket's body, or opening it, selects that one instead; it stays where it is, and the one you were on stays open. With nothing selected, the first ticket you have not set aside is selected and scrolled to the top. Sending a reply, a merge decision or a resume frees the selection, as does collapsing the selected ticket, which sets it aside for this browser tab (it takes its ranked place as a one-line row tagged "set aside"). A set-aside ticket re-expands when new work arrives on it, but does not take the selection from another ticket. If the selected ticket leaves the list without you doing anything, it stays, greyed, until you collapse it. The selection survives moving between Tower's pages and is cleared by a browser refresh. Picking an option keeps that card at the top, folded, with its comment box; "Use ..." and your own answer scroll to the next open question (or the reply box). The tag row shows repo pill, stage,
  epic, tags, and a summary like "2 questions · waiting 5m". Each row expands to show option mini-cards
  (label, Recommended badge, consequence, a red **Risk** box when the option has one (never cut), option impact, affects chips, a vote tally such as "2 for, 1 against,
  1 prefer another, 1 no view" (the last two are omitted when zero) that opens the reasons, Select this option) and similar
  decisions. Recommended is marked but never pre-selected; Select this option only drafts your pick. A picked card folds and keeps an optional comment box; the comment is sent with the pick, and anything already in **Write my own answer** becomes it. Words you
  type on a card count as that card's answer as you type; the card folds only when you press "Use ...", and a
  folded card shows the question, your pick and "Hard to undo" where it applies. It opens again to change it. The last box on every
  card is **Write my own answer**. **Reject** hides an option from the card; it is listed at the end with
  **Restore**. Rejecting is only a view filter in this browser and is never sent. A row you send something from (reply, merge decision or resume) moves at once to an **In progress**
  list at the bottom. It comes back if the command fails, or if the ticket is still waiting 30
  seconds after the command finished, at its ranked place. A row that leaves the list is removed, unless it is
  the selected one. The server orders the list by score, highest first
  (`scripts/flow3/score.py`): the ticket's effective priority (inherited from tickets that require it), plus an
  age bonus `5*(2^days-1)` for days waiting, plus up to 30 for a card that arrived within 10 minutes of your last
  answer to that ticket, plus 10 for a merge gate, plus 100 for a broken merge (a stop at the merge or merge
  gate stage). Each part is a whole number, rounded half up. Ties go to merge gates, then questions before
  stops, then fewest open cards, then longest waiting. An answer is a reply, an answer, a merge, a send back or a
  resume you started; Tower's own automatic resumes (`resume --auto`) do not count. Nothing is sent until **Send reply**, which
  sends every pick and anything you typed or dictated as one reply. A card your words contradict stays open, and
  you can send with some cards unanswered. **Write my own answer** has a Select this option button that only folds the card: what you type goes with Send reply (`<id>: <words>`). Words that settle the question close the card and are kept verbatim. A question, a doubt or anything undecided does not answer it: the question is put again, with the same id, rewritten and re-judged in light of your words, and says what changed; it stays open (three rounds per card, then answer it). A reply shows its receipt when the orchestrator has run it: for
  each card, your own words or the option you picked, and how it was taken (option chosen, your words read as an
  option, passed on as written, not clear enough, a follow-up question, or asked again with your feedback). The
  receipt stays while the follow-up or check card is open in the same row; if the row leaves the list and returns, the
  card itself quotes your words. After sending, picks are cleared only for cards the receipt says were
  answered; words on cards still open are kept, and the card says it was sent but left open. A check card says what was
  heard instead ("This is what I heard: ..."). Merge gates offer
  merge, send back and stop; a conflicting one offers update from main instead of merge. The repo chips at
  the top choose which repos this window shows ([Window views](#window-views)): a repo it hides is not listed,
  counted in the title or notified by it, whatever its priority, stops and orchestrator notice included. Every
  chip, shown or hidden, shows how many of its unblocked tickets need you, and nothing at zero. Similar past
  decisions load for the first 3 tickets of each repo. Monitor's Timings and its slow-read badge are the exception: they cover every repo, hidden ones included, because they describe the machine. Each tab has a search box to find a ticket by number, text or state.
- **Finished.** An entry whose issue is closed (from the saved issue states above), or a stop of class
  `merge` whose reason says the pull request is already merged, is finished work: it is not a row in Needs
  you and is not counted, but is listed in a collapsed **Finished** group under the list with the reason. An
  issue whose state is unknown stays in the list. **Put away** is on every card, not only finished ones. It runs
  `flow3 abandon` through the orchestrator, and nothing is put away by itself. It opens a confirmation first: the
  confirmation lists what is dropped (open questions, open steps, agents that will be stopped), and it asks first what
  happens to any issue waiting for your yes. It says which queued tickets wait on this one. The confirmation has a
  button that also drops steps, for when the open steps are no longer needed. After a put away, the ticket leaves the
  queue and is not relaunched; its pull request, worktree and branch stay. The issue stays open unless you tick **Also
  close issue**, which is unticked each time and names the queued tickets that closing would let start; if the close
  fails, the flow is still put away and the card shows the error. The button is off while a merge command or an
  unverified agent is still running. A new run for the issue reuses that
  worktree and branch, so it starts on the abandoned work; for a fresh start, remove them first with the
  `git worktree remove` and `git branch -D` commands that `abandon` prints.
  A flow with a live driver is refused and nothing is moved. The group still shows a `merged-elsewhere` command to copy
  where it applies. `GET /api/snapshot` carries these entries in `needs.finished` and their count in
  `counts.needs_finished`.
- **Waiting on another ticket.** A stop of class `dependency` waits on another ticket, not on you (#1397): it
  is not a row in Needs you and is not counted, but is listed in a collapsed **Waiting on another ticket** group
  under the list, naming the ticket that would unblock it ("Waits on #N, which is not merged yet"). It has the
  same confirmed **Put away**. `GET /api/snapshot` carries these entries in `needs.waiting` (each with
  `waiting_on`, the blocking issue or null) and their count in `counts.needs_waiting`.
- **Readable stops.** A stop card (in Needs you and on the flow page) leads with plain wording: a headline,
  what happened, a recommended next step and the choices you have (#1396). The class wording comes from
  `scripts/flow3/stop_copy.py`, one entry per stop class plus `driver-died`, worked out when the stop is read, so
  stops already on disk get it too; reading a stop never makes a model call. It never quotes the raw reason, a log
  or a path. A check stop's wording depends on what flow3 recorded: no fix tried, no fixer could be started, how many
  fix rounds ran, fixes a judge called for, or neutral wording when the record is missing or not recognised. The card
  lists up to five failing test names, with "and N more" (or "and at least N more") for the rest. flow3 stores up to
  10 names per stop. Stops recorded before this change list none. The wording still never quotes the raw
  reason. The raw
  reason, worktree, last refused attempt and evidence are under a collapsed **Details**. A class with no wording
  gets the generic headline "This ticket stopped". The field is `copy` on the stop's Needs you entry and on
  `stop` in the flow detail. A stop may instead carry a card of its own (#1420), which flow3 writes when the ticket
  stops: **Why it stopped**, **Why it matters**, **Your decision** and **Recommended**, with the reason. flow3 writes
  most of these from fixed text; for a stop it has no wording for, one small model call writes it (see "When a flow
  stops" in `docs/v3/USING.md`). A card written by a model can quote the stop's facts. The field is `card` beside
  `copy`, null when there is none.
- **Ways forward.** A stop card in Needs you shows one row per action the stop carries, each with what it does, and
  marks the recommended one (#1398). The actions come from one closed table, `scripts/flow3/stop_actions.py`, by
  stop class; a stop may add its own entries from the same table, and what a button does is always the table's to
  say. The kinds are: **Recheck**, which runs `flow3 recheck` (the fast check again in the worktree, no model call,
  no resume) and then shows "passes now, ready to resume" or "still failing" with the first errors; **Resume**;
  **Resume with a note**, which saves your note with `flow3 say` (a direction that binds every later step) and then
  resumes, and neither saves nor resumes when the flow cannot be resumed now (it is not offered for a dirty tree or an
  unfinished git operation); **Raise this ticket's limit**, on a budget stop only,
  which asks you to confirm the amount and runs `flow3 raise-budget` for this ticket (`flow.yaml` is not edited and
  the ticket is not resumed); **Copy a Claude prompt**, a prompt with the stop's facts, the worktree, the flow folder
  with its logs and the last recheck's errors, which asks for a fix and a commit but no resume, merge or push; and
  the confirmed **Put away**. An action Tower does not know is shown without a button, and the server refuses to run
  one. When commits were made after the stop, the card says its suggestions are older than the code and puts Recheck
  first. A dead driver or a held stop offers no Recheck and no note; a held ticket is refused by the orchestrator
  before its note is saved, as `resume` is. In dry run these only record the flow3 command. The Needs you entry
  carries `actions`, `made_at` (the commit the stop was made at, or null), `recheck` (the last result for this stop,
  or null) and `flow_dir`.
- **Say it in your own words.** Every card in Needs you takes typed text (#1398). Question cards read a typed answer
  as before. On a stop, **Or say what to do** sends your words to `flow3 read-note` (one small model call), which
  reads them into one of the card's own actions; the card shows what was understood and what the action does, and
  nothing runs until you confirm it. **No, just save my words** keeps them instead. Words that name no action, or
  that could not be read (a dead driver, the usage limit, a spent budget), are saved with `flow3 say`, and the next
  step gets them when the ticket resumes. On a merge gate or a finished card the box only saves the words, and says
  so: typed text never merges and never sends a ticket back. When the stop's card has a suggestion, **The model
  suggests** shows it, and **Use as a starting text** puts it in the box after anything you typed; it sends nothing.
  Words that started from a suggestion are never saved on their own: if they name no action or cannot be read, the
  card says that nothing was saved.
- **Out of date.** A stop whose worktree has commits after the HEAD recorded when it stopped says so at the top
  of its card: "The code has changed since this stopped: N new commits" (#1395). The count is
  `git rev-list --count <stopped head>..HEAD` in the flow's worktree; when stop.json has no usable head, it
  counts the commits made after the stop time instead, and when neither can be read the card says "new
  commits" without a number. This is not the Board's age-based `stale`. The fields are `stale` and
  `commits_since` on the stop's Needs you entry (from `flow3 inbox`).
- **This card isn't helping.** Every expanded card has a **This card isn't helping** button that opens a
  one-line box ("What would have helped?", at most 500 characters). Saving appends one JSON line to
  `$TOWER_HOME/card-feedback.jsonl` with the time, repo, issue, card kind, your text and a snapshot of the
  card as the page showed it (a snapshot over 64 KiB keeps only its size). It goes through
  `POST /api/card-feedback` with the usual token and is never sent anywhere else. List the notes with
  `python3 -m scripts.tower feedback`.
- **Board.** One card per ticket, in the column where the ticket is now. The columns, in order, are
  Not started, Error, worktree, plan, spec tests, implement, review, fix, ship, merge gate, merge and done.
  A ticket with several runs has one card, for its newest unfinished run, so a rerun of a finished ticket
  sits in the stage the rerun has reached. A run in a stage the Board does not know sits in worktree.
  - **Not started** holds tickets that have no run yet. Click its heading to fold it; the browser remembers
    that. While it is folded, a filter that matches a ticket in it opens it for as long as the filter is on.
  - **Error** holds only tickets whose launch failed with no live run, and tickets flow3 judged not to be for
    it. Any other stopped run stays in the column of the stage where it stopped, with the Problem marker, so
    you can see how far it got.
  - **Epics** are not shown while their tickets are being worked on. An epic that is ready to close sits in
    merge gate with a **Close epic** marker and its close button. A closed epic has no card, not even in done.
  - **done** holds finished tickets, including those finished without ever having a run. Those over a day old are left
    out and counted ("N older done"); they appear while searching.

  A card shows at most one **marker**, which says what the ticket waits for:

  | Marker | Meaning |
  | --- | --- |
  | ⊘ Blocked | An unmet requirement holds it back. With one blocker, the marker links to it; with several, click it for the list. |
  | ! Problem | The run stopped, or the launch failed. |
  | ? Decide | A question waits for your answer. |
  | ⇄ Merge, or Close epic | It waits at the merge gate, or the epic can be closed. |
  | i Review | There is something for you to read. |
  | ☐ Your turn | The ticket has steps only a person can do. |

  Blocked wins over every other marker. Beside the marker, grey **tags** add facts that ask nothing of you:
  `Blocks N`, the epic (a link), a hold, a shutdown wait, "Not restarted" with the reason, "not for flow3", and a
  stop that needs nothing from you ("Stopped, already finished" or "Stopped, waiting on #N").

  Cards are in the order Tower would launch them: highest effective priority first (the number after
  inheritance), then oldest first. Click a card to open its ticket page, where you also change its priority.
  The line **N need you** counts the tickets of all repos this window shows that need you, whatever the filters say. With no
  other filter set, **Needs me only** shows the counted tickets that have a card. It leaves out blocked tickets,
  because their blocker comes first. A ticket that needs you but has no card (an epic that was not made by a split
  and is not ready to close, or a closed split ticket that Tower has marked done and whose proposed issues still
  wait for your answer) is counted too, and the line names it beside the number, with a link. A split ticket that
  only waits for Start is in neither, so look for its **Start** button in Not started.

  **Filters:** search, **Epic**, **Minimum priority** (a slider and a number box, compared with the effective
  priority), and the checkboxes **Needs me only**, **Blocking** and **Blocked**. A ticket must pass all of them.
  They are kept in the page's address, so a reload, a bookmark or the way back from a ticket keeps them.
  **Clear filters** removes them all. When nothing matches, the Board names the filters that are on.

  To add a ticket, ask Claude to add it to Tower (see "Add a ticket").
  A link reading `Queue: N running, M waiting` opens Lineup. Pause a repo from its chip: it stops new launches only. Running flows and their self-heals carry on, and
  unpausing the repo lifts it.
  **Hold** is different. It parks running flows at their next step, blocks launches and heals of the tickets
  it covers, and lasts until released. Hold a ticket, an epic's members, or the whole repo from its control
  (the Hold button on a Board card or ticket page, the repo chip's Hold all flows button, or the ticket row). The
  control asks first, lists the tickets it covers, and shows Held with a Release button while a hold is on.
  Terminal equivalents:

  ```sh
  python3 -m scripts.tower hold 629 --repo claude-helpers --reason "waiting on API review"
  python3 -m scripts.tower hold --epic 600 --repo claude-helpers
  python3 -m scripts.tower hold --whole-repo --repo claude-helpers
  python3 -m scripts.tower release 629 --repo claude-helpers
  python3 -m scripts.tower release --epic 600 --repo claude-helpers
  ```

  A hold is a flow3 hold (`docs/v3/USING.md`, "Holds"), so Tower places and lifts it through the same store.
  Tower queues the command and the repo's orchestrator runs it, so nothing is held until an orchestrator has
  picked it up, and in dry run (the default) nothing is held at all. A release also resumes every held flow that
  no hold covers any more, including ones an earlier release left stopped. To hold at once without an
  orchestrator, use `flow3 hold`. The command's receipt shows the end of flow3's output, which names what was
  resumed, what is still held and what failed.
  A held flow still shows its questions, merge gate and other stops in Needs you, with a Release button. The
  `held` stop itself is hidden while a hold covers the flow; if the hold is gone and the flow is still stopped,
  it shows in Needs you and raises an alert. A whole-repo hold also covers queued tickets that have no flow yet.
  A card under a placed hold that still waits on an answer stays in its stage column with its marker, and
  Needs you lists its question, gate or other stop.
  Pause and hold stay separate: resuming a paused repo does not lift a hold, and releasing a hold does not
  unpause a repo. Search a ticket by number or text; old done tickets appear while searching.

**Search syntax (Needs you and Board):**
- `#12` or `12` matches issue numbers by prefix (`#123` matches, `#112` does not); digits never match titles.
- `status:`, `stage:`, `repo:`, `epic:` and `kind:` match inside that one field (substring, case-insensitive).
  On the Board, `stage:` matches the column: `stage:not_started` (or the older `stage:queued`) finds Not started,
  and `stage:error` finds Error.
  Needs you `status:` values are `waiting_human` (questions), `merge_gate`, `stopped` (stops), `launch_failed`,
  `ready_to_close` and `human_steps`. Needs you `kind:` values are `decision`, `merge`, `problem`, `information` and
  `your_steps`. A human-steps entry has status `human_steps` and kind `your_steps`, and it matches `status:waiting_human`
  too, because that is the status the Needs you page uses for it. Board has no `kind` field.
- `requires:N` finds tickets that require #N; `required-by:N` finds tickets that #N requires. The number
  is exact (`#N` also works). Board only.
- Priority is not searched (`priority:` has no field); use the Board's **Minimum priority** slider instead.
- Other words match title, stage, repo and epic; Needs you also searches kind, status, and reason.
  Matching is case-insensitive and treats `_` as a space (`merge gate` matches `merge_gate`).
- Every word must match (AND). A space works for `_`.
- Search never shows a repo this window hides. The status line shows how many items match, and on Needs you how many urgent items are hidden.
- Both pages keep their search and filters in the page's address, and a [quick filter](#quick-filters) can save them.

**Words Tower uses:**
- **Ticket**: one GitHub issue Tower holds. It has one Board card and one page.
- **Flow**: one flow3 run of a ticket. A ticket can have several.
- **Stage**: how far a run has got (plan, implement, review and so on).
- **State**: where the ticket is in its life: not started, running, done, or ready to close (epics).
- **Needs you**: the ticket waits for something only a person can do.
- **Not started**: Tower holds the ticket and no run has begun.
- **Blocked**: one of its requirements is not met yet.
- **Blocking**: another unfinished ticket waits on it, and it is not itself blocked.
- **Held**: a person placed a hold on the ticket, its epic or its repo.
- **Error**: the Board column for failed launches and tickets that are not for flow3.

- **Ticket page.** Clicking a Board card opens `/ticket/<repo>/<issue>`. Every ticket Tower holds has one,
  with or without a run. The header is the same on every tab: the title with a link to the GitHub issue, the
  priority and its control, the state and stage, the cost over all runs, what it requires, what it is blocking,
  its epics, and the hold control. Links to other tickets open their pages, or GitHub when Tower does not hold them.
  - **Needs you** has the same cards and buttons as the Needs you page, and the number of open ones in its
    label. When this window hides the ticket's repo, the tab says so instead of showing cards, and offers
    **Show this repo**, which shows it in this window only.
  - **Overview** starts with **This run**: stage and status, time in state, total time, cost, and the queued-check
    line. Below it are the **Requires** (**Members** for an epic), **Required by** and **Related** lists (met
    requirements are struck through; an empty list is not shown), then a strip of the stages with duration,
    cost and review rounds, questions, checks with a viewable log and the check-queue wait, heals and stops
    (with the resume command), model calls grouped by stage (collapsed), and the worktree, branch, PR and head
    commit with copy buttons.
  - **Journal** has the run's timeline of state changes and its journal, newest first.

  The page opens on Needs you when something is open there, else on Overview; the tab is kept in the address
  (`?tab=needs`, `overview` or `journal`). When a ticket has more than one run, **Run** picks which one the
  page shows (`?flow=<name>`). An old `/flow/<repo>/<flow>` address goes to the ticket's page with that run
  picked; a flow Tower cannot match to a ticket keeps a plain page of its own. Clicking a notification opens the
  ticket's Needs you tab. Times read relative; hover for the
  exact time. The page reads `GET /api/flow?repo=&flow=` and `GET /api/flow-log?repo=&flow=&name=`,
  both read-only: neither creates anything under `FLOW3_HOME`, and a log is served only from that
  flow's own `checks/` directory (last 256 KB; any other name is refused). Limits: events carry
  no check duration, so it is estimated from the previous event and shown with a `~`; the issue
  link is derived from the PR URL, so a flow with no PR yet shows no link.
- **Precedents.** Your past answers per repo, with whether you took the recommendation, and a hit
  rate per kind of question.

**macOS alert.** This alert is sent only by a Tower started with the `up`
command, on the Mac that runs it. It covers all five kinds of needs-you item (decision, merge, problem, information and your steps, which
say "has steps for you"), and the first poll sends one summary of what already needs you. After that, each new item is
announced once, up to one poll late. When more than 3 new items arrive in one poll, one summary with the count is sent instead. Items in a repo that the saved Default filter leaves out never alert, whatever any browser window shows; before any filter was saved, a repo with `shown: false` in `view.json` never alerts ([Window views](#window-views)). A "not for flow3" stop is listed in Needs you
and counted in the tab title, but it never alerts.

**In the browser.** After you click **Enable notifications**, each open window also raises a browser notification
when a repo it shows gains an item. The tab title counts what needs you in the repos the window shows:
`(N) <filter> · Tower` under a saved filter; on Default `(N) Tower`, or `(N) alpha · Tower` when it shows exactly one
repo; at zero the `(N)` is left out. The browser polls `/api/snapshot` every 5 s, with no
WebSocket or SSE.

### Error messages

Every error Tower shows has the same two buttons (#1564). Validation hints, warnings and stop cards are not
errors and keep their own controls.

- **Copy Claude prompt** copies a shell command: `cd '<folder>' && claude '<prompt>'`. The folder is the ticket's
  worktree, else the repo checkout, else `$TOWER_HOME`; an error in Tower itself uses the claude-helpers checkout.
  The prompt says what Tower was doing, the error, the ticket or file involved and what to look at first, and
  tells Claude to explain before it changes anything. Tower runs nothing itself. When Tower knows no folder, the
  command has no `cd` and the page says so: run it from the right folder. When the browser refuses the clipboard,
  the command is shown so you can copy it by hand.
- **Dismiss** only hides the message in this page. It comes back when the error clears and happens again, when its
  text changes, or when the page reloads. It never unblocks anything: a control the error disables stays disabled,
  and "orchestrator not running" stays in place.

**Look at the command before you paste it.** The error text goes into your shell history and the Claude session.
Tower replaces its own token, a user name or password in a URL, `Bearer` values, and keys that look like GitHub's
or start with `sk-` with `[redacted]`. A secret of any other shape is copied as it is.

**Damaged settings files.** When `view.json` or `control.json` under `$TOWER_HOME` can't be read, each page shows an
error that names the file. Tower only reports it and does not repair or change the file. What Tower holds back until
you repair it, and how to recover, is in [When a settings file is bad](#when-a-settings-file-is-bad).

## Suitability check rows

When flow3 checks a new ticket and it is not something flow3 should run, the ticket gets a row in Needs You
instead of a build. This is the suitability check (ADR-0031), not a fit check.

- **Not for flow3** (tag "not for flow3", heading "Not something to run in flow3"): the ticket is an experiment,
  investigation or human action. The row shows "Looks like: <kind>" in the expanded block, with "Why:" and
  "Try instead:". A declined ticket shows "You chose not to build this" instead.
- **Copy prompt**: copies a prompt for continuing the work in Claude outside flow3.
- **Run anyway**: starts the flow anyway (`python3 -m scripts.flow3 run-anyway <issue> --text-sha SHA`). It is offered only while the
  flow is stopped as `not_fit`, and it uses the hash of the text you saw.
- **Remove from queue**: drops the row (`python3 -m scripts.flow3 remove <issue>`). Offered only for a stopped `not_fit` flow.

A row stays until you remove it. Tower never removes it automatically, even when the GitHub issue is closed.

When the check cannot tell, the row asks "Should flow3 build this?" with **Build it**, **Don't build it**, or your
own answer. Your answer applies only to the text the check judged; if the ticket changes, the check runs again.

## Human steps rows

A ticket whose issue has a `## Human steps` checklist (see [the flow3 guide](../v3/USING.md#human-steps)) shows
the steps on its row and card. The row says **your turn (n/m)** on the board, where n is the steps done or
dropped and m the total (plain **your turn** while only the panel waits), and the collapsed row says "3 things for you to do, 1 done" (3 is the total). Expanding it shows
one count line, "1 of 3 done". A step dropped as no longer needed counts as finished and is named:
"2 of 3 done (1 dropped)". The row, the card label and the checklist use the same count. A stopped card shows
the checklist too when expanded.

Each step shows what to do, what to bring back (**Bring back:**), and its timing: **before the build** (the
default) or **before the merge**. Each open step has:

- **Done**: a step that asks for something shows a "paste result here" box with "Paste the result to finish",
  and **Done** works once there is text in it. A result is kept on this machine only. The box says "Don't paste secrets. This stays on this machine. It goes to this ticket's plan and build, and nowhere else. On a steps-only ticket the box says nothing will use the result."
  A private key or a GitHub token is refused. Tower does not show a stored result again.
- **Do it with Claude**: copies a prompt with the step and the ticket. Claude shows you what it will record and
  waits for a clear yes. It then records the step with one command, which you can also run yourself.
- **Drop...**: asks for a reason. On a steps-only ticket, dropping the last step also asks whether the ticket is
  **Finished** or **Not happening**.

A box ticked on GitHub shows "ticked in the issue". The step stays open until you click **Done** once.
A step removed from the issue stays, marked "no longer in the issue", until you drop it. A done step can be
**Reopen**ed while its gate has not passed.

While a ticket waits on its steps or at the merge gate, the checklist refreshes from the issue about every two
minutes. `step list` refreshes it at once.
An edit to the issue adds steps and never completes or removes one, even while the ticket waits for you before
the build or at the merge gate.

**The steps panel.** It is asked when the check found steps the checklist does not list (on a `mixed` ticket
too), or when a ticket with listed steps is an errand, or the check cannot tell, or the body is only the
checklist. The panel asks **Is there also something to build?** with **Build it**, **Only these steps**, and **Don't build**, and
**Confirm**. The check's extra steps appear in "The check found these steps", which you can keep or remove. A
checklist-only ticket skips the check and goes straight to the panel. The answer applies only to the ticket
text it was asked about.

## Merge gates

Expanding a merge-gate card shows a recap above the buttons:

- **Merge checklist.** A ticket with human steps shows the steps before the Merge button. While a step is
  open, Merge is off: "Merge is off: 1 step left for you". Steps done here appear with their timing.
- **Changed-code warning.** A step done before the merge is kept. If the code changed since you did it, it shows
  "The code changed since you did this". It is only a reminder: you can merge anyway, or use **Reopen** and do
  the step again, which means pasting the result again. Nothing is sent by this warning.

- A verdict. Red: the base branch already has a commit naming the issue, or the branch conflicts with it.
  Amber: review findings left unfixed, a failed check, a branch that moved since ship, or something that
  could not be worked out. Green: none of these was found, which is not proof the branch is safe.
- Commits behind and ahead of `origin/<base>`, conflicting files, the date the branch last had the base,
  the last commit date, cost and the pull request.
- Unfixed review findings, in the verdict box, grouped into problems in plain words with a report count;
  finding ids are under **Technical details**. flow3 writes the grouping with one model call at ship and keeps
  it only if it lists every finding exactly once. Without one (an older flow, or a failed call) each finding is
  its own bullet.
- What changed, the check results, fixed findings, anything deferred or decided, and the files changed.

**Issues waiting for your yes.** flow3 files nothing you did not ask for (#1290). Issues it wants to file are listed
above the buttons, each with its reason, any open issues with a close title, and the choices: start now, blocked by this
ticket, for later, or leave. The recommended choice is tagged and nothing is preselected; **Use the recommended choice
for all** fills the rest. **Confirm merge** stays off until every one has a choice. If filing one fails, the merge does
not go ahead, and the item shows the error so you can retry or leave it. A flow that stopped early shows the same list
on its stop card with **Save these choices**, and **Put away** stays off until they are saved.

"Start now" puts the issue in this queue and Tower starts it when a slot is free. "Blocked by this ticket" queues it with
this ticket in its `requires`, so it waits until this ticket's work is merged. An issue that is already queued keeps
what it waits for and gains this ticket.

**Stopping a ticket others wait on.** A ticket is released only when the work of what it requires is merged (closing
it unmerged does not release it unless `deps.strict_closed: false`), so stopping or putting away a ticket leaves the
ones that require it waiting. **Stop** and **Put away** name them before
the confirming click.

**Conflicts.** A card whose branch conflicts with its base has no Merge button; Send back and Stop stay, and
**Update from main** (the button names the base) takes Merge's place. It merges the base into the branch, runs the
check, pushes and returns to the merge gate. Clear conflicts are settled without asking; where the two sides disagree
about behaviour you get an ordinary question card, and the merge finishes with your answer. The gate then lists the
conflicting files and how they were settled. It never merges the pull request.
`flow3 merge --merge` on the command line is unchanged: it still tries to resolve conflicts itself.

**Copy** in a card's header opens Claude in the worktree with a first message naming the ticket and the gate,
stop or questions it is at.

It is read from the flow's records and the local checkout. Tower calls no forge and fetches nothing, so the
comparison is only as new as the "last fetched" time it shows.

A merge-gate row shows the short sha it will merge (the first 7 characters of the recorded head). Merge
checks that the branch has not moved since you looked. The check covers moves made before the decision is
handled; the merge stage may still merge base into the branch before merging, so the merged commit is not
guaranteed to equal the sha on the card.

- **A refusal says "decide again".** Tower refused the merge, and the row shows the command error, for example
  "#N's branch moved to X since the decision (was Y); decide again". The same "decide again" ending is also
  used when the flow was replaced or has left the merge gate. The card keeps showing the recorded short sha.
  Look again and decide again.
- **If it keeps repeating**, the branch no longer matches the shipped commit, for example after a commit you
  added by hand at the gate. Deciding again will not help, because the recorded head changes only when flow3
  ships. Use **Send back** with notes instead: it re-runs the flow, re-ships and records a new head.
- **The card warning** "The branch changed since you looked. Review it again." appears only when the recorded
  head or flow changes while **Confirm merge** is open. In that case nothing is sent. It does not appear after a
  refusal.
- **A row with no recorded head** shows "Not checked: no recorded head" and merges unchecked.
- **Send back and Stop are not blocked by a moved branch.** They work whatever the branch has done.

## Develop the web app against the Python server

Run the Python server as above (dry run is fine), then in another terminal:

```sh
cd tower-web
npm run dev
```

Open `http://127.0.0.1:5173/#<token>`, using the token from `python3 -m scripts.tower token`.
Vite serves the page with hot reload and forwards `/api` to `127.0.0.1:8787`. The proxy rewrites
the Host and Origin headers so the server's loopback checks pass. The token check still applies, and
it is what protects the API in dev mode. If you run the server on another port, change the proxy target in
`tower-web/vite.config.ts`.

Checks: `just web-check` at the repo root runs `npm run check` in `tower-web/` (lint, typecheck,
tests, build), and skips with a message when `tower-web/node_modules` is absent. `just check-minimum`
runs the Python side and also runs `web-check` when `tower-web/` differs from the merge base with
`origin/main`. `just check` (the full gate) does not run the web check.

## Timings

Each orchestrator times its ticks and the reads inside them, and the server times each snapshot
build. Records go to `$TOWER_HOME/<repo>/timings.jsonl`, one JSON line each, with `kind` `tick` or
`snapshot`, the repo, the duration in milliseconds and the flow count. Tick records also carry
`read_ms`, the total time spent reading flows in one tick (the tick reads twice, so this is both reads
summed).

**Read times.** The Timings sub-tab shows these lines: `Snapshot: {n} ms` for the last snapshot build (or `Snapshot: not
yet measured`), and for each repo `{repo}: tick {n} ms, reads {n} ms`, with `not yet measured` for
any value not yet recorded.

**Slow-read badge.** A repo's reads are slow when the time spent reading flows in one tick (both
reads, summed) exceeds 10% of `--poll-secs` (default 5, so 500 ms). A slow repo puts an error badge on
the Monitor icon and on the Timings sub-tab; the icon then opens Timings, which explains what to do. The
badge follows the latest check and sends no browser notification. The comparison is strict: a read exactly
at the limit is not slow. Only a running orchestrator is flagged: a stopped orchestrator's last read time
stays in `orchestrator.json` and on the Timings sub-tab but is not flagged.

**`tower timings`.** Prints the last 100 records per repo and kind, and exits 0:

```sh
python3 -m scripts.tower timings
```

The first line says `recent = last 100 records per repo and kind`. Then one row per repo and kind
with the columns `repo`, `kind`, `n` (records in the window), `median_ms` and `max_ms`. The `kind`
column is `tick`, `read` or `snapshot`. `read` is not a stored kind: its rows are the `read_ms` values of
tick records. When nothing has been recorded yet, it prints `no timings
recorded yet` instead of rows.

## Where things live

| Path | What |
|---|---|
| `$TOWER_HOME/token` | the API token (mode 0600) |
| `$TOWER_HOME/view.json` | each repo's colour, and the `shown` flag that the macOS alert and `flow3 inbox` follow only while there is no `views.json` (see [Window views](#window-views)) |
| `$TOWER_HOME/views.json` | the saved quick filters; the macOS alert and `flow3 inbox` follow its Default. Holds repo names: do not commit it to a public repo |
| `$TOWER_HOME/views-history/` | the newest 20 earlier versions of `views.json`; other files there are left alone |
| `$TOWER_HOME/views.v<N>.bak.json` | `views.json` as it was before Tower moved it on from version N; never overwritten |
| `$FLOW3_HOME/<repo>/tickets.json` | the shared ticket registry (Tower and flow3 rows, priorities); flow3 owns it |
| `$TOWER_HOME/<repo>/tickets.json.migrated` | the pre-#675 Tower ticket file, renamed after import |
| `$TOWER_HOME/<repo>/events.jsonl` | the timeline |
| `$TOWER_HOME/<repo>/commands/`, `commands-running/`, `commands-done/`, `commands-rejected/` | queued, claimed, finished and refused commands |
| `$TOWER_HOME/<repo>/receipts/` | what each reply, answer, resume and merge did |
| `$TOWER_HOME/<repo>/control.json` | paused flag and repo root |
| `$FLOW3_HOME/<repo>/holds/` | human holds, one file per scope (`ticket-<n>.json`, `epic-<n>.json`, `repo.json`), written atomically; see `docs/v3/USING.md`, "Holds" |
| `$TOWER_HOME/<repo>/orchestrator.lock` | held while an orchestrator runs |
| `$TOWER_HOME/<repo>/orchestrator.json` | the orchestrator's pid, running flag, last tick and last error, plus `last_tick_ms`, `last_read_ms` and `poll_secs` |
| `$TOWER_HOME/<repo>/timings.jsonl` | tick and snapshot durations (bounded: trimmed to the newest 2000 records once it passes 2500) |
| `$TOWER_HOME/card-feedback.jsonl` | "This card isn't helping" notes, one JSON line each, with a card snapshot; local only (`tower feedback` lists them) |

## When a settings file is bad

A settings file that Tower cannot read, or that is not the right kind of JSON, is never overwritten. What you see depends on the file:

- **`view.json`**: Tower shows default colours and every repo visible. Saves of the view are refused with `Not saved: view.json cannot be read or is not valid`.
- **`<repo>/control.json`**: `Cannot start new tickets: Tower cannot tell whether this repo is paused` is shown for that repo. Tower holds that repo's new tickets and, as when it is paused, its own automatic resumes of stopped flows and its sending-on of answered flows and flows whose human steps are done. Those stopped flows show in Needs you until the file is repaired. Running flows, other commands and flows parked by a shutdown carry on. Pausing the repo or changing its checkout path is refused.
- **`<repo>/precedents-retired.json`**: retiring or restoring a decision fails.

A bad `control.json` also holds that repo's orchestrator at start. On a restart, `tower up` prints `not started: <repo>: ...` for each such repo, and the page shows the same error. After you repair the file, press Start, or restart Tower.

To recover, repair the JSON or its permissions, or rename the file to keep a copy, then try again. A running orchestrator needs no restart. Renaming a `control.json` means defaults apply: the repo is no longer paused, and if no orchestrator is running you must give its checkout path again.

## Rollout: priority numbers (#1129)

Ticket priority became a number 0-100. After this change merges, restart Tower at once with `just tower`,
which rebuilds the web app when its sources changed. If you start it with `tower up` directly, run
`npm run build` in `tower-web/` first. An old Tower or flow3 driver silently reads a number as `normal`
(so a priority-100 card in a hidden repo stops showing), and the same happens after a rollback. Let
running flows finish, or resume them, so their drivers pick up the new reading.

## Rollout: Needs you by score (#1130)

Needs you and `flow3 inbox` order by score (priority, age, quick return, kind, broken merge) instead of
priority first. Events written before this change carry no `human_answer`, so no older card gets the
quick-return bonus, and long-waiting cards gain their full age bonus at once: expect the backlog to jump
up the list. Look at the live top of the list after restarting Tower. A hidden repo no longer shows a
priority-100 card or a stop.

## Rollout: queues by score (#1131)

The check queue (inside each class) and the flow3 model-slot queue order waiters by score instead of by band
and arrival. Score ordering is on at once; there is no flag. Restart Tower with `just tower` so the lineup shows
`score N`. During an upgrade, checks and model calls started by old code still order by band and new ones by
score. Neither can stall the other: in the check queue any up-to-date waiter grants the head tickets, whoever
wrote them, and old waiters already treat such a grant as their turn; in the model-slot queue a slot left free
for 2 s goes to whichever waiter polls it. New waiter files keep the band word, so old runners still read them.
Grants are logged (`granted` events in each check queue's `events.jsonl` and in `<flow home>/slots/events.jsonl`)
so the wait rate can be checked later. Let running flows finish, or resume them, so their drivers pick up the
new ordering.
