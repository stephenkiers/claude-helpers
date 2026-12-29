// The row inside a ticket page: the page header has the title, priority, hold and flow link.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { NeedsEntry } from "../types";
import { TicketRow } from "./TicketRow";

const base: NeedsEntry = {
  repo: "alpha",
  issue: 12,
  kind: "decision",
  status: "waiting_human",
  priority: 30,
  cards: [
    {
      id: "q1",
      status: "open",
      kind: "approach",
      stage: "plan",
      ticket: { issue: 12, title: "Ticket", purpose: "Purpose", stage: "plan" },
      decision: "Question q1?",
      why: "Context q1",
      options: [{ id: "a", label: "Alpha", consequence: "does a" }],
      experts: [],
      recommended: "a",
      themes: [],
      similar: [],
    },
  ],
  waiting_secs: 60,
  title: "Ticket twelve",
  flow: "12-ticket-aaaa",
  stage: "plan",
  since: "2026-12-01T10:00:00+00:00",
  reason: null,
};

function show(entry: NeedsEntry, embedded: boolean) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <TicketRow
        entry={entry}
        worktree={null}
        expanded={!embedded}
        onToggle={() => {}}
        embedded={embedded}
      />
    </QueryClientProvider>,
  );
}

const stop: NeedsEntry = {
  ...base,
  kind: "problem",
  status: "stopped",
  cards: [],
  cls: "refused",
  reason: "It stopped",
};

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 200 })),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

test("embedded: open with its cards and reply box, without the title toggle, priority or hold controls", () => {
  const plain = show(base, false);
  const controls = () => ({
    toggle: screen.queryByTestId("ticket-chevron") !== null,
    priority: screen.queryAllByRole("combobox").length > 0,
    hold: screen.queryAllByRole("button", { name: /hold/i }).length > 0,
  });
  expect(controls()).toEqual({ toggle: true, priority: true, hold: true });
  plain.unmount();

  show(base, true);
  expect(controls()).toEqual({ toggle: false, priority: false, hold: false });
  expect(screen.queryByText("Ticket twelve")).toBeNull();
  expect(screen.getByRole("region", { name: "Needs you" })).toBeVisible();
  expect(screen.getByText("Question q1?")).toBeVisible();
  expect(screen.getByRole("textbox", { name: "Reply" })).toBeVisible();
});

test("embedded: the summary line still counts picks that were not sent", () => {
  show(base, true);
  fireEvent.click(
    screen.getByRole("button", { name: "Select this option: Alpha" }),
  );
  expect(screen.getByText(/· 1 picked, not sent$/)).toBeVisible();
});

test("embedded: a stop has no Open flow link", () => {
  const plain = show(stop, false);
  expect(screen.getByRole("link", { name: "Open flow" })).toBeVisible();
  plain.unmount();
  show(stop, true);
  expect(screen.queryByRole("link", { name: "Open flow" })).toBeNull();
});
