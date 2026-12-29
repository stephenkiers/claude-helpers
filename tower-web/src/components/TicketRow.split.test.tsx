// TicketRow keeps its behaviour with the merge gate, stop box and row state split into their own files.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { NeedsEntry } from "../types";
import { TicketRow } from "./TicketRow";

function entry(over: Partial<NeedsEntry> = {}): NeedsEntry {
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
    stage: "plan",
    since: "2026-12-01T10:00:00+00:00",
    reason: null,
    ...over,
  };
}

const gate = () =>
  entry({
    kind: "merge",
    status: "merge_gate",
    stage: "merge_gate",
    head: "abcdef123456",
  });
const stop = () =>
  entry({
    kind: "problem",
    status: "stopped",
    stage: "implement",
    reason: "checks failed",
  });

let client: QueryClient;

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({}), { status: 200 })),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

function Harness({ value }: { value: NeedsEntry }) {
  const [expanded, setExpanded] = useState(true);
  return (
    <QueryClientProvider client={client}>
      <TicketRow
        entry={value}
        worktree={null}
        expanded={expanded}
        onToggle={() => setExpanded((open) => !open)}
      />
    </QueryClientProvider>
  );
}

const button = (name: string) => screen.queryByRole("button", { name });
const toggle = (expanded: boolean) =>
  fireEvent.click(screen.getByRole("button", { expanded }));

const GATE_ACTIONS = [
  "Merge",
  "Send back",
  "Finish with Sonnet",
  "Finish by hand",
  "Stop",
];

test("a merge_gate entry renders the merge gate actions, which collapse and expand", () => {
  render(<Harness value={gate()} />);
  for (const name of GATE_ACTIONS) expect(button(name)).toBeInTheDocument();
  expect(button("Resume")).not.toBeInTheDocument();

  toggle(true);
  for (const name of GATE_ACTIONS) expect(button(name)).not.toBeInTheDocument();

  toggle(false);
  for (const name of GATE_ACTIONS) expect(button(name)).toBeInTheDocument();
});

test("a stop entry renders the stop actions, which collapse and expand", () => {
  render(<Harness value={stop()} />);
  expect(screen.getByTestId("stop-summary")).toHaveTextContent("checks failed");
  expect(button("Resume")).toBeInTheDocument();
  expect(button("Merge")).not.toBeInTheDocument();

  toggle(true);
  expect(button("Resume")).not.toBeInTheDocument();

  toggle(false);
  expect(button("Resume")).toBeInTheDocument();
});

test.each([
  { field: "Notes", make: gate },
  { field: "Reply", make: () => entry() },
])(
  "text typed in $field survives collapsing and a new entry object",
  ({ field, make }) => {
    const { rerender } = render(<Harness value={make()} />);
    const box = () => screen.getByRole("textbox", { name: field });
    fireEvent.change(box(), { target: { value: "keep these words" } });

    toggle(true);
    rerender(<Harness value={{ ...make(), waiting_secs: 120 }} />);
    toggle(false);

    expect(box()).toHaveValue("keep these words");
  },
);
