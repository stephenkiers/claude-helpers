// #786: the epic group in the web UI. "Make this a rule for epic #N" on an answered card, the reused-answers
// list with each one's overrule command, and Needs you's "Group by epic" toggle.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "./api";
import { FlowDetail } from "./components/FlowDetail";
import { groupByEpic, NO_EPIC } from "./epicGroups";
import { NeedsYou } from "./routes/NeedsYou";
import type { FlowDetail as Detail, NeedsEntry, Snapshot } from "./types";

function detail(over: Partial<Detail> = {}): Detail {
  return {
    name: "7-alpha-seven-aaaa",
    repo: "alpha",
    issue: 7,
    title: "Alpha seven",
    stage: "implement",
    status: "running",
    review_round: 0,
    sendbacks: 0,
    cost_usd: 0,
    created: "2026-12-04T10:00:00+00:00",
    last_activity: "2026-12-04T11:55:00+00:00",
    total_secs: 60,
    in_state_secs: 60,
    alive: true,
    priority: 30,
    epic: "#100 The epic",
    worktree: null,
    branch: null,
    base: null,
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
    answered_questions: [
      {
        id: "q1",
        ts: "2026-12-04T11:00:00+00:00",
        stage: "plan",
        question: "Which wood?",
        answer: "Oak",
        source: "human",
        options: ["oak", "pine"],
      },
      {
        id: "q2",
        ts: "2026-12-04T11:01:00+00:00",
        stage: "plan",
        question: "Which nails?",
        answer: "Steel",
        source: "epic:r3",
        options: ["steel", "brass"],
      },
    ],
    ...over,
  };
}

function entry(over: Partial<NeedsEntry> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue: 1,
    kind: "problem",
    status: "stopped",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: "Ticket one",
    flow: "1-one-aaaa",
    stage: "plan",
    since: "2026-12-01T10:00:00+00:00",
    reason: "stopped",
    epic: null,
    ...over,
  };
}

function snap(entries: NeedsEntry[]): Snapshot {
  return {
    repos: ["alpha"],
    view: { repos: {} },
    flows: {},
    needs: { top: entries, rest: {}, entries },
    counts: {},
  } as unknown as Snapshot;
}

const fetchMock = vi.fn();
let current: Detail;

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function wrap(node: React.ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return <QueryClientProvider client={client}>{node}</QueryClientProvider>;
}

function posted(): { repo: string; kind: string; payload: unknown }[] {
  return fetchMock.mock.calls
    .filter((c) => String(c[0]) === "/api/command")
    .map((c) => JSON.parse(String((c[1] as RequestInit).body)));
}

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u === "/api/command") return json({ id: "cmd1" });
    if (u.startsWith("/api/command?"))
      return json({ id: "cmd1", kind: "make_rule", status: "pending" });
    if (u === "/api/check-queue") return json([]);
    if (u.startsWith("/api/flow?")) return json(current);
    return json({});
  });
  vi.stubGlobal("fetch", fetchMock);
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

test("an answered card of a ticket in an epic group sends make_rule with the question and answer", async () => {
  current = detail({ epic_group: 100 });
  render(wrap(<FlowDetail repo="alpha" flow="7-alpha-seven-aaaa" />));
  const buttons = await screen.findAllByRole("button", {
    name: "Make this a rule for epic #100",
  });
  // Only the human answer gets one: the reused answer already is a ruling.
  expect(buttons).toHaveLength(1);
  fireEvent.click(buttons[0] as HTMLElement);
  expect(posted()).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(posted()).toEqual([
      {
        repo: "alpha",
        kind: "make_rule",
        payload: { issue: 7, epic: 100, text: "Which wood?: Oak" },
      },
    ]),
  );
});

test("a ticket in no epic group has no make-rule button", async () => {
  current = detail({ epic_group: null });
  render(wrap(<FlowDetail repo="alpha" flow="7-alpha-seven-aaaa" />));
  await screen.findAllByTestId("answered-question");
  expect(
    screen.queryByRole("button", { name: /Make this a rule/ }),
  ).not.toBeInTheDocument();
});

test("reused answers are listed with the overrule command flow3 prints", async () => {
  current = detail();
  render(wrap(<FlowDetail repo="alpha" flow="7-alpha-seven-aaaa" />));
  const list = await screen.findByTestId("reused-answers");
  const rows = within(list).getAllByTestId("reused-answer");
  expect(rows).toHaveLength(1);
  expect(rows[0]).toHaveTextContent("Which nails?");
  expect(rows[0]).toHaveTextContent(
    "python3 -m scripts.flow3 overrule 7 q2 '<steel|brass>' --repo alpha --reason 'WHY'",
  );
});

test("no reused answers, no reused list", async () => {
  current = detail({
    answered_questions: [detail().answered_questions[0] as never],
  });
  render(wrap(<FlowDetail repo="alpha" flow="7-alpha-seven-aaaa" />));
  await screen.findAllByTestId("answered-question");
  expect(screen.queryByTestId("reused-answers")).not.toBeInTheDocument();
});

test("groupByEpic keeps order within a group and puts No epic last", () => {
  const got = groupByEpic(
    [
      { n: 1, e: null },
      { n: 2, e: "#100 A" },
      { n: 3, e: "#200 B" },
      { n: 4, e: "#100 A" },
      { n: 5, e: "  " },
    ],
    (x) => x.e,
  );
  expect(got.map((g) => [g.label, g.items.map((x) => x.n)])).toEqual([
    ["#100 A", [2, 4]],
    ["#200 B", [3]],
    [NO_EPIC, [1, 5]],
  ]);
});

test("Needs you groups entries by epic only when the toggle is on", () => {
  render(
    wrap(
      <NeedsYou
        snapshot={snap([
          entry({ issue: 1, title: "Ticket one", epic: "#100 Walls" }),
          entry({ issue: 2, title: "Ticket two", flow: "2-two-aaaa" }),
          entry({
            issue: 3,
            title: "Ticket three",
            flow: "3-three-aaaa",
            epic: "#100 Walls",
          }),
        ])}
      />,
    ),
  );
  expect(screen.queryByTestId("epic-heading")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("checkbox", { name: "Group by epic" }));
  const headings = screen.getAllByTestId("epic-heading");
  expect(headings).toHaveLength(2);
  expect(headings[0]).toHaveTextContent("#100 Walls");
  expect(headings[1]).toHaveTextContent(NO_EPIC);
  const inOrder = [
    headings[0] as HTMLElement,
    screen.getByTestId("ticket-alpha-1"),
    screen.getByTestId("ticket-alpha-3"),
    headings[1] as HTMLElement,
    screen.getByTestId("ticket-alpha-2"),
  ];
  for (let i = 1; i < inOrder.length; i++) {
    expect(
      (inOrder[i - 1] as HTMLElement).compareDocumentPosition(
        inOrder[i] as HTMLElement,
      ) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  }
});
