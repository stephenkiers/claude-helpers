// markerOf and markerText: the one status marker a ticket's card shows, and its exact wording.
import { expect, test } from "vitest";
import {
  isLaunchFailed,
  type Marker,
  markerOf,
  markerText,
  ticketStateOf,
} from "./ticketStatus";
import type {
  NeedsYouKind,
  ReadableFlowRow,
  RequirementLink,
  Suitability,
  TicketRow,
} from "./types";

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

function needing(kind: NeedsYouKind, over: Partial<TicketRow> = {}): TicketRow {
  return row({ needs_you: true, needs_you_kind: kind, ...over });
}

function flow(over: Partial<ReadableFlowRow> = {}): ReadableFlowRow {
  return {
    name: "12-flow",
    repo: "alpha",
    issue: 12,
    title: "Ticket 12",
    stage: "build",
    status: "running",
    ...over,
  };
}

const unmet: RequirementLink = { issue: 7, met: false, why: "open" };
const met: RequirementLink = { issue: 8, met: true, why: "merged" };
const notFit: Suitability = {
  state: "declined",
  reason: "not wanted",
  copy_prompt: "p",
  text_sha: "s",
};
const readyEpic = needing("information", {
  kind: "epic",
  registry_state: "ready_to_close",
  ticket_state: "ready_to_close",
});

function shown(marker: Marker): string | null {
  const text = markerText(marker);
  return text && `${text.icon} ${text.word}`;
}

test.each<[string, Marker, string | null]>([
  ["problem", markerOf(needing("problem")), "! Problem"],
  ["decision", markerOf(needing("decision")), "? Decide"],
  ["merge", markerOf(needing("merge")), "⇄ Merge"],
  ["information", markerOf(needing("information")), "i Review"],
  ["your steps", markerOf(needing("your_steps")), "☐ Your turn"],
  ["ready epic", markerOf(readyEpic), "⇄ Close epic"],
  ["nothing needed", markerOf(row({ needs_you: false })), null],
  ["no row or flow", markerOf(undefined), null],
  [
    "not for flow3, on the row",
    markerOf(needing("problem", { suitability: notFit })),
    "? Decide",
  ],
  [
    "not for flow3, on the flow",
    markerOf(
      needing("problem"),
      flow({ status: "stopped", suitability: notFit }),
    ),
    "? Decide",
  ],
  [
    "a stopped flow with no row",
    markerOf(undefined, flow({ status: "stopped" })),
    "! Problem",
  ],
  ["set aside", markerOf(needing("problem"), undefined, true), null],
  [
    "set aside and not for flow3",
    markerOf(needing("problem", { suitability: notFit }), undefined, true),
    null,
  ],
])("%s", (_name, marker, expected) => {
  expect(shown(marker)).toBe(expected);
});

test.each<[string, Marker]>([
  ["problem", markerOf(needing("problem", { blocked: true }))],
  [
    "not for flow3",
    markerOf(needing("problem", { blocked: true, suitability: notFit })),
  ],
  ["set aside", markerOf(needing("merge", { blocked: true }), undefined, true)],
])("blocked wins over %s", (_name, marker) => {
  expect(shown(marker)).toBe("⊘ Blocked");
});

test("a blocked marker names the unmet requirements only", () => {
  expect(markerOf(row({ blocked: true, requires: [met, unmet] }))).toEqual({
    tag: "blocked",
    blockers: [unmet],
  });
});

test("the server's blocked wins when it disagrees with requires", () => {
  expect(markerOf(row({ blocked: false, requires: [unmet] })).tag).toBe("none");
  expect(markerOf(row({ blocked: true, requires: [met] })).tag).toBe("blocked");
});

test.each([
  ["queued", "not_started"],
  ["launch_failed", "not_started"],
  ["launched", "running"],
  ["done", "done"],
  ["ready_to_close", "ready_to_close"],
  ["removed", null],
])("without ticket_state, %s maps to %s", (state, expected) => {
  expect(ticketStateOf(row({ state }))).toBe(expected);
  // registry_state is read before the old `state`
  expect(ticketStateOf(row({ state: "other", registry_state: state }))).toBe(
    expected,
  );
});

test("ticket_state wins when present, null included", () => {
  expect(ticketStateOf(row({ ticket_state: "done" }))).toBe("done");
  expect(ticketStateOf(row({ ticket_state: null }))).toBeNull();
});

test("isLaunchFailed reads registry_state, then state", () => {
  expect(isLaunchFailed(row({ state: "launch_failed" }))).toBe(true);
  expect(
    isLaunchFailed(row({ state: "launch_failed", registry_state: "launched" })),
  ).toBe(false);
});
