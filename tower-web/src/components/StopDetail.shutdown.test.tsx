import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { StopActions } from "./StopDetail";

const shutdownHold = {
  id: "shutdown",
  repo: "alpha",
  scope: "shutdown",
  target: null,
  reason: "flow3 is shutting down",
  placed_at: "2026-12-15T10:00:00Z",
  placed_by: "flow3 shutdown",
};

const preview = {
  scope: "ticket",
  target: 7,
  covers: [
    {
      issue: 7,
      title: "Runner",
      status: "open",
      stage: "implement",
      running: false,
      held_by: [shutdownHold],
    },
  ],
  existing: null,
};

afterEach(() => {
  vi.unstubAllGlobals();
});

test("a stop held by a shutdown offers no release control and no 'Release the hold' text", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      ok: true,
      status: 200,
      statusText: "OK",
      json: async () => preview,
    })),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <StopActions repo="alpha" issue={7} stage="implement" cls="held" />
    </QueryClientProvider>,
  );

  await waitFor(() => {
    expect(screen.queryByText("Checking holds...")).toBeNull();
  });

  expect(screen.queryByText(/Release the hold/)).toBeNull();
  expect(screen.queryByRole("button", { name: /release/i })).toBeNull();
});
