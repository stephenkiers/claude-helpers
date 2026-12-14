import { PRIORITY_DEFAULT, PRIORITY_URGENT } from "./priority";
import {
  isReadable,
  type NeedsKind,
  type Priority,
  type Snapshot,
} from "./types";

/** One thing waiting on the human, from needs.top or from a flow row. */
export interface NeedItem {
  repo: string;
  issue: number;
  kind: NeedsKind;
  priority: Priority;
  title: string;
}

const KIND_OF_STATUS: Record<string, NeedsKind> = {
  waiting_human: "question",
  merge_gate: "merge_gate",
  stopped: "stop",
};

// Same preference as scripts/tower/needs.py when one issue has several needs.
const KIND_RANK: Record<NeedsKind, number> = {
  merge_gate: 0,
  question: 1,
  stop: 2,
};

function keyOf(e: { repo: string; issue: number; kind: string }): string {
  return `${e.repo}#${e.issue}:${e.kind}`;
}

/**
 * The full needs set, hidden repos included: needs.top (only the first few per repo, and hidden non-urgent
 * items left out) plus every flow waiting on the human. One item per repo#issue, preferring
 * merge_gate > question > stop.
 */
export function allNeeds(snapshot: Snapshot): NeedItem[] {
  const byIssue = new Map<string, NeedItem>();
  const put = (item: NeedItem) => {
    const id = `${item.repo}#${item.issue}`;
    const have = byIssue.get(id);
    if (!have || KIND_RANK[item.kind] < KIND_RANK[have.kind]) {
      byIssue.set(id, item);
    }
  };
  for (const e of snapshot.needs.top) {
    put({
      repo: e.repo,
      issue: e.issue,
      kind: e.kind,
      priority: e.priority,
      title: e.title,
    });
  }
  for (const [repo, rows] of Object.entries(snapshot.flows)) {
    const tickets = snapshot.tickets?.[repo] ?? [];
    for (const r of rows) {
      if (!isReadable(r)) continue;
      const kind = KIND_OF_STATUS[r.status];
      if (!kind) continue;
      const ticket = tickets.find((t) => t.issue === r.issue);
      put({
        repo,
        issue: r.issue,
        kind,
        priority: ticket?.priority ?? r.priority ?? PRIORITY_DEFAULT,
        title: r.title,
      });
    }
  }
  return [...byIssue.values()];
}

/** One key per need, hidden repos included: `${repo}#${issue}:${kind}`. */
export function needsKeys(snapshot: Snapshot): Set<string> {
  return new Set(allNeeds(snapshot).map(keyOf));
}

export function isNotifiable(
  snapshot: Snapshot,
  entry: { repo: string; priority: Priority },
): boolean {
  return (
    snapshot.view.repos[entry.repo]?.shown !== false ||
    entry.priority >= PRIORITY_URGENT
  );
}

/**
 * Keys of notifiable needs that were not in `prev` (null on first load: nothing is new). `prev` holds hidden
 * needs too, so showing a hidden repo again does not announce what was already waiting.
 */
export function newNeedsKeys(
  prev: Set<string> | null,
  snapshot: Snapshot,
): string[] {
  if (prev === null) return [];
  const out: string[] = [];
  for (const e of allNeeds(snapshot)) {
    const k = keyOf(e);
    if (isNotifiable(snapshot, e) && !prev.has(k) && !out.includes(k)) {
      out.push(k);
    }
  }
  return out;
}

/** Notifiable needs plus all stops: the full set including all stop entries (even from hidden repos), never fewer than the server's top plus its counts beyond the top. */
export function needsCount(snapshot: Snapshot): number {
  const full = allNeeds(snapshot).filter((e) => {
    // Always count stops (even from hidden repos)
    if (e.kind === "stop") return true;
    // Otherwise check if notifiable
    return isNotifiable(snapshot, e);
  }).length;
  const top = snapshot.needs.top.filter((e) => {
    // Always count stops (even from hidden repos)
    if (e.kind === "stop") return true;
    // Otherwise check if notifiable
    return isNotifiable(snapshot, e);
  }).length;
  let rest = 0;
  for (const kinds of Object.values(snapshot.needs.rest)) {
    for (const n of Object.values(kinds)) rest += n;
  }
  return Math.max(full, top + rest);
}

/** The browser's notification permission, or "unsupported" without the Notification API. */
export function notificationPermission():
  | NotificationPermission
  | "unsupported" {
  return typeof Notification === "undefined"
    ? "unsupported"
    : Notification.permission;
}

/** Ask for notification permission. Call it from a user gesture (a button), never from a timer. */
export async function requestNotificationPermission(): Promise<
  NotificationPermission | "unsupported"
> {
  if (typeof Notification === "undefined") return "unsupported";
  try {
    return await Notification.requestPermission();
  } catch {
    return Notification.permission;
  }
}

export function createNotifier(): { update(snapshot: Snapshot): void } {
  let prev: Set<string> | null = null;
  return {
    update(snapshot: Snapshot): void {
      const count = needsCount(snapshot);
      document.title = count === 0 ? "Tower" : `(${count}) Tower`;
      if (notificationPermission() === "granted") {
        const items = allNeeds(snapshot);
        for (const k of newNeedsKeys(prev, snapshot)) {
          const e = items.find((x) => keyOf(x) === k);
          new Notification(`Tower: ${e?.title ?? k}`, {
            tag: k,
            body: `${e?.repo ?? ""} #${e?.issue ?? ""} needs you`,
          });
        }
      }
      prev = needsKeys(snapshot);
    },
  };
}
