// A fake Tower server and the whole app over it, for tests that go through the real routes.
// Use with fake timers: `flush` moves them on.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { act, render } from "@testing-library/react";
import { vi } from "vitest";
import { createAppRouter } from "./App";
import { TOKEN_KEY } from "./api";
import type {
  CommandRecord,
  FlowDetail,
  LineupTicket,
  NeedsEntry,
  QuestionCard,
  ReadableFlowRow,
  Receipt,
  Snapshot,
  TicketRow,
} from "./types";

export function ticketRow(
  over: Partial<TicketRow> & { issue: number },
): TicketRow {
  return {
    title: `Ticket ${over.issue}`,
    priority: 30,
    requires: [],
    required_by: [],
    related: [],
    waits_on_steps: [],
    epic: null,
    added: "2026-12-01T10:00:00+00:00",
    state: "queued",
    ...over,
  };
}

export function flowRow(
  over: Partial<ReadableFlowRow> & { issue: number },
): ReadableFlowRow {
  return {
    name: `${over.issue}-thing-aaaa`,
    repo: "alpha",
    title: `Ticket ${over.issue}`,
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

export function flowDetail(over: Partial<FlowDetail> = {}): FlowDetail {
  return {
    name: "12-thing-aaaa",
    repo: "alpha",
    issue: 12,
    title: "Ticket 12",
    stage: "implement",
    status: "running",
    review_round: 0,
    sendbacks: 0,
    cost_usd: 0.75,
    created: "2026-12-01T10:00:00+00:00",
    last_activity: "2026-12-01T11:55:00+00:00",
    total_secs: 6900,
    in_state_secs: 300,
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
    ...over,
  };
}

export function questionCard(id: string): QuestionCard {
  return {
    id,
    status: "open",
    kind: "approach",
    stage: "plan",
    ticket: { issue: 12, title: "Ticket", purpose: "Purpose", stage: "plan" },
    decision: `Question ${id}?`,
    why: `Context ${id}`,
    options: [
      { id: "a", label: `Alpha ${id}`, consequence: "does a" },
      { id: "b", label: `Beta ${id}`, consequence: "does b" },
    ],
    experts: [],
    recommended: "a",
    themes: [],
    similar: [],
  };
}

export function needsEntry(over: Partial<NeedsEntry> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue: 12,
    kind: "decision",
    status: "waiting_human",
    priority: 30,
    cards: [questionCard("q1")],
    waiting_secs: 60,
    title: "Ticket 12",
    flow: "12-thing-aaaa",
    stage: "plan",
    since: "2026-12-01T10:00:00+00:00",
    reason: null,
    ...over,
  };
}

export function snapshotOf(over: Partial<Snapshot> = {}): Snapshot {
  return {
    repos: ["alpha"],
    view: { repos: {} },
    flows: {},
    needs: { top: [], rest: {} },
    counts: {},
    tickets: {},
    ...over,
  };
}

/** A snapshot whose needs-you list is `entries`. */
export function asking(
  entries: NeedsEntry[],
  over: Partial<Snapshot> = {},
): Snapshot {
  return snapshotOf({ needs: { top: entries, rest: {}, entries }, ...over });
}

export interface Post {
  path: string;
  body: { repo?: string; kind?: string; payload?: unknown; shown?: boolean };
}

/** What the fake server answers; change it between polls. */
export class FakeTower {
  flows: Record<string, FlowDetail> = {};
  queue: LineupTicket[] = [];
  /** By command id. A missing one answers 404, as before the orchestrator lists it. */
  commands: Record<string, CommandRecord> = {};
  receipts: Record<string, Receipt> = {};
  posts: Post[] = [];
  gets: string[] = [];

  constructor(public snapshot: Snapshot) {}

  /** The bodies posted to /api/command. */
  get sent() {
    return this.posts
      .filter((p) => p.path === "/api/command")
      .map((p) => p.body);
  }

  private answer(url: URL, init?: RequestInit): unknown {
    const { pathname: path, searchParams: q } = url;
    if (init?.method === "POST") {
      this.posts.push({ path, body: JSON.parse(String(init.body)) });
      return path === "/api/command" ? { id: `cmd${this.sent.length}` } : {};
    }
    this.gets.push(path + url.search);
    switch (path) {
      case "/api/snapshot":
        return this.snapshot;
      case "/api/flow":
        return this.flows[q.get("flow") ?? ""];
      case "/api/command":
        return this.commands[q.get("id") ?? ""];
      case "/api/receipt":
        return this.receipts[q.get("id") ?? ""];
      case "/api/check-queue":
        return this.queue;
      case "/api/timeline":
        return [];
      default:
        return {};
    }
  }

  install() {
    sessionStorage.setItem(TOKEN_KEY, "tok");
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: unknown, init?: RequestInit) => {
        const body = this.answer(
          new URL(String(input), "http://tower.test"),
          init,
        );
        return body === undefined
          ? new Response(JSON.stringify({ error: "not found" }), {
              status: 404,
            })
          : new Response(JSON.stringify(body), { status: 200 });
      }),
    );
  }
}

export async function flush(ms = 20) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

/** The app at the last of `urls`, with the earlier ones behind it in the history. */
export async function openApp(tower: FakeTower, ...urls: string[]) {
  tower.install();
  const history = createMemoryHistory({ initialEntries: urls });
  const router = createAppRouter(history);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  await flush();
  return {
    ...view,
    history,
    router,
    at: () => history.location.pathname + history.location.search,
    async go(href: string) {
      await act(async () => {
        history.push(href);
      });
      await flush();
    },
  };
}

/** For afterEach. */
export function resetTower() {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  sessionStorage.clear();
  localStorage.clear();
}
