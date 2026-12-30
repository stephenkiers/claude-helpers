// notify.ts counts exactly the server's needs.entries for shown repos and only sets the tab title.
import { afterEach, expect, test, vi } from "vitest";
import { needsCount, updateTitle } from "./notify";
import type { NeedsEntry, Snapshot } from "./types";

function entry(issue: number, over: Record<string, unknown> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue,
    kind: "problem",
    status: "stopped",
    priority: 30,
    cards: [],
    waiting_secs: 60,
    title: `Ticket ${issue}`,
    flow: `${issue}-thing-aaaa`,
    stage: "implement",
    since: "2026-12-04T11:59:00+00:00",
    reason: "it stopped",
    ...over,
  } as unknown as NeedsEntry;
}

const fourKinds = [
  entry(1, { kind: "decision", status: "waiting_human" }),
  entry(2, { kind: "merge", status: "merge_gate" }),
  entry(3, { kind: "problem", status: "stopped" }),
  entry(4, {
    kind: "information",
    status: "ready_to_close",
    flow: null,
    stage: null,
    since: null,
    reason: "every requirement is met",
  }),
];

// beta is hidden. alpha has waiting flow rows (7, 8) that no entry names.
function snapshot(entries: NeedsEntry[]): Snapshot {
  const row = (issue: number, status: "waiting_human" | "stopped") => ({
    name: `${issue}-thing-aaaa`,
    repo: "alpha",
    issue,
    title: `Ticket ${issue}`,
    stage: "implement",
    status,
  });
  return {
    repos: ["alpha", "beta"],
    view: { repos: { beta: { shown: false } } },
    flows: { alpha: [row(7, "waiting_human"), row(8, "stopped")] },
    needs: { top: entries.slice(0, 3), rest: {}, entries },
    counts: {},
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

test("needsCount counts the shown-repo entries of all four kinds and nothing else", () => {
  const hidden = entry(9, { repo: "beta", priority: 100 });
  expect(needsCount(snapshot([...fourKinds, hidden]))).toBe(4);
});

test("updateTitle sets the count, clears it at zero, and raises no notification", () => {
  const ctor = vi.fn();
  vi.stubGlobal(
    "Notification",
    class {
      static permission = "granted";
      static requestPermission = vi.fn();
      constructor() {
        ctor();
      }
    },
  );
  document.title = "Tower";

  updateTitle(snapshot(fourKinds.slice(0, 1)));
  expect(document.title).toBe("(1) alpha · Tower");
  updateTitle(snapshot(fourKinds));
  expect(document.title).toBe("(4) alpha · Tower");
  updateTitle(snapshot([]));
  expect(document.title).toBe("alpha · Tower");
  expect(ctor).not.toHaveBeenCalled();
});
