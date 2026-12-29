// Acceptance tests for #785: requires on the board and in the flow drawer.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "./api";
import { FlowDetail } from "./components/FlowDetail";
import { Board } from "./routes/Board";
import { matchesQuery, type SearchFields } from "./search";
import type { Snapshot } from "./types";

const REPO = "owner.alpha";

function req(
  issue: number,
  met: boolean,
  over: Record<string, unknown> = {},
): Record<string, unknown> {
  return {
    issue,
    met,
    why: met ? "closed" : "open",
    queued: true,
    label: null,
    title: `Dep ${issue}`,
    stage: met ? "done" : "review",
    has_flow: false,
    ...over,
  };
}

function link(issue: number, stage: string | null, has_flow = false) {
  return { issue, title: `Linked ${issue}`, stage, has_flow };
}

function ticket(issue: number, over: Record<string, unknown> = {}) {
  return {
    issue,
    title: `Ticket ${issue}`,
    priority: 30,
    requires: [],
    required_by: [],
    required_by_links: [],
    related: [],
    related_links: [],
    epic: null,
    added: "2026-12-02T00:00:00+00:00",
    state: "queued",
    ...over,
  };
}

function flowRow(issue: number, over: Record<string, unknown> = {}) {
  return {
    name: `${issue}-thing-aaaa`,
    repo: REPO,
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

function snap(flows: unknown[], tickets: unknown[]): Snapshot {
  return {
    repos: [REPO],
    view: { repos: {} },
    flows: { [REPO]: flows },
    needs: { top: [], rest: {} },
    counts: {},
    tickets: { [REPO]: tickets },
  } as unknown as Snapshot;
}

function detail(over: Record<string, unknown> = {}) {
  return {
    name: "7-thing-aaaa",
    repo: REPO,
    issue: 7,
    title: "Seven",
    stage: "implement",
    status: "running",
    review_round: 0,
    sendbacks: 0,
    cost_usd: 0,
    created: "2026-12-04T10:00:00+00:00",
    last_activity: "2026-12-04T11:55:00+00:00",
    total_secs: 100,
    in_state_secs: 100,
    alive: true,
    priority: 30,
    epic: null,
    worktree: null,
    branch: null,
    base: "main",
    pr: null,
    head: null,
    stages: [],
    journal: [],
    calls: [],
    checks: [],
    waits: [],
    heals: [],
    stops: [],
    stop: null,
    open_questions: [],
    answered_questions: [],
    requires: [],
    required_by: [],
    required_by_links: [],
    related: [],
    related_links: [],
    ...over,
  };
}

const fetchMock = vi.fn();
let snapshot: Snapshot;
let flowDetail: unknown;

function reply(body: unknown) {
  return { ok: true, status: 200, statusText: "OK", json: async () => body };
}

async function flush(ms = 10) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

async function mount(ui: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
  await flush();
}

async function showBoard(s: Snapshot) {
  snapshot = s;
  await mount(<Board />);
}

async function showDrawer(d: unknown) {
  flowDetail = d;
  await mount(<FlowDetail repo={REPO} flow="7-thing-aaaa" />);
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-04T12:00:00Z"));
  snapshot = snap([flowRow(7), flowRow(40), flowRow(60), flowRow(70)], []);
  flowDetail = detail();
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u === "/api/snapshot") return reply(snapshot);
    if (u.startsWith("/api/flow?")) return reply(flowDetail);
    if (u === "/api/check-queue") return reply([]);
    if (u.startsWith("/api/timeline")) return reply([]);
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

// Badge

test("only a card the server calls blocked has the blocked badge, linking to its one blocker", async () => {
  await showBoard(
    snap(
      [],
      [
        ticket(9, {
          blocked: true,
          requires: [req(40, true), req(41, false)],
        }),
        ticket(10, { blocked: false, requires: [req(40, true)] }),
        ticket(11),
        // Unmet, but the server does not call it blocked.
        ticket(12, { requires: [req(41, false)] }),
      ],
    ),
  );
  const badge = within(screen.getByTestId(`card-${REPO}-9`)).getByTestId(
    `blocked-${REPO}-9`,
  );
  expect(badge).toHaveTextContent("Blocked");
  expect(badge.tagName).toBe("A");
  expect(badge).toHaveAccessibleName("Blocked by #41");
  expect(screen.queryByTestId(`blocked-${REPO}-10`)).toBeNull();
  expect(screen.queryByTestId(`blocked-${REPO}-11`)).toBeNull();
  expect(screen.queryByTestId(`blocked-${REPO}-12`)).toBeNull();
});

test("a flow card with an unmet requirement has the blocked badge", async () => {
  await showBoard(
    snap(
      [flowRow(9)],
      [
        ticket(9, {
          state: "launched",
          blocked: true,
          requires: [req(41, false)],
        }),
      ],
    ),
  );
  expect(
    within(screen.getByTestId(`card-${REPO}-9`)).getByTestId(
      `blocked-${REPO}-9`,
    ),
  ).toHaveTextContent("Blocked");
});

// Blocker list

function blockedTicket() {
  return ticket(9, {
    blocked: true,
    requires: [
      req(40, true, { title: "Met dep", stage: "done" }),
      req(41, false, { title: "Open dep", stage: "review" }),
      req(42, false, {
        title: "Loose dep",
        stage: null,
        queued: false,
        label: "requires #42, not queued",
      }),
    ],
  });
}

test("clicking the badge of several blockers lists the unmet ones; the met one is struck through on the card", async () => {
  await showBoard(snap([], [blockedTicket()]));
  expect(screen.queryByTestId(`blocked-list-${REPO}-9`)).toBeNull();
  fireEvent.click(screen.getByTestId(`blocked-${REPO}-9`));
  await flush();

  const list = within(screen.getByTestId(`blocked-list-${REPO}-9`));
  expect(list.queryByTestId(`blocked-item-${REPO}-9-40`)).toBeNull();
  const open = list.getByTestId(`blocked-item-${REPO}-9-41`);
  const loose = list.getByTestId(`blocked-item-${REPO}-9-42`);
  for (const text of ["#41", "Open dep", "review"])
    expect(open).toHaveTextContent(text);
  for (const text of ["#42", "Loose dep", "not queued"])
    expect(loose).toHaveTextContent(text);
  const line = (n: number) => screen.getByTestId(`requires-${REPO}-9-${n}`);
  expect(line(40)).toHaveClass("line-through");
  expect(line(41)).not.toHaveClass("line-through");
  expect(line(42)).not.toHaveClass("line-through");
  expect(open).not.toHaveTextContent("not queued");
});

test("the list closes on Escape and on a second click", async () => {
  await showBoard(snap([], [blockedTicket()]));
  const badge = screen.getByTestId(`blocked-${REPO}-9`);
  expect(badge).toHaveAccessibleName("Blocked by 2 tickets");
  expect(badge).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(badge);
  expect(badge).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByTestId(`blocked-list-${REPO}-9`)).toHaveTextContent(
    "Open dep",
  );
  fireEvent.keyDown(badge, { key: "Escape" });
  expect(screen.queryByTestId(`blocked-list-${REPO}-9`)).toBeNull();
  fireEvent.click(badge);
  fireEvent.click(badge);
  expect(screen.queryByTestId(`blocked-list-${REPO}-9`)).toBeNull();
});

test("the blocked list says what to do about a closed-unmerged requirement", async () => {
  const message =
    "#41 is closed without merged work; reopen it, link the merged PR, or set `deps.strict_closed: false`";
  await showBoard(
    snap(
      [],
      [
        ticket(9, {
          blocked: true,
          requires: [
            req(41, false, { why: "closed-unmerged", message }),
            req(42, false),
          ],
        }),
        ticket(10, {
          blocked: true,
          requires: [req(41, false, { why: "closed-unmerged", message })],
        }),
      ],
    ),
  );
  // One blocker: the badge is a link with no list, so its title carries the message.
  expect(screen.getByTestId(`blocked-${REPO}-10`).title).toContain(
    "link the merged PR",
  );
  fireEvent.click(screen.getByTestId(`blocked-${REPO}-9`));
  await flush();
  expect(screen.getByTestId(`blocked-item-${REPO}-9-41`)).toHaveTextContent(
    "link the merged PR",
  );
});

// Drawer lists

const ISSUES = "https://github.com/owner/alpha/issues";

function expectEntry(
  testid: string,
  n: number,
  title: string,
  stage: string,
  /** Tower holds the ticket (it has a flow or a stage), so the link stays in the app. */
  inTower: boolean,
) {
  const entry = screen.getByTestId(testid);
  for (const text of [`#${n}`, title, stage].filter(Boolean))
    expect(entry).toHaveTextContent(text);
  const anchor = entry.closest("a") ?? entry.querySelector("a");
  expect(anchor).not.toBeNull();
  const href = anchor?.getAttribute("href") ?? "";
  expect(href).toBe(inTower ? `/ticket/owner.alpha/${n}` : `${ISSUES}/${n}`);
}

test("the drawer lists Requires, Required by and Related with links", async () => {
  await showDrawer(
    detail({
      requires: [
        req(40, true, { title: "Met dep", stage: "done", has_flow: true }),
        req(41, false, { title: "Open dep", stage: "queued" }),
      ],
      required_by: [60, 61],
      required_by_links: [link(60, "plan", true), link(61, "queued")],
      related: [70, 71],
      related_links: [link(70, "ship", true), link(71, "")],
    }),
  );

  expect(screen.getByTestId("links-requires")).toHaveTextContent("Requires");
  expect(screen.getByTestId("links-required-by")).toHaveTextContent(
    "Required by",
  );
  expect(screen.getByTestId("links-related")).toHaveTextContent("Related");

  expectEntry("link-requires-40", 40, "Met dep", "done", true);
  expectEntry("link-requires-41", 41, "Open dep", "queued", true);
  expectEntry("link-required-by-60", 60, "Linked 60", "plan", true);
  expectEntry("link-required-by-61", 61, "Linked 61", "queued", true);
  expectEntry("link-related-70", 70, "Linked 70", "ship", true);
  expectEntry("link-related-71", 71, "Linked 71", "", false);

  expect(screen.getByTestId("link-requires-40")).toHaveClass("line-through");
  expect(screen.getByTestId("link-requires-41")).not.toHaveClass(
    "line-through",
  );
});

test("a drawer section with no entries is not rendered", async () => {
  await showDrawer(
    detail({ required_by: [61], required_by_links: [link(61, "queued")] }),
  );
  expect(screen.getByTestId("links-required-by")).toBeInTheDocument();
  expect(screen.queryByTestId("links-requires")).toBeNull();
  expect(screen.queryByTestId("links-related")).toBeNull();
});

// Search

function fields(over: Record<string, unknown>): SearchFields {
  return {
    issue: 9,
    title: "Nine",
    stage: "queued",
    priority: 30,
    repo: REPO,
    ...over,
  } as SearchFields;
}

test.each([
  ["requires", "requires"],
  ["required-by", "required_by"],
])("%s:N matches the exact linked number", (term, key) => {
  const f = fields({ [key]: [40, 41] });
  expect(matchesQuery(f, `${term}:40`)).toBe(true);
  expect(matchesQuery(f, `${term}:#41`)).toBe(true);
  expect(matchesQuery(f, `${term}:4`)).toBe(false);
  expect(matchesQuery(f, `${term}:400`)).toBe(false);
  expect(matchesQuery(fields({ [key]: [] }), `${term}:40`)).toBe(false);
  expect(matchesQuery(fields({}), `${term}:40`)).toBe(false);
});

test("requires: and required-by: filter the Board", async () => {
  await showBoard(
    snap(
      [flowRow(12)],
      [
        ticket(9, { requires: [req(40, false)] }),
        ticket(10, { required_by: [50] }),
        ticket(11),
        ticket(12, { state: "launched", requires: [req(40, false)] }),
      ],
    ),
  );
  const shown = () =>
    screen
      .queryAllByTestId(/^card-/)
      .map((e) => e.getAttribute("data-testid"))
      .sort();
  const box = within(screen.getByTestId("filters")).getByRole("searchbox", {
    name: /search/i,
  });

  fireEvent.change(box, { target: { value: "requires:40" } });
  expect(shown()).toEqual([`card-${REPO}-12`, `card-${REPO}-9`]);
  fireEvent.change(box, { target: { value: "required-by:#50" } });
  expect(shown()).toEqual([`card-${REPO}-10`]);
});
