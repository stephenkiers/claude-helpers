import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import { QueueLink } from "./QueueLink";

const fetchMock = vi.fn();

function answer(rows: unknown) {
  fetchMock.mockImplementation(async () => ({
    ok: true,
    status: 200,
    statusText: "OK",
    json: async () => rows,
  }));
}

function ticket(over: Record<string, unknown>) {
  return {
    repo: "owner.alpha",
    label: "fast",
    worktree: "/work/alpha-7",
    state: "waiting",
    position: 1,
    priority: "normal",
    limit: 1,
    waiting_secs: 5,
    running_secs: null,
    flow: null,
    behind: null,
    ...over,
  };
}

function show() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <QueueLink hidden={(r) => r === "beta"} repos={["alpha", "beta"]} />
    </QueryClientProvider>,
  );
}

async function expectLink(name: string) {
  expect(await screen.findByRole("link", { name })).toHaveAttribute(
    "href",
    "/monitor/lineup",
  );
}

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

test("counts running and waiting checks, leaving out hidden repos", async () => {
  answer([
    ticket({ state: "running", position: null }),
    ticket({ position: 1 }),
    ticket({ position: 2 }),
    ticket({ position: 3 }),
    ticket({ position: 4, repo: "owner.beta", worktree: "/work/beta-1" }),
  ]);
  show();
  await expectLink("Queue: 1 running, 3 waiting");
});

test("an empty queue reads zero running and zero waiting", async () => {
  answer([]);
  show();
  await expectLink("Queue: 0 running, 0 waiting");
});

test("reads loading before the answer arrives", async () => {
  fetchMock.mockImplementation(() => new Promise(() => {}));
  show();
  await expectLink("Queue: loading");
});

test("reads unavailable when the queue cannot be fetched", async () => {
  fetchMock.mockRejectedValue(new Error("down"));
  show();
  await expectLink("Queue unavailable");
});
