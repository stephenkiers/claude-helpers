# Flow v3: the epic layer

A fleet is normally one epic: several tickets about one topic. This page is the goal for the layer that
runs an epic as one thing instead of as several unrelated tickets. `PLAN.md` section 10 is the fleet it
builds on. `USING.md` is the operator's guide.

## The problem

Run a fleet today and three things go wrong.

1. **The same question is asked in every ticket.** Building a house, "wood or brick?" is one decision. Each
   wall's ticket asks it again, because a ticket knows only its own answers.
2. **There is no one list.** Questions, merge gates and stops live in the inbox per ticket. Nothing reprints
   the whole set when a new one arrives, nothing groups related questions, and nothing can wait for a change
   without a hand-written polling loop.
3. **A stall needs a person to notice it.** The supervisor exits when only stopped tickets are left, so a
   ticket resumed by hand never starts its dependants. A stop that a second try would clear waits for a human.

## The goal

One command shows everything an epic needs from you, grouped by theme, and prints the whole set again each
time something new arrives. An answer given once is used for every ticket in the epic that asks the same
thing. The fleet keeps itself moving. A model is paid only for judgment: deciding whether two questions are
the same decision, and reading a free-text reply. Everything else is plain code.

## What does what

| Part | Kind | Job |
|---|---|---|
| Rulings ledger | file | Every answer you give in the fleet, and every rule you state up front. |
| Matcher | one model call | "Does an earlier ruling already decide this question?" |
| Resolver hook | code | Before a question becomes a card, ask the matcher. |
| Sweep | code, in the supervisor | After a new ruling, re-check the open cards of the other parked tickets. |
| Board | code | The one list: questions by theme, gates, stops, what was answered for you. |
| `board --wait` | code | Block until the board has something new. No model, no polling loop to write. |
| Supervisor | code | Launch, sweep, retry transient stops, restart finished batches. |
| `/flow3 watch` | agent | Wait, show the board, relay your words, explain a stop. Nothing else. |

### Rulings

`fleets/<id>.epic/rulings.jsonl`, append-only. A row is written when you answer a card in a fleet ticket
(`source: answer`) and when you state a rule (`fleet rule <id> TEXT`, or `fleet start --rule TEXT`;
`source: stated`). An `overrule` of an answer you gave by hand appends a row that replaces it. Rows carry the
question, the options offered, the option you chose, your words, and the ticket.

A ticket belongs to the newest fleet that lists it.

### Reusing an answer

Before a question becomes a card, and again for every open card whenever the ledger grows, one matcher call
is given the question and the fleet's active rulings. It returns the ruling that decides the question, the
option that ruling selects, and `high` or `low` confidence. The call is skipped when the fleet has no
rulings, and a card is checked once per ledger version.

- **High confidence** and `questions.epic_answers: apply` (the default): the question is answered with
  source `epic`. It is recorded like any other answer, shown on the board under *Answered from your earlier
  answers* with the `overrule` command beside it, and listed at the merge gate with the other answers you did
  not give by hand.
- **Low confidence**, or `questions.epic_answers: suggest`: the card is still shown, with the earlier answer
  on it. Nothing is applied.
- `questions.epic_answers: off`: no matcher call.
- A `risk` or `purpose` question (and so any question about a protected path) is never answered this way.
  It gets the earlier answer as a note on the card only.
- A matcher call that fails is not a stop: the question becomes a card.

This is deliberately different from `questions.trust`. At `trust: low` a principle or a step's
recommendation never answers for you. An epic ruling is your own answer, given in this epic, to a question
the matcher judged to be the same one. `suggest` gives the conservative behaviour to anyone who wants it.

### The board

`fleet board [id]` prints, in this order: questions grouped by theme (each card in full, with its reply
line), merge gates, stops with their resume command, what was answered from earlier answers, and one line
per ticket. Themes come from the tags the cards already carry: a card goes to its most common tag among the
open cards, so four questions tagged `building-materials` are one group. No model is involved.

`fleet board [id] --wait` blocks until an item appears that the board has not shown before, then prints the
whole board. Its first line is one of:

- `BOARD changed`: something new needs you.
- `BOARD finished`: every ticket is done.
- `BOARD blocked-on-you`: nothing is running and nothing is new; the fleet moves when you answer.
- `BOARD unchanged`: the timeout passed.

The board remembers what it last showed in `fleets/<id>.epic/shown.json`. Printing it also restarts the
supervisor if it has died while there is still work.

### Self-healing

All of it is code in the supervisor, and each heal is bounded.

| Fault | Heal | Bound |
|---|---|---|
| Supervisor is dead and work remains | `board`, `reply`, `answer`, `resume`, `merge` and `fleet rule` restart it | one supervisor per fleet (lock) |
| A stopped ticket was resumed by hand | the restarted supervisor launches its dependants | - |
| A stop of class `limit` or `merge-contended` | resume the ticket after a cool-off (15 minutes, 2 minutes) | once per class per ticket |
| Every card of a parked ticket is answered but no driver picked it up | send `answered` after a 60 second grace period | twice per batch of questions |
| The matcher call fails, or the sweep raises | logged; the card stays for you | - |
| A launch that never gets going | unchanged: three launches, then `stopped` | 3 |

Anything else that stops is shown on the board, a `runner` stop included: retrying one blindly would spend
a model call on a fault that may not have gone away. A stop the supervisor is about to retry is not put to
you until the retry has been used. A supervisor started by a human `resume` or `merge` stays up for 30
seconds so that it sees the ticket move. The supervisor never answers a card from anything but a ruling,
never merges, and never edits a worktree.

### The agent

`/flow3 watch [fleet id]` is the only part that is a model session, and it is a loop of four steps: run
`fleet board --wait`, show what it printed, ask you, pass your words to `reply` unchanged. For a stop it runs
`stop-screen` and says what it would do; it resumes a ticket only when you say so. It does not choose an
option and it does not merge.

## Not built yet

- **A model pre-pass** that reads every ticket before the fleet starts and asks the cross-cutting questions
  once. Until then, state what you already know with `--rule`, and the first ticket to ask a question
  settles it for the rest.
- **Rulings in the planners' prompts**, so that a settled question is not raised at all. Today it is raised
  and answered by the matcher, which costs one small call.
- **One epic across repos.** A fleet is one repo.
- **A notification** when the board changes. `board --wait` returns; nothing pings you.

## Known limits

- The matcher is a model judging that two questions are the same decision. A wrong `high` applies your
  earlier answer where it did not fit. The board and the merge gate both list every such answer, and
  `overrule` changes one.
- Tickets that plan at the same moment all ask before any answer exists. You see them as one theme group,
  answer one, and the sweep answers the rest.
- An overrule of an answer that the matcher applied changes that ticket only. It does not withdraw the
  ruling the matcher used.
