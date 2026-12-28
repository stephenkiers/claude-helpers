// A ready-to-close epic on Needs you is held as an epic, the same as its Board card, not as a ticket.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { NeedsEntry } from "../types";
import { TicketRow } from "./TicketRow";

function entry(over: Partial<NeedsEntry> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue: 12,
    kind: "merge",
    status: "ready_to_close",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: "Epic twelve",
    flow: null,
    stage: null,
    since: null,
    reason: "every requirement is met",
    ...over,
  };
}

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({}), { status: 200 })),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

test("a ready-to-close epic row offers the epic hold, not a ticket hold", async () => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <TicketRow
        entry={entry()}
        worktree={null}
        expanded
        onToggle={() => {}}
      />
    </QueryClientProvider>,
  );
  screen.getByRole("button", { name: "Hold" }).click();
  expect(
    await screen.findByRole("heading", { name: "Hold epic #12?" }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("heading", { name: "Hold #12?" }),
  ).not.toBeInTheDocument();
});
