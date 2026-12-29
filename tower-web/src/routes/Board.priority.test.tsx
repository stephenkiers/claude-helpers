import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import type { Snapshot, TicketRow } from "../types";
import { Board } from "./Board";
import { TicketPage } from "./ticket/TicketPage";

function ticket(over: Partial<TicketRow> & { issue: number }): TicketRow {
  return {
    title: `Ticket ${over.issue}`,
    priority: 30,
    requires: [],
    required_by: [],
    related: [],
    waits_on_steps: [],
    epic: null,
    added: "2026-12-01T10:00:00+00:00",
    state: "queued",
    ...over,
  };
}

// #12 is stored at 30 and raised to 80 by #13, which requires it.
const snapshot: Snapshot = {
  repos: ["alpha"],
  view: { repos: {} },
  flows: {},
  needs: { top: [], rest: {} },
  counts: {},
  tickets: {
    alpha: [
      ticket({
        issue: 12,
        required_by: [13],
        priority_reason: { own: 30, effective: 80, inherited_from: [13] },
      }),
      ticket({
        issue: 13,
        priority: 80,
        requires: [{ issue: 12, met: false, why: "open" }],
        priority_reason: { own: 80, effective: 80, inherited_from: [] },
      }),
    ],
  },
};

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: unknown) => ({
      ok: true,
      status: 200,
      statusText: "OK",
      json: async () => (String(url) === "/api/snapshot" ? snapshot : {}),
    })),
  );
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

test("a raised priority is shown on the card and used by the filter, while the select keeps the stored one", async () => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Board />
      <TicketPage
        repo="alpha"
        issue={12}
        search={{}}
        onSearchChange={() => {}}
      />
    </QueryClientProvider>,
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(10);
  });

  expect(screen.getByTestId("priority-alpha-12")).toHaveTextContent("80");

  const filter = within(screen.getByTestId("filters")).getByLabelText(
    "Minimum priority",
  );
  fireEvent.change(filter, { target: { value: "80" } });
  expect(screen.getByTestId("card-alpha-13")).toBeInTheDocument();
  expect(screen.getByTestId("card-alpha-12")).toBeInTheDocument();

  fireEvent.change(filter, { target: { value: "81" } });
  expect(screen.queryByTestId("card-alpha-13")).not.toBeInTheDocument();
  expect(screen.queryByTestId("card-alpha-12")).not.toBeInTheDocument();
  expect(
    within(screen.getByTestId("ticket-head")).getByLabelText(
      "Priority for #12",
    ),
  ).toHaveValue("30");
});
