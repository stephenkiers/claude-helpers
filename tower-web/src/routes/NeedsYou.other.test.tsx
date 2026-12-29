// The Needs you page also lists tickets that need you but have no entry (a failed launch);
// a ready epic gets its own card among the ranked rows.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { qk } from "../queries";
import { renderInRouter } from "../test-router";
import type { NeedsEntry, Snapshot, TicketRow } from "../types";
import { NeedsYou } from "./NeedsYou";

function ticket(issue: number, over: Partial<TicketRow> = {}): TicketRow {
  return {
    issue,
    title: `Ticket ${issue}`,
    priority: 30,
    requires: [],
    required_by: [],
    related: [],
    waits_on_steps: [],
    epic: null,
    added: "2026-12-02T00:00:00+00:00",
    state: "launched",
    needs_you: false,
    needs_you_kind: null,
    ...over,
  };
}

function launchFailed(issue: number, title: string): TicketRow {
  return ticket(issue, {
    title,
    state: "launch_failed",
    registry_state: "launch_failed",
    ticket_state: "not_started",
    needs_you: true,
    needs_you_kind: "problem",
  });
}

async function show(
  tickets: Record<string, TicketRow[]>,
  entries: NeedsEntry[] = [],
  hidden: string[] = [],
) {
  const snapshot: Snapshot = {
    repos: ["alpha", "beta"],
    view: {
      repos: Object.fromEntries(hidden.map((r) => [r, { shown: false }])),
    },
    flows: {},
    needs: { top: entries, rest: {}, entries },
    counts: {},
    tickets,
  };
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  // The row's own priority and effective priority come from the cached snapshot (useTicketRef).
  client.setQueryData(qk.snapshot, snapshot);
  await renderInRouter(
    <QueryClientProvider client={client}>
      <NeedsYou snapshot={snapshot} />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  sessionStorage.clear();
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 200 })),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

test("a failed launch with no entry is listed with no button, not Nothing is waiting", async () => {
  await show({ alpha: [launchFailed(11, "Broken launch")] });
  const other = within(screen.getByTestId("other-needs-you"));
  expect(other.getByText("Also needs you")).toBeInTheDocument();
  expect(other.getByText(/Broken launch/)).toBeInTheDocument();
  expect(other.getByText(/launch failed/)).toBeInTheDocument();
  expect(other.queryByRole("button")).toBeNull();
  expect(screen.queryByText(/Nothing is waiting on you/)).toBeNull();
});

test("a ready epic is a card with a Close button, ranked by priority", async () => {
  const epic = ticket(20, {
    title: "Finished epic",
    priority: 65,
    kind: "epic",
    state: "ready_to_close",
    registry_state: "ready_to_close",
    ticket_state: "ready_to_close",
    needs_you: true,
    needs_you_kind: "information",
    requires: [{ issue: 21, title: "Part one", met: true, why: "closed" }],
  });
  const stop = (issue: number, score: number): NeedsEntry => ({
    repo: "alpha",
    issue,
    kind: "problem",
    status: "stopped",
    priority: score,
    score,
    cards: [],
    waiting_secs: 60,
    title: `Stopped ${issue}`,
    flow: `${issue}-thing-aaaa`,
    stage: "implement",
    since: "2026-12-01T10:00:00+00:00",
    reason: "check failed",
  });
  await show({ alpha: [epic] }, [stop(30, 90), stop(31, 30)]);
  const card = screen.getByTestId("epic-close-card");
  expect(card).toHaveTextContent("Part one");
  expect(
    within(card).getByRole("button", { name: "Close issue #20" }),
  ).toBeEnabled();
  expect(screen.queryByTestId("other-needs-you")).toBeNull();
  const text = document.body.textContent ?? "";
  expect(text.indexOf("Stopped 30")).toBeLessThan(
    text.indexOf("Finished epic"),
  );
  expect(text.indexOf("Finished epic")).toBeLessThan(
    text.indexOf("Stopped 31"),
  );
});

test("a ticket that is already an entry, or in a hidden repo, is not listed", async () => {
  const entry: NeedsEntry = {
    repo: "alpha",
    issue: 12,
    kind: "problem",
    status: "stopped",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: "Already an entry",
    flow: "12-thing-aaaa",
    stage: "implement",
    since: "2026-12-01T10:00:00+00:00",
    reason: "check failed",
  };
  await show(
    {
      alpha: [
        ticket(12, {
          title: "Already an entry",
          needs_you: true,
          needs_you_kind: "problem",
        }),
        launchFailed(11, "Listed launch"),
      ],
      beta: [launchFailed(13, "Hidden launch")],
    },
    [entry],
    ["beta"],
  );
  const other = screen.getByTestId("other-needs-you");
  expect(other).toHaveTextContent("Listed launch");
  expect(other).not.toHaveTextContent("Already an entry");
  expect(other).not.toHaveTextContent("Hidden launch");
});

test("with no such ticket the section is absent", async () => {
  await show({ alpha: [ticket(14)] });
  expect(screen.queryByTestId("other-needs-you")).toBeNull();
});

function search(text: string) {
  fireEvent.change(screen.getByLabelText("Search"), {
    target: { value: text },
  });
}

test("status:stopped and kind:stop keep a launch-failed row, kind:question hides it", async () => {
  await show({ alpha: [launchFailed(11, "Broken launch")] });
  search("status:stopped");
  expect(screen.getByTestId("other-needs-you")).toHaveTextContent(
    "Broken launch",
  );
  search("kind:stop");
  expect(screen.getByTestId("other-needs-you")).toHaveTextContent(
    "Broken launch",
  );
  search("kind:question");
  expect(screen.queryByTestId("other-needs-you")).toBeNull();
});

test("a row with stored priority 30 and effective 100 shows Urgent and counts as urgent hidden", async () => {
  const raised = ticket(15, {
    title: "Raised ticket",
    needs_you: true,
    needs_you_kind: "problem",
    state: "stopped",
    registry_state: "stopped",
    priority_reason: { own: 30, effective: 100, inherited_from: [16] },
  });
  const entry: NeedsEntry = {
    repo: "alpha",
    issue: 15,
    kind: "problem",
    status: "stopped",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: "Raised ticket",
    flow: "15-thing-aaaa",
    stage: "implement",
    since: "2026-12-01T10:00:00+00:00",
    reason: "check failed",
  };
  await show({ alpha: [raised] }, [entry]);
  expect(screen.getByText(/Urgent/)).toBeInTheDocument();
  search("kind:question");
  expect(screen.getByText(/1 urgent hidden/)).toBeInTheDocument();
});
