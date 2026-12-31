// The Board marks a flow or ticket card as needing you only when the server's needs.entries names it (a flow card
// by its flow). The card stays in its own column (#1450).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import type { NeedsEntry, ReadableFlowRow, Snapshot } from "../types";
import { Board } from "./Board";

function flow(over: Partial<ReadableFlowRow> = {}): ReadableFlowRow {
  const issue = over.issue ?? 12;
  return {
    name: `${issue}-thing-aaaa`,
    repo: "alpha",
    issue,
    title: `Ticket ${issue}`,
    stage: "implement",
    status: "running",
    priority: 30,
    epic: null,
    in_state_secs: 100,
    stale: false,
    worktree: null,
    created: "2026-12-01T10:00:00+00:00",
    ...over,
  };
}

function entry(issue: number, over: Partial<NeedsEntry> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue,
    kind: "problem",
    status: "stopped",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: `Ticket ${issue}`,
    flow: `${issue}-thing-aaaa`,
    stage: "implement",
    since: "2026-12-04T11:59:00+00:00",
    reason: "it stopped",
    ...over,
  } as NeedsEntry;
}

function ticket(issue: number, over: Record<string, unknown> = {}) {
  return {
    issue,
    title: `Ticket ${issue}`,
    priority: 30,
    requires: [],
    required_by: [],
    related: [],
    epic: null,
    added: "2026-12-01T10:00:00+00:00",
    state: "queued",
    ...over,
  };
}

async function show(
  flows: ReadableFlowRow[],
  entries: NeedsEntry[],
  tickets: unknown[] = [],
) {
  const snapshot = {
    repos: ["alpha"],
    view: { repos: {} },
    flows: { alpha: flows },
    needs: { top: [], rest: {}, entries },
    counts: {},
    tickets: { alpha: tickets },
  } as unknown as Snapshot;
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      ok: true,
      status: 200,
      statusText: "OK",
      json: async () => snapshot,
    })),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Board />
    </QueryClientProvider>,
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(10);
  });
}

function cardsIn(col: string): string[] {
  return within(screen.getByTestId(`column-${col}`))
    .queryAllByTestId(/^card-/)
    .map((e) => e.getAttribute("data-testid") ?? "")
    .sort();
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-04T12:00:00Z"));
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

/** The cards that carry a needs-you marker, by issue. */
function needing(): string[] {
  return screen
    .queryAllByTestId(/^need-alpha-/)
    .map((el) => el.dataset.testid?.replace("need-", "card-") ?? "")
    .sort();
}

test("only the flow named by a needs entry is marked and counted as needing me", async () => {
  await show(
    [
      // Stopped, but no entry.
      flow({ issue: 1, stage: "plan", status: "stopped" }),
      // Running, but the entry says stopped.
      flow({ issue: 2, stage: "review" }),
      // Two flows for one issue; the entry names the second.
      flow({ issue: 3, stage: "spec_tests", status: "stopped" }),
      flow({
        issue: 3,
        name: "3-thing-bbbb",
        stage: "fix",
        status: "stopped",
      }),
    ],
    [
      entry(2, { stage: "review" }),
      entry(3, { flow: "3-thing-bbbb", stage: "fix" }),
    ],
  );

  // Each card stays in its own column.
  expect(cardsIn("plan")).toEqual(["card-alpha-1"]);
  expect(cardsIn("review")).toEqual(["card-alpha-2"]);
  expect(cardsIn("fix")).toEqual(["card-alpha-3"]);
  expect(cardsIn("spec_tests")).toEqual([]);

  // Only the entries' flows carry the marker.
  expect(needing()).toEqual(["card-alpha-2", "card-alpha-3"]);
  expect(screen.getByTestId("need-alpha-2")).toHaveTextContent("Problem");
  expect(screen.getByTestId("need-alpha-3")).toHaveTextContent("Problem");

  fireEvent.click(screen.getByLabelText("Needs me only"));
  expect(cardsIn("plan")).toEqual([]);
  expect(cardsIn("review")).toEqual(["card-alpha-2"]);
  expect(cardsIn("fix")).toEqual(["card-alpha-3"]);
  expect(needing()).toEqual(["card-alpha-2", "card-alpha-3"]);
  expect(screen.queryAllByTestId(/^card-/)).toHaveLength(2);
});

test("failed launches, ready epics with an entry and held questions are marked in their own columns", async () => {
  const noFlow = { flow: null, stage: null };
  await show(
    [
      flow({
        issue: 42,
        stage: "plan",
        status: "waiting_human",
        held_by: [
          {
            id: "h1",
            repo: "alpha",
            scope: "ticket",
            target: 42,
            reason: "later",
            placed_at: "2026-12-04T11:00:00+00:00",
            placed_by: "human",
          },
        ],
      }),
      // Control: a running flow with no entry must not be counted as needing me.
      flow({ issue: 43, stage: "implement" }),
    ],
    [
      entry(40, {
        ...noFlow,
        status: "launch_failed",
        cls: "launch_failed",
        reason: "the launch failed",
      }),
      entry(41, {
        ...noFlow,
        since: null,
        kind: "information",
        status: "ready_to_close",
        reason: "every requirement is met",
      }),
      entry(42, { kind: "decision", status: "waiting_human", stage: "plan" }),
    ],
    [
      ticket(40, { state: "launch_failed", last_error: "the launch failed" }),
      ticket(41, { state: "ready_to_close", kind: "epic" }),
    ],
  );

  expect(needing()).toEqual([
    "card-alpha-40",
    "card-alpha-41",
    "card-alpha-42",
  ]);
  expect(cardsIn("error")).toEqual(["card-alpha-40"]);
  expect(cardsIn("merge_gate")).toEqual(["card-alpha-41"]);
  expect(cardsIn("plan")).toEqual(["card-alpha-42"]);
  expect(screen.getByTestId("need-alpha-40")).toHaveTextContent(
    "launch failed",
  );
  expect(screen.getByTestId("need-alpha-41")).toHaveTextContent("Close epic");
  expect(screen.getByTestId("need-alpha-42")).toHaveTextContent("Decide");

  expect(screen.getByTestId("needs-you-count")).toHaveTextContent("3 need you");
  fireEvent.click(screen.getByLabelText("Needs me only"));
  expect(
    screen
      .queryAllByTestId(/^card-/)
      .map((e) => e.getAttribute("data-testid") ?? "")
      .sort(),
  ).toEqual(["card-alpha-40", "card-alpha-41", "card-alpha-42"]);
});

test("an entry for an older run does not mark the newer run the card shows", async () => {
  await show(
    [
      flow({ issue: 4, stage: "fix", status: "stopped" }),
      flow({
        issue: 4,
        name: "4-thing-bbbb",
        stage: "review",
        status: "running",
        created: "2026-12-02T10:00:00+00:00",
      }),
    ],
    [entry(4, { flow: "4-thing-aaaa", stage: "fix" })],
  );

  expect(cardsIn("review")).toEqual(["card-alpha-4"]);
  expect(cardsIn("fix")).toEqual([]);
  expect(screen.queryByTestId("need-alpha-4")).toBeNull();
});
