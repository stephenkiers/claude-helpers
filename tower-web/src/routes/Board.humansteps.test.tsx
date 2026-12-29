import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import type { HumanStepsView, NeedsEntry, Snapshot } from "../types";
import { Board } from "./Board";

type StepView = HumanStepsView["steps"][number];

function step(id: string, status: StepView["status"]): StepView {
  return {
    id,
    text: `Task ${id}`,
    asks: null,
    when: "before_build",
    source: "issue",
    status,
    reason: null,
    via: null,
    ticked_in_issue: false,
    in_issue: true,
    has_result: false,
    can_reopen: false,
    stale: false,
  };
}

const waiting: NeedsEntry = {
  repo: "alpha",
  issue: 12,
  kind: "your_steps",
  status: "human_steps",
  priority: 30,
  cards: [],
  waiting_secs: 60,
  title: "Ticket twelve",
  flow: "12-ticket-aaaa",
  stage: "worktree",
  since: "2026-12-01T10:00:00+00:00",
  reason: null,
  steps: {
    gate: "before_build",
    total: 3,
    done: 1,
    dropped: 0,
    open: 2,
    steps_only: false,
    notes: [],
    proposal: null,
    steps: [
      step("aaaa1111", "done"),
      step("bbbb2222", "open"),
      step("cccc3333", "open"),
    ],
  },
};

const snapshot = {
  repos: ["alpha"],
  view: { repos: {} },
  flows: {
    alpha: [
      {
        name: "12-ticket-aaaa",
        repo: "alpha",
        issue: 12,
        title: "Ticket twelve",
        stage: "worktree",
        status: "waiting_human",
        priority: 30,
        epic: null,
        in_state_secs: 60,
        stale: false,
        worktree: null,
        created: "2026-12-01T10:00:00+00:00",
      },
    ],
  },
  needs: { top: [waiting], rest: {}, entries: [waiting] },
  counts: {},
  tickets: {},
} as Snapshot;

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: unknown) => {
      const body = String(url) === "/api/snapshot" ? snapshot : {};
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

test("the card of a ticket with three steps and one done shows 'your turn (1/3)'", async () => {
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <Board />
    </QueryClientProvider>,
  );

  expect(await screen.findByTestId("card-alpha-12")).toHaveTextContent(
    "your turn (1/3)",
  );
});

test("a stopped ticket with steps left keeps its 'stopped' label, not 'your turn'", async () => {
  const stopped: NeedsEntry = { ...waiting, kind: "problem", cls: "failed" };
  const snap = {
    ...snapshot,
    flows: {
      alpha: (snapshot.flows.alpha ?? []).map((f) => ({
        ...f,
        status: "stopped",
        stop_cls: "failed",
      })),
    },
    needs: { top: [stopped], rest: {}, entries: [stopped] },
  } as Snapshot;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: unknown) => {
      const body = String(url) === "/api/snapshot" ? snap : {};
      return new Response(JSON.stringify(body), { status: 200 });
    }),
  );
  render(
    <QueryClientProvider
      client={
        new QueryClient({ defaultOptions: { queries: { retry: false } } })
      }
    >
      <Board />
    </QueryClientProvider>,
  );

  const card = await screen.findByTestId("card-alpha-12");
  expect(card).toHaveTextContent(/stopped/i);
  expect(card).not.toHaveTextContent("your turn");
});
