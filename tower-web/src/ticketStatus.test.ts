// needsYouKind(row, flow): whether a ticket needs a human, and why.
import { expect, test } from "vitest";
import { type NeedsYouFlow, needsYouKind } from "./ticketStatus";
import type { Hold, NeedsYouKind, TicketRow } from "./types";

const ticketHold: Hold = {
  id: "ticket-12",
  repo: "alpha",
  scope: "ticket",
  target: 12,
  reason: "waiting on a design call",
  placed_at: "2026-12-15T10:00:00Z",
  placed_by: "human",
};

const shutdownHold: Hold = {
  ...ticketHold,
  id: "shutdown",
  scope: "shutdown",
  reason: "draining for a restart",
  placed_by: "shutdown",
};

function row(over: Partial<TicketRow> = {}): TicketRow {
  return {
    issue: 12,
    title: "Ticket 12",
    priority: 30,
    requires: [],
    required_by: [],
    related: [],
    waits_on_steps: [],
    epic: null,
    added: "2026-12-02T00:00:00+00:00",
    state: "launched",
    ...over,
  };
}

const KINDS: NeedsYouKind[] = ["decision", "problem", "merge", "information"];

test.each(KINDS)("the server's needs_you wins: %s", (kind) => {
  const needs = row({ needs_you: true, needs_you_kind: kind });
  expect(needsYouKind(needs)).toBe(kind);
  expect(needsYouKind(needs, { status: "running" })).toBe(kind);
  expect(
    needsYouKind(
      { ...needs, held: true, held_by: [ticketHold] },
      { status: "stopped", stop_cls: "held", held_by: [ticketHold] },
    ),
  ).toBe(kind);
});

test("needs_you false is null even when the flow is stopped", () => {
  const quiet = row({ needs_you: false, needs_you_kind: null });
  expect(needsYouKind(quiet, { status: "stopped" })).toBeNull();
});

test("a done flow is null even when the row needs a human", () => {
  const needs = row({ needs_you: true, needs_you_kind: "decision" });
  expect(needsYouKind(needs, { status: "done" })).toBeNull();
});

const FALLBACKS: [string, NeedsYouFlow, NeedsYouKind | null][] = [
  ["waiting_human", { status: "waiting_human" }, "decision"],
  ["merge_gate", { status: "merge_gate" }, "merge"],
  ["stopped", { status: "stopped" }, "problem"],
  ["running", { status: "running" }, null],
  [
    "held stop under a placed hold",
    { status: "stopped", stop_cls: "held", held_by: [ticketHold] },
    null,
  ],
  [
    "held stop under a shutdown hold",
    { status: "stopped", stop_cls: "held", held_by: [shutdownHold] },
    null,
  ],
  [
    "held stop with no hold left",
    { status: "stopped", stop_cls: "held", held_by: [] },
    "problem",
  ],
  [
    "held stop that was not restarted",
    {
      status: "stopped",
      stop_cls: "held",
      held_by: [ticketHold],
      shutdown_skip: "not restarted: its worktree is gone",
    },
    "problem",
  ],
  [
    "question under a placed hold",
    { status: "waiting_human", held_by: [ticketHold] },
    "decision",
  ],
];

test.each(FALLBACKS)(
  "without the server field: %s",
  (_name, flow, expected) => {
    // No row at all, and a row from a server that sends no needs_you.
    expect(needsYouKind(undefined, flow)).toBe(expected);
    expect(needsYouKind(row(), flow)).toBe(expected);
  },
);

test("without the server field a ready_to_close epic with no flow is information", () => {
  const epic = row({
    kind: "epic",
    state: "ready_to_close",
    registry_state: "ready_to_close",
    ticket_state: "ready_to_close",
  });
  expect(needsYouKind(epic)).toBe("information");
});
