import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import type { Snapshot } from "../types";
import { Board } from "./Board";

const snapshot = {
  repos: ["alpha"],
  view: { repos: {} },
  flows: {
    alpha: [
      {
        name: "12-thing-aaaa",
        repo: "alpha",
        issue: 12,
        title: "Ticket 12",
        stage: "implement",
        status: "running",
        priority: 30,
        epic: null,
        in_state_secs: 100,
        stale: false,
        worktree: null,
        created: "2026-12-01T10:00:00+00:00",
      },
    ],
  },
  needs: { top: [], rest: {} },
  counts: {},
  tickets: {},
} as unknown as Snapshot;

const fetchMock = vi.fn();

async function flush(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    const body =
      u === "/api/snapshot"
        ? snapshot
        : u.startsWith("/api/check-queue")
          ? []
          : {};
    return { ok: true, status: 200, statusText: "OK", json: async () => body };
  });
  vi.stubGlobal("fetch", fetchMock);
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

test("the board links to the queue instead of showing the check lineup panel", async () => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Board />
    </QueryClientProvider>,
  );
  await flush(10);
  // Long enough for any poll the board starts once its cards are up.
  await flush(10_000);

  expect(screen.getByTestId("card-alpha-12")).toBeInTheDocument();
  expect(
    screen.getByRole("link", { name: "Queue: 0 running, 0 waiting" }),
  ).toHaveAttribute("href", "/monitor/lineup");
  expect(screen.queryByTestId("check-lineup")).toBeNull();
  expect(fetchMock.mock.calls.map((c) => String(c[0]))).not.toContain(
    "/api/check-queue/limits",
  );
});
