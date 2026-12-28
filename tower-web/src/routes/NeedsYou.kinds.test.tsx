// The Needs you page's failed-launch and ready-epic rows, and its search over the new status and kind values.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { NeedsEntry, Snapshot } from "../types";
import { NeedsYou } from "./NeedsYou";

function entry(over: Partial<NeedsEntry>): NeedsEntry {
  return {
    repo: "alpha",
    issue: 1,
    kind: "problem",
    status: "stopped",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: "Ticket",
    flow: "1-ticket-aaaa",
    stage: "implement",
    since: "2026-12-01T10:00:00+00:00",
    reason: "check failed",
    ...over,
  };
}

const failed = entry({
  issue: 31,
  title: "Broken start",
  status: "launch_failed",
  priority: 10,
  flow: null,
  stage: null,
  since: null,
  cls: "launch_failed",
  reason: "gh: worktree already exists",
});

const ready = entry({
  issue: 30,
  title: "Big epic",
  kind: "information",
  status: "ready_to_close",
  priority: 90,
  flow: null,
  stage: null,
  since: null,
  reason: "every requirement is met",
});

function renderEntries(entries: NeedsEntry[]) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const snapshot = {
    repos: ["alpha"],
    view: { repos: {} },
    flows: {},
    needs: { top: entries.slice(0, 3), rest: {}, entries },
    counts: {},
  } as Snapshot;
  render(
    <QueryClientProvider client={client}>
      <NeedsYou snapshot={snapshot} />
    </QueryClientProvider>,
  );
}

function rowOrder(): (string | null)[] {
  return screen
    .queryAllByTestId(/^ticket-alpha-/)
    .map((el) => el.getAttribute("data-testid"));
}

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 200 })),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  sessionStorage.clear();
});

test("a failed launch and a ready epic have their own rows, in the server's order", () => {
  renderEntries([failed, ready]);

  expect(rowOrder()).toEqual(["ticket-alpha-31", "ticket-alpha-30"]);

  const failedRow = within(screen.getByTestId("ticket-alpha-31"));
  expect(
    failedRow.getByRole("button", { name: /Broken start/ }),
  ).toHaveTextContent(/launch failed · waiting/);
  expect(
    failedRow.getByText("gh: worktree already exists", { exact: false }),
  ).toBeInTheDocument();
  expect(
    failedRow.getByText(
      "Tower will not launch it again until it is requeued.",
      { exact: false },
    ),
  ).toBeInTheDocument();

  const readyRow = within(screen.getByTestId("ticket-alpha-30"));
  const header = readyRow.getByRole("button", { name: /Big epic/ });
  expect(header).toHaveTextContent("ready to close");
  fireEvent.click(header);
  expect(
    readyRow.getByRole("button", { name: "Close issue #30" }),
  ).toBeInTheDocument();
});

test("search tells a failed launch from a stop, and kind:problem finds both", () => {
  renderEntries([failed, entry({ issue: 32, title: "Stopped work" }), ready]);
  const search = screen.getByRole("searchbox", { name: /search/i });
  const find = (value: string) => {
    fireEvent.change(search, { target: { value } });
    return rowOrder();
  };

  expect(find("status:launch_failed")).toEqual(["ticket-alpha-31"]);
  expect(find("status:stopped")).toEqual(["ticket-alpha-32"]);
  expect(find("kind:problem")).toEqual(["ticket-alpha-31", "ticket-alpha-32"]);
});
