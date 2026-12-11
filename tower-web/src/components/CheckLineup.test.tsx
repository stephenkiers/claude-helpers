import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import { CheckLineup, flowTestsLine, ordinal } from "./CheckLineup";

let rows: unknown;
const fetchMock = vi.fn();

function reply(body: unknown) {
  return { ok: true, status: 200, statusText: "OK", json: async () => body };
}

function ticket(over: Record<string, unknown>) {
  return {
    repo: "owner.alpha",
    label: "fast",
    worktree: "/work/alpha-7",
    state: "running",
    position: null,
    priority: "normal",
    limit: 1,
    waiting_secs: null,
    running_secs: 65,
    flow: null,
    behind: null,
    ...over,
  };
}

function show(props: Parameters<typeof CheckLineup>[0] = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <CheckLineup {...props} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  rows = [];
  fetchMock.mockReset();
  fetchMock.mockImplementation(async () => reply(rows));
  vi.stubGlobal("fetch", fetchMock);
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

test("a short-lane row carries a short label and a main-lane row does not", async () => {
  rows = [
    ticket({ label: "suite", lane: "main" }),
    ticket({ label: "spec", lane: "short", key: "owner.alpha.short" }),
  ];
  show();
  const running = await screen.findAllByTestId("lineup-running");
  expect(running).toHaveLength(2);
  expect(
    within(running[0] as HTMLElement).queryByTestId("lineup-short"),
  ).toBeNull();
  expect(
    within(running[1] as HTMLElement).getByTestId("lineup-short"),
  ).toHaveTextContent("short");
  expect(screen.getAllByTestId("lineup-short")).toHaveLength(1);
});

test("an empty queue says so", async () => {
  show();
  expect(await screen.findByText("No checks queued")).toBeInTheDocument();
});

test("running rows come first, then waiting rows in position order, with gate badge and times", async () => {
  rows = [
    ticket({
      flow: { repo: "alpha", name: "7-x-aaaa", issue: 7, title: "Alpha seven" },
    }),
    ticket({
      state: "waiting",
      position: 1,
      priority: "gate",
      running_secs: null,
      waiting_secs: 30,
      label: "merge-gate",
      worktree: "/work/beta-9",
      repo: "owner.beta",
    }),
    ticket({
      state: "waiting",
      position: 2,
      running_secs: null,
      waiting_secs: 5,
      worktree: "/work/alpha-8",
    }),
  ];
  show();
  const running = await screen.findByTestId("lineup-running");
  expect(running).toHaveTextContent("#7 Alpha seven");
  expect(running).toHaveTextContent("running 1m 5s");
  expect(within(running).getByRole("link")).toHaveAttribute(
    "href",
    "/flow/alpha/7-x-aaaa",
  );
  const waiting = screen.getAllByTestId("lineup-waiting");
  expect(waiting).toHaveLength(2);
  expect(waiting[0]).toHaveTextContent("#1");
  expect(waiting[0]).toHaveTextContent("merge-gate beta-9");
  expect(waiting[0]).toHaveTextContent("waited 30s");
  expect(
    within(waiting[0] as HTMLElement).getByTestId("lineup-gate"),
  ).toHaveTextContent("gate");
  expect(waiting[1]).toHaveTextContent("#2");
  expect(screen.getAllByTestId("lineup-gate")).toHaveLength(1);
  const order = screen
    .getAllByTestId(/^lineup-(running|waiting)$/)
    .map((e) => e.getAttribute("data-testid"));
  expect(order).toEqual(["lineup-running", "lineup-waiting", "lineup-waiting"]);
});

test("a hidden repo hides its checks", async () => {
  rows = [
    ticket({
      flow: { repo: "alpha", name: "7-x-aaaa", issue: 7, title: "Alpha seven" },
    }),
    ticket({
      repo: "owner.beta",
      worktree: "/work/beta-1",
      label: "beta-check",
    }),
  ];
  show({
    hidden: (r) => r === "alpha" || r === "beta",
    repos: ["alpha", "beta"],
  });
  expect(await screen.findByText("No checks queued")).toBeInTheDocument();
});

test("a non-list answer is treated as an empty queue", async () => {
  rows = {};
  show();
  expect(await screen.findByText("No checks queued")).toBeInTheDocument();
});

test("flowTestsLine and ordinal", () => {
  const t = ticket({
    state: "waiting",
    position: 3,
    waiting_secs: 1,
    running_secs: null,
    flow: { repo: "alpha", name: "f", issue: 1, title: null },
    behind: { label: "slow", worktree: "/w/x", issue: null },
  });
  expect(flowTestsLine([t] as never, "alpha", "f")).toBe(
    "Tests: waiting, 3rd in line (behind slow)",
  );
  expect(flowTestsLine([t] as never, "beta", "f")).toBeNull();
  expect([1, 2, 3, 4, 11, 12, 21, 22].map(ordinal)).toEqual([
    "1st",
    "2nd",
    "3rd",
    "4th",
    "11th",
    "12th",
    "21st",
    "22nd",
  ]);
});
