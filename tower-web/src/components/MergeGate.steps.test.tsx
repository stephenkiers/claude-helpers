// The shared merge gate (components/MergeGate.tsx) and the stop card both carry the ticket's human steps (#1292).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { HumanStepsView, NeedsEntry } from "../types";
import { TicketRow } from "./TicketRow";

type StepView = HumanStepsView["steps"][number];

function step(id: string, status: StepView["status"]): StepView {
  return {
    id,
    text: `Task ${id}`,
    asks: null,
    when: "before_merge",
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

function steps(list: StepView[]): HumanStepsView {
  const n = (s: StepView["status"]) =>
    list.filter((x) => x.status === s).length;
  return {
    gate: null,
    total: list.length,
    done: n("done"),
    dropped: n("dropped"),
    open: n("open"),
    steps_only: false,
    notes: [],
    proposal: null,
    steps: list,
  };
}

function entry(over: Partial<NeedsEntry> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue: 12,
    kind: "merge",
    status: "merge_gate",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: "Ticket twelve",
    flow: "12-ticket-aaaa",
    stage: "ship",
    since: "2026-12-01T10:00:00+00:00",
    reason: null,
    head: "abc1234def567890000011112222333344445555",
    ...over,
  };
}

let client: QueryClient;
let record: Record<string, unknown> | null;

function row(e: NeedsEntry, expanded = true) {
  return (
    <QueryClientProvider client={client}>
      <TicketRow
        entry={e}
        worktree={null}
        expanded={expanded}
        onToggle={() => {}}
      />
    </QueryClientProvider>
  );
}

const button = (name: string) => screen.getByRole("button", { name });

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  record = null;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST" && url === "/api/command")
        return new Response(JSON.stringify({ id: "cmd-1" }), { status: 200 });
      if (url.startsWith("/api/command?") && record)
        return new Response(JSON.stringify(record), { status: 200 });
      if (url.startsWith("/api/step-prompt"))
        return new Response(JSON.stringify({ prompt: "p" }), { status: 200 });
      return new Response(JSON.stringify({ error: "not found" }), {
        status: 404,
      });
    }),
  );
});

afterEach(() => vi.unstubAllGlobals());

test("a merge gate with steps left shows the panel and turns Merge off", () => {
  render(
    row(
      entry({
        steps: steps([step("aaaa1111", "open"), step("bbbb2222", "done")]),
      }),
    ),
  );
  expect(screen.getByText("Task aaaa1111")).toBeInTheDocument();
  expect(
    screen.getByText("Merge is off: 1 step left for you"),
  ).toBeInTheDocument();
  expect(button("Merge")).toBeDisabled();
});

test("a merge gate with every step finished leaves Merge on and says nothing is left", () => {
  render(
    row(
      entry({
        steps: steps([step("aaaa1111", "done"), step("bbbb2222", "dropped")]),
      }),
    ),
  );
  expect(screen.queryByText(/Merge is off/)).toBeNull();
  expect(button("Merge")).toBeEnabled();
});

test("the merge gate's steps panel stays closed while the card is collapsed", () => {
  render(row(entry({ steps: steps([step("aaaa1111", "open")]) }), false));
  expect(screen.queryByText("Task aaaa1111")).toBeNull();
});

test("a stopped card shows the steps panel when expanded and not when collapsed", () => {
  const stop = entry({
    kind: "problem",
    status: "stopped",
    cls: "failed",
    steps: steps([step("aaaa1111", "open")]),
  });
  const open = render(row(stop));
  expect(screen.getByText("Task aaaa1111")).toBeInTheDocument();
  open.unmount();
  render(row(stop, false));
  expect(screen.queryByText("Task aaaa1111")).toBeNull();
});

test("a stopped card without steps shows no panel", () => {
  render(row(entry({ kind: "problem", status: "stopped", cls: "failed" })));
  expect(screen.queryByText(/of \d+ done/)).toBeNull();
});

test("when the server refuses a merge over open steps, its message is shown and Merge stays", async () => {
  const detail = "1 step is still open: finish or drop it before merging";
  record = {
    id: "cmd-1",
    kind: "merge",
    status: "error",
    detail,
    submitted_at: "2026-12-01T10:01:00+00:00",
    finished_at: "2026-12-01T10:01:01+00:00",
    receipt_id: null,
  };
  // The UI would not offer Merge here, so the steps arrive finished: the server's view is what it refuses on.
  render(row(entry({ steps: steps([step("aaaa1111", "done")]) })));
  fireEvent.click(button("Merge"));
  fireEvent.click(button("Confirm merge"));
  await waitFor(() =>
    expect(screen.getByTestId("ticket-alpha-12")).toHaveTextContent(detail),
  );
  expect(button("Merge")).toBeEnabled();
});
