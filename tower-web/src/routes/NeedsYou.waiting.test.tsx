// #1397: a dependency stop waits on another ticket, not on you. It sits in a collapsed "Waiting on another
// ticket" group under the list, names the ticket that would unblock it, and is not counted as needing you.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import type { NeedsEntry, Snapshot } from "../types";
import { NeedsYou } from "./NeedsYou";

const waitingStop: NeedsEntry = {
  repo: "alpha",
  issue: 41,
  kind: "problem",
  status: "stopped",
  priority: 30,
  cards: [],
  waiting_secs: 60,
  title: "Needs the parser first",
  flow: "41-parser-aaaa",
  stage: "worktree",
  since: "2026-12-01T10:00:00+00:00",
  reason: "issue #41 depends on #40, which is not merged yet (state: open)",
  cls: "dependency",
  group: "waiting",
  group_why:
    "Waits on #40, which is not merged yet. Resume it once #40 is merged.",
  waiting_on: 40,
  put_away: {
    can: true,
    why: "",
    command: "python3 -m scripts.flow3 abandon 41 --repo alpha",
  },
};

function ui(s: Snapshot) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return (
    <QueryClientProvider client={client}>
      <NeedsYou snapshot={s} />
    </QueryClientProvider>
  );
}

function snap(waiting: NeedsEntry[], shown = true): Snapshot {
  return {
    repos: ["alpha"],
    view: { repos: { alpha: { shown } } },
    flows: {},
    needs: { top: [], rest: {}, entries: [], finished: [], waiting },
    counts: {},
  } as unknown as Snapshot;
}

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 200 })),
  );
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
  localStorage.clear();
});

test("a waiting stop is not a row; it shows under Waiting on another ticket, naming the blocker", () => {
  render(ui(snap([waitingStop])));
  expect(screen.queryByTestId("ticket-alpha-41")).toBeNull();
  expect(screen.getByText("Nothing is waiting on you.")).toBeInTheDocument();
  const group = screen.getByTestId("needs-waiting");
  expect(
    within(group).getByText(/Waiting on another ticket \(1\)/),
  ).toBeInTheDocument();
  const row = within(group).getByTestId("needs-waiting-alpha-41");
  expect(within(row).getByText(/Waits on #40/)).toBeInTheDocument();
  expect(within(row).getByText(/Needs the parser first/)).toBeInTheDocument();
});

test("no waiting group without waiting entries, or when the repo is hidden", () => {
  const { unmount } = render(ui(snap([])));
  expect(screen.queryByTestId("needs-waiting")).toBeNull();
  unmount();
  render(ui(snap([waitingStop], false)));
  expect(screen.queryByTestId("needs-waiting")).toBeNull();
});
