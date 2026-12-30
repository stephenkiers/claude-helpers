// One card per ticket, in the column it is really in.
import { screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  asking,
  FakeTower,
  flowRow,
  needsEntry,
  openApp,
  resetTower,
  snapshotOf,
  ticketRow,
} from "../test-tower";
import type {
  ReadableFlowRow,
  Snapshot,
  Suitability,
  TicketRow,
} from "../types";

const declined: Suitability = {
  state: "declined",
  reason: "it is an experiment",
  copy_prompt: "",
  text_sha: "abc",
};

const OLD = "2026-12-01T10:00:00+00:00";
const NEW = "2026-12-03T10:00:00+00:00";
const WEEK = 7 * 86400;

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-04T12:00:00Z"));
});

afterEach(resetTower);

const show = (snapshot: Snapshot) => openApp(new FakeTower(snapshot), "/board");

const board = (
  tickets: TicketRow[],
  flows: ReadableFlowRow[] = [],
  over: Partial<Snapshot> = {},
) =>
  snapshotOf({ tickets: { alpha: tickets }, flows: { alpha: flows }, ...over });

/** Every card on the Board as "<column> <repo>-<issue>". */
function placed(): string[] {
  return screen.getAllByTestId(/^column-/).flatMap((col) =>
    within(col)
      .queryAllByTestId(/^card-/)
      .map(
        (card) =>
          `${col.dataset.testid?.replace("column-", "")} ${card.dataset.testid?.replace("card-", "")}`,
      ),
  );
}

const failedLaunch = (issue: number) =>
  ticketRow({
    issue,
    state: "launch_failed",
    registry_state: "launch_failed",
    ticket_state: "not_started",
    needs_you: true,
    needs_you_kind: "problem",
  });

test.each<[string, TicketRow[], ReadableFlowRow[], string[]]>([
  ["a failed launch is in Error", [failedLaunch(1)], [], ["error alpha-1"]],
  [
    "a failed launch with a live flow is in that flow's stage",
    [failedLaunch(1)],
    [flowRow({ issue: 1, stage: "review" })],
    ["review alpha-1"],
  ],
  [
    "a ticket that is not for flow3 is in Error",
    [ticketRow({ issue: 1, state: "launched" })],
    [
      flowRow({
        issue: 1,
        stage: "worktree",
        status: "stopped",
        suitability: declined,
      }),
    ],
    ["error alpha-1"],
  ],
  [
    "an ordinary stopped run stays in its stage",
    [
      ticketRow({
        issue: 1,
        state: "launched",
        needs_you: true,
        needs_you_kind: "problem",
      }),
    ],
    [flowRow({ issue: 1, stage: "fix", status: "stopped" })],
    ["fix alpha-1"],
  ],
  [
    "a ticket waiting on an answer stays in its stage",
    [ticketRow({ issue: 1, state: "launched" })],
    [flowRow({ issue: 1, stage: "plan", status: "waiting_human" })],
    ["plan alpha-1"],
  ],
  [
    "a rerun is in its live stage, not beside its finished run",
    [ticketRow({ issue: 1, state: "launched" })],
    [
      flowRow({
        issue: 1,
        name: "1-a",
        stage: "done",
        status: "done",
        created: OLD,
      }),
      flowRow({ issue: 1, name: "1-b", stage: "spec_tests", created: NEW }),
    ],
    ["spec_tests alpha-1"],
  ],
  [
    "an old stopped run beside a newer finished one is in Done",
    [ticketRow({ issue: 1, state: "launched", ticket_state: "done" })],
    [
      flowRow({
        issue: 1,
        name: "1-a",
        stage: "fix",
        status: "stopped",
        created: OLD,
      }),
      flowRow({
        issue: 1,
        name: "1-b",
        stage: "done",
        status: "done",
        created: NEW,
      }),
    ],
    ["done alpha-1"],
  ],
  [
    "a stage this page does not know falls back to worktree",
    [],
    [flowRow({ issue: 1, stage: "polish" })],
    ["worktree alpha-1"],
  ],
  [
    "a stage that has the name of a column with no stage falls back to worktree",
    [],
    [flowRow({ issue: 1, stage: "error" })],
    ["worktree alpha-1"],
  ],
  [
    "a ticket that has not started is in Not started",
    [ticketRow({ issue: 1 })],
    [],
    ["queued alpha-1"],
  ],
])("%s", async (_name, tickets, flows, want) => {
  await show(board(tickets, flows));
  expect(placed()).toEqual(want);
});

test("a ready epic is in merge gate and every other epic is left out", async () => {
  await show(
    board([
      ticketRow({ issue: 1, kind: "epic", state: "ready_to_close" }),
      ticketRow({ issue: 2, kind: "epic", state: "queued" }),
      ticketRow({ issue: 3, kind: "epic", state: "tracking" }),
    ]),
  );
  expect(placed()).toEqual(["merge_gate alpha-1"]);
});

test("a hidden repo has no cards, whether from tickets or from flows", async () => {
  await openApp(
    new FakeTower(
      snapshotOf({
        repos: ["alpha", "beta"],
        tickets: {
          alpha: [ticketRow({ issue: 1 })],
          beta: [ticketRow({ issue: 2 })],
        },
        flows: { beta: [flowRow({ issue: 3, repo: "beta" })] },
      }),
    ),
    "/board?repos=alpha",
  );
  expect(placed()).toEqual(["queued alpha-1"]);
});

test("a finished ticket that never ran is a card in Done, with no time on it", async () => {
  await show(
    board([ticketRow({ issue: 1, state: "launched", ticket_state: "done" })]),
  );
  expect(placed()).toEqual(["done alpha-1"]);
  expect(screen.queryByTestId("in-state-alpha-1")).toBeNull();
  expect(screen.queryByTestId("done-collapsed")).toBeNull();
});

test("old done cards collapse to a count, except one that still needs you", async () => {
  const done = (issue: number) =>
    flowRow({ issue, stage: "done", status: "done", in_state_secs: WEEK });
  await show(
    asking(
      [
        needsEntry({
          issue: 1,
          kind: "problem",
          status: "stopped",
          flow: "1-thing-aaaa",
        }),
      ],
      {
        flows: { alpha: [done(1), done(2), done(3)] },
        tickets: {
          alpha: [
            ticketRow({
              issue: 1,
              state: "launched",
              ticket_state: "done",
              needs_you: true,
              needs_you_kind: "problem",
            }),
            ticketRow({ issue: 2, state: "launched", ticket_state: "done" }),
            ticketRow({ issue: 3, state: "launched", ticket_state: "done" }),
          ],
        },
      },
    ),
  );
  expect(placed()).toEqual(["done alpha-1"]);
  expect(screen.getByTestId("done-collapsed")).toHaveTextContent(
    "2 older done",
  );
});
