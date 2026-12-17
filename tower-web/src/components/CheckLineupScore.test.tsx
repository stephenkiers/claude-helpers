import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import { CheckLineup } from "./CheckLineup";

let rows: unknown[];
const fetchMock = vi.fn();

function reply(body: unknown) {
  return { ok: true, status: 200, statusText: "OK", json: async () => body };
}

function waiting(over: Record<string, unknown>) {
  return {
    repo: "o.shown",
    label: "shown-check",
    worktree: "/work/shown-1",
    state: "waiting",
    position: 1,
    priority: "normal",
    limit: 1,
    waiting_secs: 10,
    running_secs: null,
    flow: null,
    behind: null,
    key: "o.shown",
    ticket: "0000000001.json",
    enqueued: 1,
    band: 0,
    moved: false,
    movable: false,
    tower_repo: null,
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
  fetchMock.mockImplementation(async (url: string) =>
    reply(url === "/api/check-queue/limits" ? [] : rows),
  );
  vi.stubGlobal("fetch", fetchMock);
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

test("a hidden repo's scored waiter is never named, shown or counted", async () => {
  rows = [
    waiting({
      repo: "o.hidden",
      key: "o.hidden",
      label: "secret-suite",
      worktree: "/work/secret-wt",
      score: 980,
      scored: true,
    }),
    waiting({
      repo: "o.hidden",
      key: "o.hidden",
      label: "secret-flow-check",
      worktree: "/work/secret-flow-wt",
      position: 2,
      ticket: "0000000002.json",
      enqueued: 2,
      score: 870,
      scored: true,
      flow: {
        repo: "hidden",
        name: "9-secret-zzzz",
        issue: 9,
        title: "Secret nine",
      },
    }),
    waiting({ score: 135, scored: true }),
  ];
  show({
    hidden: (r) => r === "hidden",
    repos: ["hidden", "shown"],
  });
  const rowsShown = await screen.findAllByTestId("lineup-waiting");
  expect(rowsShown).toHaveLength(1);
  const shownText = rowsShown[0]?.textContent ?? "";
  expect(shownText).toContain("#1");
  expect(shownText).toContain("score 135");

  const text = screen.getByTestId("check-lineup").textContent ?? "";
  expect(text).not.toContain("o/hidden");
  expect(text).not.toContain("o.hidden");
  expect(text).not.toContain("hidden");
  for (const name of [
    "secret-suite",
    "secret-wt",
    "secret-flow-check",
    "secret-flow-wt",
    "Secret nine",
    "#9",
    "980",
    "870",
  ]) {
    expect(text).not.toContain(name);
  }
  expect(text.match(/score/g) ?? []).toHaveLength(1);
  // No count or summary reflects the hidden waiters: nothing says 2 or 3 of anything.
  expect(text).not.toMatch(/\b[23]\b/);
  expect(text).not.toContain("#2");
});

test("a waiting row with no score renders no score text", async () => {
  rows = [waiting({})];
  show();
  await screen.findByTestId("lineup-waiting");
  expect(screen.queryByTestId("lineup-score")).toBeNull();
  expect(screen.getByTestId("check-lineup").textContent).not.toContain("score");
});
