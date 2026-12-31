// A split parent's card: its flow row carries `split` (SplitCard | null), built by the server.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import type {
  Hold,
  ReadableFlowRow,
  Snapshot,
  SplitCard,
  TicketRow,
} from "../types";
import { Board } from "./Board";

const NOTE =
  "The order of these parts is read from GitHub when you press Start.";

function splitCard(over: Partial<SplitCard> = {}): SplitCard {
  return {
    parent: 30,
    flow: "30-thing-aaaa",
    started: false,
    can_start: true,
    closed: false,
    parts: [
      { issue: 31, title: "First part", state: "not_queued", blocked_by: [] },
      {
        issue: 32,
        title: "Second part",
        state: "not_queued",
        blocked_by: [31],
      },
    ],
    depends_unknown: false,
    ...over,
  };
}

function splitFlow(split: SplitCard): ReadableFlowRow {
  return {
    name: "30-thing-aaaa",
    repo: "alpha",
    issue: 30,
    title: "Parent ticket",
    stage: "plan",
    status: "stopped",
    stop_cls: "split",
    priority: 30,
    epic: null,
    in_state_secs: 100,
    stale: false,
    worktree: null,
    created: "2026-12-01T10:00:00+00:00",
    split_into: [31, 32],
    split,
  };
}

function parentRow(state: string, kind: "epic" | null = "epic"): TicketRow {
  return {
    issue: 30,
    title: "Parent ticket",
    priority: 30,
    requires: [],
    required_by: [],
    related: [],
    epic: null,
    kind,
    added: "2026-12-01T10:00:00+00:00",
    state,
    // The server lists a ready epic; a split parent that only waits for Start is not listed.
    needs_you: state === "ready_to_close",
    waits_on_steps: [],
  };
}

function reply(body: unknown) {
  return { ok: true, status: 200, statusText: "OK", json: async () => body };
}

const fetchMock = vi.fn();
let current: Snapshot;

function postedCommands(): unknown[] {
  return fetchMock.mock.calls
    .filter((c) => String(c[0]) === "/api/command")
    .map((c) => JSON.parse(String((c[1] as RequestInit).body)));
}

async function flush(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function show(
  split: SplitCard,
  rows: TicketRow[],
  flowOver: Partial<ReadableFlowRow> = {},
) {
  current = {
    repos: ["alpha"],
    view: { repos: {} },
    flows: { alpha: [{ ...splitFlow(split), ...flowOver }] },
    needs: { top: [], entries: [], rest: {} },
    counts: {},
    tickets: { alpha: rows },
  };
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Board />
    </QueryClientProvider>,
  );
  await flush(10);
}

/** The parent's one card, asserted to be the only one and to sit in `column`. */
function onlyCardIn(column: string) {
  expect(screen.queryAllByTestId("card-alpha-30")).toHaveLength(1);
  return within(
    within(screen.getByTestId(`column-${column}`)).getByTestId("card-alpha-30"),
  );
}

/** What the parent's card marks itself with: a needs-you kind, or none. */
function marker() {
  return screen
    .getByTestId("card-alpha-30")
    .querySelector("[data-marker]")
    ?.getAttribute("data-marker");
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-04T12:00:00Z"));
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u === "/api/snapshot") return reply(current);
    if (u === "/api/command") return reply({ id: "cmd1" });
    return reply({});
  });
  vi.stubGlobal("fetch", fetchMock);
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

test.each([
  ["has no ticket row", []],
  ["has a plain ticket row", [parentRow("launched", null)]],
  ["is an epic with a part missing", [parentRow("queued")]],
])(
  "a startable split parent that %s is one unmarked Not started card with its parts and Start",
  async (_name, rows) => {
    await show(splitCard(), rows);
    const card = onlyCardIn("queued");
    expect(marker()).toBe("none");
    expect(card.queryByTestId("need-alpha-30")).toBeNull();
    const parts = within(card.getByTestId("split-parts"));
    expect(parts.getByTestId("split-part-31")).toHaveTextContent("First part");
    expect(parts.getByTestId("split-part-32")).toHaveTextContent("Second part");
    expect(card.queryByRole("button", { name: /resume/i })).toBeNull();
    expect(card.queryByText(NOTE)).toBeNull();

    fireEvent.click(card.getByRole("button", { name: "Start" }));
    await flush(10);
    expect(postedCommands()).toEqual([
      { repo: "alpha", kind: "start_split", payload: { issue: 30 } },
    ]);

    fireEvent.click(screen.getByLabelText("Needs me only"));
    expect(screen.queryByTestId("card-alpha-30")).toBeNull();
  },
);

test("depends_unknown adds the note that the order is read from GitHub", async () => {
  await show(splitCard({ depends_unknown: true }), []);
  expect(onlyCardIn("queued").getByText(NOTE)).toBeInTheDocument();
});

const started = (over: Partial<SplitCard> = {}) =>
  splitCard({
    started: true,
    can_start: false,
    parts: [
      { issue: 31, title: "First part", state: "running", blocked_by: [] },
      { issue: 32, title: "Second part", state: "waiting", blocked_by: [31] },
    ],
    ...over,
  });

test("a started split parent whose row is queued is one Queued card with its parts and no Start", async () => {
  await show(started(), [parentRow("queued")]);
  const card = onlyCardIn("queued");
  expect(card.getByTestId("split-part-31")).toBeInTheDocument();
  expect(card.getByTestId("split-part-32")).toBeInTheDocument();
  expect(card.queryByRole("button", { name: "Start" })).toBeNull();
  expect(card.queryByRole("button", { name: /resume/i })).toBeNull();
});

test("a split parent ready to close is one merge gate card that needs you, with the Close button", async () => {
  await show(started(), [parentRow("ready_to_close")]);
  const card = onlyCardIn("merge_gate");
  expect(marker()).toBe("merge");
  expect(card.getByTestId("need-alpha-30")).toHaveTextContent("Close epic");
  expect(
    card.getByRole("button", { name: "Close issue #30" }),
  ).toBeInTheDocument();
  expect(card.queryByRole("button", { name: "Start" })).toBeNull();

  fireEvent.click(screen.getByLabelText("Needs me only"));
  onlyCardIn("merge_gate");
});

function hold(scope: "ticket" | "epic"): Hold {
  return {
    id: `h-${scope}`,
    repo: "alpha",
    scope,
    target: 30,
    reason: "",
    placed_at: "",
    placed_by: "",
  };
}

test("a ready split parent shows Close and Start when a part is still missing from its requires", async () => {
  await show(started({ can_start: true }), [parentRow("ready_to_close")]);
  const card = onlyCardIn("merge_gate");
  expect(marker()).toBe("merge");
  expect(card.getByTestId("need-alpha-30")).toHaveTextContent("Close epic");
  expect(
    card.getByRole("button", { name: "Close issue #30" }),
  ).toBeInTheDocument();
  expect(card.getByRole("button", { name: "Start" })).toBeInTheDocument();
});

test("a placed hold on a startable split parent leaves it in Not started, unmarked and not needing you", async () => {
  await show(splitCard(), [], { held_by: [hold("ticket")] });
  const card = onlyCardIn("queued");
  expect(marker()).toBe("none");
  expect(card.queryByTestId("need-alpha-30")).toBeNull();
  expect(card.getByTestId("held-alpha-30")).toHaveTextContent("Held · ticket");
  fireEvent.click(screen.getByLabelText("Needs me only"));
  expect(screen.queryByTestId("card-alpha-30")).toBeNull();
});

test("an epic hold placed after Start shows Held on the split card and can be released", async () => {
  await show(started(), [{ ...parentRow("queued"), held_by: [hold("epic")] }]);
  const card = within(screen.getByTestId("card-alpha-30"));
  expect(card.getByTestId("held-alpha-30")).toHaveTextContent("Held · epic");
  fireEvent.click(card.getByRole("button", { name: "Release" }));
  await flush(10);
  expect(postedCommands()).toContainEqual(
    expect.objectContaining({
      kind: "release",
      payload: expect.objectContaining({ scope: "epic" }),
    }),
  );
});

test("a ticket hold placed before Start can be released on the split card with scope ticket", async () => {
  await show(started(), [
    { ...parentRow("queued"), held_by: [hold("ticket")] },
  ]);
  const card = within(screen.getByTestId("card-alpha-30"));
  expect(card.getByTestId("held-alpha-30")).toHaveTextContent("Held · ticket");
  fireEvent.click(card.getByRole("button", { name: "Release" }));
  await flush(10);
  expect(postedCommands()).toContainEqual(
    expect.objectContaining({
      kind: "release",
      payload: expect.objectContaining({ scope: "ticket" }),
    }),
  );
});

test.each([
  ["before it was an epic", []],
  ["as a queued epic", [parentRow("queued")]],
  ["as an epic ready to close", [parentRow("ready_to_close")]],
])("a closed split parent has no card, %s", async (_name, rows) => {
  await show(started({ closed: true }), rows);
  expect(screen.getByTestId("column-queued")).toBeInTheDocument();
  expect(screen.queryAllByTestId("card-alpha-30")).toHaveLength(0);
});
