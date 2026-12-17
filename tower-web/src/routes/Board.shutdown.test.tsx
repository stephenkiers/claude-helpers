// Board cards during a graceful shutdown: held ones wait without a release, skipped ones say why.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Hold, ReadableFlowRow, Snapshot, TicketRow } from "../types";
import { Board } from "./Board";

function shutdownHold(issue: number): Hold {
  return {
    id: "shutdown",
    repo: "alpha",
    scope: "shutdown",
    target: issue,
    reason: "draining for a restart",
    placed_at: "2026-12-15T10:00:00Z",
    placed_by: "shutdown",
  };
}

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

function ticket(issue: number, over: Partial<TicketRow> = {}): TicketRow {
  return {
    issue,
    title: `Ticket ${issue}`,
    priority: 30,
    requires: [],
    required_by: [],
    related: [],
    epic: null,
    added: "2026-12-02T00:00:00+00:00",
    state: "queued",
    ...over,
  };
}

async function show(flows: ReadableFlowRow[], tickets: TicketRow[]) {
  const snapshot = {
    repos: ["alpha"],
    view: { repos: {} },
    flows: { alpha: flows },
    needs: { top: [], rest: {} },
    counts: {},
    tickets: { alpha: tickets },
  } as unknown as Snapshot;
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

beforeEach(() => {
  sessionStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

test("a shutdown-held card reads Shutdown · waiting and offers no release", async () => {
  await show(
    [flow({ issue: 12, held_by: [shutdownHold(12)] })],
    [ticket(13, { held_by: [shutdownHold(13)] })],
  );
  for (const id of ["card-alpha-12", "card-alpha-13"]) {
    const card = screen.getByTestId(id);
    expect(card).toHaveTextContent("Shutdown · waiting");
    expect(
      within(card).queryByRole("button", { name: /release/i }),
    ).not.toBeInTheDocument();
  }
});

test("a skipped card shows its reason", async () => {
  await show(
    [flow({ issue: 12, shutdown_skip: "not restarted: its worktree is gone" })],
    [ticket(13, { shutdown_skip: "not restarted: its repo is paused" })],
  );
  expect(screen.getByTestId("card-alpha-12")).toHaveTextContent(
    "not restarted: its worktree is gone",
  );
  expect(screen.getByTestId("card-alpha-13")).toHaveTextContent(
    "not restarted: its repo is paused",
  );
});
