// needsYouTickets, boardNeedsYou and repoNeedsCount: which tickets count as needing the human.
import { expect, test } from "vitest";
import { boardNeedsYou, needsYouTickets, repoNeedsCount } from "./needsYouView";
import type { NeedsEntry, Snapshot, TicketRow } from "./types";

function row(issue: number, over: Partial<TicketRow> = {}): TicketRow {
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
    registry_state: "launched",
    needs_you: true,
    needs_you_kind: "problem",
    ...over,
  };
}

function entry(repo: string, issue: number): NeedsEntry {
  return {
    repo,
    issue,
    kind: "problem",
    status: "stopped",
    priority: 30,
    cards: [],
    waiting_secs: 0,
    title: `Ticket ${issue}`,
    flow: `${issue}-flow`,
    stage: "build",
    since: "2026-12-02T00:00:00+00:00",
    reason: null,
  };
}

function snapshot(over: Partial<Snapshot> = {}): Snapshot {
  return {
    repos: ["alpha", "beta"],
    view: { repos: { beta: { shown: false } } },
    flows: {},
    needs: {
      top: [],
      rest: {},
      entries: [entry("alpha", 1), entry("alpha", 2), entry("beta", 1)],
      finished: [entry("alpha", 3)],
      waiting: [entry("alpha", 4)],
    },
    counts: {},
    tickets: {
      alpha: [
        row(1), // also an entry: listed once
        row(2, { blocked: true }),
        row(3), // finished
        row(4), // waiting on another ticket
        row(5, { registry_state: "launch_failed" }), // no entry
        row(6, { registry_state: "removed" }),
        row(7, { needs_you: false, needs_you_kind: null }), // a stop Tower is retrying
        row(8, { blocked: true }),
      ],
      beta: [
        row(1),
        row(2),
        row(3, { blocked: true }),
        row(4, { registry_state: "removed" }),
        row(5, { needs_you: false }),
      ],
    },
    ...over,
  };
}

const issues = (list: { repo: string; issue: number }[]) =>
  list.map((t) => `${t.repo}#${t.issue}`);

test("needsYouTickets lists the entries and the other needs-you rows, each once", () => {
  expect(issues(needsYouTickets(snapshot()))).toEqual([
    "alpha#1",
    "alpha#2",
    "alpha#5",
    "alpha#8",
  ]);
});

test("needsYouTickets falls back to needs.top when an older server sends no entries", () => {
  const old = snapshot({
    needs: { top: [entry("alpha", 1), entry("beta", 1)], rest: {} },
  });
  expect(issues(needsYouTickets(old))).toEqual(["alpha#1"]);
});

test("boardNeedsYou drops the blocked tickets", () => {
  expect(issues(boardNeedsYou(snapshot()))).toEqual(["alpha#1", "alpha#5"]);
});

test("repoNeedsCount counts a repo's unblocked needs-you rows, shown or hidden", () => {
  expect(repoNeedsCount(snapshot(), "beta")).toBe(2);
  // Every needs-you row counts (#1, #3, #4, #5), listed in entries or not.
  expect(repoNeedsCount(snapshot(), "alpha")).toBe(4);
  expect(repoNeedsCount(snapshot(), "unknown")).toBe(0);
});
