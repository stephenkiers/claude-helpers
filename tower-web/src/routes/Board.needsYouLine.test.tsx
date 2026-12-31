// The "N need you" line and "Needs me only" agree with the server's needs list, split parents included.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import type {
  NeedsEntry,
  ReadableFlowRow,
  SplitCard,
  TicketRow,
} from "../types";
import { Board } from "./Board";

/** What one ticket puts into a snapshot. */
interface Part {
  repo?: string;
  flow?: ReadableFlowRow;
  entry?: NeedsEntry;
  row?: TicketRow;
}

function flow(
  issue: number,
  over: Partial<ReadableFlowRow> = {},
): ReadableFlowRow {
  return {
    name: `${issue}-thing-aaaa`,
    repo: "alpha",
    issue,
    title: `Ticket ${issue}`,
    stage: "plan",
    status: "stopped",
    priority: 30,
    epic: null,
    in_state_secs: 100,
    stale: false,
    worktree: null,
    created: "2026-12-01T10:00:00+00:00",
    ...over,
  };
}

function entry(issue: number, over: Partial<NeedsEntry> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue,
    kind: "problem",
    status: "stopped",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: `Ticket ${issue}`,
    flow: `${issue}-thing-aaaa`,
    stage: "plan",
    since: "2026-12-04T11:59:00+00:00",
    reason: "it stopped",
    ...over,
  };
}

function row(issue: number, over: Partial<TicketRow> = {}): TicketRow {
  return {
    issue,
    title: `Ticket ${issue}`,
    priority: 30,
    requires: [],
    required_by: [],
    related: [],
    epic: null,
    added: "2026-12-01T10:00:00+00:00",
    state: "queued",
    waits_on_steps: [],
    ...over,
  };
}

const blockedRow = (issue: number) =>
  row(issue, {
    blocked: true,
    requires: [{ issue: 9, met: false, why: "open" }],
  });

/** A listed ticket with its own card. */
const ordinary = (issue: number): Part => ({
  flow: flow(issue),
  entry: entry(issue),
});

/** A split parent; it waits for Start unless `over` says otherwise. */
function split(issue: number, over: Partial<SplitCard> = {}): Part {
  const card: SplitCard = {
    parent: issue,
    flow: `${issue}-thing-aaaa`,
    started: false,
    can_start: true,
    closed: false,
    depends_unknown: false,
    parts: [
      {
        issue: issue + 100,
        title: "A part",
        state: "not_queued",
        blocked_by: [],
      },
    ],
    ...over,
  };
  return {
    flow: flow(issue, {
      stop_cls: "split",
      split_into: [issue + 100],
      split: card,
    }),
  };
}

/** A listed epic that cannot be closed yet: it gets no card. */
const cardless = (issue: number): Part => ({
  flow: flow(issue, { status: "waiting_human" }),
  entry: entry(issue, { kind: "decision", status: "waiting_human" }),
  row: row(issue, { kind: "epic" }),
});

async function show(...parts: Part[]) {
  const of = <K extends "flow" | "row">(repo: string, k: K) =>
    parts
      .filter((p) => (p.repo ?? "alpha") === repo)
      .flatMap((p) => p[k] ?? []);
  const snapshot = {
    repos: ["alpha", "beta"],
    view: { repos: { beta: { shown: false } } },
    flows: { alpha: of("alpha", "flow"), beta: of("beta", "flow") },
    needs: { top: [], rest: {}, entries: parts.flatMap((p) => p.entry ?? []) },
    counts: {},
    tickets: { alpha: of("alpha", "row"), beta: of("beta", "row") },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      ok: true,
      status: 200,
      statusText: "OK",
      json: async () => snapshot,
    })),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Board />
    </QueryClientProvider>,
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(10);
  });
}

const line = () => screen.getByTestId("needs-you-count");
const noCard = () => screen.queryByTestId("needs-you-no-card");
const needsMeOnly = () =>
  fireEvent.click(screen.getByLabelText("Needs me only"));
const cardIds = () =>
  screen
    .queryAllByTestId(/^card-/)
    .map((e) => e.getAttribute("data-testid"))
    .sort();
const markerOn = (issue: number) =>
  screen
    .getByTestId(`card-alpha-${issue}`)
    .querySelector("[data-marker]")
    ?.getAttribute("data-marker");
const noCardLinks = () =>
  within(screen.getByTestId("needs-you-no-card"))
    .getAllByRole("link")
    .map((a) => [a.textContent, a.getAttribute("href")])
    .sort();

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-04T12:00:00Z"));
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

test("a split parent waiting for Start that the needs list leaves out does not need you", async () => {
  await show(split(30), ordinary(12));
  expect(line()).toHaveTextContent(/^1 needs you$/);
  const queued = within(screen.getByTestId("column-queued"));
  const card = within(queued.getByTestId("card-alpha-30"));
  expect(card.getByRole("button", { name: "Start" })).toBeInTheDocument();
  expect(markerOn(30)).toBe("none");
  expect(screen.queryByTestId("need-alpha-30")).toBeNull();
  needsMeOnly();
  expect(cardIds()).toEqual(["card-alpha-12"]);
});

test.each([
  ["a started", { started: true, can_start: false }, 0],
  ["a startable", { started: true, can_start: true }, 1],
])(
  "%s split parent in the needs list is counted and marked",
  async (_name, over, starts) => {
    await show({ ...split(30, over), entry: entry(30) });
    expect(line()).toHaveTextContent(/^1 needs you$/);
    expect(noCard()).toBeNull();
    needsMeOnly();
    expect(cardIds()).toEqual(["card-alpha-30"]);
    expect(markerOn(30)).toBe("problem");
    expect(screen.queryAllByRole("button", { name: "Start" })).toHaveLength(
      starts,
    );
  },
);

test("a blocked split parent in the needs list shows Blocked and is not counted", async () => {
  await show({ ...split(30), entry: entry(30), row: blockedRow(30) });
  expect(line()).toHaveTextContent(/^0 need you$/);
  expect(markerOn(30)).toBe("blocked");
  needsMeOnly();
  expect(cardIds()).toEqual([]);
});

test.each([
  ["an epic not ready to close", cardless(30)],
  [
    "a closed split parent",
    { ...split(30, { closed: true, can_start: false }), entry: entry(30) },
  ],
])("%s has no card, so the line names and links it", async (_name, part) => {
  await show(part);
  expect(cardIds()).toEqual([]);
  expect(line()).toHaveTextContent(
    /^1 needs you \(1 has no card here: alpha #30\)$/,
  );
  expect(noCardLinks()).toEqual([["alpha #30", "/ticket/alpha/30"]]);
});

test("the count, the cards without one and the filtered cards agree, whatever the filters", async () => {
  await show(
    ordinary(12),
    { ...split(20, { started: true, can_start: false }), entry: entry(20) },
    split(21),
    { ...ordinary(22), row: blockedRow(22) },
    cardless(30),
    cardless(31),
    {
      repo: "beta",
      flow: flow(40, { repo: "beta" }),
      entry: entry(40, { repo: "beta" }),
    },
  );
  const text = line().textContent;
  expect(line()).toHaveTextContent(/^4 need you \(2 have no card here:/);
  expect(noCard()).toHaveTextContent(/^\(2 have no card here:/);
  expect(noCardLinks()).toEqual([
    ["alpha #30", "/ticket/alpha/30"],
    ["alpha #31", "/ticket/alpha/31"],
  ]);
  needsMeOnly();
  expect(cardIds()).toEqual(["card-alpha-12", "card-alpha-20"]);
  expect(line().textContent).toBe(text);
  fireEvent.change(screen.getByRole("searchbox", { name: "Search" }), {
    target: { value: "nothing-matches-this" },
  });
  expect(cardIds()).toEqual([]);
  expect(line().textContent).toBe(text);
});

test.each([
  [[], /^0 need you$/],
  [[12], /^1 needs you$/],
  [[12, 13], /^2 need you$/],
])(
  "with tickets %j, all with cards, the line is %s",
  async (issues, wording) => {
    await show(...issues.map(ordinary));
    expect(line()).toHaveTextContent(wording);
    expect(noCard()).toBeNull();
  },
);

test("a held split parent ready to close that the needs list names shows Close epic", async () => {
  const part = split(30, { started: true, can_start: false });
  if (!part.flow) throw new Error("split() always has a flow");
  const held_by = [
    {
      id: "h1",
      repo: "alpha",
      scope: "ticket" as const,
      target: 30,
      reason: "",
      placed_at: "",
      placed_by: "",
    },
  ];
  await show({
    flow: { ...part.flow, held_by },
    entry: entry(30, {
      kind: "information",
      status: "ready_to_close",
      flow: null,
      stage: null,
    }),
    row: row(30, { kind: "epic", state: "ready_to_close", held_by }),
  });
  expect(line()).toHaveTextContent(/^1 needs you$/);
  needsMeOnly();
  expect(cardIds()).toEqual(["card-alpha-30"]);
  expect(markerOn(30)).toBe("merge");
});

test("an unheld ready-to-close split parent that the needs list leaves out is not marked or counted", async () => {
  await show({
    ...split(30, { started: true, can_start: false }),
    row: row(30, { kind: "epic", state: "ready_to_close" }),
  });
  expect(line()).toHaveTextContent(/^0 need you$/);
  expect(markerOn(30)).toBe("none");
  needsMeOnly();
  expect(cardIds()).toEqual([]);
});

test("a split parent listed only through its ticket row takes the row's kind", async () => {
  await show({
    ...split(30),
    row: row(30, { needs_you: true, needs_you_kind: "problem" }),
  });
  expect(line()).toHaveTextContent(/^1 needs you$/);
  expect(markerOn(30)).toBe("problem");
});
