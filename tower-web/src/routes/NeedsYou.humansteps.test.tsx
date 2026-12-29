import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { HumanStepsView, NeedsEntry, Snapshot } from "../types";
import { NeedsYou } from "./NeedsYou";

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

function entry(over: Partial<NeedsEntry>): NeedsEntry {
  return {
    repo: "alpha",
    issue: 12,
    kind: "decision",
    status: "waiting_human",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: "Ticket twelve",
    flow: "12-ticket-aaaa",
    stage: "worktree",
    since: "2026-12-01T10:00:00+00:00",
    reason: null,
    ...over,
  };
}

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 200 })),
  );
});
afterEach(() => vi.unstubAllGlobals());

test("a ticket with three steps and one done is one collapsed 'your turn' row", () => {
  const steps = [
    step("aaaa1111", "done"),
    step("bbbb2222", "open"),
    step("cccc3333", "open"),
  ];
  // Only the top row starts expanded, so another ticket goes first.
  const top = [
    entry({ issue: 5, title: "Ticket five", flow: "5-ticket-bbbb" }),
    entry({
      kind: "your_steps",
      status: "human_steps",
      steps: {
        gate: "before_build",
        total: 3,
        done: 1,
        dropped: 0,
        open: 2,
        steps_only: false,
        notes: [],
        proposal: null,
        steps,
      },
    }),
  ];
  const snapshot = {
    repos: ["alpha"],
    view: { repos: {} },
    flows: {},
    needs: { top, rest: {} },
    counts: {},
  } as Snapshot;

  render(
    <QueryClientProvider client={new QueryClient()}>
      <NeedsYou snapshot={snapshot} />
    </QueryClientProvider>,
  );

  const rows = screen.getAllByTestId("ticket-alpha-12");
  expect(rows).toHaveLength(1);
  const row = within(rows[0] as HTMLElement);
  expect(row.getByRole("button", { name: /Ticket twelve/ })).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  expect(row.getByText(/your turn/)).toBeVisible();
  expect(row.getByText(/3 things for you to do, 1 done/)).toBeVisible();
});
