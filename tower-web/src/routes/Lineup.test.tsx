import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { LineupTicket, Snapshot } from "../types";
import { Lineup } from "./Lineup";

const snapshot: Snapshot = {
  repos: ["alpha", "beta"],
  view: { repos: { beta: { shown: false } } },
  flows: { alpha: [], beta: [] },
  needs: { top: [], rest: {} },
  counts: {},
};

function running(repo: string, issue: number, title: string): LineupTicket {
  return {
    repo: `owner.${repo}`,
    label: "fast",
    worktree: `/work/${repo}-${issue}`,
    state: "running",
    position: null,
    priority: "normal",
    limit: 1,
    waiting_secs: null,
    running_secs: 65,
    flow: { repo, name: `${issue}-x-aaaa`, issue, title },
    behind: null,
  };
}

const fetchMock = vi.fn();
const queueRequests = () =>
  fetchMock.mock.calls.filter((c) => String(c[0]) === "/api/check-queue")
    .length;

async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function show() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Lineup />
    </QueryClientProvider>,
  );
  await advance(10);
}

beforeEach(() => {
  vi.useFakeTimers();
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u.startsWith("/api/snapshot")) {
      return new Response(JSON.stringify(snapshot));
    }
    if (u === "/api/check-queue") {
      return new Response(
        JSON.stringify([
          running("alpha", 7, "Alpha seven"),
          running("beta", 9, "Beta nine"),
        ]),
      );
    }
    return new Response("[]");
  });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("shows the check lineup without the checks of a hidden repo", async () => {
  await show();
  const panel = screen.getByTestId("check-lineup");
  expect(panel).toHaveTextContent("#7 Alpha seven");
  expect(panel).not.toHaveTextContent("Beta nine");
});

test("a running check's time advances without a new response", async () => {
  await show();
  const row = screen.getByTestId("lineup-running");
  expect(row).toHaveTextContent("running 1m 5s");
  const requests = queueRequests();

  // Short of the 5 s re-fetch, so only the page's own clock can move the time.
  await advance(4000);

  expect(queueRequests()).toBe(requests);
  expect(row).toHaveTextContent(/running 1m [89]s/);
});
