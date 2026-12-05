// Assumed interface (the implementer writes notify.ts):
//
//   Pure core (no DOM, no globals):
//     export function needsKeys(snapshot: Snapshot): Set<string>
//       One key per entry of snapshot.needs.top, regardless of repo visibility: `${repo}#${issue}:${kind}`.
//     export function isNotifiable(snapshot: Snapshot, entry: NeedsEntry): boolean
//       true when the entry's repo is shown (snapshot.view.repos[repo]?.shown !== false) OR entry.priority is
//       "urgent". Hidden, non-urgent entries are false.
//     export function newNeedsKeys(prev: Set<string> | null, snapshot: Snapshot): string[]
//       prev === null means first load: returns []. Otherwise the keys of notifiable entries whose key is not
//       in prev (each once, in needs.top order).
//     export function needsCount(snapshot: Snapshot): number
//       The number of notifiable entries in snapshot.needs.top.
//
//   Side-effecting shell (uses the global Notification and document.title, both mockable):
//     export function createNotifier(): { update(snapshot: Snapshot): void }
//       Holds the previous key set (starts null). Each update(snapshot):
//         1. sets document.title to "Tower" when needsCount is 0, otherwise `(${count}) Tower`;
//         2. if Notification.permission === "default" and this notifier has not asked yet, calls
//            Notification.requestPermission() once (never again from this notifier, whatever the answer);
//         3. if Notification.permission === "granted", constructs one `new Notification(title, options)` per
//            key from newNeedsKeys(prev, snapshot): title is a string containing the entry's title,
//            options.tag is the key;
//         4. stores needsKeys(snapshot) as the new prev (so the first update never notifies).
//       When Notification is undefined, update still sets the title and never throws.
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  createNotifier,
  isNotifiable,
  needsCount,
  needsKeys,
  newNeedsKeys,
} from "./notify";
import type { NeedsEntry, Snapshot } from "./types";

function entry(over: Partial<NeedsEntry> = {}): NeedsEntry {
  return {
    repo: "alpha",
    issue: 1,
    kind: "question",
    priority: "normal",
    cards: [],
    waiting_secs: 10,
    title: "Ticket one",
    flow: "1-ticket-aaaa",
    stage: "plan",
    since: "2026-12-01T10:00:00+00:00",
    reason: null,
    ...over,
  };
}

function snap(top: NeedsEntry[], hidden: string[] = []): Snapshot {
  const repos: Record<string, { shown?: boolean }> = {};
  for (const r of hidden) repos[r] = { shown: false };
  return {
    repos: ["alpha", "beta"],
    view: { repos },
    flows: {},
    needs: { top, rest: {} },
    counts: {},
  };
}

test("needsKeys has one key per entry, hidden repos included", () => {
  const keys = needsKeys(
    snap([entry(), entry({ repo: "beta", issue: 2, kind: "stop" })], ["beta"]),
  );
  expect([...keys].sort()).toEqual(["alpha#1:question", "beta#2:stop"]);
});

test("No notification on first load", () => {
  expect(newNeedsKeys(null, snap([entry(), entry({ issue: 2 })]))).toEqual([]);
});

test("a key not in prev is new; known keys are not", () => {
  const prev = new Set(["alpha#1:question"]);
  expect(
    newNeedsKeys(
      prev,
      snap([entry(), entry({ issue: 2, kind: "merge_gate" })]),
    ),
  ).toEqual(["alpha#2:merge_gate"]);
});

test("A new item in a hidden repo notifies only when urgent", () => {
  const prev = new Set<string>();
  const hiddenNormal = entry({ repo: "beta", issue: 7 });
  const hiddenUrgent = entry({ repo: "beta", issue: 8, priority: "urgent" });
  expect(newNeedsKeys(prev, snap([hiddenNormal], ["beta"]))).toEqual([]);
  expect(
    newNeedsKeys(prev, snap([hiddenNormal, hiddenUrgent], ["beta"])),
  ).toEqual(["beta#8:question"]);
});

test("a shown repo notifies for any priority", () => {
  expect(newNeedsKeys(new Set(), snap([entry({ priority: "low" })]))).toEqual([
    "alpha#1:question",
  ]);
});

test("isNotifiable: shown, hidden, hidden-urgent", () => {
  const s = snap([], ["beta"]);
  expect(isNotifiable(s, entry())).toBe(true);
  expect(isNotifiable(s, entry({ repo: "beta" }))).toBe(false);
  expect(isNotifiable(s, entry({ repo: "beta", priority: "urgent" }))).toBe(
    true,
  );
});

test("a hidden item that later becomes shown does not notify as new", () => {
  const e = entry({ repo: "beta", issue: 3 });
  const prev = needsKeys(snap([e], ["beta"]));
  expect(newNeedsKeys(prev, snap([e], []))).toEqual([]);
});

test("needsCount counts notifiable entries only", () => {
  const s = snap(
    [
      entry(),
      entry({ issue: 2 }),
      entry({ repo: "beta", issue: 3 }),
      entry({ repo: "beta", issue: 4, priority: "urgent" }),
    ],
    ["beta"],
  );
  expect(needsCount(s)).toBe(3);
});

// ---- side-effecting shell ----

const ctor = vi.fn();
const requestPermission = vi.fn();

function stubNotification(permission: string) {
  ctor.mockReset();
  requestPermission.mockReset();
  requestPermission.mockResolvedValue(permission);
  const N = function (this: unknown, title: string, options?: unknown) {
    ctor(title, options);
  } as unknown as {
    permission: string;
    requestPermission: typeof requestPermission;
  };
  N.permission = permission;
  N.requestPermission = requestPermission;
  vi.stubGlobal("Notification", N);
}

beforeEach(() => {
  document.title = "Tower";
});

afterEach(() => {
  vi.unstubAllGlobals();
});

test("notifier: first update sets the title but notifies nothing", () => {
  stubNotification("granted");
  const n = createNotifier();
  n.update(snap([entry(), entry({ issue: 2 })]));
  expect(document.title).toBe("(2) Tower");
  expect(ctor).not.toHaveBeenCalled();
});

test("notifier: a later new key raises one notification with title and tag", () => {
  stubNotification("granted");
  const n = createNotifier();
  n.update(snap([entry()]));
  n.update(snap([entry(), entry({ issue: 2, title: "Second ticket" })]));
  expect(ctor).toHaveBeenCalledTimes(1);
  const [title, options] = ctor.mock.calls[0] as [string, { tag: string }];
  expect(title).toContain("Second ticket");
  expect(options.tag).toBe("alpha#2:question");
  expect(document.title).toBe("(2) Tower");
});

test("notifier: the same key is not notified twice", () => {
  stubNotification("granted");
  const n = createNotifier();
  n.update(snap([]));
  const s = snap([entry()]);
  n.update(s);
  n.update(s);
  expect(ctor).toHaveBeenCalledTimes(1);
});

test("notifier: hidden-repo item notifies only when urgent", () => {
  stubNotification("granted");
  const n = createNotifier();
  n.update(snap([], ["beta"]));
  n.update(snap([entry({ repo: "beta", issue: 5 })], ["beta"]));
  expect(ctor).not.toHaveBeenCalled();
  n.update(
    snap(
      [
        entry({ repo: "beta", issue: 5 }),
        entry({ repo: "beta", issue: 6, priority: "urgent" }),
      ],
      ["beta"],
    ),
  );
  expect(ctor).toHaveBeenCalledTimes(1);
  expect((ctor.mock.calls[0] as [string, { tag: string }])[1].tag).toBe(
    "beta#6:question",
  );
});

test("permission is asked once, not on every update", () => {
  stubNotification("default");
  const n = createNotifier();
  n.update(snap([]));
  n.update(snap([entry()]));
  n.update(snap([entry(), entry({ issue: 2 })]));
  expect(requestPermission).toHaveBeenCalledTimes(1);
  expect(ctor).not.toHaveBeenCalled();
});

test("permission is not asked when already granted or denied", () => {
  stubNotification("granted");
  createNotifier().update(snap([]));
  stubNotification("denied");
  const n = createNotifier();
  n.update(snap([]));
  n.update(snap([entry()]));
  expect(requestPermission).not.toHaveBeenCalled();
  expect(ctor).not.toHaveBeenCalled();
});

test("tab title carries the count and clears at zero", () => {
  stubNotification("granted");
  const n = createNotifier();
  n.update(snap([entry(), entry({ issue: 2 }), entry({ issue: 3 })]));
  expect(document.title).toBe("(3) Tower");
  n.update(snap([]));
  expect(document.title).toBe("Tower");
});

test("without a Notification API the title still updates", () => {
  vi.stubGlobal("Notification", undefined);
  const n = createNotifier();
  expect(() => n.update(snap([entry()]))).not.toThrow();
  expect(document.title).toBe("(1) Tower");
});
