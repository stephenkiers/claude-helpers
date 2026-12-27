// notify.ts with the server's ticket-row fields (needs_you, needs_you_kind).
import { afterEach, expect, test, vi } from "vitest";
import {
  allNeeds,
  createNotifier,
  needsCount,
  needsKeys,
  newNeedsKeys,
} from "./notify";
import type {
  FlowRow,
  FlowStatus,
  NeedsYouKind,
  Snapshot,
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
    epic: null,
    added: "2026-12-02T00:00:00+00:00",
    state: "launched",
    ...over,
  };
}

function needing(kind: NeedsYouKind, over: Partial<TicketRow> = {}): TicketRow {
  return row({ needs_you: true, needs_you_kind: kind, ...over });
}

/** A ticket whose launch failed for good, as the server sends it: no flow, a `problem`. */
const launchFailed = needing("problem", {
  state: "launch_failed",
  registry_state: "launch_failed",
  ticket_state: "not_started",
  attempts: 3,
  last_error: "no worktree",
});

function flow(repo: string, status: FlowStatus): FlowRow {
  return {
    repo,
    issue: 12,
    name: "12-flow",
    title: "Ticket 12",
    stage: "plan",
    status,
  };
}

function snap(
  tickets: Record<string, TicketRow[]>,
  flows: Record<string, FlowRow[]> = {},
  hidden: string[] = [],
): Snapshot {
  return {
    repos: ["alpha", "beta"],
    view: {
      repos: Object.fromEntries(hidden.map((r) => [r, { shown: false }])),
    },
    flows,
    tickets,
    needs: { top: [], rest: {} },
    counts: {},
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  document.title = "Tower";
});

const CASES: [string, TicketRow, FlowStatus | null, string][] = [
  ["decision", needing("decision"), "waiting_human", "question"],
  ["merge", needing("merge"), "merge_gate", "merge_gate"],
  ["problem", needing("problem"), "stopped", "stop"],
  ["information", needing("information"), null, "information"],
  ["launch_failed", launchFailed, null, "stop"],
];

test.each(CASES)(
  "a row that needs you is one item: %s",
  (_name, ticket, status, kind) => {
    const s = snap(
      { alpha: [ticket] },
      status ? { alpha: [flow("alpha", status)] } : {},
    );
    expect(allNeeds(s)).toHaveLength(1);
    expect([...needsKeys(s)]).toEqual([`alpha#12:${kind}`]);
  },
);

test("a done flow listed before a waiting flow does not hide the server's need", () => {
  const s = snap(
    { alpha: [needing("decision")] },
    {
      alpha: [flow("alpha", "done"), flow("alpha", "waiting_human")],
    },
  );
  const items = allNeeds(s);
  expect(items).toHaveLength(1);
  expect(items[0]).toMatchObject({
    repo: "alpha",
    issue: 12,
    kind: "question",
  });
  expect(newNeedsKeys(new Set(), s)).toEqual(["alpha#12:question"]);
});

test("needs_you false suppresses the ticket's stopped flow", () => {
  const s = snap(
    { alpha: [row({ needs_you: false, needs_you_kind: null })] },
    { alpha: [flow("alpha", "stopped")] },
  );
  expect(allNeeds(s)).toEqual([]);
  expect(needsCount(s)).toBe(0);
});

function stubNotification() {
  const ctor = vi.fn();
  // biome-ignore lint/complexity/useArrowFunction: the code calls it with new
  const N = function (title: string, options?: unknown) {
    ctor(title, options);
  };
  vi.stubGlobal(
    "Notification",
    Object.assign(N, { permission: "granted", requestPermission: vi.fn() }),
  );
  return ctor;
}

test("a hidden repo's row is in needsKeys but never notified or counted", () => {
  const ctor = stubNotification();
  const n = createNotifier();
  n.update(snap({}, {}, ["beta"]));
  const s = snap({ beta: [launchFailed] }, {}, ["beta"]);
  n.update(s);
  expect(needsKeys(s).has("beta#12:stop")).toBe(true);
  expect(needsCount(s)).toBe(0);
  expect(document.title).toBe("Tower");
  expect(ctor).not.toHaveBeenCalled();
});

test("a newly launch-failed ticket notifies once and is in the tab count", () => {
  const ctor = stubNotification();
  const n = createNotifier();
  n.update(
    snap({
      alpha: [row({ state: "queued", needs_you: false, needs_you_kind: null })],
    }),
  );
  const failed = snap({ alpha: [launchFailed] });
  n.update(failed);
  n.update(failed);
  expect(ctor).toHaveBeenCalledTimes(1);
  expect(ctor).toHaveBeenCalledWith(
    "Tower: Ticket 12",
    expect.objectContaining({ body: "alpha #12 needs you" }),
  );
  expect(document.title).toBe("(1) Tower");
});
