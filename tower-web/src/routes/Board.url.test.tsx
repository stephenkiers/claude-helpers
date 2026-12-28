// The Board's filters in the URL, through the app's real routes.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { createAppRouter } from "../App";
import type { ReadableFlowRow } from "../types";
import { TEXT_DEBOUNCE_MS } from "./board/useBoardSearch";

function flow(issue: number, over: Partial<ReadableFlowRow>): ReadableFlowRow {
  return {
    name: `${issue}-thing-aaaa`,
    repo: "alpha",
    issue,
    title: `Ticket ${issue}`,
    stage: "implement",
    status: "running",
    priority: 30,
    epic: null,
    in_state_secs: 100,
    stale: false,
    worktree: null,
    created: "2026-12-01T10:00:00+00:00",
    ...over,
  };
}

const SNAPSHOT = {
  repos: ["alpha"],
  view: { repos: {} },
  flows: {
    alpha: [
      flow(1, { title: "Walls" }),
      flow(2, { title: "Doors", status: "waiting_human" }),
    ],
  },
  needs: { top: [], rest: {} },
  counts: {},
  tickets: {},
};

async function flush(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function open(url: string) {
  const history = createMemoryHistory({ initialEntries: [url] });
  const router = createAppRouter(history);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  await flush(20);
  return { history, router };
}

const cards = () =>
  screen
    .queryAllByTestId(/^card-/)
    .map((e) => e.getAttribute("data-testid"))
    .sort();
const box = () => screen.getByRole("searchbox", { name: "Search" });
const type = (value: string) => fireEvent.change(box(), { target: { value } });

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("scrollTo", vi.fn());
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async (url: unknown) =>
        new Response(
          JSON.stringify(String(url) === "/api/snapshot" ? SNAPSHOT : {}),
          { status: 200 },
        ),
    ),
  );
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("filters in the URL apply on load, and the Board tab stays active", async () => {
  const { history } = await open("/board?needsMe=true");
  expect(cards()).toEqual(["card-alpha-2"]);
  expect(screen.getByLabelText("Needs me only")).toBeChecked();
  expect(screen.getByRole("link", { name: "Board" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(history.location.search).toBe("?needsMe=true");
});

test("loading the plain Board writes no defaults into the URL", async () => {
  const { history } = await open("/board");
  expect(cards()).toEqual(["card-alpha-1", "card-alpha-2"]);
  expect(history.location.href).toBe("/board");
});

test("typing filters at once; the URL follows after the pause, by replace", async () => {
  const { history } = await open("/board");
  const entries = history.length;
  type("wal");
  expect(cards()).toEqual(["card-alpha-1"]);
  await flush(TEXT_DEBOUNCE_MS - 1);
  expect(history.location.search).toBe("");
  type("walls");
  await flush(TEXT_DEBOUNCE_MS - 1);
  expect(history.location.search).toBe("");
  await flush(20);
  expect(history.location.search).toBe("?q=walls");
  expect(history.length).toBe(entries);
  expect(box()).toHaveValue("walls");
});

test("a filter set while the text waits keeps both", async () => {
  const { history } = await open("/board");
  type("doors");
  fireEvent.click(screen.getByLabelText("Needs me only"));
  await flush(TEXT_DEBOUNCE_MS + 20);
  const params = new URLSearchParams(history.location.search);
  expect(params.get("q")).toBe("doors");
  expect(params.get("needsMe")).toBe("true");
  expect(box()).toHaveValue("doors");
});

test("leaving before the pause ends does not come back to the Board", async () => {
  const { history } = await open("/board");
  type("walls");
  fireEvent.click(screen.getByRole("link", { name: /monitor/i }));
  await flush(20);
  expect(history.location.pathname).toBe("/monitor/disk");
  await flush(TEXT_DEBOUNCE_MS * 2);
  expect(history.location.href).toBe("/monitor/disk");
});

test("search text changed from outside replaces the box, even back to an earlier text", async () => {
  const { router } = await open("/board");
  type("walls");
  await flush(TEXT_DEBOUNCE_MS + 20);
  for (const q of ["doors", "walls"]) {
    await act(async () => {
      void router.navigate({ to: "/board", search: { q } });
    });
    await flush(20);
    expect(box()).toHaveValue(q);
  }
  expect(cards()).toEqual(["card-alpha-1"]);
});
