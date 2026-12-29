# Epic #788: Tower runs linked tickets (unattended build report)

## Outcome

All six branches are built and committed locally. Nothing was pushed, and no pull request or issue was touched.

The stack is rebased onto `main` at `d7d63401` (a local copy; a fetch was not possible). Conflicts in `docs/tower/USING.md`, `scripts/flow3/cli.py`, `scripts/tower/flow3cli.py` and `tests/run_all.py` were resolved by keeping both sides. One related fix went into #786: `drive --detach` now passes on the `--commit` option that #811 added.

After the rebase, `check-minimum` passed on #783, #784, #637 and #785. #786 failed the six environmental suites below plus `test_tower_server_extra`, a socket timing race in the test (passed three times alone, and in the full run on top). `just check` on top fails only the six environmental suites (6 of 457). `npm run check` passed on every branch (332 tests on top). The check table further down is from before the rebase.

After the human-only card fix, #786 and the top branch were rechecked: each fails the six environmental suites plus `test_flow3_implement`, which hit the runner's 900s limit in the parallel run and passes alone.

| Branch | Commit | Status | Why |
|---|---|---|---|
| `feature/783-tower-requires` | `b1623c24` | Ready to review | All Acceptance lines met |
| `feature/784-tower-pull-in-requirements` | `ef7d03b3` | Ready to review | All met; the GitHub "blocked by" call has not run against real GitHub |
| `feature/637-tower-epic-tickets` | `a45beb64` | Ready to review | All met; the sub-issue and close-issue calls have not run against real GitHub |
| `feature/785-tower-requires-ui` | `b094df62` | Ready to review | All met |
| `feature/786-tower-fleet-parity` | `67537f5a` | Ready to review | All met; the "must ask" leak is fixed |
| `feature/787-remove-flow3-fleet` | `e11caeda` | Ready to review | All met; ADR-0025 is amended to record Tower as successor |

This report is in the commits on top of `feature/787-remove-flow3-fleet`.

## Check results

Each branch ran `just check-minimum` through the check queue, plus `npm run check` in `tower-web/` where it changed. The top branch ran `just check`: lint and typecheck passed, and `test` failed 6 of 451 suites.

| Branch | Suites | Failed | `tower-web` |
|---|---|---|---|
| #783 | 445 | 7 (the six below, plus `test_flow3_implement` once; it passes alone) | |
| #784 | 447 | 6 | |
| #637 | 449 | 6 | |
| #785 | 449 | 6 | 321 passed (two new tests failed first; fixed) |
| #786 | 451 | 6 | 327 passed |
| #787 (`just check`) | 451 | 6 | not touched |

The six environmental suites (sandbox: no writes to the system temp folder, no `ps`):

- `test_cleanup_command_shell_syntax`, `test_fleet`, `test_merge_queue_stop_paths`, `test_search_claude`: fail the same way on a copy of the stack's `origin/main` base.
- `test_expert_review_status`, `test_test_change_check`: fail only in the parallel run. Both pass alone, rechecked on the top branch.

Run `just check` outside the sandbox after rebasing. No test was skipped or weakened to get green; existing tests that changed because behaviour changed are listed per issue.

## Per issue

### #783: requires and related links

Built: tickets store `requires` and `related` (an old `depends_on` reads as `requires`); cycle check on `requires` only; one batched issue-state lookup per tick that fails closed and is saved to `$TOWER_HOME/<repo>/issue_states.json`; `required_by`; `--requires` and `--related` (`--after` removed); API and web show requirements.

| Acceptance line | Met | Proof |
|---|---|---|
| An open required issue with no flow holds the ticket; closing it starts it next tick | Yes | `tests/test_tower_requires.py` |
| Requiring a ticket whose flow is done starts | Yes | same |
| A met requirement is still listed, marked met | Yes | same |
| `required_by` is right for a chain and a fan-in | Yes | same |
| An old `depends_on` registry loads and launches the same | Yes | same |
| `USING.md` describes both links | Yes | `docs/tower/USING.md` |

Extra tests: `tests/test_tower_requires_unit.py`. The adversary pass fixed three bugs: a stale registry read that could launch a ticket twice, all-digit owner or repo names sent to `gh` as numbers, and a 120s lookup timeout (now 20s).

Decisions: the lookup covers requirements of all live tickets; a closed or merged PR number counts as closed; an unknown number stays unmet; `required_by` ignores removed rows and self.

Known limits (2026-12 note: a closed issue with no merged pull request is no longer met. Strict met now blocks it
as `closed-unmerged`, and `deps.strict_closed: false` in `flow.yaml` rolls back to the earlier rule); the board shows saved states without their age; one `gh` call per tick (about 720 an hour); a non-integer requirement is dropped silently.

### #784: pull in requirements and import GitHub links

Built: `scripts/tower/addplan.py`; GitHub "blocked by" links and `Blocked by #N` body lines offered with their source; CLI asks once (`--yes` skips); `POST /api/add-plan` writes nothing; a requirement inherits its dependant's higher priority; a web "Add ticket" form (Tower had none).

| Acceptance line | Met | Proof |
|---|---|---|
| Adding a ticket with an unqueued requirement offers it; accepting queues both, requirement first | Yes | `tests/test_tower_requires_import.py` |
| Declining leaves it waiting with "requires #N, not queued" | Yes | same |
| A body line and a native link are both offered with source | Yes | same |
| A low-priority requirement of a high-priority ticket launches ahead of normal ones | Yes | same |
| Docs | Yes | `docs/tower/USING.md` |

Extra tests: `tests/test_tower_addplan.py`, `tower-web` `AddTicket.test.tsx`. I fixed a setup fault in two of the independently written tests (missing directory; assertions unchanged) and updated two exact-match assertions for new fields.

Decisions: declining keeps what you typed and applies no imported link; pulled-in tickets are queued at normal priority; cross-repo references are ignored; the body phrase must start a line outside code fences; with no provider the CLI adds as typed and the web form adds nothing.

### #637: epic tickets

Built: `tower add N --epic`; an epic ticket is never launched and becomes `ready_to_close` when every requirement is met; a Close button.

**Breaking change:** the free-text epic label and `set_epic` are gone, and `tickets.add` lost its positional `epic` argument. Other open branches that pass it will break.

| Acceptance line | Met | Proof |
|---|---|---|
| Adding an epic with 4+ sub-issues shows the matching plan and queues on confirm | Yes | `tests/test_tower_epic_tickets.py` |
| The epic is never launched and becomes ready to close | Yes | same |
| Closed sub-issues appear met | Yes | same |
| `USING.md` and `commands/flow3.md` describe epics | Yes | those files |

Extra tests: `tests/test_tower_epic_impl.py`. Existing tests changed for the removed label: `test_tower_addplan`, `_cli`, `_orchestrator`, `_tickets` (three `set_epic` checks deleted), `_server`, `_server_extra`, `_flow_detail`, `_needs`, `_requires`, and `test_flow3_tickets`.

Decisions: an epic with no requirements is accepted and stays queued; sub-issues that already have flows are adopted, and their requirements replaced by the imported ones; re-marking a held ticket resets it to queued; a failed lookup sends a ready epic back to queued; pause does not hold epic state changes; the web form cannot add epics; a ready epic is in the board's "Needs action" column but not in "Needs you"; Close asks for no confirmation; declining an epic plan queues nothing; an epic whose number has a running flow is refused.

### #785: requires links on the board

Built: a badge on blocked cards with a hover list (met requirements struck through); "Requires", "Required by" and "Related" drawer sections; `requires:N` and `required-by:N` search.

| Acceptance line | Met | Proof |
|---|---|---|
| Component tests for badge, hover list and drawer lists | Yes | `tower-web/src/requires-ui.test.tsx`, `links.test.tsx` |
| `npm run check` passes | Yes | 321 passed |
| `USING.md` describes badge, lists and search terms | Yes | `docs/tower/USING.md` |

The first run showed the badge outside the card element; I fixed the code, not the tests. Two whole-record assertions in `test_tower_requires_unit.py` gained the new keys.

Decisions: repo keys without a dot show a plain number; the "Needs you" search does not match requires terms; a done card with an unmet requirement still shows the badge.

### #786: self-healing and epic answer reuse

Built: an epic group (tickets directly required by the lowest-numbered live epic) with its own rulings ledger; `scripts/tower/heals.py` (limit and merge-contention stops retried at most twice; unresumed answers re-sent at most twice); `make_rule`; web rules, reused answers with the overrule command, and "Group by epic".

| Acceptance line | Met | Proof |
|---|---|---|
| The "Self-healing" stop scenarios pass as Tower tests | Yes | `tests/test_tower_fleet_parity.py`, `test_tower_heals.py` |
| An answer is suggested on a sibling's matching card, never outside the epic | Yes, with the fake matcher | same, `tower-web` `epic-ui.test.tsx` |
| `USING.md` documents each; `EPIC.md` marked as moving to Tower | Yes at #786; #787 then folds `EPIC.md` into `USING.md` | docs |

Existing tests changed: `test_flow3_siblings` and `test_flow3_affects`, for the new relations and labels.

The adversary pass fixed seven bugs, including stops that stayed hidden after a failed resume, a double resume, running more flows than the limit, and answers crossing epics when a ticket moved mid-sweep.

Fixed after the build, at your request: a card marked for you alone (`must_ask`) now only ever gets a suggestion, even with `questions.epic_answers: apply` (test in `tests/test_flow3_epic.py`). Cards already open before this change do not carry the mark.

Still open:

- A ticket moved to another epic may not be checked against all its rulings, and overruling after a move does not supersede the old ruling.
- A corrupt `heals.json` resets retry counts.
- A failing answer send is retried every tick without limit (it stays visible), and "answered but not resumed" may false-alarm.

### #787: remove flow3's fleet layer

Built: removed `scripts/flow3/fleet.py`, `epic_board.py`, the fleet subcommands, `docs/v3/EPIC.md` (surviving text is in `USING.md` under "Epic groups"); added `scripts/flow3/detach.py`; `/expert-fleet` and `scripts/fleet.py` marked deprecated.

| Acceptance line | Met | Proof |
|---|---|---|
| `grep -rn "fleet" scripts/flow3` finds only deprecation notes | Yes | `tests/test_flow3_fleet_removed.py` |
| `just check` passes | **Not shown** | only the six environmental suites fail |
| `commands/expert-fleet.md` says deprecated and names Tower | Yes | `tests/test_flow3_fleet_removed.py` |

Tests removed with the feature: all of `test_flow3_fleet.py`; nine fleet cases in `test_flow3_integration.py`; two in `test_flow3_cli.py`; one in `test_tower_heals.py`; three in `test_tower_fleet_parity.py` (one sibling case rewritten). In `test_flow3_epic.py`, board, supervisor and command cases were deleted, four unreadable-ticket rows became one case, and membership, ledger and rule cases were moved onto epic groups.

Decisions: no config key was fleet-only; historical mentions in `docs/v3/REPORT.md`, `FEEDBACK.md` and `KICKOFF.md` stay; without the fleet board, reused answers are listed at the merge gate and on Tower's flow page, and rulings are listed only by reading `rulings.jsonl`.

## Publishing the stack

Not run. Run `just check` outside the sandbox first, and rebase again if `main` has moved (`git rebase --update-refs origin/main` from the top branch).

Then push and open the pull requests, bottom to top:

```bash
git push -u origin feature/783-tower-requires
gh pr create --base main --head feature/783-tower-requires --title "tower: add requires and related links between tickets" --body "Closes #783"

git push -u origin feature/784-tower-pull-in-requirements
gh pr create --base feature/783-tower-requires --head feature/784-tower-pull-in-requirements --title "tower: pull in requirements and import GitHub links on add" --body "Closes #784"

git push -u origin feature/637-tower-epic-tickets
gh pr create --base feature/784-tower-pull-in-requirements --head feature/637-tower-epic-tickets --title "tower: add epic tickets that are ready to close" --body "Closes #637"

git push -u origin feature/785-tower-requires-ui
gh pr create --base feature/637-tower-epic-tickets --head feature/785-tower-requires-ui --title "tower: show requires links on the board and flow drawer" --body "Closes #785"

git push -u origin feature/786-tower-fleet-parity
gh pr create --base feature/785-tower-requires-ui --head feature/786-tower-fleet-parity --title "tower: self-healing and epic answer reuse" --body "Closes #786"

git push -u origin feature/787-remove-flow3-fleet
gh pr create --base feature/786-tower-fleet-parity --head feature/787-remove-flow3-fleet --title "tower: remove flow3's fleet layer and deprecate /expert-fleet" --body "Closes #787"
```
