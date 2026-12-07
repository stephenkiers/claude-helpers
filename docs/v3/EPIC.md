# Flow v3: the epic layer

> **Moving to Tower (#786).** Tower now runs this layer for the tickets one epic ticket requires: the stop
> heals, the answered heal, the rulings ledger (`epics/epic-<N>/`), the sweep and stated rules. See
> `docs/tower/USING.md` ("Epic groups" and "Self-healing"). The flow3 fleet parts below stay until the
> fleet is removed.

A fleet is normally one epic: several tickets about one topic. This page is the goal for the layer that
runs an epic as one thing instead of as several unrelated tickets. `PLAN.md` section 10 is the fleet it
builds on. `USING.md` is the operator's guide.

## Status: built before the trial

This layer was built on purpose before the v3 trial tracked in epic #582. It is not on the single-ticket
trial path. Set `questions.epic_answers: off` in the repo's `flow.yaml` to turn the matcher off. The trial
would justify keeping the layer with two kinds of evidence: fleets where the same question really is asked
in several tickets, and reused answers that the human did not overrule.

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
question, the options offered, the option you chose, your words, the ticket, and the batch of questions the
answer was given in.

Question ids repeat from one batch to the next, so an overrule is tied to the answer it replaces. The ticket's
decision record says who gave the current answer and in which batch. When you gave it, the overrule replaces
that batch's ruling and no other. When the matcher gave it, the overrule adds no ruling and replaces none.

A line that is not JSON, or a row with no valid ruling id or source, is skipped and named on stderr. Its id
is not given to a later ruling.

A ticket belongs to the newest fleet that lists it. When that fleet has finished, the ticket belongs to no
fleet: an older fleet that also lists it does not claim it again.

### Reusing an answer

Before a question becomes a card, and again for every open card whenever the ledger grows, one matcher call
is given the question and the fleet's active rulings. It returns the ruling that decides the question, the
option that ruling selects, and `high` or `low` confidence. The call is skipped when the fleet has no
rulings. A card is re-checked only against rulings it has not seen, so a card is not sent again until the
ledger has a ruling it has not met.

One call is shown every stated rule and at most 20 answered rulings, oldest first. A card with more unseen
rulings than that is marked checked only as far as the last ruling it was shown. The next pass shows it the
rest, so no ruling is skipped.

- **High confidence** and `questions.epic_answers: apply` (opt-in; the default is `suggest`, per decision 58): the question is answered with
  source `epic`. It is recorded like any other answer, shown on the board under *Answered from your earlier
  answers* with the `overrule` command beside it, and listed at the merge gate with the other answers you did
  not give by hand.
- **Low confidence**, or `questions.epic_answers: suggest` (the default): the card is still shown, with the earlier answer
  on it. Nothing is applied.
- `questions.epic_answers: off`: no matcher call.
- A `risk` or `purpose` question (and so any question about a protected path) is never answered this way.
  It gets the earlier answer as a note on the card only.
- A `high` verdict is applied only when the question's kind is `architecture`, `behaviour`, `detail` or
  `fact`, and either the ruling is a rule you stated, or the ruling's kind is the question's kind and the
  option it chose is the option being applied (the same id, or the same label).
- An answer you gave in your own words, with no option chosen, is never applied to another question. It is
  shown on the card as a note. To have your words applied, state them as a rule.
- A matcher call that fails is not a stop: the question becomes a card. The sweep tries the card again after
  60 seconds, at most 5 times for one state of the ledger. After the fifth failure the card is left for you
  until a new ruling arrives, which starts the count again. The first failure and the fifth are logged and
  journaled. The ones between are not.

This is deliberately different from `questions.trust`. At `trust: low` a principle or a step's
recommendation never answers for you. An epic ruling is your own answer, given in this epic, to a question
the matcher judged to be the same one. `suggest` gives the conservative behaviour to anyone who wants it.

**Panel consensus (when `questions.consensus: apply` and `questions.panel_stances: true`):** a question
is answered by the panel when every live stance view favours one option, Contrarian Carl is included, the
recommended option is the one the panel favours, and no view marks it as needing human review. The answer is
recorded like any other answer, shown on the board under *Decided by the panel* with the voters and an
`overrule` command beside it, and listed at the merge gate with the other answers you did not give by hand.
An overruled panel answer (via the `overrule` command) drops off the board listings. At the default `questions.consensus: show`,
agreement is marked on the card but the question still goes to you.

### The board

`fleet board [id]` prints, in this order: questions grouped by theme (each card in full, with its reply
line), merge gates, stops with their resume command, what was answered from earlier answers, the rulings in
force (`RULINGS IN FORCE`), and one line per ticket. Themes come from the tags the cards already carry: a card goes to its most common tag among the
open cards, so four questions tagged `building-materials` are one group. No model is involved.

`fleet board [id] --wait` blocks until an item appears that the board has not shown before, then prints the
whole board. Its first line is one of:

- `BOARD changed`: something new needs you.
- `BOARD finished`: every ticket is done.
- `BOARD blocked-on-you`: nothing is running and nothing is new; the fleet moves when you answer.
- `BOARD unchanged`: the timeout passed.

`--wait` gives up after 1800 seconds (30 minutes) by default and prints `BOARD unchanged`. `--timeout SECONDS`
changes that. `--json` prints the board as JSON, with the verdict in a `verdict` field.

The board remembers what it last showed in `fleets/<id>.epic/shown.json`. Printing it also restarts the
supervisor if it has died while there is still work. A single command (`board`, `reply`, `answer`, `resume`,
`merge` or `fleet rule`) always restarts it. `board --wait` relaunches a dead supervisor at most every 30
seconds, so a loop cannot relaunch a dying one on every poll.

Two lines at the top of the board report a fault. `Supervisor keeps dying; see <fleet id>.log` appears after
three unforced relaunches in a row. `Epic layer failing: <message> (x<count>)` shows the last error of the
epic layer and how many times it has failed. A ticket whose state cannot be read is shown as an `unreadable`
row, and the rest of the board still prints.

### Self-healing

All of it is code in the supervisor, and each heal is bounded.

| Fault | Heal | Bound |
|---|---|---|
| Supervisor is dead and work remains | `board`, `reply`, `answer`, `resume`, `merge` and `fleet rule` restart it | one supervisor per fleet (lock) |
| A stopped ticket was resumed by hand | the restarted supervisor launches its dependants | - |
| A stop of class `limit` or `merge-contended` | resume the ticket after a cool-off (15 minutes, 2 minutes) | once per stop, and twice per ticket for each class |
| Every card of a parked ticket is answered but no driver picked it up | send `answered` after a 60 second grace period (`FLOW3_FLEET_GRACE`, in seconds, overrides it) | twice per batch of questions |
| The answered heal is used up and the ticket is still parked | shown on the board as a stop: `answered but not resumed` | - |
| The matcher call fails | logged; the card stays for you, and the sweep tries it again after 60 seconds | 5 tries per card for one state of the ledger |
| The sweep raises | logged; shown as `Epic layer failing`; the epic pass is skipped for about 30 seconds | - |
| A launch that never gets going | unchanged: three launches, then `stopped` | 3 |

Anything else that stops is shown on the board, a `runner` stop included: retrying one blindly would spend
a model call on a fault that may not have gone away. A stop the supervisor is about to retry is not put to
you until the retry has been used. A supervisor started by a human `resume` or `merge` stays up for 30
seconds so that it sees the ticket move. The supervisor never answers a card from anything but a ruling,
never merges, and never edits a worktree.

Stop scenarios:

- **A `limit` stop is resumed once.** Given a ticket stopped with class `limit`, when its 15 minute cool-off
  has passed, then the supervisor resumes it once, and the board does not show that stop while the retry is
  pending. Each stop gets one resume, so a later `limit` stop is a new stop with its own resume. The board
  shows a stop to you only when the supervisor has no retry left for it.
- **A third `limit` stop is yours.** Given a ticket the supervisor has already resumed twice after a `limit`
  stop, when it stops with class `limit` again, then the supervisor does not resume it. The board shows the
  stop to you and says the fleet restarted the ticket twice and will not again. A resume by hand does not
  reset the count. The count is kept for each class, so two `limit` resumes leave two for `merge-contended`.
- **A `merge-contended` stop is resumed once.** Given a ticket stopped with class `merge-contended`, when its
  2 minute cool-off has passed, then the supervisor resumes it once, on the same terms as a `limit` stop.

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
- The `earlier` note is a third advisory line on a card, beside the recommendation and the principle pick.
  #613 and #614 rework the same card layout. The card renderer should change once: the `earlier`-note
  rendering follows whichever of #613 and #614 lands first, rather than being reworked separately.
