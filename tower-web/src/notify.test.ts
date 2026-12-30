// notify.ts: the pure needs count the tab title and the notifier read.
//
//   isNotifiable(snapshot, item): repo shown. A hidden repo is never counted, priority 100 included (#1130).
//   needsCount(snapshot): notifiable needs.top entries plus every needs.rest count.
//   updateTitle(snapshot): sets document.title to "(N) Tower" or "Tower" at zero; "alpha · Tower" when only alpha is shown.
//
// Production shape (scripts/tower/needs.py): a hidden repo's items are NOT in needs.top (nor counted in
// needs.rest); they only show up as flow rows.
import { afterEach, beforeEach, expect, test } from "vitest";
import { isNotifiable, needsCount, updateTitle } from "./notify";
import type { FlowRow, NeedsEntry, Snapshot } from "./types";

function entry(over: Partial<NeedsEntry> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue: 1,
    kind: "decision",
    status: "waiting_human",
    priority: 30,
    cards: [],
    waiting_secs: 10,
    title: "Ticket one",
    flow: "1-ticket-aaaa",
    stage: "plan",
    since: "2026-12-01T10:00:00+00:00",
    reason: null,
    ...over,
  } as NeedsEntry;
}

function flow(
  over: Partial<FlowRow> & { repo: string; issue: number },
): FlowRow {
  return {
    name: `${over.issue}-flow`,
    title: `Flow ${over.issue}`,
    stage: "plan",
    status: "waiting_human",
    ...over,
  } as FlowRow;
}

function snap(
  top: NeedsEntry[],
  hidden: string[] = [],
  flows: FlowRow[] = [],
): Snapshot {
  const repos: Record<string, { shown?: boolean }> = {};
  for (const r of hidden) repos[r] = { shown: false };
  const byRepo: Record<string, FlowRow[]> = {};
  for (const f of flows) {
    byRepo[f.repo] = [...(byRepo[f.repo] ?? []), f];
  }
  return {
    repos: ["alpha", "beta"],
    view: { repos },
    flows: byRepo,
    needs: { top, rest: {} },
    counts: {},
  } as unknown as Snapshot;
}

test("isNotifiable: shown, hidden, hidden-urgent", () => {
  const s = snap([], ["beta"]);
  expect(isNotifiable(s, entry())).toBe(true);
  expect(isNotifiable(s, entry({ repo: "beta" }))).toBe(false);
  expect(isNotifiable(s, entry({ repo: "beta", priority: 100 }))).toBe(false);
});

test("needsCount counts notifiable entries only", () => {
  const s = snap(
    [
      entry(),
      entry({ issue: 2 }),
      entry({ repo: "beta", issue: 3 }),
      entry({ repo: "beta", issue: 4, priority: 100 }),
    ],
    ["beta"],
  );
  expect(needsCount(s)).toBe(2);
});

test("needsCount includes the counts beyond the top", () => {
  const s = snap([entry()]);
  s.needs.rest = { alpha: { decision: 2, problem: 1 } };
  expect(needsCount(s)).toBe(4);
});

test("needsCount counts no hidden-repo entry, stopped flows included", () => {
  const s = snap(
    [entry()],
    ["beta"],
    [
      flow({ repo: "beta", issue: 5, status: "stopped" }),
      flow({ repo: "beta", issue: 6, status: "waiting_human" }),
    ],
  );
  expect(needsCount(s)).toBe(1);
});

// ---- tab title ----

beforeEach(() => {
  document.title = "Tower";
});

afterEach(() => {
  document.title = "Tower";
});

test("tab title carries the count and clears at zero", () => {
  updateTitle(snap([entry(), entry({ issue: 2 }), entry({ issue: 3 })]));
  expect(document.title).toBe("(3) Tower");
  updateTitle(snap([]));
  expect(document.title).toBe("Tower");
});

test("the tab title counts a single entry without a Notification API", () => {
  expect(() => updateTitle(snap([entry()]))).not.toThrow();
  expect(document.title).toBe("(1) Tower");
});

test("the tab title leaves hidden-repo entries out of the count", () => {
  updateTitle(snap([entry({ repo: "beta", issue: 3 })], ["beta"]));
  expect(document.title).toBe("alpha · Tower");
});
