# Using Tower

Tower is a local control panel for flow3. It watches every flow3 ticket in the repos you give it,
lists what needs a human in one place, and drives flow3 for you: it launches queued tickets,
forwards your answers, and runs merge, stop and resume commands. It is a proof of concept; read
[REPORT.md](REPORT.md) before trusting it with real flows.

Tower never writes flow3's state itself. It reads `$FLOW3_HOME` (default `~/.claude/flow3`) and
changes things only by running `python3 -m scripts.flow3 ...` commands. Its own state lives in
`$TOWER_HOME` (default `~/.claude/tower`).

## Start it

1. Build the web app once (and after every change to `tower-web/`):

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
   page keeps the token for the browser tab and removes it from the address bar. `python3 -m scripts.tower token` prints the token again.

Stop it with Ctrl-C. Only one Tower may drive a repo at once: a second `up` for the same repo
fails with one line naming the lock.

## Dry run (the default)

Without `--live`, Tower runs in **dry run**. It reads flows, builds the needs-you list, and accepts
your commands, but the flow3 gateway only records the command it would have run; no flow3 process
starts and nothing in `$FLOW3_HOME` changes. The page shows a dry-run banner. Use dry run to check
that Tower sees your flows correctly before you let it act.

With `--live`, every command you give runs the real flow3 command, and queued tickets are launched
as slots free up.

## Add a ticket

```sh
python3 -m scripts.tower add 42 --repo alpha --title "Fix the parser" --priority high --after 40,41
```

`--priority` is `urgent`, `high`, `normal` (default) or `low`. `--after` lists issues that must
merge first. `--epic` tags the ticket with an epic name. The command is queued in
`$TOWER_HOME/alpha/commands/`; the running orchestrator picks it up on its next tick.
`python3 -m scripts.tower status` lists each repo's tickets and pending commands.

## The tabs

- **Needs you.** Every question card, merge gate and stop across the shown repos, ordered by
  priority, then merge gates first, then fewest open cards, then longest waiting. The first three
  are shown in full; the rest are counted per repo. Answer a card by picking an option or writing
  a reply. A reply shows its receipt (each card's state before and after, and the answer recorded)
  when the orchestrator has run it. Merge gates offer merge, send back and stop. The repo chips at
  the top hide a repo's items, except urgent ones.
- **Board.** One column per stage (queued, worktree, plan, spec tests, implement, review, fix, ship,
  merge gate, done, stopped), one card per ticket, with the time in its current state counting
  live. Change a ticket's priority from its card; open a card to see its timeline of state changes.
  Pause a repo from its chip: that stops new launches but leaves running flows alone.
- **Precedents.** Your past answers per repo, with whether you took the recommendation, and a hit
  rate per kind of question.
- **Disk.** The size of each flow's worktree and state, so you can see what to clean up. Each visit
  measures again (with `du`), and the last result is kept in `disk-cache.json`.

The page can notify you when a new item needs you, if the browser allows notifications.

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

Checks: `npm run check` in `tower-web/` (lint, typecheck, tests, build); `just check-minimum` at the
repo root for the Python side.

## Where things live

| Path | What |
|---|---|
| `$TOWER_HOME/token` | the API token (mode 0600) |
| `$TOWER_HOME/view.json` | which repos are shown |
| `$TOWER_HOME/<repo>/tickets.json` | Tower's tickets and priorities |
| `$TOWER_HOME/<repo>/events.jsonl` | the timeline |
| `$TOWER_HOME/<repo>/commands/`, `commands-done/` | queued and finished commands |
| `$TOWER_HOME/<repo>/receipts/` | what each reply did |
| `$TOWER_HOME/<repo>/control.json` | paused flag and repo root |
| `$TOWER_HOME/<repo>/orchestrator.lock` | held while an orchestrator runs |
