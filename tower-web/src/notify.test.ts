// notify.ts: pure core plus a side-effecting shell.
//
//   allNeeds(snapshot): the full needs set, hidden repos included: needs.top plus every readable flow whose
//     status is waiting_human / merge_gate / stopped (kind question / merge_gate / stop), one per repo#issue,
//     preferring merge_gate > question > stop. Priority from tickets, then the flow row, else "normal".
//   needsKeys(snapshot): `${repo}#${issue}:${kind}` for every item of allNeeds.
//   isNotifiable(snapshot, item): repo shown, or priority "urgent".
//   newNeedsKeys(prev, snapshot): [] on first load (prev null); else notifiable keys not in prev.
//   needsCount(snapshot): max(notifiable allNeeds, notifiable needs.top + every needs.rest count).
//   requestNotificationPermission(): asks; meant for a button, never called by the notifier itself.
//   createNotifier().update(snapshot): sets document.title, notifies new keys when permission is "granted",
//     stores needsKeys as prev. Never requests permission.
//
// Production shape (scripts/tower/needs.py): a hidden repo's non-urgent item is NOT in needs.top; it only
// shows up as a flow row. Fixtures below follow that shape.
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  allNeeds,
  createNotifier,
  isNotifiable,
  needsCount,
  needsKeys,
  newNeedsKeys,
  requestNotificationPermission,
} from "./notify";
import type { FlowRow, NeedsEntry, Snapshot } from "./types";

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
  // The server leaves a hidden non-urgent item out of needs.top; it is only a flow row.
  const hiddenNormal = flow({ repo: "beta", issue: 7 });
  const hiddenUrgent = entry({ repo: "beta", issue: 8, priority: "urgent" });
  expect(newNeedsKeys(prev, snap([], ["beta"], [hiddenNormal]))).toEqual([]);
  expect(
    newNeedsKeys(prev, snap([hiddenUrgent], ["beta"], [hiddenNormal])),
  ).toEqual(["beta#8:question"]);
});

test("allNeeds covers flows beyond the top, one per issue, merge gate first", () => {
  const items = allNeeds(
    snap(
      [entry({ issue: 1, kind: "stop" })],
      [],
      [
        flow({ repo: "alpha", issue: 1, status: "merge_gate" }),
        flow({ repo: "alpha", issue: 4, status: "stopped" }),
        flow({ repo: "alpha", issue: 5, status: "running" }),
        { name: "bad", repo: "alpha", status: "unreadable", error: "boom" },
      ],
    ),
  );
  expect(items.map((i) => `${i.repo}#${i.issue}:${i.kind}`).sort()).toEqual([
    "alpha#1:merge_gate",
    "alpha#4:stop",
  ]);
});

test("allNeeds takes priority from the ticket, then the flow row", () => {
  const s = snap([], [], [flow({ repo: "beta", issue: 9 })]);
  s.tickets = {
    beta: [
      {
        issue: 9,
        title: "t",
        priority: "urgent",
        depends_on: [],
        epic: null,
        added: "",
        state: "launched",
      },
    ],
  };
  expect(allNeeds(s)[0]?.priority).toBe("urgent");
  expect(
    allNeeds(snap([], [], [flow({ repo: "beta", issue: 9 })]))[0]?.priority,
  ).toBe("normal");
});

test("a fourth waiting item beyond the top 3 notifies", () => {
  const top = [1, 2, 3].map((issue) => entry({ issue }));
  const flows = [1, 2, 3, 4].map((issue) => flow({ repo: "alpha", issue }));
  const prev = needsKeys(snap(top, [], flows.slice(0, 3)));
  expect(newNeedsKeys(prev, snap(top, [], flows))).toEqual([
    "alpha#4:question",
  ]);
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
  // Hidden: absent from needs.top, present as a waiting flow.
  const f = flow({ repo: "beta", issue: 3 });
  const prev = needsKeys(snap([], ["beta"], [f]));
  expect(prev.has("beta#3:question")).toBe(true);
  // Shown again: the server now lists it in needs.top.
  const e = entry({ repo: "beta", issue: 3 });
  expect(newNeedsKeys(prev, snap([e], [], [f]))).toEqual([]);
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

test("needsCount includes the counts beyond the top", () => {
  const s = snap([entry()]);
  s.needs.rest = { alpha: { question: 2, stop: 1 } };
  expect(needsCount(s)).toBe(4);
});

test("needsCount counts hidden-repo stops but not hidden non-stop entries", () => {
  const s = snap(
    [
      entry(),
      entry({ repo: "beta", issue: 5, kind: "stop" }),
      entry({ repo: "beta", issue: 6, kind: "question" }),
    ],
    ["beta"],
  );
  // alpha#1:question (shown, counts)
  // beta#5:stop (hidden but is a stop, counts)
  // beta#6:question (hidden non-stop non-urgent, does not count)
  expect(needsCount(s)).toBe(2);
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
  const hidden = flow({ repo: "beta", issue: 5 });
  n.update(snap([], ["beta"]));
  n.update(snap([], ["beta"], [hidden]));
  expect(ctor).not.toHaveBeenCalled();
  n.update(
    snap(
      [entry({ repo: "beta", issue: 6, priority: "urgent" })],
      ["beta"],
      [hidden],
    ),
  );
  expect(ctor).toHaveBeenCalledTimes(1);
  expect((ctor.mock.calls[0] as [string, { tag: string }])[1].tag).toBe(
    "beta#6:question",
  );
});

test("the notifier never asks for permission itself (only a button may)", () => {
  stubNotification("default");
  const n = createNotifier();
  n.update(snap([]));
  n.update(snap([entry()]));
  expect(requestPermission).not.toHaveBeenCalled();
  expect(ctor).not.toHaveBeenCalled();
});

test("requestNotificationPermission asks and returns the answer", async () => {
  stubNotification("default");
  requestPermission.mockResolvedValue("granted");
  await expect(requestNotificationPermission()).resolves.toBe("granted");
  expect(requestPermission).toHaveBeenCalledTimes(1);
});

test("requestNotificationPermission without the API is unsupported", async () => {
  vi.stubGlobal("Notification", undefined);
  await expect(requestNotificationPermission()).resolves.toBe("unsupported");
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
