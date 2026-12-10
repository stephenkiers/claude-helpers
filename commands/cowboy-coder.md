---
description: Hand a detailed plan to an unattended Opus build agent in its own worktree (permissions bypassed, no sandbox, never pushes or merges)
argument-hint: "[<issue-number> | <plan-file>]"
---

# /cowboy-coder

Take a plan, make sure it is detailed, create or reuse the ticket worktree, and start a separate Claude
session that carries the plan out and writes a report. This session does not build anything itself.

The build agent runs Opus with permissions bypassed and **no sandbox**. Its controls are best-effort:
never describe them as a boundary. It never pushes, opens PRs, comments or merges.

Input: `$ARGUMENTS`

## Setup

```bash
source "$HOME/.claude/scripts/resolve-claude-helpers-dir.sh"
COWBOY="$CLAUDE_HELPERS_DIR/scripts/cowboy-coder.py"
MAIN="$(git worktree list --porcelain | sed -n 's/^worktree //p' | sed -n 1p)"
```

Run the workflow CLI as `PYTHONPATH="$CLAUDE_HELPERS_DIR" python3 -m scripts.workflow.cli`. Shell state
does not persist between calls, so set these again in each block. Build any JSON with `jq --arg` and pipe
values with `printf '%s'`. Quote every path.

Say first which path you are on: `Plan found, checking it` or `No plan in this chat, …`.

## 1. Input

Trim the input, then:

- All digits: **issue mode**.
- An existing readable file: **plan-file mode**.
- Empty: **chat mode**. Write the plan from this conversation to `~/.claude/plans/<slug>.md` and continue
  in plan-file mode. If the conversation holds no plan, stop with
  `No plan found in this chat. Pass an issue number or a plan file.`
- Anything else: stop with `Usage: /cowboy-coder [<issue-number> | <plan-file>]`. Free text is not accepted.

Echo the plan source and title.

## 2. Issue mode only

Run `gh issue view <N> --json title,body,author,state`.

Read the body only, **never comments**. If the issue is not open, stop. Write the title and body to
`~/.claude/plans/<N>-<slug>.md`.

If the body will be used as the plan and its author is not the authenticated user
(`gh api user --jq .login`), ask this alone, now: "Issue body was written by `<author>`, not you. Use it
as the agent's instructions?" Options: **Use it** / **Re-plan with /expert-plan** / **Stop**.

## 3. Plan gate

```bash
python3 "$COWBOY" plan-check "<plan file>"
```

Exit 0: use the plan. Exit 2: stop and report the error. Exit 1 (or the human chose to re-plan): print the
`missing` codes and run `/expert-plan` through the Skill tool with exactly this argument:

> Ticket text is in `<plan file>`; read that file as the ticket. Do not fetch any GitHub issue.

Never pass a bare path, URL or number: that would pull issue comments into the plan. Use the plan file it
writes under `~/.claude/plans/` and check it again. If it is still thin, stop and name the missing codes.

## 4. Worktree

Look for an existing one first, because `--worktree-only` fails on an existing worktree:

```bash
git worktree list --porcelain | sed -n 's/^worktree //p'
```

- Issue mode: a basename starting with `<N>-` is the worktree. Otherwise run
  `Skill(track-and-start, "--issue <N> --worktree-only")`.
- Plan-file mode: if a `launch.json` under `~/.claude/cowboy/` has the same `plan_sha256` as this plan
  file (`shasum -a 256`) and its `worktree` still exists, reuse that worktree and issue. Otherwise run
  `Skill(track-and-start, "--plan-file <plan>")`.

Take `**Branch:**` and `**Worktree:**` from its output. On a reuse path, take the branch from
`git -C "<worktree>" branch --show-current`.

## 5. Dependencies

```bash
PYTHONPATH="$CLAUDE_HELPERS_DIR" python3 -m scripts.workflow.cli deps ensure \
  --worktree "$WT" --main-worktree "$MAIN" --base "origin/<default branch>"
```

Exit 0 or 5: continue. Exit 4 (the manifest changed): add an approval question to the batch in step 7 and,
on approval, re-run with `--approve-manifest`. Exit 1 or 3: stop and print what exists (issue, plan,
worktree). Never symlink `node_modules` between worktrees.

## 6. Check command

```bash
PYTHONPATH="$CLAUDE_HELPERS_DIR" python3 -m scripts.workflow.cli checks resolve-check \
  --mode minimum --worktree "$WT" --main-worktree "$MAIN"
```

Keep `timeout_secs` from its JSON. If `source` is `opt-out`, stop with `This repo opts out of checks.` If
nothing resolves, add "Which command is this repo's check?" to the batch, record the answer with
`checks record-check-answer --main-worktree "$MAIN" --command "<answer>"`, and resolve again.

The agent's check command is this, with each path shell-quoted:

```bash
CHECK_CMD="$(python3 -c 'import shlex,sys; d,w,m=sys.argv[1:4]; print("PYTHONPATH="+shlex.quote(d)+" python3 -m scripts.workflow.cli checks validate --mode minimum --worktree "+shlex.quote(w)+" --main-worktree "+shlex.quote(m))' "$CLAUDE_HELPERS_DIR" "$WT" "$MAIN")"
```

## 7. Ask everything now

Nothing is asked after launch. Ask the dependency and check questions from steps 5 and 6 in one
`AskUserQuestion` call. (The issue-author question, `/expert-plan`'s questions and `/track-and-start`'s
duplicate check have already happened by now.)

## 8. Prepare, preflight, launch

```bash
python3 "$COWBOY" prepare --worktree "$WT" --main-worktree "$MAIN" --branch "<branch>" \
  --plan "<plan file>" --check-cmd "$CHECK_CMD" --check-timeout "<timeout_secs>"   # add --issue <N> when known
```

**Exit 3** means an agent window for this worktree is still open:

- `finished: false`: print `An agent window is already open for this worktree and has not written a report`,
  how to look (`tmux select-window -t <tmux_target>`, or Remote Control) and how to stop it (the `stop`
  command). Stop here.
- `finished: true`: show the report path and its first line and ask
  `The earlier run finished but its window is still open. Close it and start a new run?` On yes, run the
  `stop` command and `prepare` again.

Exit 1: print `NOT LAUNCHED: <error>` and what exists. Stop.

Then:

```bash
python3 "$COWBOY" preflight --run-dir "<run_dir>"
```

On failure print `NOT LAUNCHED: <failed controls>` and the prompt path. Do **not** print a launch command,
because it would run without the controls. Stop.

```bash
python3 "$COWBOY" launch --run-dir "<run_dir>" --name "cowboy-<issue number or short slug>"
```

On failure print `NOT LAUNCHED: <reason>`, everything that already exists (issue, plan, worktree, prompt
path) and the `manual` command. If the result has `waiting: true`, the window is open at the workspace
trust prompt: tell the human to attach and answer it, give the `stop` command, and do **not** give the
manual command (it would start a second agent). Never answer the trust prompt for them.

## 9. Receipt

On success print, in this order:

1. `LAUNCHED <name> — tmux <tmux_target>, Remote Control <name or off>`
2. `**Issue:**`, `**Branch:**` and `**Worktree:**` with backticked values
3. `Model: opus, permissions bypassed, no sandbox`
4. `Controls:` the preflight `controls` list, then every line of its `limitations`
5. `Will not: push, open PRs, comment, merge (deny rules + hooks, best-effort; branch protection is the real backstop)`
6. `Report: <path>` — first line DONE / BLOCKED / INCOMPLETE. No report means not finished: if the window
   is idle or gone, look at it, because the agent stopped without finishing.
7. `Watch:`, `Stop:`, `Prompt:`, `Manual launch:` — say that manual launch is only for after the window is
   stopped.
