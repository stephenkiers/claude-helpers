import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { ticketIndex, ticketKey, useRepoMeta, useTicketRef } from "./ticketRef";
import type { Snapshot, TicketRow } from "./types";

function row(issue: number, title: string, state = "queued"): TicketRow {
  return {
    issue,
    title,
    state,
    priority: 50,
    requires: [],
    required_by: [],
    related: [],
    waits_on_steps: [],
    epic: null,
    added: "2026-01-01T00:00:00Z",
  };
}

function snapshot(betaTitle = "Other", total = 1): Snapshot {
  return {
    repos: ["alpha", "beta"],
    view: { repos: {} },
    flows: {},
    needs: { top: [], rest: {} },
    counts: { total },
    tickets: { alpha: [row(12, "Walls")], beta: [row(12, betaTitle)] },
    repo_meta: {
      alpha: { color: null, issue_url_base: "https://example.test/issues/" },
    },
  };
}

const fetchMock = vi.fn();
let client: QueryClient;

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

async function flush() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(10);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  fetchMock.mockReset();
  fetchMock.mockImplementation(async () => new Response("{}"));
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  client.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("ticketIndex returns the same map for the same snapshot object", () => {
  const snap = snapshot();
  expect(ticketIndex(snap)).toBe(ticketIndex(snap));
  expect(ticketIndex(snap).get(ticketKey("alpha", 12))?.title).toBe("Walls");
  expect(ticketIndex(snap).get(ticketKey("beta", 12))?.title).toBe("Other");
});

test.each([
  ["removed first", [row(7, "Old", "removed"), row(7, "Live")]],
  ["removed last", [row(7, "Live"), row(7, "Old", "removed")]],
])("ticketIndex prefers the live row, %s", (_name, rows) => {
  const snap = { ...snapshot(), tickets: { alpha: rows } };
  expect(ticketIndex(snap).get(ticketKey("alpha", 7))?.title).toBe("Live");
});

test("useTicketRef and useRepoMeta read the cache without requesting", async () => {
  const { result, rerender } = renderHook(
    () => ({
      ticket: useTicketRef("alpha", 12),
      meta: useRepoMeta("alpha"),
      noTicket: useTicketRef("alpha", 99),
      noMeta: useRepoMeta("gamma"),
    }),
    { wrapper },
  );
  await flush();
  expect(result.current.ticket).toBeUndefined();
  expect(result.current.meta).toBeUndefined();

  act(() => {
    client.setQueryData(["snapshot"], snapshot());
  });
  await flush();
  const { ticket, meta } = result.current;
  expect(ticket).toEqual(row(12, "Walls"));
  expect(meta).toEqual(snapshot().repo_meta?.alpha);
  expect(result.current.noTicket).toBeUndefined();
  expect(result.current.noMeta).toBeUndefined();

  act(() => {
    client.setQueryData(["snapshot"], snapshot("Renamed", 2));
  });
  await flush();
  rerender();
  expect(result.current.ticket).toBe(ticket);
  expect(result.current.meta).toBe(meta);
  expect(fetchMock).not.toHaveBeenCalled();
});
