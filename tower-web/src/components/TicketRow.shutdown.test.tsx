// A shutdown hold on a ticket row is shown but never releasable; a skipped restart shows why.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Hold, NeedsEntry } from "../types";
import { TicketRow } from "./TicketRow";

const shutdownHold: Hold = {
  id: "shutdown",
  repo: "alpha",
  scope: "shutdown",
  target: 12,
  reason: "draining for a restart",
  placed_at: "2026-12-15T10:00:00Z",
  placed_by: "shutdown",
};

const repoHold: Hold = {
  id: "0123456789ab",
  repo: "alpha",
  scope: "repo",
  target: null,
  reason: "freeze for release",
  placed_at: "2026-12-15T09:00:00Z",
  placed_by: "human",
};

function entry(over: Partial<NeedsEntry> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue: 12,
    kind: "decision",
    status: "waiting_human",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: "Ticket twelve",
    flow: "12-ticket-aaaa",
    stage: "plan",
    since: "2026-12-01T10:00:00+00:00",
    reason: null,
    ...over,
  };
}

let posts: Array<{ kind: string; payload: unknown }>;

beforeEach(() => {
  posts = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method === "POST") posts.push(JSON.parse(String(init.body)));
      return new Response(JSON.stringify({ id: "c1", status: "ok" }), {
        status: 200,
      });
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

function renderRow(e: NeedsEntry, held?: Hold[]) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <TicketRow
        entry={e}
        worktree={null}
        expanded
        onToggle={() => {}}
        held={held}
      />
    </QueryClientProvider>,
  );
  return screen.getByTestId("ticket-alpha-12");
}

test("a shutdown hold shows its reason and offers no release", () => {
  const row = renderRow(entry(), [shutdownHold]);
  expect(row).toHaveTextContent("draining for a restart");
  expect(
    screen.queryByRole("button", { name: /release/i }),
  ).not.toBeInTheDocument();
});

test("a skipped restart shows its reason", () => {
  const row = renderRow(
    entry({ shutdown_skip: "not restarted: its worktree is gone" }),
  );
  expect(row).toHaveTextContent("not restarted: its worktree is gone");
});

test("a real hold beside a shutdown hold can still be released", async () => {
  const row = renderRow(entry(), [shutdownHold, repoHold]);
  expect(row).toHaveTextContent("draining for a restart");
  expect(row).toHaveTextContent("freeze for release");

  // getByRole throws on two matches, so the shutdown hold adds no second Release.
  fireEvent.click(screen.getByRole("button", { name: /release/i }));
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0]?.kind).toBe("release");
  expect(posts[0]?.payload).toEqual({ scope: "repo" });
});
