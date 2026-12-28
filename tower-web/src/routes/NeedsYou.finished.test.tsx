// #1394: finished work (issue closed, PR already merged) sits in a collapsed "Finished" group under the list,
// is not counted as needing you, and offers a confirmed Put away (flow3 abandon) only where abandon can work.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import type { NeedsEntry, Snapshot } from "../types";
import { NeedsYou } from "./NeedsYou";

function entry(over: Partial<NeedsEntry> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue: 12,
    kind: "stop",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: "Ticket twelve",
    flow: "12-ticket-aaaa",
    stage: "implement",
    since: "2026-12-01T10:00:00+00:00",
    reason: "check failed",
    cls: "check",
    ...over,
  };
}

function snap(
  entries: NeedsEntry[],
  finished: NeedsEntry[],
  over: Partial<Snapshot> = {},
): Snapshot {
  return {
    repos: ["alpha"],
    view: { repos: {} },
    flows: {},
    needs: { top: entries, rest: {}, entries, finished },
    counts: {},
    ...over,
  } as Snapshot;
}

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

const fetchMock = vi.fn();

function posted(): { kind: string; payload: Record<string, unknown> }[] {
  return fetchMock.mock.calls
    .filter((c) => String(c[0]) === "/api/command")
    .map((c) => JSON.parse(String((c[1] as RequestInit).body)));
}

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockImplementation(
    async () =>
      new Response(JSON.stringify({ id: "cmd1" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
  );
  vi.stubGlobal("fetch", fetchMock);
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
  localStorage.clear();
});

const closedStop = entry({
  issue: 40,
  title: "Closed elsewhere",
  group: "finished",
  group_why: "Its issue is closed.",
  put_away: {
    can: true,
    why: "",
    command: "python3 -m scripts.flow3 abandon 40 --repo alpha",
  },
});

test("a finished entry is not a row and not counted; it shows under a collapsed Finished group", () => {
  render(ui(snap([], [closedStop])));
  expect(screen.queryByTestId("ticket-alpha-40")).toBeNull();
  expect(screen.getByText("Nothing is waiting on you.")).toBeInTheDocument();
  const group = screen.getByTestId("needs-finished");
  expect(group.tagName).toBe("DETAILS");
  expect(group).not.toHaveAttribute("open");
  expect(within(group).getByText("Finished (1)")).toBeInTheDocument();
  expect(within(group).getByText("Its issue is closed.")).toBeInTheDocument();
});

test("Put away asks to confirm and only then sends abandon", async () => {
  render(ui(snap([], [closedStop])));
  const group = screen.getByTestId("needs-finished");
  await userEvent.click(within(group).getByText("Finished (1)"));
  await userEvent.click(
    within(group).getByRole("button", { name: "Put away" }),
  );
  expect(posted()).toHaveLength(0);
  await userEvent.click(
    within(group).getByRole("button", { name: "Confirm put away" }),
  );
  await waitFor(() => expect(posted()).toHaveLength(1));
  expect(posted()[0]).toMatchObject({
    repo: "alpha",
    kind: "abandon",
    payload: { issue: 40, yes: true },
  });
});

test("Cancel leaves the flow alone", async () => {
  render(ui(snap([], [closedStop])));
  const group = screen.getByTestId("needs-finished");
  await userEvent.click(
    within(group).getByRole("button", { name: "Put away" }),
  );
  await userEvent.click(within(group).getByRole("button", { name: "Cancel" }));
  expect(posted()).toHaveLength(0);
  expect(
    within(group).getByRole("button", { name: "Put away" }),
  ).toBeInTheDocument();
});

test("a finished question offers Put away, and the confirm view lists the question it drops", async () => {
  const question = entry({
    issue: 41,
    kind: "question",
    group: "finished",
    group_why: "Its issue is closed.",
    put_away: {
      can: true,
      why: "",
      command: "python3 -m scripts.flow3 abandon 41 --repo alpha",
      drops: {
        status: "waiting_human",
        questions: [{ id: "q1", text: "Which store should hold it?" }],
        pr: null,
        steps: [],
        panel_waiting: false,
        agents: [],
        unknown: [],
        merged_hint: false,
        token: "0a1b2c3d4e5f",
      },
    },
  });
  render(ui(snap([], [question])));
  const group = screen.getByTestId("needs-finished");
  await userEvent.click(within(group).getByText("Finished (1)"));
  await userEvent.click(within(group).getByRole("button", { name: "Put away" }));
  expect(within(group).getByText("Which store should hold it?")).toBeInTheDocument();
});

test("a finished entry of a hidden repo is not shown", () => {
  render(
    ui(
      snap([], [closedStop], { view: { repos: { alpha: { shown: false } } } }),
    ),
  );
  expect(screen.queryByTestId("needs-finished")).toBeNull();
});

test("the waiting list still shows beside the finished group", () => {
  render(ui(snap([entry()], [closedStop])));
  expect(screen.getByTestId("ticket-alpha-12")).toBeInTheDocument();
  expect(screen.getByTestId("needs-finished")).toBeInTheDocument();
});
