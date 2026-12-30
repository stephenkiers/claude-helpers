// Who a card asks for follows the server's needs_you and needs entries, not the flow status alone.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Hold, ReadableFlowRow, Snapshot, TicketRow } from "../types";
import { Board } from "./Board";
import { TicketPage } from "./ticket/TicketPage";

const ticketHold: Hold = {
  id: "ticket-12",
  repo: "alpha",
  scope: "ticket",
  target: 12,
  reason: "waiting on a design call",
  placed_at: "2026-12-15T10:00:00Z",
  placed_by: "human",
};

function flow(
  issue: number,
  over: Partial<ReadableFlowRow> = {},
): ReadableFlowRow {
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

function ticket(issue: number, over: Partial<TicketRow> = {}): TicketRow {
  return {
    issue,
    title: `Ticket ${issue}`,
    priority: 30,
    requires: [],
    required_by: [],
    related: [],
    waits_on_steps: [],
    epic: null,
    added: "2026-12-02T00:00:00+00:00",
    state: "launched",
    needs_you: false,
    needs_you_kind: null,
    ...over,
  };
}

// 11: failed launch, no flow. 12: held, needs a human. 13: stopped, does not.
// 14: running. 15: queued.
const snapshot = {
  repos: ["alpha"],
  view: { repos: {} },
  flows: {
    alpha: [
      flow(12, { status: "waiting_human", held_by: [ticketHold] }),
      flow(13, { status: "stopped" }),
      flow(14),
    ],
  },
  needs: {
    top: [],
    rest: {},
    entries: [
      {
        repo: "alpha",
        issue: 11,
        flow: null,
        kind: "problem",
        status: "launch_failed",
        reason: "git push was rejected",
        priority: 30,
        cards: [],
        waiting_secs: 60,
        title: "Ticket 11",
        stage: null,
        since: null,
      },
      {
        repo: "alpha",
        issue: 12,
        flow: "12-thing-aaaa",
        kind: "decision",
        status: "waiting_human",
      },
    ],
  },
  counts: {},
  tickets: {
    alpha: [
      ticket(11, {
        state: "launch_failed",
        registry_state: "launch_failed",
        ticket_state: "not_started",
        needs_you: true,
        needs_you_kind: "problem",
      }),
      ticket(12, {
        needs_you: true,
        needs_you_kind: "decision",
        held: true,
        held_by: [ticketHold],
      }),
      ticket(13),
      ticket(14),
      ticket(15, { state: "queued" }),
    ],
  },
} as unknown as Snapshot;

async function show() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: unknown) => ({
      ok: true,
      status: 200,
      statusText: "OK",
      json: async () => (String(url) === "/api/snapshot" ? snapshot : {}),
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
  await screen.findByTestId("column-queued");
}

const column = (name: string) => within(screen.getByTestId(`column-${name}`));

beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

test("a failed launch with no flow is in Error with a launch failed badge", async () => {
  await show();
  const card = column("error").getByTestId("card-alpha-11");
  const need = within(card).getByTestId("need-alpha-11");
  expect(need).toHaveTextContent("Problem");
  expect(need).toHaveTextContent("launch failed");
});

test("a failed-launch ticket's page shows why it failed and that it will not relaunch", async () => {
  await show();
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <TicketPage
        repo="alpha"
        issue={11}
        search={{ tab: "needs" }}
        onSearchChange={() => {}}
      />
    </QueryClientProvider>,
  );
  expect(await screen.findAllByText("git push was rejected")).not.toHaveLength(
    0,
  );
  expect(
    screen.getByText("Tower will not launch it again until it is requeued."),
  ).toBeInTheDocument();
});

test("a held flow whose row needs a human stays in its stage and asks for a decision", async () => {
  await show();
  const card = column("implement").getByTestId("card-alpha-12");
  expect(within(card).getByTestId("need-alpha-12")).toHaveTextContent("Decide");
});

test("a stopped flow whose row needs no human stays in its stage column", async () => {
  await show();
  expect(column("implement").getByTestId("card-alpha-13")).toBeInTheDocument();
  expect(screen.queryByTestId("need-alpha-13")).not.toBeInTheDocument();
});

test("Needs me only keeps exactly the cards that need you", async () => {
  await show();
  fireEvent.click(screen.getByLabelText("Needs me only"));
  const cards = () =>
    screen
      .queryAllByTestId(/^card-alpha-\d+$/)
      .map((el) => el.dataset.testid)
      .sort();
  expect(cards()).toEqual(["card-alpha-11", "card-alpha-12"]);
});
