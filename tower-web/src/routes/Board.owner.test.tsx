// One issue can have several flow dirs; only the flow the server's entry names is pinned.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { ReadableFlowRow, Snapshot, TicketRow } from "../types";
import { Board } from "./Board";

function flow(
  name: string,
  over: Partial<ReadableFlowRow> = {},
): ReadableFlowRow {
  return {
    name,
    repo: "alpha",
    issue: 12,
    title: "Ticket 12",
    stage: "implement",
    status: "stopped",
    priority: 30,
    epic: null,
    in_state_secs: 100,
    stale: false,
    worktree: null,
    created: "2026-12-01T10:00:00+00:00",
    ...over,
  };
}

function ticket(over: Partial<TicketRow> = {}): TicketRow {
  return {
    issue: 12,
    title: "Ticket 12",
    priority: 30,
    requires: [],
    required_by: [],
    related: [],
    waits_on_steps: [],
    epic: null,
    added: "2026-12-02T00:00:00+00:00",
    state: "launched",
    needs_you: true,
    needs_you_kind: "decision",
    ...over,
  };
}

function snapshotWith(flows: ReadableFlowRow[]): Snapshot {
  return {
    repos: ["alpha"],
    view: { repos: {} },
    flows: { alpha: flows },
    needs: {
      top: [],
      rest: {},
      entries: [
        {
          repo: "alpha",
          issue: 12,
          flow: "12-new-bbbb",
          kind: "decision",
          status: "waiting_human",
        },
      ],
    },
    counts: {},
    tickets: { alpha: [ticket()] },
  } as unknown as Snapshot;
}

async function show(snapshot: Snapshot) {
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

test.each(["stopped", "running"] as const)(
  "an older %s flow beside a newer waiting_human flow keeps its stage column",
  async (oldStatus) => {
    await show(
      snapshotWith([
        flow("12-old-aaaa", { status: oldStatus, stage: "implement" }),
        flow("12-new-bbbb", {
          status: "waiting_human",
          stage: "review",
          created: "2026-12-05T10:00:00+00:00",
        }),
      ]),
    );
    // Only the waiting flow is pinned; the old flow stays in its stage column.
    expect(column("needs_action").getAllByTestId("card-alpha-12")).toHaveLength(
      1,
    );
    expect(column("implement").getAllByTestId("card-alpha-12")).toHaveLength(1);
    expect(column("review").queryAllByTestId("card-alpha-12")).toHaveLength(0);
  },
);
