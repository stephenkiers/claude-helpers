import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import type { NeedsEntry } from "../types";
import { TicketHeader } from "./TicketHeader";

function readyToClose(overrides: Partial<NeedsEntry> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue: 12,
    kind: "merge",
    status: "ready_to_close",
    priority: 50,
    cards: [],
    waiting_secs: 0,
    title: "Walls",
    flow: null,
    stage: null,
    since: null,
    reason: "every requirement is met",
    ...overrides,
  } as NeedsEntry;
}

function renderHeader(entry: NeedsEntry, readOnly = false) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <TicketHeader
        entry={entry}
        expanded={false}
        bodyId="body-12"
        titleId="title-12"
        onToggle={() => {}}
        worktree={null}
        readOnly={readOnly}
      />
    </QueryClientProvider>,
  );
}

test("a ready_to_close entry with no tags reads 'ready to close' with no leading separator", () => {
  const { container } = renderHeader(readyToClose());
  const line = container.querySelector("button > span.block");
  expect(line?.textContent?.trim()).toBe("ready to close");
  expect(line?.textContent?.startsWith("·")).toBe(false);
  expect(screen.getByText("ready to close")).toBeTruthy();
});
