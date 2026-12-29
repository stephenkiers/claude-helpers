// Assumed interface (the implementer writes routes/Board.tsx, components/TicketCard.tsx,
// components/Timeline.tsx, time.ts to match; types.ts gains the additions below):
//
//   export function Board(): JSX.Element            // props-less named export; App.tsx is unchanged
//
//   Board reads the snapshot itself with TanStack Query: queryKey ["snapshot"], queryFn api.getSnapshot,
//   refetchInterval 5000. The tests provide a QueryClientProvider and mock global fetch (api.ts only).
//
//   types.ts additions:
//     export interface TicketRow { issue: number; title: string; priority: Priority; requires: RequirementLink[];
//                                  required_by: number[]; related: number[];
//                                  epic: string | null; added: string; state: string }
//     Snapshot gains   tickets?: Record<string, TicketRow[]>   (per repo, as scripts/tower/server.py sends)
//     FlowRow may carry `created` (ISO string) and `cost` (number) through its index signature.
//
//   Columns, in document order, each data-testid="column-<id>":
//     queued (labelled "Not started"), error, worktree, plan, spec_tests, implement, review, fix, ship,
//     merge_gate, merge, done.
//   - A flow row with status "unreadable" is not a card; it is listed in data-testid="unreadable-flows" with
//     its name and error.
//   - One card per ticket. A ticket with a run is in the column of that run's stage, stopped or not.
//     column-error holds only failed launches and tickets that are not for flow3.
//   - Whether a card waits on a human follows the ticket row's needs_you, else the snapshot.needs entries,
//     not the flow status alone.
//   - A ticket (snapshot.tickets) with state "queued" and no flow row of the same repo and issue goes in
//     column-queued.
//   - A flow with stage "done" and in_state_secs > 86400 is not rendered as a card; instead one element
//     data-testid="done-collapsed" (absent when there are none) whose text contains the count. Done flows
//     within a day are cards.
//
//   Card: data-testid="card-<repo>-<issue>", shows repo, "#<issue>", title and epic as text, plus
//     data-testid="priority-<repo>-<issue>"   text contains the priority shown
//     data-testid="in-state-<repo>-<issue>"   text is formatDuration(live seconds) (see time.ts)
//     data-testid="stale-<repo>-<issue>"      present only when the flow row has stale: true
//     data-testid="priority-pending-<repo>-<issue>"  present from the moment a priority is chosen until the
//                                             snapshot row's priority equals the chosen one, or the command
//                                             fails (then the error is shown in the detail)
//   Live seconds = row.in_state_secs plus whole seconds elapsed (client clock, Date.now) since the snapshot
//   carrying that row arrived. No extra request is made to tick; a newer snapshot replaces the base value.
//
//   A card is a link to the ticket's page (routes/ticket/TicketPage.tsx), which shows:
//     - on its Journal tab, the timeline: GET /api/timeline?repo=<repo>&flow=<flow name>, rows {ts, flow, issue, from, to};
//       each row's `to` is shown as text.
//     - a <select> labelled "Priority" (presets urgent (100), high (65), normal (30), low (10)). Choosing a value POSTs
//       /api/command {repo, kind: "set_priority", payload: {issue, priority}} via api.postCommand.
//
//   Filters live in data-testid="filters": "Epic" (value "" = all, else the epic), a "Minimum priority" slider, and the
//     checkboxes "Needs me only", "Blocking" and "Blocked". Cards are ordered by priority (higher number
//     first), ties oldest first by the flow's `created`, a ticket's `added`.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import type { FlowRow, ReadableFlowRow, Snapshot } from "../types";
import { Board } from "./Board";
import { TicketPage } from "./ticket/TicketPage";

function flow(over: Partial<ReadableFlowRow> = {}): ReadableFlowRow {
  const issue = over.issue ?? 12;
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

function need(repo: string, issue: number, flow: string | null) {
  return { repo, issue, flow, kind: "problem", status: "stopped" };
}

function snap(
  flows: Record<string, FlowRow[]>,
  tickets: Record<string, unknown[]> = {},
  entries: unknown[] = [],
): Snapshot {
  return {
    repos: ["alpha", "beta"],
    view: { repos: {} },
    flows,
    needs: { top: [], rest: {}, entries },
    counts: {},
    tickets,
  } as unknown as Snapshot;
}

/** #12's ticket row; the priority control needs one. The flow's priority is the one the card shows. */
const ROW_12 = {
  alpha: [
    {
      issue: 12,
      title: "Ticket 12",
      priority: 30,
      requires: [],
      required_by: [],
      related: [],
      epic: null,
      added: "2026-12-01T10:00:00+00:00",
      state: "launched",
    },
  ],
};

function reply(body: unknown) {
  return { ok: true, status: 200, statusText: "OK", json: async () => body };
}

const fetchMock = vi.fn();
let current: Snapshot;
let timelineRows: unknown[] = [];

function postedCommands(): {
  repo: string;
  kind: string;
  payload: Record<string, unknown>;
}[] {
  return fetchMock.mock.calls
    .filter((c) => String(c[0]) === "/api/command")
    .map((c) => JSON.parse(String((c[1] as RequestInit).body)));
}

function snapshotCalls(): number {
  return fetchMock.mock.calls.filter((c) => String(c[0]) === "/api/snapshot")
    .length;
}

async function flush(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

/** `page`: also show this ticket's page, which shares the query client as in the app. */
async function show(
  s: Snapshot,
  page?: { issue: number; tab?: "overview" | "journal" },
) {
  current = s;
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <Board />
      {page ? (
        <TicketPage
          repo="alpha"
          issue={page.issue}
          search={{ tab: page.tab ?? "overview" }}
          onSearchChange={() => {}}
        />
      ) : null}
    </QueryClientProvider>,
  );
  await flush(10);
}

function cardsIn(col: string): string[] {
  return within(screen.getByTestId(`column-${col}`))
    .queryAllByTestId(/^card-/)
    .map((e) => e.getAttribute("data-testid") ?? "");
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-04T12:00:00Z"));
  timelineRows = [];
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u === "/api/snapshot") return reply(current);
    if (u === "/api/command") return reply({ id: "cmd1" });
    if (u.startsWith("/api/timeline")) return reply(timelineRows);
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

// Acceptance: Time in state ticks without a new request
test("time in state ticks without a new request", async () => {
  await show(snap({ alpha: [flow({ issue: 12, in_state_secs: 100 })] }));
  const el = screen.getByTestId("in-state-alpha-12");
  expect(el).toHaveTextContent("1m 40s");
  const calls = fetchMock.mock.calls.length;
  expect(snapshotCalls()).toBe(1);

  await flush(3000);
  expect(el).toHaveTextContent("1m 43s");
  expect(fetchMock.mock.calls.length).toBe(calls);

  await flush(1000);
  expect(screen.getByTestId("in-state-alpha-12")).toHaveTextContent("1m 44s");
  expect(fetchMock.mock.calls.length).toBe(calls);
});

test("a polled snapshot replaces the base value of the ticking time", async () => {
  await show(snap({ alpha: [flow({ issue: 12, in_state_secs: 100 })] }));
  current = snap({ alpha: [flow({ issue: 12, in_state_secs: 400 })] });
  await flush(5001);
  expect(snapshotCalls()).toBe(2);
  expect(screen.getByTestId("in-state-alpha-12")).toHaveTextContent("6m 40s");
});

test("the snapshot is polled every five seconds", async () => {
  await show(snap({}));
  expect(snapshotCalls()).toBe(1);
  await flush(4000);
  expect(snapshotCalls()).toBe(1);
  await flush(1100);
  expect(snapshotCalls()).toBe(2);
});

// Acceptance: Setting priority sends a set_priority command and the card shows pending until the snapshot agrees
test("setting priority sends set_priority and shows pending until the snapshot agrees", async () => {
  await show(snap({ alpha: [flow({ issue: 12, priority: 30 })] }, ROW_12), {
    issue: 12,
  });
  expect(screen.queryByTestId("priority-pending-alpha-12")).toBeNull();
  expect(screen.getByTestId("priority-alpha-12")).toHaveTextContent("30");

  const detail = within(screen.getByTestId("ticket-head"));
  fireEvent.change(detail.getByLabelText("Priority"), {
    target: { value: "100" },
  });
  await flush(10);

  expect(postedCommands()).toEqual([
    {
      repo: "alpha",
      kind: "set_priority",
      payload: { issue: 12, priority: 100 },
    },
  ]);
  expect(screen.getByTestId("priority-pending-alpha-12")).toBeInTheDocument();

  // A poll that still says normal does not clear pending.
  await flush(5001);
  expect(snapshotCalls()).toBeGreaterThanOrEqual(2);
  expect(screen.getByTestId("priority-pending-alpha-12")).toBeInTheDocument();

  // The snapshot now agrees.
  current = snap({ alpha: [flow({ issue: 12, priority: 100 })] });
  await flush(5001);
  expect(screen.queryByTestId("priority-pending-alpha-12")).toBeNull();
  expect(screen.getByTestId("priority-alpha-12")).toHaveTextContent("100");
});

test("a card shows repo, issue, title, epic, priority and a stale mark", async () => {
  await show(
    snap({
      alpha: [
        flow({
          issue: 12,
          title: "Fix the thing",
          epic: "launch",
          priority: 65,
          stale: true,
        }),
        flow({ issue: 13, title: "Calm one" }),
      ],
    }),
  );
  const c = within(screen.getByTestId("card-alpha-12"));
  expect(c.getByText(/alpha/)).toBeInTheDocument();
  expect(c.getByText(/#12/)).toBeInTheDocument();
  expect(c.getByText(/Fix the thing/)).toBeInTheDocument();
  expect(c.getByText(/launch/)).toBeInTheDocument();
  expect(c.getByTestId("priority-alpha-12")).toHaveTextContent("65");
  expect(c.getByTestId("stale-alpha-12")).toBeInTheDocument();
  expect(screen.queryByTestId("stale-alpha-13")).toBeNull();
});

test("columns appear in flow order after Not started and Error", async () => {
  await show(snap({}));
  const ids = Array.from(
    document.querySelectorAll('[data-testid^="column-"]'),
  ).map((e) => e.getAttribute("data-testid"));
  expect(ids).toEqual([
    "column-queued",
    "column-error",
    "column-worktree",
    "column-plan",
    "column-spec_tests",
    "column-implement",
    "column-review",
    "column-fix",
    "column-ship",
    "column-merge_gate",
    "column-merge",
    "column-done",
  ]);
});

test("flows land in the column of their stage, a stopped flow included", async () => {
  await show(
    snap(
      {
        alpha: [
          flow({ issue: 1, stage: "plan" }),
          flow({ issue: 2, stage: "review" }),
          flow({ issue: 3, stage: "implement", status: "stopped" }),
          flow({ issue: 4, stage: "done", status: "done", in_state_secs: 60 }),
        ],
      },
      {},
      [need("alpha", 3, "3-thing-aaaa")],
    ),
  );
  expect(cardsIn("plan")).toEqual(["card-alpha-1"]);
  expect(cardsIn("review")).toEqual(["card-alpha-2"]);
  expect(cardsIn("implement")).toEqual(["card-alpha-3"]);
  expect(cardsIn("error")).toEqual([]);
  expect(cardsIn("done")).toEqual(["card-alpha-4"]);
});

test("a flow that was split into sub-tickets is no card: it is finished, not waiting on you", async () => {
  await show(
    snap({
      alpha: [
        flow({
          issue: 5,
          stage: "plan",
          status: "stopped",
          split_into: [6, 7],
        }),
        flow({ issue: 6, stage: "plan" }),
      ],
    }),
  );
  expect(screen.queryByTestId("card-alpha-5")).toBeNull();
  expect(cardsIn("error")).toEqual([]);
  expect(cardsIn("plan")).toEqual(["card-alpha-6"]);
});

test("queued tickets appear in the queued column unless they already have a flow", async () => {
  await show(
    snap(
      { alpha: [flow({ issue: 5, stage: "plan" })] },
      {
        alpha: [
          {
            issue: 7,
            title: "Waiting ticket",
            priority: 10,
            requires: [],
            required_by: [],
            related: [],
            epic: null,
            added: "2026-12-02T00:00:00+00:00",
            state: "queued",
          },
          {
            issue: 5,
            title: "Already running",
            priority: 30,
            requires: [],
            required_by: [],
            related: [],
            epic: null,
            added: "2026-12-02T00:00:00+00:00",
            state: "queued",
          },
          {
            issue: 8,
            title: "Gone",
            priority: 30,
            requires: [],
            required_by: [],
            related: [],
            epic: null,
            added: "2026-12-02T00:00:00+00:00",
            state: "removed",
          },
        ],
      },
    ),
  );
  expect(cardsIn("queued")).toEqual(["card-alpha-7"]);
  expect(
    within(screen.getByTestId("card-alpha-7")).getByText(/Waiting ticket/),
  ).toBeInTheDocument();
  expect(cardsIn("plan")).toEqual(["card-alpha-5"]);
});

test("a queued card lists its requirements and strikes through the met ones", async () => {
  await show(
    snap(
      { alpha: [] },
      {
        alpha: [
          {
            issue: 9,
            title: "Needs two",
            priority: 30,
            requires: [
              { issue: 40, met: true, why: "closed" },
              { issue: 41, met: false, why: "open" },
            ],
            required_by: [],
            related: [50],
            epic: null,
            added: "2026-12-02T00:00:00+00:00",
            state: "queued",
          },
        ],
      },
    ),
  );
  expect(screen.getByTestId("requires-alpha-9")).toHaveTextContent("#40");
  expect(screen.getByTestId("requires-alpha-9-40")).toHaveClass("line-through");
  expect(screen.getByTestId("requires-alpha-9-41")).not.toHaveClass(
    "line-through",
  );
});

test("done cards older than a day collapse to a count", async () => {
  await show(
    snap({
      alpha: [
        flow({ issue: 1, stage: "done", status: "done", in_state_secs: 100 }),
        flow({ issue: 2, stage: "done", status: "done", in_state_secs: 86401 }),
        flow({
          issue: 3,
          stage: "done",
          status: "done",
          in_state_secs: 200000,
        }),
      ],
    }),
  );
  expect(cardsIn("done")).toEqual(["card-alpha-1"]);
  expect(screen.getByTestId("done-collapsed")).toHaveTextContent("2");
});

test("no collapsed count is shown when no done card is old", async () => {
  await show(
    snap({
      alpha: [
        flow({ issue: 1, stage: "done", status: "done", in_state_secs: 100 }),
      ],
    }),
  );
  expect(screen.queryByTestId("done-collapsed")).toBeNull();
});

test("a repo hidden in the repo bar is left off the board", async () => {
  const s = snap({
    alpha: [flow({ issue: 1 })],
    beta: [flow({ repo: "beta", issue: 3 })],
  });
  s.view = { repos: { beta: { shown: false } } };
  await show(s);
  expect(
    screen.queryAllByTestId(/^card-/).map((e) => e.dataset.testid),
  ).toEqual(["card-alpha-1"]);
});

test("filters narrow the board by epic, priority and needs-me", async () => {
  await show(
    snap(
      {
        alpha: [
          flow({ issue: 1, epic: "e1", priority: 100 }),
          flow({
            issue: 2,
            epic: "e2",
            priority: 10,
            status: "waiting_human",
          }),
        ],
        beta: [
          flow({
            repo: "beta",
            issue: 3,
            epic: "e1",
            priority: 10,
            status: "stopped",
          }),
          flow({
            repo: "beta",
            issue: 4,
            epic: "e2",
            priority: 10,
            stage: "merge_gate",
            status: "merge_gate",
          }),
        ],
      },
      {},
      [
        need("alpha", 2, "2-thing-aaaa"),
        need("beta", 3, "3-thing-aaaa"),
        need("beta", 4, "4-thing-aaaa"),
      ],
    ),
  );
  const all = () => screen.queryAllByTestId(/^card-/).length;
  expect(all()).toBe(4);
  const f = within(screen.getByTestId("filters"));

  expect(f.queryByLabelText("Repo")).toBeNull();

  fireEvent.change(f.getByLabelText("Epic"), { target: { value: "e1" } });
  expect(
    screen
      .queryAllByTestId(/^card-/)
      .map((e) => e.dataset.testid)
      .sort(),
  ).toEqual(["card-alpha-1", "card-beta-3"]);
  fireEvent.change(f.getByLabelText("Epic"), { target: { value: "" } });

  fireEvent.change(f.getByLabelText("Minimum priority"), {
    target: { value: "100" },
  });
  expect(
    screen.queryAllByTestId(/^card-/).map((e) => e.dataset.testid),
  ).toEqual(["card-alpha-1"]);
  fireEvent.change(f.getByLabelText("Minimum priority"), {
    target: { value: "0" },
  });

  fireEvent.click(f.getByLabelText("Needs me only"));
  expect(
    screen
      .queryAllByTestId(/^card-/)
      .map((e) => e.dataset.testid)
      .sort(),
  ).toEqual(["card-alpha-2", "card-beta-3", "card-beta-4"]);
});

test("cards order by priority, ties oldest first", async () => {
  await show(
    snap({
      alpha: [
        flow({
          issue: 1,
          priority: 10,
          created: "2026-12-01T01:00:00+00:00",
        }),
        flow({
          issue: 2,
          priority: 100,
          created: "2026-12-01T03:00:00+00:00",
        }),
        flow({
          issue: 3,
          priority: 30,
          created: "2026-12-01T02:00:00+00:00",
        }),
        flow({
          issue: 4,
          priority: 65,
          created: "2026-12-01T04:00:00+00:00",
        }),
        flow({
          issue: 5,
          priority: 65,
          created: "2026-12-01T00:30:00+00:00",
        }),
      ],
    }),
  );
  expect(cardsIn("implement")).toEqual([
    "card-alpha-2",
    "card-alpha-5",
    "card-alpha-4",
    "card-alpha-3",
    "card-alpha-1",
  ]);
});

test("a card links to its ticket page, whose journal shows the timeline from /api/timeline", async () => {
  timelineRows = [
    {
      ts: "2026-12-04T10:00:00+00:00",
      flow: "12-thing-aaaa",
      issue: 12,
      from: null,
      to: "plan/running",
    },
    {
      ts: "2026-12-04T11:00:00+00:00",
      flow: "12-thing-aaaa",
      issue: 12,
      from: "plan/running",
      to: "implement/waiting_human",
    },
  ];
  await show(snap({ alpha: [flow({ issue: 12 })] }));
  expect(
    within(screen.getByTestId("card-alpha-12")).getByRole("link"),
  ).toHaveAttribute("href", "/ticket/alpha/12");
  expect(
    fetchMock.mock.calls.some((c) => String(c[0]).startsWith("/api/timeline")),
  ).toBe(false);
  cleanup();
  await show(snap({ alpha: [flow({ issue: 12 })] }), {
    issue: 12,
    tab: "journal",
  });

  const url = new URL(
    String(
      fetchMock.mock.calls.find((c) =>
        String(c[0]).startsWith("/api/timeline"),
      )?.[0],
    ),
    "http://127.0.0.1",
  );
  expect(url.searchParams.get("repo")).toBe("alpha");
  expect(url.searchParams.get("flow")).toBe("12-thing-aaaa");
  const detail = within(screen.getByRole("tabpanel"));
  expect(detail.getByText(/plan\/running/)).toBeInTheDocument();
  expect(detail.getByText(/implement\/waiting_human/)).toBeInTheDocument();
});

test("a title containing markup is shown as text", async () => {
  const evil = "<script>window.__pwned = 1</script>";
  await show(snap({ alpha: [flow({ issue: 12, title: evil })] }));
  expect(document.querySelector("script")).toBeNull();
  expect(screen.getByText(evil, { exact: false })).toBeInTheDocument();
});

test("a flow in the merge stage lands in the merge column", async () => {
  await show(
    snap({ alpha: [flow({ issue: 8, stage: "merge", status: "running" })] }),
  );
  expect(cardsIn("merge")).toEqual(["card-alpha-8"]);
});

test("two flow dirs for one issue render as one card, for the newest run", async () => {
  const errors = vi.spyOn(console, "error").mockImplementation(() => {});
  await show(
    snap({
      alpha: [
        flow({ issue: 9, name: "9-thing-aaaa", stage: "plan" }),
        flow({
          issue: 9,
          name: "9-thing-bbbb",
          stage: "review",
          created: "2026-12-02T10:00:00+00:00",
        }),
      ],
    }),
  );
  expect(cardsIn("plan")).toEqual([]);
  expect(cardsIn("review")).toEqual(["card-alpha-9"]);
  expect(errors.mock.calls.some((c) => String(c[0]).includes("same key"))).toBe(
    false,
  );
  errors.mockRestore();
});

test("an unreadable flow is listed with its error, not as a card", async () => {
  await show(
    snap({
      alpha: [
        flow({ issue: 1, stage: "plan" }),
        {
          name: "2-broken-cccc",
          repo: "alpha",
          status: "unreadable",
          error: "state.json: bad json",
        } as FlowRow,
      ],
    }),
  );
  expect(screen.queryAllByTestId(/^card-/)).toHaveLength(1);
  const list = screen.getByTestId("unreadable-flows");
  expect(list).toHaveTextContent("2-broken-cccc");
  expect(list).toHaveTextContent("state.json: bad json");
});

test("a failed priority command clears pending and shows the error", async () => {
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u === "/api/snapshot") return reply(current);
    if (u === "/api/command") return reply({ id: "cmd1" });
    if (u.startsWith("/api/timeline")) return reply(timelineRows);
    if (u.startsWith("/api/command?")) {
      return reply({
        id: "cmd1",
        kind: "set_priority",
        status: "error",
        detail: "ticket not found",
        submitted_at: "2026-12-04T12:00:00Z",
        finished_at: "2026-12-04T12:00:01Z",
        receipt_id: null,
      });
    }
    return reply({});
  });
  await show(snap({ alpha: [flow({ issue: 12, priority: 30 })] }, ROW_12), {
    issue: 12,
  });
  const detail = within(screen.getByTestId("ticket-head"));
  fireEvent.change(detail.getByLabelText("Priority"), {
    target: { value: "100" },
  });
  await flush(1500);
  expect(screen.queryByTestId("priority-pending-alpha-12")).toBeNull();
  expect(detail.getByRole("alert")).toHaveTextContent("ticket not found");
  expect(detail.getByLabelText("Priority")).toHaveValue("30");
});

test("a card's link takes focus and says which ticket it opens", async () => {
  await show(snap({ alpha: [flow({ issue: 12 })] }));
  const link = within(screen.getByTestId("card-alpha-12")).getByRole("link", {
    name: "#12 Ticket 12",
  });
  link.focus();
  expect(document.activeElement).toBe(link);
  expect(screen.queryByTestId("ticket-detail")).toBeNull();
});

// Search box tests
test("a searchbox labelled Search is present in the filters row and is not focused on mount", async () => {
  await show(snap({ alpha: [flow({ issue: 12 })] }));
  const filters = screen.getByTestId("filters");
  const searchbox = within(filters).getByRole("searchbox", { name: /search/i });
  expect(searchbox).toBeInTheDocument();
  expect(searchbox).not.toBe(document.activeElement);
});

test("typing #12 leaves only the card for issue 12 and other cards disappear", async () => {
  await show(
    snap({
      alpha: [
        flow({ issue: 12, title: "Ticket twelve" }),
        flow({ issue: 13, title: "Ticket thirteen" }),
        flow({ issue: 14, title: "Ticket fourteen" }),
      ],
    }),
  );
  const filters = screen.getByTestId("filters");
  const searchbox = within(filters).getByRole("searchbox", { name: /search/i });
  fireEvent.change(searchbox, { target: { value: "#12" } });
  expect(cardsIn("implement")).toEqual(["card-alpha-12"]);
  expect(screen.queryByTestId("card-alpha-13")).toBeNull();
  expect(screen.queryByTestId("card-alpha-14")).toBeNull();
});

test("a ticket in a hidden repo does not appear for a query that matches it", async () => {
  const s = snap({
    alpha: [flow({ issue: 12, title: "Ticket in alpha" })],
    beta: [
      flow({
        repo: "beta",
        issue: 99,
        title: "Ticket in beta hidden",
      }),
    ],
  });
  s.view = { repos: { beta: { shown: false } } };
  await show(s);
  const filters = screen.getByTestId("filters");
  const searchbox = within(filters).getByRole("searchbox", { name: /search/i });
  fireEvent.change(searchbox, { target: { value: "ticket" } });
  expect(
    screen
      .queryAllByTestId(/^card-/)
      .map((e) => e.dataset.testid)
      .sort(),
  ).toEqual(["card-alpha-12"]);
});

test("a done ticket older than a day is collapsed with empty query and shown with its number", async () => {
  await show(
    snap({
      alpha: [
        flow({
          issue: 100,
          stage: "done",
          status: "done",
          in_state_secs: 86401,
          title: "Old done ticket",
        }),
      ],
    }),
  );
  expect(screen.getByTestId("done-collapsed")).toHaveTextContent("1");
  expect(screen.queryByTestId("card-alpha-100")).toBeNull();

  const filters = screen.getByTestId("filters");
  const searchbox = within(filters).getByRole("searchbox", { name: /search/i });
  fireEvent.change(searchbox, { target: { value: "#100" } });

  expect(screen.queryByTestId("done-collapsed")).toBeNull();
  expect(screen.getByTestId("card-alpha-100")).toBeInTheDocument();
});

test("while searching, a role=status element reads Showing N of M", async () => {
  await show(
    snap({
      alpha: [
        flow({ issue: 1, title: "Alpha" }),
        flow({ issue: 2, title: "Beta" }),
        flow({ issue: 3, title: "Gamma" }),
      ],
    }),
  );
  expect(screen.queryByRole("status")).toBeNull();

  const filters = screen.getByTestId("filters");
  const searchbox = within(filters).getByRole("searchbox", { name: /search/i });
  fireEvent.change(searchbox, { target: { value: "Beta" } });

  const status = screen.getByRole("status");
  expect(status).toHaveTextContent("Showing 1 of 3");
});

test("a non-matching query shows Showing 0 of N and clicking Clear empties the input", async () => {
  await show(
    snap({
      alpha: [flow({ issue: 1 }), flow({ issue: 2 }), flow({ issue: 3 })],
    }),
  );
  const filters = screen.getByTestId("filters");
  const searchbox = within(filters).getByRole("searchbox", { name: /search/i });
  fireEvent.change(searchbox, { target: { value: "nonexistent" } });

  const status = screen.getByRole("status");
  expect(status).toHaveTextContent("Showing 0 of 3");
  expect(screen.queryAllByTestId(/^card-/)).toHaveLength(0);

  fireEvent.click(within(status).getByRole("button", { name: /clear/i }));
  expect(searchbox).toHaveValue("");
  expect(screen.queryByRole("status")).toBeNull();
  expect(screen.queryAllByTestId(/^card-/)).toHaveLength(3);
});

test("with an empty query, no role=status search line is rendered", async () => {
  await show(snap({ alpha: [flow({ issue: 1 })] }));
  expect(screen.queryByRole("status")).toBeNull();
});

test("search ANDs with the epic and minimum priority filters", async () => {
  await show(
    snap({
      alpha: [
        flow({
          issue: 1,
          epic: "e1",
          priority: 100,
          title: "Title one",
        }),
        flow({
          issue: 2,
          epic: "e1",
          priority: 65,
          title: "Title one",
        }),
        flow({
          issue: 3,
          epic: "e2",
          priority: 100,
          title: "Title one",
        }),
      ],
    }),
  );
  const f = within(screen.getByTestId("filters"));
  fireEvent.change(f.getByLabelText("Epic"), { target: { value: "e1" } });
  fireEvent.change(f.getByLabelText("Minimum priority"), {
    target: { value: "100" },
  });
  expect(cardsIn("implement")).toEqual(["card-alpha-1"]);

  const searchbox = f.getByRole("searchbox", { name: /search/i });
  fireEvent.change(searchbox, { target: { value: "Title" } });
  expect(cardsIn("implement")).toEqual(["card-alpha-1"]);

  fireEvent.change(searchbox, { target: { value: "nonexistent" } });
  expect(cardsIn("implement")).toEqual([]);
});

test("kind:x yields zero ticket rows on the Board since Board has no kind field", async () => {
  await show(
    snap({
      alpha: [
        flow({ issue: 1, title: "Ticket one" }),
        flow({ issue: 2, title: "Ticket two" }),
      ],
    }),
  );
  const filters = screen.getByTestId("filters");
  const searchbox = within(filters).getByRole("searchbox", { name: /search/i });
  fireEvent.change(searchbox, { target: { value: "kind:stop" } });

  const status = screen.getByRole("status");
  expect(status).toHaveTextContent("Showing 0 of 2");
  expect(screen.queryAllByTestId(/^card-/)).toHaveLength(0);
});

function epicRow(issue: number, state: string) {
  return {
    issue,
    title: `Epic ${issue}`,
    priority: 30,
    requires: [],
    required_by: [],
    related: [],
    epic: null,
    kind: "epic",
    added: "2026-12-01T10:00:00+00:00",
    state,
  };
}

test("a ready epic says so and its Close button sends close_epic", async () => {
  await show(
    snap({}, { alpha: [epicRow(30, "ready_to_close")] }, [
      {
        ...need("alpha", 30, null),
        kind: "information",
        status: "ready_to_close",
      },
    ]),
  );
  expect(cardsIn("merge_gate")).toEqual(["card-alpha-30"]);
  const card = within(screen.getByTestId("card-alpha-30"));
  expect(card.getByTestId("need-alpha-30")).toHaveTextContent("Close epic");
  fireEvent.click(card.getByRole("button", { name: "Close issue #30" }));
  await flush(10);
  expect(postedCommands()).toEqual([
    { repo: "alpha", kind: "close_epic", payload: { issue: 30 } },
  ]);
});

test("a queued epic is not on the board, so it has no Close button", async () => {
  await show(snap({}, { alpha: [epicRow(31, "queued")] }));
  expect(cardsIn("queued")).toEqual([]);
  expect(screen.queryByTestId("card-alpha-31")).toBeNull();
  expect(screen.queryByRole("button", { name: /^Close/ })).toBeNull();
  expect(screen.queryByText("Close epic")).toBeNull();
});

// Spec 18 (#1129): priority is not searched; the Minimum priority filter does that.
test("searching urgent or priority:urgent does not match a ticket by its priority alone", async () => {
  await show(
    snap({ alpha: [flow({ issue: 1, priority: 100, title: "Fix parser" })] }),
  );
  const searchbox = within(screen.getByTestId("filters")).getByRole(
    "searchbox",
    { name: /search/i },
  );
  fireEvent.change(searchbox, { target: { value: "urgent" } });
  expect(screen.queryAllByTestId(/^card-/)).toHaveLength(0);
  fireEvent.change(searchbox, { target: { value: "priority:urgent" } });
  expect(screen.queryAllByTestId(/^card-/)).toHaveLength(0);
  fireEvent.change(searchbox, { target: { value: "parser" } });
  expect(screen.queryAllByTestId(/^card-/)).toHaveLength(1);
});

test("a minimum priority of 65 shows tickets at 65 and 80 and hides one at 30", async () => {
  await show(
    snap({
      alpha: [
        flow({ issue: 1, priority: 65 }),
        flow({ issue: 2, priority: 80 }),
        flow({ issue: 3, priority: 30 }),
      ],
    }),
  );
  fireEvent.change(
    within(screen.getByTestId("filters")).getByLabelText("Minimum priority"),
    { target: { value: "65" } },
  );
  expect(cardsIn("implement").sort()).toEqual(["card-alpha-1", "card-alpha-2"]);
});
