// A merge gate whose branch conflicts has no Merge button.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { NeedsEntry } from "../types";
import { TicketRow } from "./TicketRow";

const entry: NeedsEntry = {
  repo: "alpha",
  issue: 12,
  kind: "merge",
  status: "merge_gate",
  priority: 30,
  cards: [],
  waiting_secs: 60,
  title: "Ticket twelve",
  flow: "12-ticket-aaaa",
  stage: "ship",
  since: "2026-12-01T10:00:00+00:00",
  reason: null,
  head: "abc1234def567890000011112222333344445555",
};

function show(conflicts: string[]) {
  const recap = {
    level: conflicts.length ? "danger" : "ok",
    warnings: [],
    base: "main",
    head: entry.head,
    facts: {
      ahead: 1,
      behind: 1,
      branched_at: null,
      head_at: null,
      conflicts,
      base_commits_naming_issue: [],
      files: [],
      fetched_at: null,
    },
    sections: [],
    cost_usd: null,
    pr_url: null,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(recap), { status: 200 })),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <TicketRow
        entry={entry}
        worktree="/tmp/wt"
        expanded
        onToggle={() => {}}
      />
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

test("a conflicted branch has no Merge, and keeps Send back and Stop", async () => {
  show(["a.txt"]);
  await screen.findByText(/Merge is off: this branch conflicts with main/);
  expect(screen.queryByRole("button", { name: "Merge" })).toBeNull();
  expect(screen.getByRole("button", { name: "Send back" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Update from main" }),
  ).toBeEnabled();
});

test("a clean branch keeps Merge", async () => {
  show([]);
  await screen.findByText("Nothing found against merging");
  expect(screen.getByRole("button", { name: "Merge" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Update from/ })).toBeNull();
});
